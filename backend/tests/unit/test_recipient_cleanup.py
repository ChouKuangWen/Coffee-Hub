import asyncio
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4
import pytest
from tests.unit.test_account_permissions import isolated_app


def order(**changes):
    return SimpleNamespace(**(dict(status='已完成', terminal_at=datetime(2026, 1, 1),
        created_at=datetime(2025, 12, 1), recipient_cleared_at=None,
        recipient_name='Fictional', recipient_phone='000', recipient_address='Fictional',
        recipient_hold=False, recipient_hold_ref=None) | changes))


@pytest.mark.parametrize('delta,eligible', [(timedelta(days=89), False),
    (timedelta(days=90, microseconds=-1), False), (timedelta(days=90), True),
    (timedelta(days=91), True)])
@pytest.mark.parametrize('status', ['已取消', '已完成'])
def test_recipient_exact_boundary(isolated_app, delta, eligible, status):
    from app.services.recipient_lifecycle import cleanup_status, recipient_state
    row = order(status=status)
    at = row.terminal_at + delta
    assert (cleanup_status(row, at) == 'ELIGIBLE') == eligible
    assert recipient_state(row, at) == ('expired' if eligible else 'provided')


@pytest.mark.parametrize('change,expected', [
    ({'status': '待出貨'}, 'NOT_TERMINAL'), ({'status': '已出貨'}, 'NOT_TERMINAL'),
    ({'terminal_at': None}, 'TERMINAL_TIME_REVIEW_REQUIRED'),
    ({'terminal_at': datetime(2020, 1, 1)}, 'TERMINAL_TIME_REVIEW_REQUIRED'),
    ({'terminal_at': datetime(2040, 1, 1)}, 'TERMINAL_TIME_REVIEW_REQUIRED'),
    ({'recipient_hold': True, 'recipient_hold_ref': 'approved-ref'}, 'HELD'),
    ({'recipient_hold': True}, 'HOLD_REVIEW_REQUIRED'),
    ({'recipient_hold_ref': 'unresolved-ref'}, 'HOLD_REVIEW_REQUIRED'),
    ({'recipient_name': None, 'recipient_phone': None, 'recipient_address': None}, 'MISSING_RECIPIENT'),
    ({'recipient_cleared_at': datetime(2026, 4, 1)}, 'ALREADY_CLEARED')])
def test_recipient_legacy_hold_and_state(isolated_app, change, expected):
    from app.services.recipient_lifecycle import cleanup_status
    assert cleanup_status(order(**change), datetime(2026, 5, 1)) == expected


def test_utc_hold_release_and_shared_read_policy(isolated_app, monkeypatch):
    from app.services import recipient_lifecycle as life, order_query_service as query
    row = order(terminal_at=datetime(2026, 1, 1, 8, tzinfo=timezone(timedelta(hours=8))),
                recipient_hold=True, recipient_hold_ref='approved-ref')
    at = datetime(2026, 4, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(query, 'now', lambda: at)
    assert life.recipient_state(row, at) == 'provided'
    state, masked, recipient = query.recipient_view(row, True)
    assert state == 'provided' and masked and recipient.phone == recipient.address == '***'
    row.recipient_hold, row.recipient_hold_ref = False, None
    assert life.cleanup_status(row, at) == 'ELIGIBLE'
    assert query.recipient_view(row, False) == ('expired', False, None)
    row.recipient_name = row.recipient_phone = row.recipient_address = None
    assert life.recipient_state(row, at) == 'missing'
    row.recipient_cleared_at = at
    assert life.recipient_state(row, at) == 'cleared'


@pytest.mark.parametrize('fault', ['flush', 'commit', 'rollback'])
def test_cleanup_failure_has_no_success_and_safe_diagnostic(isolated_app, monkeypatch, caplog, fault):
    from app.services import recipient_cleanup_service as service
    ids = Mock(); ids.scalars.return_value.all.return_value = [10]
    row = Mock(); row.scalar_one_or_none.return_value = order()
    db = SimpleNamespace(execute=AsyncMock(side_effect=[ids, row, Mock()]),
        rollback=AsyncMock(), commit=AsyncMock(), invalidate=AsyncMock())
    audit = AsyncMock()
    monkeypatch.setattr(service, 'record_required_action', audit)
    if fault == 'flush': audit.side_effect = RuntimeError('private payload')
    else: db.commit.side_effect = RuntimeError('private payload')
    if fault == 'rollback': db.rollback.side_effect = RuntimeError('private payload')
    request = SimpleNamespace(state=SimpleNamespace(request_id=str(uuid4())))
    async def run():
        with pytest.raises(service.RecipientCleanupFailed, match='RECIPIENT_CLEANUP_FAILED'):
            await service.cleanup_recipients(db, request, after_id=0, through_id=100,
                dry_run=False, at=datetime(2026, 5, 1))
    asyncio.run(run())
    assert 'private payload' not in caplog.text
    db.rollback.assert_awaited()
    if fault == 'rollback': db.invalidate.assert_awaited_once()


def test_cli_scope_mismatch_never_connects(isolated_app, monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location('cleanup_recipients_cli', Path('scripts/cleanup_recipients.py'))
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    monkeypatch.setenv('APP_ENV', 'test')
    monkeypatch.setenv('RECIPIENT_CLEANUP_DATABASE_URL', 'mysql+asyncmy://test:private@127.0.0.1:19999/wrong')
    monkeypatch.setenv('RECIPIENT_CLEANUP_APPROVED_SCOPE', json.dumps(dict(environment='test',
        database='approved', server_uuid='test-server', datadir='/isolated-test/', through_id=100)))
    engine = Mock(side_effect=AssertionError('must not connect'))
    monkeypatch.setattr(module, 'create_async_engine', engine)
    monkeypatch.setattr('sys.argv', ['cleanup_recipients.py', '--environment', 'test',
        '--database', 'approved', '--through-id', '100', '--apply', '--confirm-database', 'approved'])
    assert module.main() == 1
    assert 'private' not in capsys.readouterr().err
    engine.assert_not_called()


@pytest.mark.parametrize('fault', ['disabled', 'range', 'bare_cursor', 'preview_cursor', 'other_target_cursor'])
def test_cli_authorization_and_cursor_guards_before_connection(isolated_app, monkeypatch, fault):
    import hashlib
    spec = importlib.util.spec_from_file_location('cleanup_cli_guards', Path('scripts/cleanup_recipients.py'))
    cli = importlib.util.module_from_spec(spec); spec.loader.exec_module(cli)
    monkeypatch.setenv('APP_ENV', 'test')
    monkeypatch.setenv('RECIPIENT_CLEANUP_DATABASE_URL', 'mysql+asyncmy://test:private@127.0.0.1:19999/approved')
    monkeypatch.setenv('RECIPIENT_CLEANUP_ENABLED', 'true')
    approved = dict(environment='test', database='approved', server_uuid='server', datadir='/isolated', through_id=100)
    monkeypatch.setenv('RECIPIENT_CLEANUP_APPROVED_SCOPE', json.dumps(approved))
    args = SimpleNamespace(environment='test', database='approved', through_id=100, after_id=0,
        limit=1, scan_limit=10, apply=True, confirm_database='approved', operation_id=None, cursor=None)
    if fault == 'disabled': monkeypatch.delenv('RECIPIENT_CLEANUP_ENABLED')
    if fault == 'range': args.through_id = 101
    if fault == 'bare_cursor': args.after_id = 10
    if fault in ('preview_cursor', 'other_target_cursor'):
        scope = hashlib.sha256(json.dumps(['test', 'approved', 'server', '/isolated', 100], separators=(',', ':')).encode()).hexdigest()
        args.cursor = json.dumps(dict(scope=scope if fault=='preview_cursor' else 'other',
            dry_run=fault=='preview_cursor', after_id=10))
    engine = Mock(side_effect=AssertionError('must not connect'))
    monkeypatch.setattr(cli, 'create_async_engine', engine)
    with pytest.raises(ValueError): asyncio.run(cli.run(args))
    engine.assert_not_called()


def test_preview_does_not_advance_actual_cleanup_cursor(isolated_app):
    from app.services.recipient_cleanup_service import cleanup_recipients
    ids = Mock(); ids.scalars.return_value.all.return_value = [10]
    row = Mock(); row.scalar_one_or_none.return_value = order()
    db = SimpleNamespace(execute=AsyncMock(side_effect=[ids, row]), rollback=AsyncMock(), commit=AsyncMock())
    result = asyncio.run(cleanup_recipients(db, SimpleNamespace(state=SimpleNamespace(request_id=str(uuid4()))),
        after_id=0, through_id=100, dry_run=True, at=datetime(2026,5,1)))
    assert result['next_after_id'] == 0 and result['preview_next_after_id'] == 100
    assert result['cleared'] == 0
    db.commit.assert_not_awaited()


@pytest.mark.parametrize('recovery,exists,success', [(False, False, False),
    (True, False, True), (False, True, True)])
def test_local_notfound_requires_prior_intent(isolated_app, tmp_path, recovery, exists, success):
    import hashlib
    from app.services.image_service import _inspect_cleanup_object
    from app.core.local_image_storage import LocalImageStorage
    store = LocalImageStorage(tmp_path)
    key = f'coffeehub-managed/test/unit-images/1/{uuid4()}.png'
    if exists: store.upload_bytes(key, b'fictional image')
    asset = SimpleNamespace(object_name=key, content_sha256=hashlib.sha256(b'fictional image').hexdigest())
    async def run():
        if success:
            await _inspect_cleanup_object(asset, ('local', '', None, '', '', store), recovery=recovery)
        else:
            with pytest.raises(ValueError, match='MISSING_WITHOUT_INTENT'):
                await _inspect_cleanup_object(asset, ('local', '', None, '', '', store), recovery=recovery)
    asyncio.run(run())
