import json
from pathlib import Path
from threading import Thread
import time
from secrets import token_urlsafe
from cryptography.fernet import Fernet
import pytest
from src.agent import runtime as rt, server, worker

ORIGIN = "https://fel.example.org"


@pytest.fixture
def portal(tmp_path,monkeypatch):
    master = tmp_path/"master"
    master.write_bytes(Fernet.generate_key())
    bootstrap=tmp_path/"bootstrap"
    bootstrap.write_text(token_urlsafe())
    for key,value in dict(FEL_SERVER="1", FEL_MASTER_FILE=master,FEL_BOOTSTRAP_FILE=bootstrap,
                          FEL_ORIGIN=ORIGIN,FEL_ODOO_HOSTS="erp.example.org",FEL_DATA=tmp_path/"data").items():
        monkeypatch.setenv(key,str(value))
    rt.cipher.cache_clear()
    app=server.create_app()
    client=app.test_client()
    def post(path,**data):
        return client.post("/api/"+path,base_url=ORIGIN,headers={"Origin":ORIGIN},json=data)
    data=dict(code="EMPRESA",nit="12345678",name="Pruebas",database="prueba",host="erp.example.org",
              login="admin",password=token_urlsafe(),create=True,bootstrap=bootstrap.read_text())
    yield client,post,data
    rt.cipher.cache_clear()


def test_recovery(portal):
    client,post,data=portal
    assert post("recovery",current=data["password"]).status_code==403
    assert post("login",**data).status_code==200
    assert post("recovery",current=token_urlsafe()).status_code==403
    def issue():
        return post("recovery",current=data["password"]).json["key"]
    old,key=issue(),issue()
    with rt.control() as db:
        assert db.execute("SELECT digest FROM recovery").fetchone()[0]!=key
    args=dict(login=data["login"],code=data["code"],password=token_urlsafe())
    assert post("login",recover=True,recovery=old,**args).status_code==403
    assert post("login",recover=True,recovery=key,**dict(args,code="OTHER")).status_code==403
    assert post("login",recover=True,recovery=key,**args).json["reset"]
    assert post("fel",action="list").status_code==403
    assert post("login",recover=True,recovery=key,**args).status_code==403
    assert post("login",**args).status_code==200
    key=post("recovery",current=args["password"]).json["key"]
    with rt.control(True) as db:
        db.execute("UPDATE recovery SET expires=0")
    assert post("login",recover=True,recovery=key,**args).status_code==403


def test_session_secrets_roles(portal):
    client,post,data=portal
    assert post("fel",action="list").status_code==403
    assert post("login",**dict(data,host="otro.example.org")).status_code==400
    login=post("login",**data)
    assert login.status_code==200
    assert "HttpOnly" in login.headers["Set-Cookie"] and "Secure" in login.headers["Set-Cookie"]
    assert post("fel",action="list",code="B").json["company"]=="Pruebas"
    assert client.post("/api/admin",base_url=ORIGIN,json={}).status_code==403
    value=token_urlsafe()
    assert post("fel",action="sat",SAT_PASSWORD=value).status_code==200
    assert rt.secret("EMPRESA","SAT_PASSWORD")==value
    with rt.control() as db:
        blob=db.execute("SELECT blob FROM secrets WHERE code='EMPRESA'").fetchone()[0]
        assert value.encode() not in blob
    with pytest.raises(PermissionError):
        rt.unseal("OTHER","SAT_PASSWORD",blob)
    password=token_urlsafe()
    assert post("admin",action="user",login="lector",password=password,role="READER").status_code==200
    assert post("logout").status_code==200
    assert post("login",code="EMPRESA",login="lector",password=password).status_code==200
    assert post("fel",action="list").status_code==200
    assert post("fel",action="sat",SAT_PASSWORD="x").status_code==403
    assert post("admin",action="pause").status_code==403
    assert post("agent",message="Procesa pendientes").status_code==403
    assert post("password",current=password,password=token_urlsafe()).status_code==200
    assert post("fel",action="list").status_code==403


def test_queue_logout_restart(portal,monkeypatch):
    client,post,data=portal
    post("login",**data)
    assert post("fel",action="analyze",uuid="sample").status_code==503
    with rt.control(True) as db:
        db.execute("INSERT INTO health VALUES('worker',?)",(time.time(),))
    res=post("fel",action="analyze",uuid="sample")
    assert res.status_code==202
    assert post("fel",action="analyze",uuid="sample").status_code==409
    post("logout")
    job=worker.claim()
    assert job["id"]==res.json["queued"]
    worker.recover()
    monkeypatch.setattr(worker,"authenticated",lambda c,r,d:{"state":"local","run":"test"})
    worker.run(worker.claim())
    with rt.control() as db:
        assert db.execute("SELECT state FROM jobs").fetchone()[0]=="done"


def test_otp_single_use(portal):
    _,post,data=portal
    post("login",**data)
    rt.enqueue("EMPRESA","admin","preview",{})
    worker.claim()
    values=[]
    t=Thread(target=lambda:values.append(rt.wait_mfa("EMPRESA",6)))
    t.start()
    nonce=None
    for _ in range(60):
        with rt.control() as db:
            nonce=db.execute("SELECT challenge FROM jobs").fetchone()[0]
        if nonce:
            break
        time.sleep(.05)
    assert nonce
    with pytest.raises(PermissionError):
        rt.answer("B","admin",nonce,"123456")
    assert post("fel",action="mfa",challenge=nonce,otp="123456").status_code==200
    t.join(8)
    assert values==["123456"]
    with rt.control() as db:
        assert db.execute("SELECT otp FROM jobs").fetchone()[0] is None
    assert post("fel",action="mfa",challenge=nonce,otp="123456").status_code==403


def test_manual_upload(portal,monkeypatch):
    from io import BytesIO
    from zipfile import ZipFile
    from test_agent import Fake, RAW
    from src.agent import engine
    client,post,data=portal
    def upload(raw,name="factura.xml"):
        return client.post("/api/upload",base_url=ORIGIN,headers={"Origin":ORIGIN},
                           data={"files":(BytesIO(raw),name)})
    def archive(name,raw):
        f=BytesIO()
        with ZipFile(f,"w") as z:
            z.writestr(name,raw)
            z.writestr("otra.xml",raw)
        return f.getvalue()
    assert upload(RAW).status_code==403
    assert post("login",**dict(data,nit="7378106")).status_code==200
    assert upload(RAW).status_code==400
    rt.update(rt.tenants()["EMPRESA"],company_id=1,upload=True,model="gemini-test",
              units={"UNI":2},taxes={"IVA":4})
    c=rt.tenants()["EMPRESA"]
    fake=Fake(c)
    monkeypatch.setattr(server,"healthy",lambda:True)
    monkeypatch.setattr(worker,"execute",lambda *a,**kw:engine.execute(*a,**kw,connect=lambda _:fake))
    monkeypatch.setattr(engine,"categories",lambda company,lines:["Bien"])
    assert upload(archive("../bad.xml",RAW),"a.zip").status_code==400
    assert upload(b"bad","a.zip").status_code==400
    assert upload(RAW.replace(b"7378106",b"7378107")).status_code==400
    assert upload(archive("folder/test.xml",RAW),"a.zip").status_code==202
    assert upload(RAW).status_code==409
    worker.run(worker.claim())
    assert fake.creates==1 and fake.move["state"]=="draft"
    assert fake.file["name"]=="test.xml"
    assert upload(RAW).status_code==202
    worker.run(worker.claim())
    assert fake.creates==1 and not list((c.folder/"uploads").iterdir())
    with rt.control() as db:
        results=[json.loads(row[0]) for row in db.execute("SELECT result FROM jobs ORDER BY created")]
    assert results[0]["drafts"]==1 and results[0]["duplicates"]==1 and results[1]["duplicates"]==1


def test_browser(portal,monkeypatch):
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    origin=f"http://127.0.0.1:{port}"
    monkeypatch.setenv("FEL_ORIGIN",origin)
    _,_,data=portal
    with sync_playwright() as pw, make_server("127.0.0.1",port,server.create_app(),threaded=True) as web:
        if not Path(pw.chromium.executable_path).exists():
            pytest.skip("Falta Chromium")
        Thread(target=web.serve_forever,daemon=True).start()
        browser=pw.chromium.launch()
        try:
            page=browser.new_page()
            page.set_default_timeout(5000)
            page.goto(origin)
            page.click("#toggle")
            for key,val in data.items():
                if key!="create":
                    page.fill(f"input[name={key}]",val)
            page.click("#submit")
            page.locator("#admin").wait_for()
            page.locator("#manualBox").wait_for()
            page.locator("#setup").filter(has_text="Pruebas").wait_for()
            assert not page.locator("#token").is_visible()
            page.click("#admin summary >> nth=0")
            page.fill("#cutoff","6")
            page.click("#saveCalendar")
            page.locator("#notice").filter(has_text="guardados").wait_for()
            assert rt.tenants()["EMPRESA"].cutoff==6
            page.click("#passwordSettings summary")
            page.fill("#currentPass",data["password"])
            page.click("#issueRecovery")
            page.locator("#recoveryKey").wait_for()
            key=page.input_value("#recoveryKey")
            page.click("#leave")
            page.wait_for_url(origin+"/login")
            page.click("#recover")
            page.fill("input[name=login]",data["login"])
            page.fill("input[name=recovery]",key)
            password=token_urlsafe()
            page.fill("input[name=password]",password)
            page.click("#submit")
            page.locator("#error").filter(has_text="actualizada").wait_for()
            page.fill("input[name=password]",password)
            page.click("#submit")
            page.locator("#admin").wait_for()
        finally:
            browser.close()
            web.shutdown()


def test_processes(portal,monkeypatch,tmp_path):
    """Waitress y worker independientes. Cerrar sesión y reiniciar no pierde la cola."""
    import os
    import sys
    import socket
    import subprocess
    from http.client import HTTPConnection
    from contextlib import ExitStack
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    origin=f"http://127.0.0.1:{port}"
    env=dict(os.environ,FEL_PORT=str(port),FEL_BIND="127.0.0.1",FEL_ORIGIN=origin)
    def stop(process):
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=8)
    def until(check):
        for _ in range(160):
            try:
                if check():
                    return
            except OSError:
                pass
            time.sleep(.1)
        pytest.fail("Sin respuesta")
    def request(path, data=None, cookie=""):
        conn=HTTPConnection("127.0.0.1",port,timeout=2)
        try:
            conn.request("GET" if data is None else "POST",path,None if data is None else json.dumps(data),
                         {"Origin":origin,"Content-Type":"application/json","Cookie":cookie})
            r=conn.getresponse()
            assert r.status in (200,202)
            return json.loads(r.read()),r.getheader("Set-Cookie","").split(";")[0]
        finally:
            conn.close()
    with ExitStack() as stack:
        def launch(name):
            p=subprocess.Popen([sys.executable,"-m","src.agent."+name],env=env)
            stack.callback(stop,p)
            return p
        launch("server")
        until(lambda:request("/health")[0]["ok"])
        cookie=request("/api/login",portal[2])[1]
        p=launch("worker")
        until(lambda:request("/api/status",cookie=cookie)[0]["worker"])
        stop(p)
        identifier=request("/api/agent",{"message":"Procesa las facturas pendientes"},cookie)[0]["queued"]
        request("/api/logout",{},cookie)
        launch("worker")
        def done():
            with rt.control() as db:
                return db.execute("SELECT state FROM jobs WHERE id=?",(identifier,)).fetchone()[0]=="done"
        until(done)
