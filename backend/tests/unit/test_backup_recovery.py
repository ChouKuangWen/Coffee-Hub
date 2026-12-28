"""Established encryption-library use, private TEMP IO and policy boundaries.
Hardware probes are test doubles, never evidence of physical disk separation.
"""
import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4
import pytest
from tests.unit.test_account_permissions import isolated_app, context


def test_backup_authenticated_manifest_wrong_key_tamper_and_truncation(isolated_app):
    from app.core.backup_storage import encrypt_package,decrypt_package,BackupError
    from cryptography.fernet import Fernet
    key=Fernet.generate_key();package={'manifest':{'backup_id':str(uuid4())},'data':'fictional private'}
    data=encrypt_package(package,key)
    assert decrypt_package(data,key)==package and b'fictional' not in data
    changed=data[:50]+bytes([data[50] ^ 1])+data[51:]
    for bad,other in ((data,Fernet.generate_key()),(data[:-1],key),(changed,key),(b'',key)):
        with pytest.raises(BackupError,match='AUTHENTICATION'):
            decrypt_package(bad,other)


def test_backup_private_atomic_publish_no_overwrite_and_readback(isolated_app,tmp_path):
    from app.core.backup_storage import publish,read_artifact,BackupError
    root=tmp_path/'private';root.mkdir(mode=0o700)
    name=str(uuid4())+'.chbackup'
    publish(root,name,b'encrypted-test-content')
    assert read_artifact(root,name)==b'encrypted-test-content'
    with pytest.raises(FileExistsError): publish(root,name,b'replacement')
    assert read_artifact(root,name)==b'encrypted-test-content'
    assert [p.name for p in root.iterdir()]==[name]
    for bad in ('../escape.chbackup','/absolute',str(uuid4())+'.sql'):
        with pytest.raises(BackupError): read_artifact(root,bad)


def test_backup_failed_publication_removes_only_own_partial(isolated_app,tmp_path,monkeypatch):
    from app.core import backup_storage as storage
    import os
    root=tmp_path/'private';root.mkdir(mode=0o700)
    old=str(uuid4())+'.chbackup';new=str(uuid4())+'.chbackup'
    storage.publish(root,old,b'verified-old-encrypted')
    def fail(*args,**kwargs):raise OSError('injected publish interruption')
    monkeypatch.setattr(storage.os,'rename' if os.name=='nt' else 'link',fail)
    with pytest.raises(OSError):storage.publish(root,new,b'new-encrypted')
    assert [p.name for p in root.iterdir()]==[old]
    assert storage.read_artifact(root,old)==b'verified-old-encrypted'


def test_backup_size_bound_fails_without_writing(isolated_app,monkeypatch):
    from app.core import backup_storage as storage
    from cryptography.fernet import Fernet
    monkeypatch.setattr(storage,'MAX_PACKAGE',128)
    with pytest.raises(storage.BackupError,match='SIZE_LIMIT'):
        storage.encrypt_package({'payload':'x'*128},Fernet.generate_key())
    with pytest.raises(storage.BackupError,match='SIZE_LIMIT'):
        storage.decrypt_package(b'x'*129,Fernet.generate_key())


def test_maintenance_failure_is_safe_503_and_never_calls_business_handler(context,monkeypatch):
    from contextlib import asynccontextmanager
    from app.core import maintenance_middleware as middleware
    from app.services.maintenance_service import MaintenanceUnavailable
    @asynccontextmanager
    async def unavailable(scope):
        raise MaintenanceUnavailable('private connection diagnostic')
        yield
    monkeypatch.setattr(middleware,'request_admission',unavailable)
    response=context.client.get('/users/7')
    assert response.status_code==503 and response.json()['code']=='MAINTENANCE_MODE'
    assert 'private' not in response.text and response.headers['cache-control']=='no-store'
    assert response.headers['x-request-id']==response.json()['request_id']
    context.db.execute.assert_not_awaited()
    context.db.commit.assert_not_awaited()


def test_backup_destination_missing_same_disk_wrong_identity_capacity(isolated_app,tmp_path,monkeypatch):
    from app.core import backup_storage as storage
    root=tmp_path/'dest';root.mkdir(mode=0o700)
    approved={'device':{'device':'target','mount':'mount'},'directory_id':[root.stat().st_dev,root.stat().st_ino]}
    def probe(p):return {'device':'target' if Path(p)==root else 'source','mount':'mount'}
    assert storage.verify_destination(root,tmp_path/'db',tmp_path/'images',approved,required_bytes=1,device_probe=probe)==approved['device']
    with pytest.raises(storage.BackupError,match='IDENTITY'):
        storage.verify_destination(root,root,tmp_path/'images',approved,required_bytes=1,device_probe=probe)
    with pytest.raises(storage.BackupError,match='IDENTITY'):
        storage.verify_destination(root,tmp_path/'db',tmp_path/'images',dict(approved,directory_id=[0,0]),required_bytes=1,device_probe=probe)
    with pytest.raises(storage.BackupError,match='UNAVAILABLE'):
        storage.verify_destination(root,tmp_path/'db',tmp_path/'images',approved,required_bytes=10**30,device_probe=probe)
    with pytest.raises(storage.BackupError,match='MISSING'):
        storage.verify_destination(root/'missing',root,root,approved,required_bytes=1,device_probe=probe)
    monkeypatch.setattr(storage.os,'access',lambda *_:False)
    with pytest.raises(storage.BackupError,match='UNAVAILABLE'):
        storage.verify_destination(root,tmp_path/'db',tmp_path/'images',approved,required_bytes=1,device_probe=probe)


def test_backup_unverifiable_windows_hardware_refused(isolated_app,tmp_path):
    from app.core.backup_storage import physical_device,BackupError
    import os
    if os.name=='nt' or Path('/.dockerenv').exists():
        with pytest.raises(BackupError,match='VERIFICATION_UNAVAILABLE'): physical_device(tmp_path)


def test_typed_rows_preserve_decimal_datetime_binary_and_digest(isolated_app):
    from app.services.backup_service import pack,unpack,table_digest
    values=[None,True,10,'fictional',datetime(2026,1,1,1,2,3,456789),Decimal('12.50'),b'bytes']
    assert [unpack(pack(v)) for v in values]==values
    table={'rows':[[pack(v)]for v in values]}
    assert table_digest(table)==table_digest({'rows':table['rows'][::-1]})


def test_rto_uses_earliest_fault_approved_calendar_and_rpo_actual_hours(isolated_app):
    from app.services.recovery_measurement import measure
    zone=timezone(timedelta(hours=8))
    fault=datetime(2026,12,21,11,tzinfo=zone);end=datetime(2026,12,22,10,tzinfo=zone)
    args=dict(fault_at=fault,repair_started_at=fault+timedelta(hours=6),safe_at=end,data_point=fault-timedelta(hours=23),
        calendar={'approval_ref':'test-approved','version':'test-v1','source':'synthetic explicit calendar',
                  'days':{'2026-12-21':True,'2026-12-22':True}},
        evidence={'earliest_fault_ref':'incident','core_validation_ref':'verified-core','restorable_point_ref':'manifest'})
    result=measure(**args)
    assert result['rto_hours']==7 and result['rpo_hours']==23 and result['target_met'] is None
    args['evidence']['actual_fault_drill']=True
    assert measure(**args)['target_met'] is True
    args['calendar']['days'].pop('2026-12-22')
    assert measure(**args)['status']=='NOT_MEASURED'


@pytest.mark.parametrize('missing',['approval_ref','version','source'])
def test_rto_unapproved_calendar_never_guessed(isolated_app,missing):
    from app.services.recovery_measurement import measure
    t=datetime.now(timezone.utc)
    calendar={'approval_ref':'test','version':'test','source':'synthetic','days':{t.date().isoformat():True}}
    calendar.pop(missing)
    assert measure(fault_at=t,repair_started_at=t,safe_at=t,data_point=t,calendar=calendar,evidence={})['status']=='NOT_MEASURED'


def test_retention_authenticated_age_hold_conflict_unknown_and_safe_deletion(isolated_app,tmp_path):
    from app.services import backup_retention as retention
    from app.core.backup_storage import encrypt_package,publish,BackupError
    from cryptography.fernet import Fernet
    # The unit isolates retention from database schema checks. Actual schema is
    # exercised by the encrypted MySQL restore integration test.
    from unittest.mock import patch
    root=tmp_path/'private';root.mkdir(mode=0o700)
    key=Fernet.generate_key();at=datetime.now(timezone.utc)
    old,new=str(uuid4()),str(uuid4())
    def put(ident,days):
        created=(at-timedelta(days=days)).isoformat()
        publish(root,ident+'.chbackup',encrypt_package({'manifest':dict(backup_id=ident,source_id='test',created_at=created,data_point=created)},key))
    put(old,30)
    holds={'approval_ref':'test','valid_on':at.date().isoformat(),'backup_ids':[]}
    with patch.object(retention,'validate_package'):
        preview=retention.plan([root],key,source_id='test',holds=holds,at=at)
        assert preview['conflict'] and len(preview['candidates'])==1
        with pytest.raises(BackupError,match='CONFLICT'):retention.apply(preview,approved=True,verify_copy=lambda _:None)
        holds['backup_ids']=[old]
        assert not retention.plan([root],key,source_id='test',holds=holds,at=at)['candidates']
        holds['backup_ids']=[];put(new,1)
        preview=retention.plan([root],key,source_id='test',holds=holds,at=at)
        assert not preview['conflict']
        assert retention.apply(preview,approved=True,verify_copy=lambda _:None)==1
        assert (root/(new+'.chbackup')).exists() and not (root/(old+'.chbackup')).exists()
        (root/'unknown.partial').write_bytes(b'unknown')
        with pytest.raises(BackupError):retention.plan([root],key,source_id='test',holds=holds,at=at)


def test_retention_rechecks_new_backup_before_deleting_old_copy(isolated_app,tmp_path):
    from app.services import backup_retention as retention
    from app.core.backup_storage import digest,BackupError
    root=tmp_path/'private';root.mkdir(mode=0o700)
    old,new=str(uuid4())+'.chbackup',str(uuid4())+'.chbackup'
    (root/old).write_bytes(b'old verified encrypted');(root/new).write_bytes(b'new verified encrypted')
    preview={'conflict':False,'candidates':[dict(root=str(root),name=old,sha256=digest((root/old).read_bytes()))],
        'usable':[dict(root=str(root),name=new,sha256=digest((root/new).read_bytes()))]}
    (root/new).write_bytes(b'changed')
    with pytest.raises(BackupError,match='FILE_CHANGED'):
        retention.apply(preview,approved=True,verify_copy=lambda _:None)
    assert (root/old).read_bytes()==b'old verified encrypted'
