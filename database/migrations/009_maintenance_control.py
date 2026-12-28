"""Additive durable maintenance gate; apply only to an approved paused database.

No historical business rows are changed. A rerun never resets an existing gate.
"""
from sqlalchemy import text

VERSION = '009_maintenance_control'
DDL = '''CREATE TABLE IF NOT EXISTS maintenance_control (
id INT NOT NULL PRIMARY KEY, state VARCHAR(30) NOT NULL,
owner VARCHAR(36) NULL, updated_at DATETIME NULL) ENGINE=InnoDB'''
OPERATIONS_DDL = '''CREATE TABLE IF NOT EXISTS maintenance_operations (
operation_id VARCHAR(36) NOT NULL PRIMARY KEY,
lease_connection_id BIGINT NOT NULL, created_at DATETIME NOT NULL,
worker_host VARCHAR(255) NULL, worker_pid INT NULL) ENGINE=InnoDB'''


async def migrate(conn, *, apply=False):
    tables = dict((await conn.execute(text('SELECT TABLE_NAME,ENGINE FROM information_schema.tables WHERE TABLE_SCHEMA=DATABASE()'))).all())
    if any(tables.get(t) != 'InnoDB' for t in ('users','orders','image_assets','audit_logs','schema_migrations')):
        raise ValueError('MAINTENANCE_SCHEMA_PREREQUISITE_MISSING')
    if not apply:
        return {'version':VERSION, 'missing': 'maintenance_control' not in tables}
    await conn.execute(text(DDL))
    engine = (await conn.execute(text("SELECT ENGINE FROM information_schema.tables WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='maintenance_control'"))).scalar_one()
    primary = (await conn.execute(text("SELECT COLUMN_NAME FROM information_schema.statistics WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='maintenance_control' AND INDEX_NAME='PRIMARY' ORDER BY SEQ_IN_INDEX"))).scalars().all()
    if engine != 'InnoDB' or primary != ['id']:
        raise ValueError('UNEXPECTED_MAINTENANCE_SCHEMA')
    columns = (await conn.execute(text("SELECT COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='maintenance_control' ORDER BY ORDINAL_POSITION"))).all()
    if [tuple(r) for r in columns] != [('id','int','NO'),('state','varchar(30)','NO'),('owner','varchar(36)','YES'),('updated_at','datetime','YES')]:
        raise ValueError('UNEXPECTED_MAINTENANCE_SCHEMA')
    rows = (await conn.execute(text('SELECT id,state,owner FROM maintenance_control ORDER BY id'))).all()
    completed = (await conn.execute(text('SELECT 1 FROM schema_migrations WHERE version=:v'),{'v':VERSION})).first()
    initialize = not rows and not completed
    if not initialize and (len(rows)!=2 or rows[0][0]!=1 or rows[1]!=(2,'barrier',None) or rows[0][1] not in ('normal','entering','quiesced','backing_up','restore_blocked','recovery_required')):
        raise ValueError('MAINTENANCE_STATE_REQUIRES_REVIEW')
    if not initialize and (rows[0][1]=='normal') != (rows[0][2] is None):
        raise ValueError('MAINTENANCE_STATE_REQUIRES_REVIEW')
    await conn.execute(text(OPERATIONS_DDL))
    operation_columns = (await conn.execute(text("SELECT COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='maintenance_operations' ORDER BY ORDINAL_POSITION"))).all()
    if [tuple(r)for r in operation_columns]==[('operation_id','varchar(36)','NO'),('lease_connection_id','bigint','NO'),('created_at','datetime','NO')]:
        await conn.execute(text('ALTER TABLE maintenance_operations ADD COLUMN worker_host VARCHAR(255) NULL, ADD COLUMN worker_pid INT NULL'))
        operation_columns = (await conn.execute(text("SELECT COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='maintenance_operations' ORDER BY ORDINAL_POSITION"))).all()
    operation_engine = (await conn.execute(text("SELECT ENGINE FROM information_schema.tables WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='maintenance_operations'"))).scalar_one()
    operation_pk = (await conn.execute(text("SELECT COLUMN_NAME FROM information_schema.statistics WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='maintenance_operations' AND INDEX_NAME='PRIMARY' ORDER BY SEQ_IN_INDEX"))).scalars().all()
    if (operation_engine!='InnoDB' or operation_pk!=['operation_id'] or [tuple(r)for r in operation_columns]!=
            [('operation_id','varchar(36)','NO'),('lease_connection_id','bigint','NO'),('created_at','datetime','NO'),('worker_host','varchar(255)','YES'),('worker_pid','int','YES')]):
        raise ValueError('UNEXPECTED_MAINTENANCE_SCHEMA')
    if initialize:
        if (await conn.execute(text('SELECT operation_id FROM maintenance_operations LIMIT 1'))).first():
            raise ValueError('MAINTENANCE_STATE_REQUIRES_REVIEW')
        # After ALL auto-committing DDL: initial normal + version are committed
        # together. An interrupted migration leaves no usable admission row.
        await conn.execute(text("INSERT INTO maintenance_control(id,state) VALUES(1,'normal'),(2,'barrier')"))
    await conn.execute(text('INSERT IGNORE INTO schema_migrations(version) VALUES(:version)'), {'version':VERSION})
    return {'version':VERSION, 'missing':False}


async def main():
    import argparse
    import json
    import os
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--maintenance-confirmed', action='store_true')
    parser.add_argument('--backup-confirmed', action='store_true')
    args = parser.parse_args()
    url = make_url(os.environ['COFFEEHUB_MIGRATION_URL'])
    scope = json.loads(os.environ['COFFEEHUB_MIGRATION_APPROVED_SCOPE'])
    if (url.get_backend_name() != 'mysql' or url.database != scope['database']
            or os.environ.get('APP_ENV') != scope['environment']
            or args.apply and not (args.maintenance_confirmed and args.backup_confirmed)):
        raise ValueError('MIGRATION_SCOPE_OR_PRECONDITION_MISMATCH')
    engine = create_async_engine(url, echo=False)
    try:
        async with engine.begin() as conn:
            actual = (await conn.execute(text('SELECT DATABASE(),@@server_uuid,@@datadir'))).one()
            if list(actual) != [scope['database'],scope['server_uuid'],scope['datadir']]:
                raise ValueError('MIGRATION_TARGET_MISMATCH')
            print(await migrate(conn, apply=args.apply))
    finally:
        await engine.dispose()


if __name__ == '__main__':
    import asyncio
    try:
        asyncio.run(main())
    except Exception:
        print('MAINTENANCE_MIGRATION_FAILED')
        raise SystemExit(1)
