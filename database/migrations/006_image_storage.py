"""Controlled incremental migration; no database creation, deletion or URL rewriting.

Run with backend's Python in a maintenance window after a verified backup:
  python database/migrations/006_image_storage.py
  python database/migrations/006_image_storage.py --apply --maintenance-confirmed \
    --backup-confirmed --approved-gcs-bucket REVIEWED_BUCKET
Connection is read from COFFEEHUB_MIGRATION_URL, never printed. Default is read-only.
Legacy rows require explicit approval of their bucket and matching managed HTTPS URLs.
Unknown sources stop the migration; resolve them through a separately reviewed procedure.
DDL auto-commits in MySQL. Each step is rerunnable; rollback means disabling image writes
and retaining these columns/data, not dropping columns or restoring expired personal data.
"""
import argparse
import asyncio
import json
import os
import re
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

VERSION = "006_image_storage"


async def migrate(conn, *, approved_buckets=(), apply=False):
    columns = set((await conn.execute(text("SELECT COLUMN_NAME FROM information_schema.columns "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='image_assets'"))).scalars())
    if not columns:
        raise ValueError("IMAGE_ASSETS_MISSING")
    # Inspect every structural prerequisite before the first auto-committing DDL
    # or backfill. A matching index name/column list alone does not prove UNIQUE.
    info = (await conn.execute(text("SELECT COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COLUMN_DEFAULT "
        "FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='image_assets'"))).all()
    expected = {'storage_backend': 'varchar(10)', 'storage_scope': 'varchar(100)', 'bucket': 'varchar(63)'}
    for name, kind, nullable, default in info:
        if name in expected and (kind.lower() != expected[name] or default is not None):
            raise ValueError("UNEXPECTED_IMAGE_COLUMN_TYPE_OR_DEFAULT")
    index_rows = (await conn.execute(text("SELECT COLUMN_NAME,NON_UNIQUE FROM information_schema.statistics WHERE "
        "TABLE_SCHEMA=DATABASE() AND TABLE_NAME='image_assets' AND INDEX_NAME='uq_image_asset_object' "
        "ORDER BY SEQ_IN_INDEX"))).all()
    index = [row[0] for row in index_rows]
    wanted = ['storage_backend', 'environment', 'storage_scope', 'object_name']
    if index not in ([], ['bucket', 'object_name'], wanted) or any(row[1] for row in index_rows):
        raise ValueError("UNEXPECTED_IMAGE_IDENTITY_INDEX")
    version_columns = (await conn.execute(text("SELECT COLUMN_NAME FROM information_schema.columns WHERE "
        "TABLE_SCHEMA=DATABASE() AND TABLE_NAME='schema_migrations'"))).scalars().all()
    if 'version' not in version_columns and apply:
        raise ValueError("MIGRATION_HISTORY_MISSING")
    rows = (await conn.execute(text("SELECT * FROM image_assets"))).mappings().all()
    updates, unknown, identities = [], [], set()
    for row in rows:
        backend, scope = row.get('storage_backend'), row.get('storage_scope')
        if backend is None and scope is None:
            bucket = row['bucket'] or ''
            prefix = f"coffeehub-managed/{row['environment']}/{row['product_id']}/"
            trusted = (bucket in approved_buckets and re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]', bucket)
                and re.fullmatch(re.escape(prefix) + r'[a-f0-9-]{36}\.(jpg|png|webp)', row['object_name'])
                and row['public_url'] == f"https://storage.googleapis.com/{bucket}/{row['object_name']}")
            if trusted:
                backend, scope = 'gcs', bucket
                updates.append((row['image_id'], scope))
        environment = row['environment']
        prefix = f"coffeehub-managed/{environment}/" + (f"{scope}/" if backend == 'local' else '')
        valid_identity = (bool(re.fullmatch(r'[a-z0-9_-]{1,30}', environment or ''))
            and bool(re.fullmatch(re.escape(prefix) + str(row['product_id']) +
                                  r'/[a-f0-9-]{36}\.(jpg|png|webp)', row['object_name']))
            and row['public_url'] == (f"/media/{row['object_name']}" if backend == 'local' else
                                     f"https://storage.googleapis.com/{scope}/{row['object_name']}"))
        valid = valid_identity and ((backend == 'gcs' and scope == row['bucket']
                  and bool(re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]', scope or ''))) or
                 (backend == 'local' and row['bucket'] is None and row['generation'] is None
                  and bool(re.fullmatch(r'[a-z0-9_-]{1,100}', scope or ''))))
        if not valid:
            unknown.append(row['image_id'])
        identity = (backend, row['environment'], scope, row['object_name'])
        if identity in identities:
            raise ValueError("DUPLICATE_STORAGE_IDENTITY")
        identities.add(identity)
    report = {'rows': len(rows), 'approved_gcs_backfills': len(updates), 'unresolved': unknown}
    if not apply:
        return report
    if unknown:
        raise ValueError("UNRESOLVED_IMAGE_SOURCES")
    if 'storage_backend' not in columns:
        await conn.execute(text("ALTER TABLE image_assets ADD COLUMN storage_backend VARCHAR(10) NULL AFTER environment"))
    if 'storage_scope' not in columns:
        await conn.execute(text("ALTER TABLE image_assets ADD COLUMN storage_scope VARCHAR(100) NULL AFTER storage_backend"))
    for image_id, scope in updates:
        await conn.execute(text("UPDATE image_assets SET storage_backend='gcs', storage_scope=:scope WHERE image_id=:id "
            "AND storage_backend IS NULL AND storage_scope IS NULL"), {'scope': scope, 'id': image_id})
    await conn.commit()
    info = (await conn.execute(text("SELECT COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE FROM information_schema.columns "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='image_assets'"))).all()
    expected = {'storage_backend': 'varchar(10)', 'storage_scope': 'varchar(100)', 'bucket': 'varchar(63)'}
    for name, kind, nullable in info:
        if name in expected:
            if kind.lower() != expected[name]:
                raise ValueError("UNEXPECTED_IMAGE_COLUMN_TYPE")
            required = 'YES' if name == 'bucket' else 'NO'
            if nullable != required:
                await conn.execute(text(f"ALTER TABLE image_assets MODIFY COLUMN {name} {expected[name]} "
                                        + ('NULL' if required == 'YES' else 'NOT NULL')))
    if index != wanted:
        if index not in ([], ['bucket', 'object_name']):
            raise ValueError("UNEXPECTED_IMAGE_IDENTITY_INDEX")
        # One ALTER retains uniqueness throughout the switch.
        drop = 'DROP INDEX uq_image_asset_object, ' if index else ''
        await conn.execute(text('ALTER TABLE image_assets ' + drop +
            'ADD UNIQUE KEY uq_image_asset_object(storage_backend,environment,storage_scope,object_name)'))
    await conn.execute(text("INSERT IGNORE INTO schema_migrations(version) VALUES (:version)"), {'version': VERSION})
    await conn.commit()
    return report


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--maintenance-confirmed', action='store_true')
    parser.add_argument('--backup-confirmed', action='store_true')
    parser.add_argument('--approved-gcs-bucket', action='append', default=[])
    args = parser.parse_args()
    if args.apply and not (args.maintenance_confirmed and args.backup_confirmed):
        parser.error('Apply requires confirmed maintenance mode and a verified backup')
    engine = create_async_engine(os.environ['COFFEEHUB_MIGRATION_URL'])
    try:
        async with engine.connect() as conn:
            print(json.dumps(await migrate(conn, approved_buckets=args.approved_gcs_bucket, apply=args.apply)))
    except Exception as exc:
        # Driver exception text can contain connection details or bound data.
        raise SystemExit('Migration stopped: ' + type(exc).__name__) from None
    finally:
        await engine.dispose()


if __name__ == '__main__':
    asyncio.run(main())
