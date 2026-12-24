"""Host-controlled commands; no public maintenance API or implicit schedules.

Examples (all identity/permission configuration is host-owned environment):
  python scripts/backup_restore.py status
  python scripts/backup_restore.py backup --apply
  python scripts/backup_restore.py restore --artifact UUID.chbackup --apply --confirm-database NEW_DB
  python scripts/backup_restore.py retention                  # default preview
  python scripts/backup_restore.py recover --owner UUID --apply

Required: COFFEEHUB_BACKUP_APPROVED_SCOPE JSON {source, destinations,
report_root, retry_delay, retention_holds, restore}; DATABASE_URL credentials
are supplied separately in COFFEEHUB_BACKUP_DATABASE_URL and (for restore)
COFFEEHUB_RESTORE_DATABASE_URL. COFFEEHUB_BACKUP_KEY is a Fernet key, environment
only. No CLI switch can set the approval or enable a mutation.

source/restore scope: environment, database, server_uuid, datadir, container,
container_id, compose_project, connection_host, connection_port, db_host_root,
image_root, image_directory_id=[st_dev,st_ino], storage_scope, source_id.
Each destination: root, directory_id=[st_dev,st_ino], device={device,mount}.
restore additionally: isolated=true, privacy={approval_ref,valid_on,holds,cleared}.
Restore validation accounts (existing isolated Customer/Seller/Admin) are in
COFFEEHUB_RESTORE_VALIDATION_ACCOUNTS, not this configuration or process argv.
Recovery may list explicitly approved operation UUIDs in reconciled_operations.
They are removed only when both the MySQL lease and the same-host OS Worker
are confirmed gone. Remote/container Workers without local OS proof stay blocked.

Use --apply only after services are configured for migration009. Native Linux
hardware verification is conservative; Windows/Docker-host mapping stops rather
than using another directory/volume as a substitute for an approved disk.
All reports have fixed codes and no raw exceptions, paths or credentials.
"""
import argparse
import asyncio
from datetime import datetime
import json
import os
from pathlib import Path
import sys
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def run(args, *, observer=None):
    from sqlalchemy import text
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from app.core.backup_storage import (BackupError, MAX_PACKAGE, canonical, digest,
        directory, verify_destination, read_artifact, decrypt_package, now)
    from app.services import backup_service as service, maintenance_service as maintenance
    from app.services import backup_retention as retention

    approved = json.loads(os.environ['COFFEEHUB_BACKUP_APPROVED_SCOPE'])
    source = approved['source']
    if os.environ.get('APP_ENV') != source['environment']:
        raise BackupError('BACKUP_APPROVED_ENVIRONMENT_MISMATCH')
    source_url = make_url(os.environ['COFFEEHUB_BACKUP_DATABASE_URL'])
    if (source_url.get_backend_name() != 'mysql' or source_url.database != source['database']
            or source_url.host != source['connection_host'] or source_url.port != source['connection_port']):
        raise BackupError('BACKUP_APPROVED_CONNECTION_MISMATCH')
    if args.apply and os.environ.get('COFFEEHUB_BACKUP_ENABLED') != 'true':
        raise BackupError('BACKUP_MUTATION_NOT_ENABLED')
    # Safe diagnostics are durable before any operation can succeed. If the
    # report directory cannot be pinned/written, operation fails closed.
    async def report(event):
        with directory(approved['report_root']) as (root, fd):
            name = str(uuid4())+'.json'
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            stream = os.open(root/name, flags | os.O_BINARY, 0o600) if fd is None else os.open(name, flags | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            with os.fdopen(stream, 'wb') as output:
                output.write(canonical(event)); output.flush(); os.fsync(output.fileno())
            if fd is not None: os.fsync(fd)
        if event.get('alert'):
            print(json.dumps({'alert':True,'code':event['code'],'operation_id':event.get('backup_id')}),file=sys.stderr)
        if observer is not None:
            await observer(event)

    engine = create_async_engine(source_url, echo=False)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    operation = str(uuid4())
    await report({'operation_id':operation,'command':args.command,'status':'started','at':now().isoformat()})
    try:
        if args.command == 'status':
            async with sessions() as db:
                actual=(await db.execute(text('SELECT DATABASE(),@@server_uuid,@@datadir'))).one()
                if list(actual)!=[source['database'],source['server_uuid'],source['datadir']]:
                    raise BackupError('BACKUP_SOURCE_IDENTITY_MISMATCH')
                state=(await db.execute(text('SELECT state,owner FROM maintenance_control WHERE id=1'))).one()
                operations=(await db.execute(text('SELECT operation_id,lease_connection_id,worker_host,worker_pid FROM maintenance_operations ORDER BY operation_id'))).mappings().all()
            return {'state':state[0],'owner':state[1],'operations':[dict(r)for r in operations]}
        if args.command == 'measure':
            from app.services.recovery_measurement import measure
            measurement=approved['measurement']
            result=measure(**{k:datetime.fromisoformat(measurement[k])for k in ('fault_at','repair_started_at','safe_at','data_point')},
                calendar=measurement['calendar'],evidence=measurement['evidence'])
            await report({'operation_id':operation,'measurement':result,'at':now().isoformat()})
            return result
        key = os.environ['COFFEEHUB_BACKUP_KEY'].encode('ascii')
        destinations = approved['destinations']
        if not destinations or len({d['root'] for d in destinations}) != len(destinations):
            raise BackupError('BACKUP_DESTINATION_APPROVAL_REQUIRED')
        def verify_copy(root):
            destination = next(d for d in destinations if d['root']==str(root))
            return verify_destination(root, source['db_host_root'], source['image_root'], destination, required_bytes=MAX_PACKAGE*2)
        if args.command == 'backup':
            if not args.apply:
                async with sessions() as db: await service.verify_source(db,source)
                verify_copy(destinations[0]['root'])
                return {'dry_run':True,'status':'preflight_only'}
            result=await service.backup(sessions,source,destinations[0],key,
                retry_delay=approved['retry_delay'],report=report)
            return result
        if args.command == 'retention':
            for destination in destinations: verify_copy(destination['root'])
            result=retention.plan([d['root'] for d in destinations],key,source_id=source['source_id'],
                holds=approved['retention_holds'],at=now())
            deleted=retention.apply(result,approved=True,verify_copy=verify_copy) if args.apply else 0
            return {'dry_run':not args.apply,'candidates':len(result['candidates']),
                'usable_count':result['usable_count'],'conflict':result['conflict'],'deleted':deleted}
        if args.command == 'recover':
            if not args.apply or not args.owner or not approved.get('recovery_approval_ref'):
                raise BackupError('MAINTENANCE_RECOVERY_APPROVAL_REQUIRED')
            async def verify_recovery():
                async with sessions() as db:
                    await service.verify_source(db,source)
                    tables,_=await service.capture_database(db)
                    service.validate_history(tables)
                    service.capture_images(tables,source['image_root'],source)
                return True
            operations=approved.get('reconciled_operations',[])
            await maintenance.recover(sessions,str(UUID(args.owner)),verify_recovery,
                reconciled_operations=[str(UUID(value))for value in operations])
            return {'state':'normal','recovery_verified':True}
        if args.command == 'restore':
            target=approved['restore']
            if (not args.apply or os.environ.get('COFFEEHUB_RESTORE_ENABLED')!='true'
                    or target.get('isolated') is not True or args.confirm_database!=target['database']):
                raise BackupError('RESTORE_APPROVAL_REQUIRED')
            verify_copy(destinations[0]['root'])
            package=decrypt_package(read_artifact(destinations[0]['root'],args.artifact),key)
            expected=digest(canonical({k:source[k]for k in ('database','server_uuid','datadir','compose_project','container_id')}))
            if package['manifest']['source_id']!=source['source_id'] or package['manifest']['source_identity']!=expected:
                raise BackupError('RESTORE_SOURCE_IDENTITY_MISMATCH')
            target_url=make_url(os.environ['COFFEEHUB_RESTORE_DATABASE_URL'])
            if (target_url.get_backend_name()!='mysql' or target_url.database!=target['database']
                    or (target_url.host,target_url.port,target_url.database)==(source_url.host,source_url.port,source_url.database)
                    or target_url.host!=target['connection_host'] or target_url.port!=target['connection_port']):
                raise BackupError('RESTORE_TARGET_IDENTITY_MISMATCH')
            roots=[Path(source['image_root']).resolve(),*[Path(d['root']).resolve()for d in destinations]]
            target_root=Path(target['image_root']).resolve()
            if any(target_root.is_relative_to(root) or root.is_relative_to(target_root) for root in roots):
                raise BackupError('RESTORE_TARGET_NOT_ISOLATED')
            if target['compose_project']==source['compose_project'] and not target.get('approved_isolated_server_ref'):
                raise BackupError('RESTORE_TARGET_NOT_ISOLATED')
            target_engine=create_async_engine(target_url,echo=False)
            target_sessions=async_sessionmaker(target_engine,expire_on_commit=False)
            async def verify_target(actual_sessions,scope,manifest):
                async with actual_sessions() as db:
                    actual=(await db.execute(text('SELECT DATABASE(),@@server_uuid,@@datadir'))).one()
                    if list(actual)!=[scope['database'],scope['server_uuid'],scope['datadir']]:
                        raise BackupError('RESTORE_TARGET_IDENTITY_MISMATCH')
                service.verify_container(scope)
                from app.core.local_image_storage import LocalImageStorage
                LocalImageStorage(scope['image_root'])
                info=Path(scope['image_root']).stat()
                if [info.st_dev,info.st_ino]!=scope['image_directory_id']:
                    raise BackupError('RESTORE_IMAGE_IDENTITY_MISMATCH')
            async def check_core(s):
                accounts=json.loads(os.environ['COFFEEHUB_RESTORE_VALIDATION_ACCOUNTS'])
                return await service.validate_core_apis(s,accounts)
            try:
                result=await service.restore(target_sessions,package,target,target['privacy'],
                    target_verifier=verify_target,functional_check=check_core)
                await report({'operation_id':operation,'backup_id':result['backup_id'],
                    'status':'restore_verified','at':now().isoformat()})
                return result
            finally: await target_engine.dispose()
        raise BackupError('UNSUPPORTED_MAINTENANCE_COMMAND')
    except Exception as error:
        code=str(error) if isinstance(error,(BackupError,maintenance.MaintenanceUnavailable)) else 'CONTROLLED_OPERATION_FAILED'
        await report({'operation_id':operation,'status':'failed','code':code,'alert':True,'at':now().isoformat()})
        raise BackupError(code) from None
    finally: await engine.dispose()


def main():
    parser=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command',choices=['status','backup','restore','retention','recover','measure'])
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--artifact')
    parser.add_argument('--confirm-database')
    parser.add_argument('--owner')
    args=parser.parse_args()
    try:
        result=asyncio.run(run(args))
        print(json.dumps(result,ensure_ascii=False))
    except Exception:
        print(json.dumps({'status':'failed','code':'CONTROLLED_OPERATION_FAILED'}))
        raise SystemExit(1)


if __name__=='__main__': main()
