"""Versioned checkout content verification; never persist the canonical payload."""
import hashlib
import hmac
import json
import re
from app.core.config import settings


def content_code(checkout, version):
    if not isinstance(version, str) or not re.fullmatch(r'canonical-v1:[a-zA-Z0-9_-]{1,27}', version):
        raise ValueError('CHECKOUT_KEY_VERSION_UNAVAILABLE')
    secret = getattr(settings, 'CHECKOUT_HMAC_KEYS', {}).get(version)
    if not isinstance(secret, str) or len(secret.encode('utf-8')) < 32:
        raise ValueError('CHECKOUT_KEY_UNAVAILABLE')
    payload = {'items': [[i.cart_item_id, i.quantity] for i in sorted(checkout.items, key=lambda i: i.cart_item_id)],
               'recipient': {key: getattr(checkout.recipient, key).strip() for key in ('name', 'phone', 'address')}}
    encoded = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    return hmac.new(secret.encode('utf-8'), encoded, hashlib.sha256).hexdigest()
