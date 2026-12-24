"""Optional real Chrome + HTTPS + isolated MySQL. No production certificates.

Run explicitly with COFFEEHUB_RUN_BROWSER=true after the frontend build.
"""
import asyncio
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import os
import re
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
from urllib.request import urlopen
from urllib.parse import urlsplit, parse_qs
import pytest
from sqlalchemy import text
from tests.unit.test_account_permissions import isolated_app
from tests.integration.test_audit_retention_mysql import setup
from tests.integration.test_maintenance_backup_mysql import prepare

pytestmark=pytest.mark.skipif(os.getenv('COFFEEHUB_RUN_BROWSER')!='true',reason='Explicit isolated browser run required')


def port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));return sock.getsockname()[1]


class Browser:
    def __init__(self,exe,root,spki):
        websocket=pytest.importorskip('websocket')
        self.number=0;self.port=port();self.requests=[];self.responses=[]
        self.request_ids={};self.finished=set()
        self.process=subprocess.Popen([exe,'--headless=new',f'--remote-debugging-port={self.port}',
            '--remote-debugging-address=127.0.0.1',f'--user-data-dir={root}',
            '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1',
            f'--ignore-certificate-errors-spki-list={spki}','--no-first-run','--disable-background-networking','about:blank'],
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                try:
                    with urlopen(f'http://127.0.0.1:{self.port}/json',timeout=1) as reply:pages=json.load(reply)
                    break
                except OSError:time.sleep(.1)
            else:raise AssertionError('CHROME_START_FAILED')
            page=next(p for p in pages if p['type']=='page')
            self.ws=websocket.create_connection(page['webSocketDebuggerUrl'],suppress_origin=True,timeout=15)
            self.command('Page.enable');self.command('Runtime.enable');self.command('Network.enable')
        except BaseException:
            self.process.terminate();self.process.wait(timeout=15);raise

    def command(self,method,params=None):
        self.number+=1;ticket=self.number
        self.ws.send(json.dumps({'id':ticket,'method':method,'params':params or {}}))
        while True:
            value=json.loads(self.ws.recv())
            if value.get('method')=='Network.requestWillBeSent':
                request=value['params']['request'];url=urlsplit(request['url'])
                self.requests.append((request['method'],url.path,parse_qs(url.query)))
                self.request_ids[value['params']['requestId']]=(request['method'],url.path)
            if value.get('method')=='Network.responseReceived':
                response=value['params']['response']
                self.responses.append((urlsplit(response['url']).path,int(response['status'])))
            if value.get('method')=='Network.loadingFinished':
                self.finished.add(value['params']['requestId'])
            if value.get('id')==ticket:
                assert 'error' not in value,'CDP_COMMAND_FAILED'
                return value.get('result',{})

    def js(self,expression):
        result=self.command('Runtime.evaluate',{'expression':expression,'awaitPromise':True,'returnByValue':True})
        assert 'exceptionDetails' not in result,'BROWSER_SCRIPT_FAILED'
        return result.get('result',{}).get('value')

    def wait(self,expression):
        for _ in range(150):
            if self.js(expression):return
            time.sleep(.1)
        diagnostic=self.js('JSON.stringify({title:document.title,text:document.body?.innerText.slice(0,300)})')
        raise AssertionError('BROWSER_CONDITION_TIMEOUT '+str(diagnostic))

    def fill(self,selector,value):
        self.js('(()=>{const e=document.querySelector('+json.dumps(selector)+');e.value='+json.dumps(value)+';e.dispatchEvent(new Event("input",{bubbles:true}));})()')

    def close(self):
        try:self.command('Browser.close')
        except Exception:pass
        self.ws.close()
        try:self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:self.process.terminate();self.process.wait(timeout=10)


def test_admin_audit_real_chrome_https(isolated_app,tmp_path,monkeypatch,request):
    evidence=asyncio.run(scenario(isolated_app,tmp_path,monkeypatch))
    request.node.user_properties.append(('browser_evidence',json.dumps(evidence)))


async def scenario(env,tmp,monkeypatch):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes,serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    chrome=os.environ.get('COFFEEHUB_BROWSER_EXE','C:/Program Files/Google/Chrome/Application/chrome.exe')
    if not Path(chrome).is_file():pytest.skip('Chrome executable unavailable')
    repo=Path(__file__).resolve().parents[3];dist=tmp/'dist'
    # Never use a deployment build's remote API URL in isolated browser tests.
    build_env=os.environ.copy();build_env['VITE_API_BASE_URL']=''
    subprocess.run(['node',str(repo/'frontend/node_modules/vite/bin/vite.js'),'build','--mode','production',
        '--outDir',str(dist),'--emptyOutDir'],cwd=repo/'frontend',env=build_env,check=True,
        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=60)
    root=tmp/'images';root.mkdir()
    async with setup(env) as (_,sessions):
        await prepare(env,sessions,root,monkeypatch)
        async with sessions() as db:
            for i in range(30):
                await db.execute(text("INSERT INTO audit_logs(category,action,user_id,status,retention_class,reason,created_at) VALUES('ORDER','SPECIAL_CANCEL',1,'SUCCESS','HIGH_RISK',:reason,'2024-02-29 02:00:00')"),
                    {'reason':'<img src=x onerror="window.__auditInjected=true">'})
            await db.commit()
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,'localhost')])
        now=datetime.now(timezone.utc)
        cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=1))
            .not_valid_after(now+timedelta(days=1)).add_extension(x509.SubjectAlternativeName([
                x509.DNSName('localhost'),x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]),critical=False)
            .sign(key,hashes.SHA256()))
        certfile=tmp/'isolated-cert.pem';keyfile=tmp/'isolated-key.pem'
        certfile.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        keyfile.write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()));keyfile.chmod(0o600)
        spki=base64.b64encode(hashlib.sha256(key.public_key().public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)).digest()).decode()
        runner=tmp/'browser_app.py'
        delay=tmp/'delay-once';hold=tmp/'hold-response'
        runner.write_text('from app.main import app\nfrom fastapi.staticfiles import StaticFiles\n'
            'from pathlib import Path\nimport asyncio\n'
            '@app.middleware("http")\n'
            'async def isolated_response_delay(request,call_next):\n'
            ' response=await call_next(request)\n'
            ' if request.method=="GET" and request.url.path=="/audit-logs" and Path('+repr(str(delay))+').exists():\n'
            '  Path('+repr(str(delay))+').unlink()\n'
            '  for _ in range(2000):\n'
            '   if not Path('+repr(str(hold))+').exists():break\n'
            '   await asyncio.sleep(.01)\n'
            ' return response\n'
            'app.mount("/",StaticFiles(directory='+repr(str(dist))+',html=True))\n',encoding='utf-8')
        url=sessions.kw['bind'].url;httpsport=port();origin=f'https://127.0.0.1:{httpsport}'
        variables=os.environ.copy()
        variables.update(APP_ENV='test',SECRET_KEY=secrets.token_urlsafe(48),ALGORITHM='HS256',ACCESS_TOKEN_EXPIRE_MINUTES='15',
            REFRESH_TOKEN_EXPIRE_DAYS='7',DB_USER=url.username,DB_PASSWORD=url.password,DB_HOST=url.host,
            DB_PORT=str(url.port),DB_NAME=url.database,DB_CONNECTION_NAME='',COOKIE_SECURE='true',CORS_ORIGINS=json.dumps([origin]),
            IMAGE_STORAGE_ENABLED='true',IMAGE_STORAGE_BACKEND='local',IMAGE_STORAGE_SCOPE='backup-accept',IMAGE_ROOT=str(root),
            PYTHONPATH=os.pathsep.join([str(repo/'backend'),str(tmp)]))
        server=subprocess.Popen([sys.executable,'-B','-m','uvicorn','browser_app:app','--host','127.0.0.1',
            '--port',str(httpsport),'--ssl-certfile',str(certfile),'--ssl-keyfile',str(keyfile),'--no-access-log'],
            env=variables,cwd=repo/'backend',stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        browser=None
        try:
            import httpx,ssl
            async with httpx.AsyncClient(verify=ssl.create_default_context(cafile=str(certfile)),timeout=1) as client:
                for _ in range(100):
                    if server.poll() is not None:raise AssertionError('ISOLATED_SERVER_START_FAILED')
                    try:
                        if (await client.get(origin+'/health')).status_code==200:break
                    except httpx.HTTPError:pass
                    await asyncio.sleep(.1)
                else:raise AssertionError('ISOLATED_SERVER_TIMEOUT')
                response=await client.get(origin+'/index.html')
                assert response.status_code==200,('ISOLATED_STATIC_UNAVAILABLE',response.status_code)
            browser=Browser(chrome,tmp/'chrome-profile',spki)
            evidence={'chrome':browser.command('Browser.getVersion')['product'],'checks':[]}
            def passed(name):evidence['checks'].append({'check':name,'status':'PASS'})
            def submit():browser.js('document.querySelector("form").requestSubmit()')
            def login(user,admin=True):
                browser.js('location.hash='+json.dumps('#/admin/login' if admin else '#/login'))
                browser.wait('!!document.querySelector("input[type=password]")')
                browser.fill('input[autocomplete=username]',f'audit{user}@example.com')
                browser.fill('input[type=password]','isolated-audit-password')
                submit();browser.wait('!document.querySelector("input[type=password]")')
            def audit_page():
                browser.js('location.hash="#/admin/audit-logs"')
                browser.wait('document.querySelectorAll("tbody tr").length===25')
            browser.command('Page.navigate',{'url':origin+'/index.html#/admin/login'})
            login(1);passed('Admin login and role-scoped navigation')
            audit_page();passed('Audit list renders 25 server-authorized records')
            cookies=browser.command('Network.getCookies',{'urls':[origin]})['cookies']
            assert all(any(c['name']==name and c['secure'] and c['httpOnly'] for c in cookies)for name in ('access_token','refresh_token','csrf_token'))
            assert not browser.js('document.cookie.includes("access_token") || document.cookie.includes("refresh_token")')
            passed('HTTPS Secure HttpOnly Cookies remain inaccessible to page JavaScript')
            assert browser.js('window.__auditInjected === undefined')
            assert browser.js('Array.from(document.querySelectorAll("pre")).some(e=>e.innerText.includes("onerror"))')
            assert browser.js('document.querySelector("pre img")==null')
            passed('Allowed reason is displayed as escaped text without HTML execution')
            browser.js('Array.from(document.querySelectorAll("button")).find(e=>e.textContent.trim()==="下一頁").click()')
            browser.wait('document.body.innerText.includes("第 2 頁")')
            passed('Server pagination')
            browser.fill('input[type=text]','NO_MATCH')
            browser.js('document.querySelector("form").dispatchEvent(new Event("submit",{bubbles:true,cancelable:true}))')
            browser.wait('document.body.innerText.includes("沒有符合條件的紀錄")')
            passed('Filter and empty state')
            browser.js('Array.from(document.querySelectorAll("button")).find(e=>e.textContent.trim()==="清除篩選").click()')
            browser.wait('document.querySelectorAll("tbody tr").length===25')
            browser.fill('input[type=datetime-local]','2024-02-29T09:00')
            # Each datetime input is the only input within its label.
            browser.js('(()=>{const e=document.querySelectorAll("input[type=datetime-local]")[1];e.value="2024-02-29T11:00";e.dispatchEvent(new Event("input",{bubbles:true}));})()')
            submit();browser.wait('document.querySelectorAll("tbody tr").length===25 && !document.body.innerText.includes("載入中")')
            dates=[params for method,path,params in browser.requests if path=='/audit-logs' and 'since' in params]
            assert dates[-1]['since']==['2024-02-29T01:00:00.000Z'] and dates[-1]['until']==['2024-02-29T03:00:00.000Z']
            passed('Taiwan date inputs are sent as UTC and accepted by real MySQL query')
            denied=browser.js('(async()=>{const r=await fetch("/audit-logs/cleanup",{method:"POST",credentials:"include",headers:{"Content-Type":"application/json"},body:"{}"});return {status:r.status,code:(await r.json()).code};})()')
            assert denied=={'status':403,'code':'CSRF_REJECTED'}
            preview=browser.js('(async()=>{const token=(await(await fetch("/auth/csrf",{credentials:"include"})).json()).csrf_token;const r=await fetch("/audit-logs/cleanup",{method:"POST",credentials:"include",headers:{"Content-Type":"application/json","X-CSRF-Token":token},body:"{}"});return {status:r.status,data:await r.json()};})()')
            assert preview['status']==200 and preview['data']['dry_run'] is True and preview['data']['deleted']==0
            passed('Cookie-authenticated cleanup rejects missing CSRF and accepts authorized dry-run without deleting data')
            async with sessions() as db:
                assert (await db.execute(text("SELECT COUNT(*) FROM audit_logs WHERE action='ADMIN_AUDIT_READ'"))).scalar_one()>=4
                await db.execute(text("CREATE TRIGGER browser_audit_failure BEFORE INSERT ON audit_logs FOR EACH ROW BEGIN IF NEW.action='ADMIN_AUDIT_READ' THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='isolated injected failure'; END IF; END"))
                await db.commit()
            browser.js('document.querySelector("form").dispatchEvent(new Event("submit",{bubbles:true,cancelable:true}))')
            browser.wait('!!document.querySelector("[role=alert]")')
            assert browser.js('document.querySelectorAll("tbody tr").length===0')
            assert browser.js('document.body.innerText.includes("必要查閱紀錄")')
            assert ('/audit-logs',503)in browser.responses
            passed('Real Audit INSERT failure returns 503 and clears all old rows')
            async with sessions() as db:
                await db.execute(text('DROP TRIGGER browser_audit_failure'))
                await db.commit()
            # Delay an already authorized response while logging out and switching Admin.
            hold.touch();delay.touch();submit()
            for _ in range(100):
                if not delay.exists():break
                await asyncio.sleep(.02)
            assert not delay.exists(),'ISOLATED_DELAY_NOT_REACHED'
            browser.js('true')  # Drain network events before identifying the delayed request.
            delayed={key for key,(method,path)in browser.request_ids.items()
                if method=='GET' and path=='/audit-logs' and key not in browser.finished}
            assert delayed,'ISOLATED_DELAYED_REQUEST_NOT_OBSERVED'
            browser.js('Array.from(document.querySelectorAll("button")).find(e=>e.textContent.trim()==="登出").click()')
            browser.wait('!!document.querySelector("input[type=password]")')
            assert browser.js('document.querySelectorAll("tbody tr").length===0')
            passed('Logout clears protected Audit view before delayed response returns')
            login(4);audit_page()
            browser.fill('input[type=number]','4');submit()
            browser.wait('document.querySelectorAll("tbody tr").length>0 && !document.body.innerText.includes("載入中")')
            hold.unlink()
            for _ in range(100):
                browser.js('true')
                if delayed.issubset(browser.finished):break
                await asyncio.sleep(.03)
            assert delayed.issubset(browser.finished),'ISOLATED_OLD_RESPONSE_NOT_FINISHED'
            browser.js('new Promise(resolve=>requestAnimationFrame(()=>resolve(true)))')
            assert browser.js('Array.from(document.querySelectorAll("tbody tr")).every(e=>e.children[1].innerText==="4")')
            passed('Admin switch and late old response cannot overwrite current filtered results')
            browser.js('window.__auditPersisted=false;window.addEventListener("pageshow",e=>{window.__auditPersisted=e.persisted;});')
            browser.command('Page.navigate',{'url':origin+'/health'})
            browser.wait('document.body.innerText.includes("ok")')
            browser.js('history.back()')
            browser.wait('!!document.querySelector("h1") && document.body.innerText.includes("審計紀錄")')
            if browser.js('window.__auditPersisted===true'):
                browser.wait('document.querySelectorAll("tbody tr").length>0')
                passed('Actual Chrome BFCache return revalidates and reloads Audit')
            else:
                evidence['checks'].append({'check':'Actual Chrome BFCache return','status':'NOT RUN','reason':'Chrome did not restore this visit from BFCache; reload is not BFCache evidence'})
            evidence['checks'].append({'check':'Full BFCache leave-again timing','status':'NOT RUN','reason':'Covered by composable regression only, not complete real-browser timing'})
            async with sessions() as db:
                await db.execute(text('UPDATE users SET token_version=token_version+1 WHERE user_id=4'))
                await db.execute(text('UPDATE refresh_tokens SET is_revoked=1 WHERE user_id=4'))
                await db.commit()
            submit();browser.wait('!!document.querySelector("input[type=password]")')
            assert browser.js('document.querySelectorAll("tbody tr").length===0')
            passed('Revoked Access and Refresh Sessions clear Audit and return to login')
            for user,role in ((3,'Customer'),(2,'Seller')):
                login(user,False)
                browser.js('location.hash="#/admin/audit-logs"')
                browser.wait('location.hash!=="#/admin/audit-logs"')
                denied=browser.js('(async()=>{const r=await fetch("/audit-logs",{credentials:"include"});return r.status;})()')
                assert denied==403 and browser.js('document.querySelectorAll("tbody tr").length===0')
                passed(role+' cannot enter Admin Audit or query API-28')
                browser.js('Array.from(document.querySelectorAll("button")).find(e=>e.textContent.trim()==="登出").click()')
                browser.wait('!!document.querySelector("input[type=password]")')
            persisted=browser.js('JSON.stringify([Object.values(localStorage),Object.values(sessionStorage)])')
            assert 'onerror'not in persisted and 'SPECIAL_CANCEL'not in persisted
            assert not re.search(r'eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+',persisted)
            assert not any(cookie['value'] in persisted for cookie in cookies if cookie['value'])
            passed('No Audit reason or JWT is persisted in localStorage/sessionStorage')
            return evidence
        finally:
            hold.unlink(missing_ok=True)
            if browser:browser.close()
            server.terminate();server.wait(timeout=20)
