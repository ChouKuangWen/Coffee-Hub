"""Read-only legacy Audit inventory; no apply mode and no public API.

Example (credentials only in AUDIT_INVENTORY_DATABASE_URL):
  APP_ENV=test python scripts/audit_retention_inventory.py --environment test \
      --database dedicated_test_database --limit 100 --after-id 0

Output contains only event IDs/labels/deadlines and review flags. All proposed
changes require a separately approved procedure; this command never applies any.
"""
import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.audit_retention import inventory_entry


async def inspect_rows(conn, *, after_id=0, limit=100):
    if after_id < 0 or not 1 <= limit <= 100:
        raise ValueError('INVALID_INVENTORY_RANGE')
    # Enforce database-level read-only transactions, independent of URL user.
    await conn.execute(text('SET SESSION TRANSACTION READ ONLY'))
    if (await conn.execute(text('SELECT @@session.transaction_read_only'))).scalar_one() != 1:
        raise ValueError('READ_ONLY_TRANSACTION_REQUIRED')
    rows = (await conn.execute(text('SELECT id,category,action,retention_class,created_at,expires_at,is_held '
        'FROM audit_logs WHERE id > :after_id ORDER BY id LIMIT :limit'),
        {'after_id': after_id, 'limit': limit})).mappings().all()
    at = datetime.now(timezone.utc)
    return {'dry_run': True, 'items': [inventory_entry(SimpleNamespace(**row), at) for row in rows],
        'next_after_id': rows[-1]['id'] if rows else after_id,
        'requires_manual_approval': True}


async def run(args):
    url = make_url(os.environ['AUDIT_INVENTORY_DATABASE_URL'])
    if os.environ.get('APP_ENV') != args.environment or url.database != args.database:
        raise ValueError('INVENTORY_SCOPE_MISMATCH')
    if url.get_backend_name() != 'mysql':
        raise ValueError('MYSQL_REQUIRED')
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            if not (await conn.execute(text('SELECT VERSION()'))).scalar_one().startswith('8.'):
                raise ValueError('MYSQL8_REQUIRED')
            await conn.rollback()
            result = await inspect_rows(conn, after_id=args.after_id, limit=args.limit)
            await conn.rollback()
            return result
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--environment', required=True)
    parser.add_argument('--database', required=True)
    parser.add_argument('--after-id', type=int, default=0)
    parser.add_argument('--limit', type=int, default=100)
    args = parser.parse_args()
    try:
        result = asyncio.run(run(args))
    except Exception:
        # Never print a URL, credentials, driver exception or arbitrary payload.
        print(json.dumps({'error': 'AUDIT_INVENTORY_FAILED', 'dry_run': True}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
