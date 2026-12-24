import asyncio
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from tests.unit.test_account_permissions import isolated_app, context


def host_module():
    path=Path(__file__).resolve().parents[2]/'scripts/host_jobs.py'
    spec=importlib.util.spec_from_file_location('review_host_jobs',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def host_config(tmp_path,monkeypatch,kind='backup'):
    module=host_module(); at=datetime.now(timezone.utc)-timedelta(seconds=2)
    value={'environment':'test','approval_ref':'isolated-test','compose_project':'isolated-test',
        'record_root':str(tmp_path),'jobs':{'daily':{'type':kind,'apply_approved':False,
        'slots':{at.isoformat():(at+timedelta(hours=1)).isoformat()}}}}
    monkeypatch.setenv('APP_ENV','test');monkeypatch.setenv('COFFEEHUB_HOST_JOBS_APPROVED_SCOPE',json.dumps(value))
    return module,at,value


@pytest.mark.parametrize('kind',['backup','restore-drill','backup-retention','recipients','audit','images'])
def test_host_preview_uses_existing_dispatch_and_durable_claim(isolated_app,tmp_path,monkeypatch,kind):
    module,at,value=host_config(tmp_path,monkeypatch,kind)
    verify=AsyncMock();execute=AsyncMock(return_value={'dry_run':True})
    monkeypatch.setattr(module,'verify_scope',verify);monkeypatch.setattr(module,'dispatch',execute)
    monkeypatch.setattr(module,'validate_target',lambda *_:None)
    result=asyncio.run(module.run('daily',at.isoformat(),manual_admin=kind in ('audit','images')))
    assert result['status']=='SUCCESS' and result['dry_run'] is True
    verify.assert_awaited_once();execute.assert_awaited_once()
    again=asyncio.run(module.run('daily',at.isoformat(),manual_admin=kind in ('audit','images')))
    assert again['status']=='BLOCKED' and execute.await_count==1


@pytest.mark.parametrize('kind',['audit','images'])
def test_host_unattended_admin_cleanup_blocked_before_credentials(isolated_app,tmp_path,monkeypatch,kind):
    module,at,_=host_config(tmp_path,monkeypatch,kind)
    dispatch=AsyncMock();monkeypatch.setattr(module,'dispatch',dispatch)
    result=asyncio.run(module.run('daily',at.isoformat()))
    assert result['status']=='BLOCKED' and result['error_code']=='HOST_ADMIN_MANUAL_AUTH_REQUIRED'
    dispatch.assert_not_awaited()


def test_restore_preview_approval_required_is_blocked(isolated_app,tmp_path,monkeypatch):
    module,at,_=host_config(tmp_path,monkeypatch,'restore-drill')
    monkeypatch.setattr(module,'verify_scope',AsyncMock())
    monkeypatch.setattr(module,'dispatch',AsyncMock(return_value={'dry_run':True,'status':'approval_required'}))
    result=asyncio.run(module.run('daily',at.isoformat()))
    assert result['status']=='BLOCKED' and module.EXIT[result['status']]!=0


def test_recipient_job_cannot_clean_different_approved_source(isolated_app,tmp_path,monkeypatch):
    module,at,approved=host_config(tmp_path,monkeypatch,'recipients')
    source={'environment':'test','database':'source_a','server_uuid':'server-a','datadir':'/isolated-a',
        'connection_host':'localhost','connection_port':43306}
    approved['jobs']['daily']['database']='source_b'
    monkeypatch.setenv('COFFEEHUB_HOST_JOBS_APPROVED_SCOPE',json.dumps(approved))
    monkeypatch.setenv('COFFEEHUB_BACKUP_APPROVED_SCOPE',json.dumps({'source':source}))
    monkeypatch.setenv('RECIPIENT_CLEANUP_APPROVED_SCOPE',json.dumps({**source,'database':'source_b'}))
    monkeypatch.setenv('RECIPIENT_CLEANUP_DATABASE_URL','mysql+asyncmy://fictional:fictional@localhost:43306/source_b')
    monkeypatch.setattr(module,'verify_scope',AsyncMock())
    dispatch=AsyncMock(return_value={'dry_run':True});monkeypatch.setattr(module,'dispatch',dispatch)
    result=asyncio.run(module.run('daily',at.isoformat()))
    assert result['status']=='BLOCKED'
    dispatch.assert_not_awaited()


@pytest.mark.parametrize('origin',[None,'https://different.example'])
def test_host_admin_origin_must_match_explicit_approval(isolated_app,monkeypatch,origin):
    module=host_module();monkeypatch.setenv('COFFEEHUB_HOST_ADMIN_ORIGIN','https://approved.example')
    with pytest.raises(ValueError,match='ORIGIN_NOT_APPROVED'):
        module.validate_target({'admin_origin':origin},{'type':'audit'})
    module.validate_target({'admin_origin':'https://approved.example'},{'type':'audit'})


def test_host_lock_survives_real_worker_termination(isolated_app,tmp_path):
    import subprocess,sys
    module=host_module();backend=Path(__file__).resolve().parents[2]
    program=('import sys;sys.path[:0]='+repr([str(backend),str(backend/'scripts')])+'\n'
        'from host_jobs import exclusive,write_record\n'
        'with exclusive(sys.argv[1]):\n'
        ' write_record(sys.argv[1],{"status":"UNKNOWN","job_id":"isolated-worker"})\n'
        ' print("OWNED",flush=True)\n'
        ' sys.stdin.readline()\n')
    async def scenario():
        worker=subprocess.Popen([sys.executable,'-B','-c',program,str(tmp_path)],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            assert await asyncio.wait_for(asyncio.to_thread(worker.stdout.readline),10)=='OWNED\n'
            with pytest.raises(FileExistsError):
                with module.exclusive(str(tmp_path)):pass
            worker.terminate();await asyncio.to_thread(worker.wait,10)
            assert (tmp_path/'active.lock').exists()
            with pytest.raises(FileExistsError):
                with module.exclusive(str(tmp_path)):pass
            assert all(json.loads(p.read_text())['status']=='UNKNOWN'for p in tmp_path.glob('*.json'))
        finally:
            if worker.poll() is None:worker.terminate();worker.wait(timeout=10)
            worker.stdin.close();worker.stdout.close();worker.stderr.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('failure',['environment','identity','device','disabled','busy','missed','unknown','followup'])
def test_host_failures_never_false_success(isolated_app,tmp_path,monkeypatch,failure):
    module,at,value=host_config(tmp_path,monkeypatch)
    async def verify(_):
        if failure in ('identity','device'): raise ValueError('private source details')
    async def execute(*_):
        if failure=='unknown':raise OSError('private exception')
        return {'has_more':failure=='followup'}
    monkeypatch.setattr(module,'verify_scope',verify);monkeypatch.setattr(module,'dispatch',execute)
    if failure=='environment':
        monkeypatch.setenv('APP_ENV','production')
        with pytest.raises(ValueError):asyncio.run(module.run('daily',at.isoformat()))
        return
    if failure=='busy':(tmp_path/'active.lock').write_text('unknown in-flight owner')
    if failure=='missed':
        value['jobs']['daily']['slots'][at.isoformat()]=(at+timedelta(seconds=1)).isoformat()
        monkeypatch.setenv('COFFEEHUB_HOST_JOBS_APPROVED_SCOPE',json.dumps(value))
    result=asyncio.run(module.run('daily',at.isoformat(),apply=failure=='disabled'))
    assert result['status']!='SUCCESS' and module.EXIT[result['status']]!=0
    assert 'private' not in json.dumps(result) and result['notification_delivery']=='NOT RUN'
    if failure=='busy':assert (tmp_path/'active.lock').exists()


def test_host_cross_job_exclusion_and_crash_record(isolated_app,tmp_path,monkeypatch):
    module,at,value=host_config(tmp_path,monkeypatch)
    value['jobs']['second']=value['jobs']['daily'].copy()
    monkeypatch.setenv('COFFEEHUB_HOST_JOBS_APPROVED_SCOPE',json.dumps(value))
    async def scenario():
        entered=asyncio.Event();release=asyncio.Event()
        async def execute(*_):entered.set();await release.wait();return {}
        monkeypatch.setattr(module,'verify_scope',AsyncMock());monkeypatch.setattr(module,'dispatch',execute)
        first=asyncio.create_task(module.run('daily',at.isoformat()));await asyncio.wait_for(entered.wait(),5)
        other=await module.run('second',at.isoformat());assert other['status']=='BLOCKED'
        release.set();assert (await first)['status']=='SUCCESS'
    asyncio.run(scenario())


def test_host_backup_attempt_observer_no_extra_retry(isolated_app,tmp_path,monkeypatch):
    module,at,value=host_config(tmp_path,monkeypatch);value['jobs']['daily']['apply_approved']=True
    monkeypatch.setenv('COFFEEHUB_HOST_JOBS_APPROVED_SCOPE',json.dumps(value))
    monkeypatch.setattr(module,'verify_scope',AsyncMock())
    async def execute(job,apply,progress):
        for n in (1,2):await progress({'attempt':n,'alert':True})
        await progress({'attempt':3,'alert':False})
        return {'backup_status':'verified','data_point':at.isoformat()}
    monkeypatch.setattr(module,'dispatch',execute)
    result=asyncio.run(module.run('daily',at.isoformat(),apply=True))
    assert result['status']=='SUCCESS' and result['attempt_count']==3
    records=[json.loads(p.read_text())for p in tmp_path.glob('*.json')]
    assert len([r for r in records if r['error_code']=='BACKUP_ATTEMPT_FAILED'])==2


def test_host_selects_approved_slot_and_records_missed(isolated_app,tmp_path,monkeypatch):
    module,at,value=host_config(tmp_path,monkeypatch)
    monkeypatch.setattr(module,'verify_scope',AsyncMock());monkeypatch.setattr(module,'dispatch',AsyncMock(return_value={}))
    assert asyncio.run(module.run('daily'))['status']=='SUCCESS'
    old=at-timedelta(days=1)
    value['jobs']['daily']['slots'][old.isoformat()]=(old+timedelta(hours=1)).isoformat()
    monkeypatch.setenv('COFFEEHUB_HOST_JOBS_APPROVED_SCOPE',json.dumps(value))
    result=asyncio.run(module.run('daily',check=True))
    assert result['status']=='MISSED' and result['attempt_count']==0 and result['alert']


def test_windows_launcher_nonzero_without_approval(tmp_path,monkeypatch):
    import subprocess,sys,os
    if os.name!='nt':pytest.skip('Windows launcher only')
    monkeypatch.delenv('COFFEEHUB_HOST_JOBS_APPROVED_SCOPE',raising=False)
    script=Path(__file__).resolve().parents[2]/'scripts/host_job.ps1'
    result=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-File',str(script),
        '-JobId','isolated-test','-Python',sys.executable],capture_output=True,text=True,timeout=30)
    assert result.returncode==2 and json.loads(result.stdout)['status']=='BLOCKED'


def test_host_admin_cleanup_preserves_auth_and_rejects_malformed_success(isolated_app,monkeypatch):
    import httpx
    module=host_module()
    for key,value in {'COFFEEHUB_HOST_ADMIN_ORIGIN':'https://isolated.example',
        'COFFEEHUB_HOST_ADMIN_COOKIE':'fictional-cookie','COFFEEHUB_HOST_CSRF_TOKEN':'fictional-csrf'}.items():monkeypatch.setenv(key,value)
    calls=[]
    class Client:
        def __init__(self,**options):assert options['follow_redirects'] is False
        async def __aenter__(self):return self
        async def __aexit__(self,*_):pass
        async def post(self,path,**options):
            calls.append((path,options))
            return SimpleNamespace(status_code=200,json=lambda:{})
    monkeypatch.setattr(httpx,'AsyncClient',Client)
    for kind in ('audit','images'):
        with pytest.raises(ValueError,match='UNCONFIRMED'):
            asyncio.run(module.dispatch({'type':kind},False))
    assert calls[0][0]=='/audit-logs/cleanup' and calls[1][0]=='/upload/cleanup'
    assert calls[0][1]['headers']['X-CSRF-Token']=='fictional-csrf'
    assert calls[0][1]['json']=={'dry_run':True,'limit':100}


def test_host_source_connection_mismatch_never_connects(isolated_app,monkeypatch):
    module=host_module()
    monkeypatch.setenv('COFFEEHUB_BACKUP_APPROVED_SCOPE',json.dumps({'source':{
        'environment':'test','compose_project':'isolated','database':'approved',
        'connection_host':'localhost','connection_port':43306}}))
    monkeypatch.setenv('COFFEEHUB_BACKUP_DATABASE_URL','mysql+asyncmy://fictional:fictional@localhost:43306/other')
    with pytest.raises(ValueError,match='CONNECTION_MISMATCH'):
        asyncio.run(module.verify_scope({'environment':'test','compose_project':'isolated'}))


@pytest.mark.parametrize('probe',['database','storage'])
def test_readiness_failure_is_private(isolated_app,monkeypatch,probe):
    from app.services import readiness_service as service
    async def database(db):
        if probe=='database':raise OSError('secret connection')
    def storage():
        if probe=='storage':raise OSError('secret root')
    monkeypatch.setattr(service,'database_ready',database);monkeypatch.setattr(service,'storage_ready',storage)
    assert asyncio.run(service.ready(None)) is False


def test_readiness_success(isolated_app,monkeypatch):
    from app.services import readiness_service as service
    monkeypatch.setattr(service,'database_ready',AsyncMock());monkeypatch.setattr(service,'storage_ready',lambda:None)
    monkeypatch.setattr(service,'gate_ready',AsyncMock())
    assert asyncio.run(service.ready(SimpleNamespace(rollback=AsyncMock()))) is True


@pytest.mark.parametrize('case',['normal','missing','permissions'])
def test_ready_local_probe_no_gcs_or_files(isolated_app,tmp_path,monkeypatch,case):
    from app.services import readiness_service as service, image_service
    from app.core.config import settings
    root=tmp_path/'public-images'
    if case!='missing':root.mkdir(mode=0o755)
    for key,value in {'APP_ENV':'test','IMAGE_STORAGE_ENABLED':True,'IMAGE_STORAGE_BACKEND':'local',
        'IMAGE_STORAGE_SCOPE':'ready-tests','IMAGE_ROOT':str(root)}.items():monkeypatch.setattr(settings,key,value,raising=False)
    if case=='permissions':monkeypatch.setattr(service.os,'access',lambda *_:False)
    if case=='normal':service.storage_ready();assert list(root.iterdir())==[]
    else:
        with pytest.raises(Exception):service.storage_ready()


@pytest.mark.parametrize('allowed',[True,False])
def test_ready_gcs_permissions_without_mutation(isolated_app,monkeypatch,allowed):
    from app.services import readiness_service as service,image_service
    import app.core.gcp_storage as storage
    from unittest.mock import Mock
    monkeypatch.setattr(image_service,'_storage',lambda:('gcs','scope','bucket','test','prefix',None))
    client=Mock();client.bucket.return_value.test_iam_permissions.return_value=['storage.objects.get','storage.objects.create'] if allowed else []
    monkeypatch.setattr(storage.gcs_storage,'client',client,raising=False)
    if allowed:service.storage_ready()
    else:
        with pytest.raises(ValueError):service.storage_ready()
    client.bucket.return_value.upload_from_string.assert_not_called()


def test_health_ready_http_special_response(context,monkeypatch):
    from app.services import readiness_service as service
    monkeypatch.setattr(service,'ready',AsyncMock(return_value=False))
    response=context.client.get('/health/ready')
    assert response.status_code==503 and set(response.json())=={'status','request_id'}
    assert response.json()['status']=='not_ready'
    assert context.client.get('/health').json()=={'status':'ok'}
    monkeypatch.setattr(service,'ready',AsyncMock(return_value=True))
    assert context.client.get('/health/ready').json()=={'status':'ready'}
