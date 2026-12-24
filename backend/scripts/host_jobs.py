"""One-shot host jobs. Configuration and credentials are supplied by the operator.

No task is installed, no mutation enabled, and no retry interval selected here.
An interrupted lock is deliberately retained for approved manual reconciliation.
"""
import argparse
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

KINDS = {'backup', 'restore-drill', 'backup-retention', 'recipients', 'audit', 'images'}
EXIT = {'SUCCESS': 0, 'FAILED': 1, 'BLOCKED': 2, 'UNKNOWN': 3, 'MISSED': 4}


def utc(value):
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None:
        raise ValueError('JOB_TIME_REQUIRES_OFFSET')
    return result.astimezone(timezone.utc)


def config():
    value = json.loads(os.environ['COFFEEHUB_HOST_JOBS_APPROVED_SCOPE'])
    if (value['environment'] != os.environ.get('APP_ENV') or not value.get('approval_ref')
            or not re.fullmatch(r'[a-z0-9_-]{1,100}', value['compose_project'])):
        raise ValueError('HOST_SCOPE_MISMATCH')
    if not isinstance(value['jobs'], dict):
        raise ValueError('HOST_JOB_APPROVAL_REQUIRED')
    for job in value['jobs'].values():
        normalized = {utc(start).isoformat():utc(end).isoformat() for start,end in job['slots'].items()}
        if len(normalized)!=len(job['slots']) or any(utc(end)<=utc(start) for start,end in normalized.items()):
            raise ValueError('HOST_INVALID_SLOTS')
        job['slots']=normalized
    return value


def write_record(root, record, name=None):
    from app.core.backup_storage import directory, canonical
    with directory(root) as (path, fd):
        name = name or str(uuid4()) + '.json'
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        handle = (os.open(path / name, flags | os.O_BINARY, 0o600) if fd is None
                  else os.open(name, flags | os.O_NOFOLLOW, 0o600, dir_fd=fd))
        with os.fdopen(handle, 'wb') as stream:
            stream.write(canonical(record)); stream.flush(); os.fsync(stream.fileno())
        if fd is not None:
            os.fsync(fd)


@contextmanager
def exclusive(root):
    """Global host lock also serializes different jobs; no stale-lock auto expiry."""
    from app.core.backup_storage import directory
    with directory(root) as (path, fd):
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        handle = (os.open(path / 'active.lock', flags | os.O_BINARY, 0o600) if fd is None
                  else os.open('active.lock', flags | os.O_NOFOLLOW, 0o600, dir_fd=fd))
        try:
            with os.fdopen(handle, 'wb') as output:
                output.write(str(uuid4()).encode()); output.flush(); os.fsync(output.fileno())
            yield
        finally:
            if fd is None:
                os.unlink(path / 'active.lock')
            else:
                os.unlink('active.lock', dir_fd=fd); os.fsync(fd)


async def verify_scope(approved):
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from app.services.backup_service import verify_source
    backup = json.loads(os.environ['COFFEEHUB_BACKUP_APPROVED_SCOPE'])
    source = backup['source']
    if (source['environment'] != approved['environment']
            or source['compose_project'] != approved['compose_project']):
        raise ValueError('HOST_SOURCE_MISMATCH')
    url = make_url(os.environ['COFFEEHUB_BACKUP_DATABASE_URL'])
    if (url.get_backend_name() != 'mysql' or (url.database, url.host, url.port) !=
            (source['database'], source['connection_host'], source['connection_port'])):
        raise ValueError('HOST_CONNECTION_MISMATCH')
    engine = create_async_engine(url, echo=False)
    try:
        async with async_sessionmaker(engine)() as db:
            await verify_source(db, source)
        return hashlib.sha256(json.dumps([source['database'],source['server_uuid'],
            source['datadir'],source['compose_project'],source['storage_scope']],separators=(',',':')).encode()).hexdigest()
    finally:
        await engine.dispose()


async def dispatch(job, apply, progress=None):
    if job['type'] in {'backup', 'restore-drill', 'backup-retention'}:
        import backup_restore
        args = SimpleNamespace(command={'backup': 'backup', 'restore-drill': 'restore',
            'backup-retention': 'retention'}[job['type']], apply=apply,
            artifact=job.get('artifact'), confirm_database=job.get('confirm_database'), owner=None)
        # A drill is never simulated as a successful restore by a preview.
        if job['type'] == 'restore-drill' and not apply:
            return {'dry_run': True, 'status': 'approval_required'}
        return await backup_restore.run(args, observer=progress)
    if job['type'] == 'recipients':
        import cleanup_recipients
        args = SimpleNamespace(environment=os.environ['APP_ENV'], database=job['database'],
            through_id=job['through_id'], after_id=0, cursor=job.get('cursor'),
            limit=job.get('limit',100), scan_limit=job.get('scan_limit',1000), operation_id=None,
            apply=apply, confirm_database=job['database'] if apply else None)
        return await cleanup_recipients.run(args)
    # Preserve the existing Admin Session + CSRF authorization. No service actor
    # or bypass credential is invented for scheduled audit/image cleanup.
    import httpx
    from urllib.parse import urlsplit
    base = os.environ['COFFEEHUB_HOST_ADMIN_ORIGIN']
    target = urlsplit(base)
    if (target.scheme != 'https' or target.username or target.password or target.query
            or target.fragment or target.path not in ('', '/')):
        raise ValueError('HOST_ADMIN_HTTPS_REQUIRED')
    csrf = os.environ['COFFEEHUB_HOST_CSRF_TOKEN']
    cookie = os.environ['COFFEEHUB_HOST_ADMIN_COOKIE']
    if any(c in csrf + cookie for c in '\r\n'):
        raise ValueError('HOST_INVALID_CREDENTIAL_FORMAT')
    async with httpx.AsyncClient(base_url=base, follow_redirects=False, timeout=60) as client:
        response = await client.post('/audit-logs/cleanup' if job['type']=='audit' else '/upload/cleanup',
            json={'dry_run':not apply,'limit':job.get('limit',100 if job['type']=='audit' else 10)},
            headers={'Cookie':cookie,'X-CSRF-Token':csrf,'Origin':base.rstrip('/')})
        if response.status_code != 200:
            raise ValueError('HOST_ADMIN_CLEANUP_REJECTED')
        result=response.json()
        if (not isinstance(result,dict) or result.get('dry_run') is not (not apply)
                or any(type(result.get(field)) is not int or result[field]<0 for field in ('candidates','deleted'))
                or (not apply and result['deleted']!=0)):
            raise ValueError('HOST_CLEANUP_RESULT_UNCONFIRMED')
        return result


def validate_target(approved, job):
    """Bind the operation's independent settings to the source just verified."""
    if job['type']=='recipients':
        from sqlalchemy.engine import make_url
        source=json.loads(os.environ['COFFEEHUB_BACKUP_APPROVED_SCOPE'])['source']
        cleanup=json.loads(os.environ['RECIPIENT_CLEANUP_APPROVED_SCOPE'])
        url=make_url(os.environ['RECIPIENT_CLEANUP_DATABASE_URL'])
        if (job.get('database')!=source['database']
                or any(cleanup.get(k)!=source[k]for k in ('environment','database','server_uuid','datadir'))
                or url.get_backend_name()!='mysql'
                or (url.database,url.host,url.port)!=(source['database'],source['connection_host'],source['connection_port'])):
            raise ValueError('HOST_OPERATION_TARGET_MISMATCH')
    elif job['type'] in {'audit','images'}:
        # Existing Admin credentials must never be sent to an unapproved origin.
        expected=approved.get('admin_origin')
        if (not isinstance(expected,str) or not expected
                or os.environ.get('COFFEEHUB_HOST_ADMIN_ORIGIN','').rstrip('/')!=expected.rstrip('/')):
            raise ValueError('HOST_ADMIN_ORIGIN_NOT_APPROVED')


def select_slot(approved, job_id, check=False):
    now = datetime.now(timezone.utc)
    slots = approved['jobs'][job_id]['slots']
    if len(slots) > 400:
        raise ValueError('HOST_TOO_MANY_APPROVED_SLOTS')
    eligible = [utc(start) for start, end in slots.items()
        if (utc(end) < now if check else utc(start) <= now <= utc(end))]
    if check:
        eligible = [start for start in eligible if not (Path(approved['record_root']) /
            (hashlib.sha256((job_id+start.isoformat()).encode()).hexdigest()+'.json')).exists()]
    if not eligible or (not check and len(eligible)!=1):
        raise ValueError('HOST_NO_UNAMBIGUOUS_APPROVED_SLOT')
    return min(eligible).isoformat()


async def run(job_id, scheduled_at=None, *, apply=False, check=False, manual_admin=False):
    approved = config()
    if not re.fullmatch(r'[a-z0-9_-]{1,80}', job_id):
        raise ValueError('HOST_INVALID_JOB_ID')
    job = approved['jobs'][job_id]
    if job['type'] not in KINDS:
        raise ValueError('HOST_INVALID_JOB_TYPE')
    scheduled = utc(scheduled_at or select_slot(approved,job_id,check))
    # Explicit slots and deadlines are host-approved, not an invented cadence.
    deadline = utc(job['slots'][scheduled.isoformat()])
    if deadline <= scheduled:
        raise ValueError('HOST_INVALID_DEADLINE')
    root = approved['record_root']
    slot = hashlib.sha256((job_id + scheduled.isoformat()).encode()).hexdigest()
    record = dict(job_id=job_id, run_id=str(uuid4()), job_type=job['type'],
        scheduled_at=scheduled.isoformat(), started_at=datetime.now(timezone.utc).isoformat(),
        ended_at=None, attempt_count=0, status='UNKNOWN', environment=approved['environment'],
        target_summary=approved['compose_project'], data_point=None, error_code=None,
        alert=False, warning=False, notification_delivery='NOT RUN', manual_required=False, dry_run=not apply)
    try:
        with exclusive(root):
            marker = Path(root) / (slot + '.json')
            if marker.exists():
                record.update(status='BLOCKED', error_code='JOB_SLOT_ALREADY_CLAIMED', manual_required=True)
            elif datetime.now(timezone.utc) > deadline:
                record.update(status='MISSED', error_code='JOB_SCHEDULE_MISSED', alert=True, manual_required=True)
                write_record(root, record, slot + '.json')
            elif check:
                record.update(status='BLOCKED', error_code='JOB_NOT_YET_DUE')
            elif datetime.now(timezone.utc) < scheduled:
                record.update(status='BLOCKED', error_code='JOB_NOT_YET_DUE')
            elif job['type'] in {'audit','images'} and not manual_admin:
                record.update(status='BLOCKED', error_code='HOST_ADMIN_MANUAL_AUTH_REQUIRED',
                    alert=True, manual_required=True)
            elif apply and job.get('apply_approved') is not True:
                record.update(status='BLOCKED', error_code='JOB_MUTATION_NOT_APPROVED', alert=True)
            else:
                # A crash after this durable claim is UNKNOWN, never auto retried.
                # Preview and apply consume separate approved scheduled slots.
                write_record(root, record, slot + '.json')
                verified = await verify_scope(approved)
                if isinstance(verified,str):record['target_summary']=verified
                validate_target(approved, job)
                record['attempt_count'] = 1
                async def progress(event):
                    record['attempt_count'] = max(record['attempt_count'], event.get('attempt', 0))
                    if event.get('alert'):
                        record['warning'] = True
                        write_record(root, {**record, 'status':'FAILED', 'alert':True,
                            'error_code':'BACKUP_ATTEMPT_FAILED', 'manual_required':True})
                result = await dispatch(job, apply, progress)
                if result.get('status')=='approval_required':
                    record.update(status='BLOCKED',error_code='RESTORE_APPROVAL_REQUIRED',manual_required=True)
                elif result.get('failed', 0) or result.get('conflict', False) or result.get('has_more',False) or result.get('skipped',0):
                    record.update(status='FAILED', error_code='JOB_REQUIRES_FOLLOWUP', alert=True, manual_required=True)
                else:
                    record['status'] = 'SUCCESS'
                if job['type']=='backup' and apply:
                    if result.get('backup_status') != 'verified' or not result.get('data_point'):
                        raise ValueError('BACKUP_RESULT_UNCONFIRMED')
                    record['data_point'] = result['data_point']
                if job['type']=='restore-drill' and apply and result.get('status')!='verified':
                    raise ValueError('RESTORE_RESULT_UNCONFIRMED')
    except FileExistsError:
        record.update(status='BLOCKED',error_code='HOST_JOB_BUSY',alert=True,manual_required=True)
    except Exception:
        record.update(status='UNKNOWN' if record['attempt_count'] else 'BLOCKED',
            error_code='HOST_JOB_FAILED_CLOSED',alert=True,manual_required=True)
    record['ended_at'] = datetime.now(timezone.utc).isoformat()
    write_record(root, record)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('job_id')
    parser.add_argument('--scheduled-at')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--check-missed', action='store_true')
    parser.add_argument('--manual-admin-session', action='store_true',
        help='Confirm supervised use of an existing short-lived Admin Session; grants no authorization')
    args = parser.parse_args()
    try:
        if args.apply and args.check_missed:
            raise ValueError('HOST_INVALID_MODE')
        result = asyncio.run(run(args.job_id,args.scheduled_at,apply=args.apply,check=args.check_missed,
            manual_admin=args.manual_admin_session))
        print(json.dumps(result)); return EXIT[result['status']]
    except Exception:
        print(json.dumps({'status':'BLOCKED','error_code':'HOST_CONFIGURATION_OR_RECORD_UNAVAILABLE',
            'alert':True,'notification_delivery':'NOT RUN','manual_required':True})); return 2


if __name__ == '__main__':
    raise SystemExit(main())
