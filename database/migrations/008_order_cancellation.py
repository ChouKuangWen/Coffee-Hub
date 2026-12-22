"""Additive lifecycle migration; read-only preflight by default.

Requires maintenance and verified backup for apply. MySQL DDL auto-commits;
interrupted runs retain additive columns and can be rerun. Rollback is disabling
lifecycle writes, not dropping evidence or restoring expired personal data.
No historical decisions, stock evidence or timestamps are repaired here.
"""
import argparse
import asyncio
import os
import re
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

VERSION = '008_order_cancellation'
COLUMNS = {
    'closed_by': 'INT NULL', 'closed_at': 'DATETIME(6) NULL',
    'closure_reason': 'VARCHAR(500) NULL',
    'pending_order_id': "INT GENERATED ALWAYS AS (CASE WHEN status = 'pending' THEN order_id ELSE NULL END) STORED",
}


async def migrate(conn, *, apply=False):
    rows = (await conn.execute(text('SELECT TABLE_NAME,COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,EXTRA,GENERATION_EXPRESSION,COLUMN_DEFAULT '
        'FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE()'))).all()
    columns = {(t, c): (kind.lower(), nullable, extra, expression, default) for t,c,kind,nullable,extra,expression,default in rows}
    required = {'order_cancellations': {'cancellation_id','order_id','requested_by','reason','status','created_at',
        'reviewed_by','reviewed_at','review_note'}, 'orders': {'order_id','terminal_at'},
        'users': {'user_id'}, 'stock_movements': {'movement_id','kind'},
        'audit_logs': {'id','retention_class','request_id'}, 'schema_migrations': {'version'}}
    engines = dict((await conn.execute(text('SELECT TABLE_NAME,ENGINE FROM information_schema.tables '
        'WHERE TABLE_SCHEMA=DATABASE()'))).all())
    if any(engines.get(t) != 'InnoDB' or any((t,c) not in columns for c in names) for t,names in required.items()):
        raise ValueError('LIFECYCLE_SCHEMA_PREREQUISITE_MISSING')
    if columns['order_cancellations','status'][:2] != ('varchar(20)', 'NO'):
        raise ValueError('UNEXPECTED_CANCELLATION_STATUS_SCHEMA')
    if (await conn.execute(text("SELECT 1 FROM order_cancellations WHERE status='pending' "
        'GROUP BY order_id HAVING COUNT(*)>1 LIMIT 1'))).first():
        raise ValueError('DUPLICATE_PENDING_REQUIRES_REVIEW')
    if (await conn.execute(text("SELECT 1 FROM order_cancellations c LEFT JOIN orders o ON c.order_id=o.order_id "
        "LEFT JOIN users u ON c.requested_by=u.user_id WHERE o.order_id IS NULL OR u.user_id IS NULL "
        "OR c.status NOT IN ('pending','approved','rejected','closed_by_admin') LIMIT 1"))).first():
        raise ValueError('CANCELLATION_HISTORY_REQUIRES_REVIEW')
    for name, kind in {'closed_by':'int','closed_at':'datetime(6)','closure_reason':'varchar(500)',
                       'pending_order_id':'int'}.items():
        existing = columns.get(('order_cancellations',name))
        if existing and (existing[:2] != (kind, 'YES') or existing[4] is not None):
            raise ValueError('UNEXPECTED_LIFECYCLE_COLUMN')
        if existing and name == 'pending_order_id':
            expression = re.sub(r"[`()\s]|_utf8mb4", '', existing[3].lower().replace("\\'", "'"))
            if expression != "casewhenstatus='pending'thenorder_idelsenullend" or 'STORED GENERATED' not in existing[2]:
                raise ValueError('UNEXPECTED_PENDING_EXPRESSION')
        elif existing and 'GENERATED' in existing[2]:
            raise ValueError('UNEXPECTED_LIFECYCLE_COLUMN')
    reason = columns.get(('audit_logs','reason'))
    if reason and (reason[:2] != ('varchar(500)', 'YES') or reason[4] is not None
                   or reason[2] or reason[3]):
        raise ValueError('UNEXPECTED_AUDIT_REASON')
    indexes = (await conn.execute(text("SELECT COLUMN_NAME,NON_UNIQUE,SUB_PART FROM information_schema.statistics "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='order_cancellations' AND INDEX_NAME='uq_cancellation_pending' "
        'ORDER BY SEQ_IN_INDEX'))).all()
    if indexes and [tuple(row) for row in indexes] != [('pending_order_id',0,None)]:
        raise ValueError('UNEXPECTED_PENDING_UNIQUE')
    fks = (await conn.execute(text("SELECT k.REFERENCED_TABLE_NAME,k.REFERENCED_COLUMN_NAME,r.DELETE_RULE "
        "FROM information_schema.key_column_usage k JOIN information_schema.referential_constraints r "
        "ON k.CONSTRAINT_SCHEMA=r.CONSTRAINT_SCHEMA AND k.TABLE_NAME=r.TABLE_NAME AND k.CONSTRAINT_NAME=r.CONSTRAINT_NAME "
        "WHERE k.CONSTRAINT_SCHEMA=DATABASE() AND k.TABLE_NAME='order_cancellations' AND k.COLUMN_NAME='closed_by'"))).all()
    if fks and [tuple(row) for row in fks] != [('users','user_id','RESTRICT')]:
        raise ValueError('UNEXPECTED_CLOSURE_FK')
    if ('order_cancellations','closed_by') in columns and (await conn.execute(text(
        'SELECT 1 FROM order_cancellations c LEFT JOIN users u ON c.closed_by=u.user_id '
        'WHERE c.closed_by IS NOT NULL AND u.user_id IS NULL LIMIT 1'))).first():
        raise ValueError('ORPHAN_CLOSURE_REQUIRES_REVIEW')
    missing = [c for c in COLUMNS if ('order_cancellations',c) not in columns]
    report = {'version':VERSION, 'missing_columns':missing, 'applied':False}
    if not apply:
        return report
    for name in missing:
        await conn.execute(text(f'ALTER TABLE order_cancellations ADD COLUMN `{name}` {COLUMNS[name]}'))
    if not reason:
        await conn.execute(text('ALTER TABLE audit_logs ADD COLUMN reason VARCHAR(500) NULL'))
    if not indexes:
        await conn.execute(text('ALTER TABLE order_cancellations ADD UNIQUE INDEX uq_cancellation_pending(pending_order_id)'))
    if not fks:
        await conn.execute(text('ALTER TABLE order_cancellations ADD CONSTRAINT fk_cancellation_closed_by '
            'FOREIGN KEY(closed_by) REFERENCES users(user_id) ON DELETE RESTRICT'))
    await conn.execute(text('INSERT IGNORE INTO schema_migrations(version) VALUES (:v)'), {'v':VERSION})
    report['applied'] = True
    return report


async def main():
    parser = argparse.ArgumentParser()
    for flag in ('apply','maintenance-confirmed','backup-confirmed'):
        parser.add_argument('--'+flag, action='store_true')
    args = parser.parse_args()
    if args.apply and not (args.maintenance_confirmed and args.backup_confirmed):
        parser.error('Apply requires maintenance and verified backup')
    engine = create_async_engine(os.environ['COFFEEHUB_MIGRATION_URL'])
    try:
        async with engine.begin() as conn:
            print(await migrate(conn, apply=args.apply))
    finally:
        await engine.dispose()


if __name__ == '__main__':
    asyncio.run(main())
