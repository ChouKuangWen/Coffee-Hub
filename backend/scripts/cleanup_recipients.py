"""Controlled recipient cleanup; defaults to dry-run, never a public API.

Credentials: RECIPIENT_CLEANUP_DATABASE_URL (environment only).
Required scope: --environment, --database, --through-id.
Actual changes require --apply --confirm-database matching --database.
Server authorization: RECIPIENT_CLEANUP_ENABLED=true for actual writes, plus
RECIPIENT_CLEANUP_APPROVED_SCOPE JSON containing environment, database,
server_uuid, datadir and through_id. No CLI option enables either setting.
Resume with --cursor using the returned resume_cursor, not a bare after-id.
Preview cursors are not valid for actual changes or for a different target.
Resume bounded scans with the returned cursor; do not reset the cursor
within a run. A future scheduled run may start from zero to reconsider holds.
"""
import argparse
import asyncio
import json
import hashlib
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import UUID, uuid4
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def run(args):
    url = make_url(os.environ['RECIPIENT_CLEANUP_DATABASE_URL'])
    approved = json.loads(os.environ['RECIPIENT_CLEANUP_APPROVED_SCOPE'])
    if (os.environ.get('APP_ENV') != args.environment or url.database != args.database
            or approved.get('environment') != args.environment or approved.get('database') != args.database
            or type(approved.get('through_id')) is not int or args.through_id > approved['through_id']
            or not approved.get('server_uuid') or not approved.get('datadir')
            or (args.apply and os.environ.get('RECIPIENT_CLEANUP_ENABLED', '').lower() != 'true')
            or (args.apply and args.confirm_database != args.database)
            or not 0 <= args.after_id < args.through_id <= 2147483647
            or not 1 <= args.limit <= 100 or not args.limit <= args.scan_limit <= 1000
            or url.get_backend_name() != 'mysql'):
        raise ValueError('RECIPIENT_CLEANUP_SCOPE_MISMATCH')
    scope = hashlib.sha256(json.dumps([args.environment, args.database, approved['server_uuid'],
        approved['datadir'], args.through_id], separators=(',', ':')).encode()).hexdigest()
    after_id = args.after_id
    cursor = getattr(args, 'cursor', None)
    if cursor:
        cursor = json.loads(cursor)
        if (set(cursor) != {'scope', 'dry_run', 'after_id'} or cursor['scope'] != scope
                or type(cursor['dry_run']) is not bool or cursor['dry_run'] != (not args.apply)
                or type(cursor['after_id']) is not int or not 0 <= cursor['after_id'] < args.through_id
                or args.after_id != 0):
            raise ValueError('RECIPIENT_CLEANUP_CURSOR_MISMATCH')
        after_id = cursor['after_id']
    elif after_id != 0:
        raise ValueError('SCOPED_CURSOR_REQUIRED')
    operation = str(UUID(args.operation_id)) if args.operation_id else str(uuid4())
    # Import the existing Model/Service only after explicit scope validation.
    from app.services.recipient_cleanup_service import cleanup_recipients
    engine = create_async_engine(url)
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as db:
            actual = (await db.execute(text('SELECT VERSION(), DATABASE(), @@server_uuid, @@datadir'))).one()
            if (not actual[0].startswith('8.') or actual[1] != approved['database']
                    or actual[2] != approved['server_uuid']
                    or actual[3].rstrip('/\\') != approved['datadir'].rstrip('/\\')):
                raise ValueError('RECIPIENT_CLEANUP_TARGET_MISMATCH')
            # Keep this physical connection through the Service transaction;
            # returning it to the pool before cleanup would lose verification.
            request = SimpleNamespace(state=SimpleNamespace(request_id=operation))
            result = await cleanup_recipients(db, request, after_id=after_id,
                through_id=args.through_id, limit=args.limit, scan_limit=args.scan_limit,
                dry_run=not args.apply)
            next_id = result['preview_next_after_id'] if not args.apply else result['next_after_id']
            result['resume_cursor'] = (json.dumps({'scope': scope, 'dry_run': not args.apply,
                'after_id': next_id}, separators=(',', ':')) if result['has_more'] else None)
            return result
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--environment', required=True)
    parser.add_argument('--database', required=True)
    parser.add_argument('--through-id', required=True, type=int)
    parser.add_argument('--after-id', type=int, default=0)
    parser.add_argument('--cursor')
    parser.add_argument('--limit', type=int, default=100)
    parser.add_argument('--scan-limit', type=int, default=1000)
    parser.add_argument('--operation-id')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--confirm-database')
    args = parser.parse_args()
    try:
        result = asyncio.run(run(args))
    except Exception:
        print(json.dumps({'error': 'RECIPIENT_CLEANUP_FAILED'}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
