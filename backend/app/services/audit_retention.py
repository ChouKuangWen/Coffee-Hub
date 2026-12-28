"""新事件與舊紀錄唯讀盤點共用的保存分類規則。

這裡不直接重分類舊紀錄。分類或期限不明的資料須人工核對，不能作為刪除依據。
"""
from datetime import datetime, timedelta, timezone
import re


HIGH_RISK = {
    'ACCOUNT': {'SELLER_APPLY', 'SELLER_REVIEW', 'USER_ENABLE', 'USER_DISABLE',
                'ROLE_CHANGE', 'UPDATE', 'CREATE', 'DELETE'},
    'USER': {'CREATE', 'ROLE_CHANGE', 'USER_DISABLE'},
    'ORDER': {'SIMULATED_CREATE', 'CREATE', 'CANCEL', 'CANCELLATION_REQUEST',
              'CANCELLATION_REVIEW', 'SPECIAL_CANCEL', 'STATUS_CHANGE', 'SHIP',
              'COMPLETE', 'RECIPIENT_CLEANUP', 'LIFECYCLE_FAILED'},
    'AUDIT': {'RETENTION_CLEANUP'},
}
READS = {'READ', 'SELLER_RECIPIENT_READ', 'ADMIN_MEMBER_READ', 'ADMIN_AUDIT_READ'}
BUSINESS = {
    'PRODUCT': {'CREATE', 'UPDATE', 'DEACTIVATE', 'PRODUCT_UPDATE'},
    'IMAGE': {'CLEANUP', 'IMAGE_ASSOCIATE', 'IMAGE_CLEANUP', 'IMAGE_UPLOAD_INTENT',
              'IMAGE_UPLOAD_READY', 'IMAGE_UPLOAD_UNCONFIRMED', 'IMAGE_DELETE_INTENT',
              'IMAGE_DELETE_COMPLETE', 'IMAGE_CLEANUP_REFERENCED', 'IMAGE_DELETE_RETRY'},
    'USER': {'UPDATE', 'REGISTER'},
    'AUTH': {'REGISTER'},
}
SECURITY_ACTIONS = {'LOGIN', 'LOGIN_FAILED', 'REFRESH_TOKEN', 'LOGOUT', 'ACCESS_DENIED'}


def utc(value):
    if not isinstance(value, datetime):
        return None
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def retention(category, action, at):
    at = utc(at)
    if at is None:
        return 'UNCLASSIFIED', None
    labels = []
    if action in HIGH_RISK.get(category, set()):
        labels.append('HIGH_RISK')
    # 已知的管理異動不能因被標成敏感查閱，就縮短原本應有的保存期限。
    if category == 'SENSITIVE_READ' and action in set().union(*HIGH_RISK.values()):
        labels.append('HIGH_RISK')
    if category in {'SENSITIVE_READ', 'AUDIT', 'USER', 'ORDER'} and action in READS:
        labels.append('SENSITIVE_READ')
    if action in BUSINESS.get(category, set()):
        labels.append('BUSINESS')
    if category in {'AUTH', 'SECURITY', 'ACCOUNT'} and action in SECURITY_ACTIONS:
        labels.append('SECURITY')
    label = next((label for label in ('HIGH_RISK', 'SENSITIVE_READ', 'BUSINESS', 'SECURITY') if label in labels), 'UNCLASSIFIED')
    if label == 'UNCLASSIFIED':
        return label, None
    if label == 'SECURITY':
        try:
            return label, at + timedelta(days=90)
        except OverflowError:
            return 'UNCLASSIFIED', None
    years = 3 if label == 'HIGH_RISK' else 1
    if at.year + years > 9999:
        return 'UNCLASSIFIED', None
    try:
        expiry = at.replace(year=at.year + years)
    except ValueError:
        expiry = at.replace(year=at.year + years, day=28)
    return label, expiry


def cleanup_eligible(row, at):
    created, expiry, at = utc(row.created_at), utc(row.expires_at), utc(at)
    if row.is_held is not False or created is None or expiry is None or created > at:
        return False
    label, expected = retention(row.category, row.action, created)
    # 不默默套用較短的保存政策，也不把未知事件或不一致的歷史期限當成刪除授權。
    # 唯讀盤點可標示這些異常，交由另外核准的程序處理。
    return label != 'UNCLASSIFIED' and row.retention_class == label and expiry == expected and expiry <= at


def inventory_entry(row, at):
    def label(value):
        return value if isinstance(value, str) and re.fullmatch(r'[A-Z_]{1,100}', value) else None
    created, expiry = utc(row.created_at), utc(row.expires_at)
    suggested, proposed = retention(row.category, row.action, created)
    missing = created is None or created > utc(at) or suggested == 'UNCLASSIFIED'
    if missing:
        suggested, proposed = 'UNCLASSIFIED', None
    return {'id': row.id, 'category': label(row.category), 'action': label(row.action),
        'retention_class': label(row.retention_class),
        'expires_at': expiry.isoformat()+'Z' if expiry else None,
        'suggested_retention_class': suggested,
        'suggested_expires_at': proposed.isoformat()+'Z' if proposed else None,
        'basis': 'INSUFFICIENT_TRUSTED_EVENT_OR_TIME' if missing else 'KNOWN_CATEGORY_ACTION_AND_UTC_EVENT_TIME',
        'is_held': row.is_held, 'missing_trusted_information': missing,
        'requires_manual_approval': True}
