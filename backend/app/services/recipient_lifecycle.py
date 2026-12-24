"""Shared read-only recipient policy. No data reconstruction or database writes."""
from datetime import datetime, timedelta, timezone

TERMINAL = ('已取消', '已完成')


def utc(value):
    if not isinstance(value, datetime):
        return None
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def values(order):
    return order.recipient_name, order.recipient_phone, order.recipient_address


def held(order):
    return bool(order.recipient_hold and isinstance(order.recipient_hold_ref, str)
                and order.recipient_hold_ref.strip())


def expired(order, at):
    terminal, at = utc(order.terminal_at), utc(at)
    return (order.status in TERMINAL and terminal is not None and at is not None
            and terminal <= at - timedelta(days=90) and not held(order))


def recipient_state(order, at):
    if order.recipient_cleared_at is not None:
        return 'cleared'
    if all(value is None for value in values(order)):
        return 'missing'
    if expired(order, at):
        return 'expired'
    return 'missing' if any(value is None for value in values(order)) else 'provided'


def cleanup_status(order, at):
    """Conservative write authorization; return only a fixed diagnostic code."""
    if order.recipient_cleared_at is not None:
        return 'ALREADY_CLEARED'
    if order.status not in TERMINAL:
        return 'NOT_TERMINAL'
    if all(value is None for value in values(order)):
        return 'MISSING_RECIPIENT'
    if order.recipient_hold is not False or order.recipient_hold_ref:
        return 'HELD' if held(order) else 'HOLD_REVIEW_REQUIRED'
    terminal, created, at = utc(order.terminal_at), utc(order.created_at), utc(at)
    if terminal is None or created is None or terminal < created or terminal > at:
        return 'TERMINAL_TIME_REVIEW_REQUIRED'
    return 'ELIGIBLE' if expired(order, at) else 'NOT_DUE'
