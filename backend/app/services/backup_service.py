"""Controlled MySQL/Local logical backup and isolated restore.

All access goes through the durable maintenance barrier. The bounded logical
format preserves MySQL DDL and typed rows, without a plaintext SQL dump on disk.
Source/target approval comes from host configuration, never an HTTP request.
"""
import asyncio
import base64
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
from types import SimpleNamespace
from uuid import UUID, uuid4

from sqlalchemy import text
from app.core.backup_storage import (BackupError, MAX_PACKAGE, canonical, digest,
    encrypt_package, decrypt_package, publish, quarantine, read_artifact, verify_destination, now)
from app.core.local_image_storage import LocalImageStorage
from app.services import maintenance_service as maintenance

FORMAT = 'coffeehub-mysql-local-v1'
REQUIRED_MIGRATIONS = {'006_image_storage', '007_checkout_core', '008_order_cancellation',
                       '009_maintenance_control'}
KNOWN_MIGRATIONS = REQUIRED_MIGRATIONS | {'001_account_lifecycle','002_simulated_checkout',
    '003_order_lifecycle','004_image_assets','005_audit_security'}


def pack(value):
    if isinstance(value, datetime):
        return {'datetime': value.isoformat()}
    if isinstance(value, date):
        return {'date': value.isoformat()}
    if isinstance(value, Decimal):
        return {'decimal': str(value)}
    if isinstance(value, bytes):
        return {'bytes': base64.b64encode(value).decode('ascii')}
    if value is None or type(value) in (str, int, float, bool):
        return value
    raise BackupError('UNSUPPORTED_BACKUP_TYPE')


def unpack(value):
    if not isinstance(value, dict):
        return value
    if len(value) != 1:
        raise BackupError('INVALID_BACKUP_VALUE')
    kind, data = next(iter(value.items()))
    constructors = {'datetime': datetime.fromisoformat, 'date': date.fromisoformat,
                    'decimal': Decimal, 'bytes': base64.b64decode}
    if kind not in constructors:
        raise BackupError('INVALID_BACKUP_VALUE')
    return constructors[kind](data)


def table_digest(table):
    return digest(canonical(sorted(table['rows'], key=lambda row: canonical(row))))


async def inventory(db):
    from app.models import Base
    from app.models.audit_log import AuditLog  # register the audit table
    tables = (await db.execute(text('SELECT TABLE_NAME,ENGINE,TABLE_TYPE FROM information_schema.tables WHERE TABLE_SCHEMA=DATABASE()'))).all()
    if ({r[0] for r in tables} != set(Base.metadata.tables) | {'schema_migrations'}
            or any(r[1] != 'InnoDB' or r[2] != 'BASE TABLE' for r in tables)):
        raise BackupError('BACKUP_SCHEMA_REVIEW_REQUIRED')
    triggers = (await db.execute(text('SELECT COUNT(*) FROM information_schema.triggers WHERE TRIGGER_SCHEMA=DATABASE()'))).scalar_one()
    routines = (await db.execute(text('SELECT COUNT(*) FROM information_schema.routines WHERE ROUTINE_SCHEMA=DATABASE()'))).scalar_one()
    if triggers or routines:
        raise BackupError('BACKUP_SCHEMA_REVIEW_REQUIRED')
    migrations = sorted((await db.execute(text('SELECT version FROM schema_migrations'))).scalars().all())
    if not REQUIRED_MIGRATIONS.issubset(migrations) or not set(migrations).issubset(KNOWN_MIGRATIONS):
        raise BackupError('BACKUP_MIGRATION_MISMATCH')
    return [t.name for t in Base.metadata.sorted_tables] + ['schema_migrations'], migrations


async def capture_database(db):
    await db.execute(text("SET SESSION time_zone='+00:00'"))
    names, migrations = await inventory(db)
    result = {}
    size = 0
    for name in names:
        ddl = (await db.execute(text(f'SHOW CREATE TABLE `{name}`'))).one()[1]
        columns = (await db.execute(text('SELECT COLUMN_NAME,EXTRA FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:name ORDER BY ORDINAL_POSITION'), {'name': name})).all()
        writable = [c[0] for c in columns if not any(kind in c[1] for kind in ('VIRTUAL GENERATED','STORED GENERATED'))]
        from app.models import Base
        if name != 'schema_migrations' and set(writable) != {c.name for c in Base.metadata.tables[name].columns if c.computed is None}:
            raise BackupError('BACKUP_SCHEMA_REVIEW_REQUIRED')
        fields = ','.join(f'`{c}`' for c in writable)
        # Refuse oversized records on the server before fetching a TEXT/BLOB
        # row into Python. COUNT also bounds container/row overhead for many
        # tiny records; streaming alone does not bound a single large row.
        length = '+'.join(f'COALESCE(OCTET_LENGTH(`{c}`),0)' for c in writable)
        estimated = (await db.execute(text(f'SELECT COALESCE(SUM({length}),0)+COUNT(*)*{64+len(writable)*16} FROM `{name}`'))).scalar_one()
        if estimated > MAX_PACKAGE // 4 - size:
            raise BackupError('BACKUP_SIZE_LIMIT')
        table = {'ddl': ddl, 'columns': writable, 'rows': []}
        # stream_results prevents an unbounded client-side SELECT buffer.
        stream = await db.stream(text(f'SELECT {fields} FROM `{name}`'))
        async for row in stream:
            encoded = [pack(v) for v in row]
            size += len(canonical(encoded))
            if size > MAX_PACKAGE // 4:
                raise BackupError('BACKUP_SIZE_LIMIT')
            table['rows'].append(encoded)
        table['sha256'] = table_digest(table)
        result[name] = table
    return result, migrations


def records(tables, name):
    table = tables[name]
    return [dict(zip(table['columns'], map(unpack, row))) for row in table['rows']]


def validate_history(tables):
    products = {r['product_id']: r for r in records(tables, 'products')}
    orders = {r['order_id']: r for r in records(tables, 'orders')}
    items = {r['order_item_id']: r for r in records(tables, 'order_items')}
    seen = set()
    deducted = set()
    for row in records(tables, 'stock_movements'):
        item = items.get(row['order_item_id'])
        key = (row['order_item_id'], row['kind'])
        if (not item or key in seen or row['quantity'] <= 0
                or row['product_id'] not in products or row['order_id'] not in orders
                or any(row[k] != item[k] for k in ('order_id', 'product_id', 'quantity'))
                or row['kind'] not in ('DEDUCT', 'RETURN')):
            raise BackupError('STOCK_EVIDENCE_REVIEW_REQUIRED')
        seen.add(key)
        if row['kind'] == 'DEDUCT':
            deducted.add(row['order_item_id'])
    if any(kind == 'RETURN' and item not in deducted for item, kind in seen):
        raise BackupError('STOCK_EVIDENCE_REVIEW_REQUIRED')
    for row in products.values():
        if row['stock'] < 0 or row['price'] <= 0:
            raise BackupError('PRODUCT_DATA_REVIEW_REQUIRED')
    for order in orders.values():
        own = [item for item in items.values() if item['order_id'] == order['order_id']]
        if own and sum((item['price'] * item['quantity'] for item in own), Decimal(0)) != order['total']:
            raise BackupError('ORDER_TOTAL_REVIEW_REQUIRED')
        # Legacy missing evidence is retained, never fabricated. New checkout
        # records with a fingerprint version must have complete DEDUCT evidence.
        if order.get('checkout_fingerprint_version') is not None and any(i['order_item_id'] not in deducted for i in own):
            raise BackupError('STOCK_EVIDENCE_REVIEW_REQUIRED')


def capture_images(tables, root, scope):
    store = LocalImageStorage(root)
    images = {}
    urls = {}
    total = 0
    for asset in records(tables, 'image_assets'):
        if (asset['storage_backend'] != 'local' or asset['storage_scope'] != scope['storage_scope']
                or asset['environment'] != scope['environment']):
            raise BackupError('IMAGE_BACKUP_SCOPE_REVIEW_REQUIRED')
        if asset['state'] == 'deleted':
            if store.inspect_object(asset['object_name']) is not None:
                raise BackupError('IMAGE_STATE_REVIEW_REQUIRED')
            continue
        if asset['state'] != 'ready':
            raise BackupError('IMAGE_INTENT_RECONCILIATION_REQUIRED')
        with store._parent(asset['object_name']) as (parent, fd, name):
            with store._read(parent, fd, name) as source:
                data = source.read(5 * 1024 * 1024 + 1)
        total += len(data)
        if (total > MAX_PACKAGE // 4 or len(data) != asset['size_bytes']
                or digest(data) != asset['content_sha256']):
            raise BackupError('IMAGE_BACKUP_INTEGRITY_FAILED')
        images[asset['object_name']] = base64.b64encode(data).decode('ascii')
        urls[asset['public_url']] = asset['product_id']
    for product in records(tables, 'products'):
        sub = product['sub_images']
        if isinstance(sub, str):
            sub = json.loads(sub)
        for url in ([product['main_image']] if product['main_image'] else []) + (sub or []):
            if urls.get(url) != product['product_id']:
                raise BackupError('IMAGE_REFERENCE_REVIEW_REQUIRED')
    return images


async def verify_source(db, scope, *, require_drained=True):
    actual = (await db.execute(text('SELECT VERSION(),DATABASE(),@@server_uuid,@@datadir'))).one()
    from app.core.config import settings
    root = Path(scope['image_root'])
    LocalImageStorage(root)
    info = root.stat()
    if (not actual[0].startswith('8.') or list(actual[1:]) != [scope['database'], scope['server_uuid'], scope['datadir']]
            or db.bind.url.host != scope['connection_host'] or db.bind.url.port != scope['connection_port']
            or scope['connection_host'] not in ('localhost','127.0.0.1','::1')
            or os.environ.get('APP_ENV') != scope['environment']
            or getattr(settings, 'IMAGE_STORAGE_BACKEND', None) != 'local'
            or Path(getattr(settings, 'IMAGE_ROOT', '')).resolve() != root.resolve()
            or getattr(settings, 'IMAGE_STORAGE_SCOPE', None) != scope['storage_scope']
            or [info.st_dev, info.st_ino] != scope['image_directory_id']):
        raise BackupError('BACKUP_SOURCE_IDENTITY_MISMATCH')
    await asyncio.to_thread(verify_container, scope)
    if require_drained:
        await maintenance.assert_drained(db)


def verify_container(scope):
    try:
        data = json.loads(subprocess.run(['docker', 'inspect', scope['container']],
            capture_output=True, check=True, timeout=15).stdout)[0]
        mounts = []
        for mount in data['Mounts']:
            try:
                relative = PurePosixPath(scope['datadir']).relative_to(mount['Destination'])
                mounts.append(str(PurePosixPath(mount['Source']) / relative))
            except ValueError:
                continue
        bindings = data['NetworkSettings']['Ports'].get('3306/tcp') or []
        if (not data['State']['Running'] or data['Config']['Labels'].get('com.docker.compose.project') != scope['compose_project']
                or scope['connection_host'] not in ('localhost','127.0.0.1','::1')
                or data['Id'] != scope['container_id']
                or scope['db_host_root'].rstrip('/') not in mounts
                or not any(int(b['HostPort']) == scope['connection_port'] for b in bindings)):
            raise ValueError()
        # The configured server UUID is also read over the independently pinned
        # SQL connection. Container identity + mount + UUID must all match.
    except Exception:
        raise BackupError('BACKUP_COMPOSE_IDENTITY_MISMATCH') from None


async def backup(sessions, scope, destination, key, *, retry_delay, report,
                 source_verifier=verify_source, destination_verifier=verify_destination):
    """report is a required durable safe event sink (first failure is an alert).

    Delay is an explicitly approved host setting; no implicit retry interval.
    All attempts stay under the same exclusive barrier, with full revalidation.
    """
    if type(retry_delay) not in (int, float) or not 0 <= retry_delay <= 60:
        raise BackupError('BACKUP_RETRY_INTERVAL_UNAPPROVED')
    if source_verifier is not verify_source or destination_verifier is not verify_destination:
        # No production command/JSON switch can replace a verifier. Internal
        # test adapters are restricted to the existing isolated test DB and
        # TEMP filesystem too, not merely a self-declared environment string.
        temporary=Path(tempfile.gettempdir()).resolve()
        expected=os.environ.get('COFFEEHUB_TEST_MYSQL_DATADIR','').rstrip('/')
        async with sessions() as test_db:
            actual=(await test_db.execute(text('SELECT DATABASE(),@@datadir'))).one()
            url=test_db.bind.url
        if (os.environ.get('APP_ENV')!='test' or scope.get('environment')!='test'
                or not os.environ.get('COFFEEHUB_TEST_MYSQL_URL') or '/coffeehub-batch3-' not in expected
                or actual[1].rstrip('/')!=expected or not actual[0].startswith('coffeehub_')
                or url.host not in ('localhost','127.0.0.1') or url.port in (None,3306,3307)
                or not all(Path(p).resolve().is_relative_to(temporary) for p in (scope['image_root'],destination['root']))):
            raise BackupError('BACKUP_TEST_ADAPTER_NOT_ALLOWED')
    backup_id = str(uuid4())
    # Identity and destination checks precede even the maintenance-state write.
    # A wrong server or missing disk must not close an unrelated database.
    first_attempt = 1
    for first_attempt in range(1,4):
        started = now().isoformat()
        try:
            async with sessions() as db:
                await source_verifier(db,scope,require_drained=False)
                destination_verifier(destination['root'],scope['db_host_root'],scope['image_root'],
                    destination,required_bytes=MAX_PACKAGE*2)
            break
        except Exception as error:
            code=str(error) if isinstance(error,(BackupError,maintenance.MaintenanceUnavailable)) else 'BACKUP_PREFLIGHT_FAILED'
            await report({'backup_id':backup_id,'attempt':first_attempt,'status':'failed',
                'started_at':started,'finished_at':now().isoformat(),'code':code,'alert':True})
            if first_attempt==3: raise BackupError(code) from None
            await asyncio.sleep(retry_delay)
    async with maintenance.quiesce(sessions) as owner:
        await maintenance.transition(sessions, owner, 'backing_up')
        for attempt in range(first_attempt, 4):
            started = now().isoformat()
            publication_started = False
            try:
                await maintenance.check_controller()
                async with sessions() as db:
                    await source_verifier(db, scope)
                    destination_verifier(destination['root'], scope['db_host_root'], scope['image_root'],
                        destination, required_bytes=MAX_PACKAGE * 2)
                    point = (await db.execute(text('SELECT UTC_TIMESTAMP(6)'))).scalar_one().replace(tzinfo=timezone.utc)
                    if abs((now()-point).total_seconds()) > 5:
                        raise BackupError('BACKUP_CLOCK_UNVERIFIED')
                    data_point = point.isoformat()
                    tables, migrations = await capture_database(db)
                    validate_history(tables)
                    images = await asyncio.to_thread(capture_images, tables, scope['image_root'], scope)
                    created = (await db.execute(text('SELECT UTC_TIMESTAMP(6)'))).scalar_one().replace(tzinfo=timezone.utc)
                    package = {'manifest': {'format': FORMAT, 'backup_id': backup_id,
                        'backup_status': 'verified', 'created_at': created.isoformat(), 'data_point': data_point,
                        'migrations': migrations, 'source_id': scope['source_id'],
                        'source_identity': digest(canonical({k: scope[k] for k in ('database','server_uuid','datadir','compose_project','container_id')})),
                        'image_identity': digest(canonical([scope['image_directory_id'], scope['storage_scope']])),
                        'destination_device': destination['device'], 'file_count': len(images),
                        'logical_bytes': sum(len(canonical(t)) for t in tables.values()),
                        'image_bytes': sum(len(base64.b64decode(v)) for v in images.values()),
                        'encryption': 'Fernet', 'verification': 'schema_rows_images', 'failure_code': None},
                        'tables': tables, 'images': images}
                    validate_package(package)
                    encrypted = encrypt_package(package, key)
                    if decrypt_package(encrypted, key) != package:
                        raise BackupError('BACKUP_READBACK_FAILED')
                    # Detect out-of-band changes instead of accepting a mixed
                    # image/database point. All managed writers hold leases.
                    await db.rollback()  # fresh read view, not the old snapshot
                    again, versions = await capture_database(db)
                    if again != tables or versions != migrations or capture_images(again, scope['image_root'], scope) != images:
                        raise BackupError('BACKUP_SOURCE_CHANGED')
                    await db.rollback()
                    await source_verifier(db, scope)
                    destination_verifier(destination['root'], scope['db_host_root'], scope['image_root'],
                        destination, required_bytes=len(encrypted) * 2)
                    await maintenance.check_controller()
                    publication_started = True
                    await asyncio.to_thread(publish, destination['root'], backup_id + '.chbackup', encrypted)
                    await maintenance.check_controller()
                await report({'backup_id': backup_id, 'attempt': attempt, 'status': 'verified',
                    'started_at': started, 'finished_at': now().isoformat(), 'code': None, 'alert': False})
                return package['manifest']
            except Exception as error:
                if publication_started:
                    try:
                        await asyncio.to_thread(quarantine,destination['root'],backup_id+'.chbackup',encrypted)
                    except FileNotFoundError:
                        pass
                    except Exception:
                        await report({'backup_id':backup_id,'attempt':attempt,'status':'failed','started_at':started,
                            'finished_at':now().isoformat(),'code':'BACKUP_FAILED_ARTIFACT_RECONCILIATION_REQUIRED','alert':True})
                        raise BackupError('BACKUP_FAILED_ARTIFACT_RECONCILIATION_REQUIRED') from None
                code = str(error) if isinstance(error, (BackupError, maintenance.MaintenanceUnavailable)) else 'BACKUP_FAILED'
                await report({'backup_id': backup_id, 'attempt': attempt, 'status': 'failed',
                    'started_at': started, 'finished_at': now().isoformat(), 'code': code, 'alert': True})
                if attempt == 3:
                    raise BackupError(code) from None
                await asyncio.sleep(retry_delay)


def validate_package(package):
    from app.models import Base
    from app.models.audit_log import AuditLog
    try:
        manifest = package['manifest']
        required = {'format','backup_id','backup_status','created_at','data_point','migrations',
            'source_id','source_identity','image_identity','destination_device','file_count','logical_bytes',
            'image_bytes','encryption','verification','failure_code'}
        if not required.issubset(manifest) or UUID(manifest['backup_id']).version != 4:
            raise ValueError()
        created = datetime.fromisoformat(manifest['created_at'])
        point = datetime.fromisoformat(manifest['data_point'])
        if (created.tzinfo is None or point.tzinfo is None or point > created or created > now()+timedelta(seconds=5)
                or manifest['encryption']!='Fernet' or manifest['verification']!='schema_rows_images'
                or manifest['failure_code'] is not None or not isinstance(manifest['source_id'],str)
                or not manifest['source_id'] or not all(re.fullmatch('[0-9a-f]{64}',manifest[k]) for k in ('source_identity','image_identity'))
                or type(manifest['file_count']) is not int or manifest['file_count']!=len(package['images'])
                or manifest['logical_bytes']!=sum(len(canonical(t)) for t in package['tables'].values())
                or manifest['image_bytes']!=sum(len(base64.b64decode(v,validate=True)) for v in package['images'].values())):
            raise ValueError()
        if (manifest['format'] != FORMAT or manifest['backup_status'] != 'verified'
                or set(package['tables']) != set(Base.metadata.tables) | {'schema_migrations'}
                or not REQUIRED_MIGRATIONS.issubset(manifest['migrations'])
                or not set(manifest['migrations']).issubset(KNOWN_MIGRATIONS)):
            raise ValueError()
        for name, table in package['tables'].items():
            if table_digest(table) != table['sha256'] or not table['ddl'].startswith(f'CREATE TABLE `{name}` ('):
                raise ValueError()
            if any(not re.fullmatch('[a-z_][a-z0-9_]*', c) for c in table['columns']):
                raise ValueError()
            if len(set(table['columns']))!=len(table['columns']) or any(len(row)!=len(table['columns']) for row in table['rows']):
                raise ValueError()
            if name != 'schema_migrations' and set(table['columns']) != {c.name for c in Base.metadata.tables[name].columns if c.computed is None}:
                raise ValueError()
        if sorted(r['version'] for r in records(package['tables'],'schema_migrations'))!=manifest['migrations']:
            raise ValueError()
        expected = {}
        urls = {}
        for asset in records(package['tables'],'image_assets'):
            if asset['storage_backend'] != 'local' or asset['state'] not in ('ready','deleted'):
                raise ValueError()
            if asset['state']=='ready':
                expected[asset['object_name']]=asset
                urls[asset['public_url']]=asset['product_id']
        if set(expected)!=set(package['images']):
            raise ValueError()
        for key,asset in expected.items():
            data=base64.b64decode(package['images'][key],validate=True)
            if len(data)!=asset['size_bytes'] or digest(data)!=asset['content_sha256']:
                raise ValueError()
        for product in records(package['tables'],'products'):
            sub=product['sub_images']
            if isinstance(sub,str): sub=json.loads(sub)
            for url in ([product['main_image']] if product['main_image'] else [])+(sub or []):
                if urls.get(url)!=product['product_id']: raise ValueError()
        validate_history(package['tables'])
    except Exception:
        raise BackupError('BACKUP_MANIFEST_OR_SCHEMA_INVALID') from None


async def restore_database(db, tables):
    """Fresh schema only. Keep FK checking enabled; parent order comes from ORM.

    maintenance_control is created first in a blocked state before any business
    rows are imported. A crash/DDL auto-Commit never makes the target readable.
    """
    await db.execute(text("SET SESSION time_zone='+00:00'"))
    if (await db.execute(text('SELECT COUNT(*) FROM information_schema.tables WHERE TABLE_SCHEMA=DATABASE()'))).scalar_one():
        raise BackupError('RESTORE_TARGET_NOT_EMPTY')
    await db.execute(text(tables['maintenance_control']['ddl']))
    await db.execute(text("INSERT INTO maintenance_control(id,state,owner) VALUES(1,'restore_blocked',:owner),(2,'barrier',NULL)"), {'owner': str(uuid4())})
    await db.commit()
    from app.models import Base
    # JSON object order is not a dependency order (canonical encryption sorts
    # keys). Explicit parent-first import keeps all FK constraints enabled.
    for name in [t.name for t in Base.metadata.sorted_tables] + ['schema_migrations']:
        table = tables[name]
        if name == 'maintenance_control':
            continue
        await db.execute(text(table['ddl']))
        if table['rows']:
            columns = ','.join(f'`{c}`' for c in table['columns'])
            binds = ','.join(f':v{i}' for i in range(len(table['columns'])))
            values = [{f'v{i}': unpack(v) for i, v in enumerate(row)} for row in table['rows']]
            await db.execute(text(f'INSERT INTO `{name}` ({columns}) VALUES({binds})'), values)
        await db.commit()  # target is still inaccessible; DDL already commits


async def privacy_and_sessions(sessions, policy, *, at):
    """A current approved overlay is required; backup-era holds are insufficient."""
    from app.models.orders import Orders
    from sqlalchemy import select
    from app.services.recipient_lifecycle import cleanup_status, values, TERMINAL, utc
    from app.services.recipient_cleanup_service import cleanup_recipients
    from app.services.audit_log_service import record_required_action
    from sqlalchemy.orm.attributes import flag_modified
    if not policy.get('approval_ref') or policy.get('valid_on') != at.date().isoformat():
        raise BackupError('RESTORE_CURRENT_PRIVACY_POLICY_REQUIRED')
    async with sessions() as db:
        orders = (await db.execute(select(Orders).execution_options(populate_existing=True))).unique().scalars().all()
        ids = {o.order_id for o in orders}
        holds = {int(k): v for k, v in policy['holds'].items()}
        cleared = {int(k): datetime.fromisoformat(v) for k, v in policy['cleared'].items()}
        if not (set(holds) | set(cleared)).issubset(ids) or set(holds) & set(cleared):
            raise BackupError('RESTORE_PRIVACY_POLICY_MISMATCH')
        for order in orders:
            # Include the historical timestamp in any flush, including the
            # required cleanup Audit helper's explicit flush below.
            flag_modified(order,'status_updated_at')
            if order.recipient_cleared_at and any(v is not None for v in values(order)):
                raise BackupError('RESTORE_CLEARED_DATA_CONFLICT')
            if order.recipient_hold and holds.get(order.order_id) != order.recipient_hold_ref:
                raise BackupError('RESTORE_HOLD_REVIEW_REQUIRED')
            if order.order_id in holds:
                if not isinstance(holds[order.order_id], str) or not holds[order.order_id].strip():
                    raise BackupError('RESTORE_HOLD_REVIEW_REQUIRED')
                order.recipient_hold = True
                order.recipient_hold_ref = holds[order.order_id]
            if order.order_id in cleared:
                if (utc(cleared[order.order_id]) > utc(at) or not order.created_at
                        or utc(cleared[order.order_id]) < utc(order.created_at)):
                    raise BackupError('RESTORE_PRIVACY_POLICY_MISMATCH')
                had_values = any(v is not None for v in values(order))
                order.recipient_name = order.recipient_phone = order.recipient_address = None
                order.recipient_cleared_at = utc(cleared[order.order_id])
                if had_values:
                    await record_required_action(db,SimpleNamespace(state=SimpleNamespace(request_id=str(uuid4()))),
                        user_id=None,category='ORDER',action='RECIPIENT_CLEANUP',target_type='ORDER',
                        target_id=order.order_id,after_data={'count':3})
            if order.status in TERMINAL and (not order.terminal_at or not order.created_at
                    or utc(order.terminal_at) < utc(order.created_at) or utc(order.terminal_at) > utc(at)):
                raise BackupError('RESTORE_TERMINAL_TIME_REVIEW_REQUIRED')
            if cleanup_status(order, at).endswith('REVIEW_REQUIRED'):
                raise BackupError('RESTORE_PRIVACY_REVIEW_REQUIRED')
        await db.flush()
        await db.execute(text('UPDATE refresh_tokens SET is_revoked=1'))
        await db.execute(text('UPDATE users SET token_version=token_version+1'))
        await db.commit()
    through = max(ids, default=0)
    after = 0
    while after < through:
        async with sessions() as db:
            result = await cleanup_recipients(db, SimpleNamespace(state=SimpleNamespace(request_id=str(uuid4()))),
                after_id=after, through_id=through, dry_run=False, at=at)
        if result['anomalies']:
            raise BackupError('RESTORE_PRIVACY_REVIEW_REQUIRED')
        after = result['next_after_id']
    async with sessions() as db:
        if (await db.execute(text('SELECT COUNT(*) FROM refresh_tokens WHERE is_revoked=0 OR is_revoked IS NULL'))).scalar_one():
            raise BackupError('RESTORE_SESSION_REVOCATION_FAILED')


async def restore(sessions, package, target, policy, *, target_verifier, functional_check):
    """Target verifier and core checks are host-controlled code, never API input.

    Keep restore_blocked on every failure; release only after all checks return.
    No automatic schema deletion, source overwrite or cleanup of partial restore.
    """
    validate_package(package)
    await target_verifier(sessions, target, package['manifest'])
    root = Path(target['image_root'])
    LocalImageStorage(root)
    if any(root.iterdir()):
        raise BackupError('RESTORE_IMAGES_NOT_EMPTY')
    async with sessions() as db:
        await restore_database(db, package['tables'])
    async with sessions() as db:
        restored, migrations = await capture_database(db)
        for name, original in package['tables'].items():
            if name != 'maintenance_control' and (restored[name]['sha256'] != original['sha256']
                    or restored[name]['columns'] != original['columns'] or restored[name]['ddl'] != original['ddl']):
                raise BackupError('RESTORE_HISTORY_VERIFICATION_FAILED')
        validate_history(restored)
    await target_verifier(sessions,target,package['manifest'])
    store = LocalImageStorage(root)
    for key, encoded in package['images'].items():
        store.upload_bytes(key, base64.b64decode(encoded, validate=True))
    if capture_images(package['tables'], root, target) != package['images']:
        raise BackupError('RESTORE_IMAGE_VERIFICATION_FAILED')
    # Controller context is scoped to this isolated target's verification only.
    token = maintenance._controller.set(True)
    try:
        await privacy_and_sessions(sessions, policy, at=now())
        if await functional_check(sessions) is not True:
            raise BackupError('RESTORE_CORE_VALIDATION_REQUIRED')
        await privacy_and_sessions(sessions,policy,at=now())
        await target_verifier(sessions,target,package['manifest'])
        if capture_images(package['tables'],root,target)!=package['images']:
            raise BackupError('RESTORE_IMAGE_VERIFICATION_FAILED')
    finally:
        maintenance._controller.reset(token)
    async with sessions() as db:
        changed = await db.execute(text("UPDATE maintenance_control SET state='normal',owner=NULL WHERE id=1 AND state='restore_blocked'"))
        if changed.rowcount != 1:
            raise BackupError('RESTORE_CONTROL_STATE_CHANGED')
        await db.commit()
    return {'status': 'verified', 'backup_id': package['manifest']['backup_id'], 'sessions_revoked': True}


async def validate_core_apis(sessions, credentials):
    """Run actual ASGI/auth/DTO paths in this standalone maintenance process.

    Operator supplies existing isolated verification accounts via environment.
    No auth override, fabricated user, bypass token or credentials in reports.
    Revoke verification sessions too before the restored service is released.
    """
    import httpx
    from app.main import app
    from app.models.base import get_db
    if not credentials or {c.get('role_id') for c in credentials} != {1, 2, 3} or app.dependency_overrides:
        raise BackupError('RESTORE_VALIDATION_ACCOUNTS_REQUIRED')
    async def target_db():
        async with sessions() as db:
            yield db
    app.dependency_overrides[get_db] = target_db
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://restore.invalid') as public:
            if (await public.get('/products')).status_code != 200 or (await public.get('/auth/me')).status_code != 401:
                raise BackupError('RESTORE_CORE_VALIDATION_FAILED')
        for credential in credentials:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://restore.invalid') as client:
                csrf = (await client.get('/auth/csrf')).json()['csrf_token']
                client.headers['X-CSRF-Token'] = csrf
                role = credential['role_id']
                login = await client.post('/auth/admin/login' if role == 1 else '/auth/login',
                    data={'username': credential['email'], 'password': credential['password']})
                if login.status_code != 200 or login.json().get('role_id') != role:
                    raise BackupError('RESTORE_CORE_VALIDATION_FAILED')
                user = login.json()['user_id']
                paths = ['/auth/me', '/users/' if role == 1 else '/cart',
                         '/orders/all' if role == 1 else '/orders/seller' if role == 2 else f'/orders/user/{user}']
                if any([(await client.get(path)).status_code != 200 for path in paths]):
                    raise BackupError('RESTORE_CORE_VALIDATION_FAILED')
                client.headers['X-CSRF-Token'] = (await client.get('/auth/csrf')).json()['csrf_token']
                if (await client.post('/auth/refresh-token')).status_code != 200:
                    raise BackupError('RESTORE_CORE_VALIDATION_FAILED')
                client.headers['X-CSRF-Token'] = (await client.get('/auth/csrf')).json()['csrf_token']
                if (await client.post('/auth/logout')).status_code != 200:
                    raise BackupError('RESTORE_CORE_VALIDATION_FAILED')
                if (await client.get('/auth/me')).status_code != 401:
                    raise BackupError('RESTORE_CORE_VALIDATION_FAILED')
        return True
    finally:
        app.dependency_overrides.pop(get_db, None)
        async with sessions() as db:
            await db.execute(text('UPDATE refresh_tokens SET is_revoked=1'))
            await db.execute(text('UPDATE users SET token_version=token_version+1'))
            await db.commit()
