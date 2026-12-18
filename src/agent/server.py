"""Aplicación web para un origen HTTPS fijo, detrás del proxy de Docker."""
from datetime import date
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from urllib.parse import urlsplit

from flask import Flask, request, jsonify, redirect, Response
from werkzeug.security import check_password_hash
from werkzeug.exceptions import HTTPException
from . import runtime as rt
from .chat import respond
from .company import ROOT, now
from .gemini import models
from .matching import normalize
from .store import database
from .web import authenticated
from .worker import healthy


def create_app():
    rt.init()
    app = Flask(__name__,static_folder=None)
    app.config["MAX_CONTENT_LENGTH"]=16384
    origin = os.environ["FEL_ORIGIN"].rstrip("/")
    local = re.fullmatch(r"http://127\.0\.0\.1:\d+",origin)
    if not local and not re.fullmatch(r"https://[a-zA-Z0-9.-]+(:\d+)?",origin):
        raise ValueError("Configura FEL_ORIGIN con HTTPS")
    cookie = "fel-local" if local else "__Host-fel"
    folder=ROOT/"src/gui"

    @app.before_request
    def origin_check():
        if request.path=="/health":
            return
        if request.host.lower()!=urlsplit(origin).netloc.lower():
            raise PermissionError
        if request.path == "/api/upload":
            request.max_content_length = 21 * 1024 * 1024
            request.max_form_parts = 100
            if request.headers.get("Origin") != origin or request.mimetype != "multipart/form-data":
                raise PermissionError
            return
        if request.method=="POST" and (request.headers.get("Origin")!=origin or not request.is_json):
            raise PermissionError

    @app.after_request
    def headers(response):
        response.headers.update({"Cache-Control":"no-store","X-Content-Type-Options":"nosniff",
            "Referrer-Policy":"no-referrer","X-Frame-Options":"DENY"})
        response.headers.setdefault("Content-Security-Policy","default-src 'none'; frame-ancestors 'none'")
        return response

    @app.errorhandler(Exception)
    def failure(exc):
        if isinstance(exc,HTTPException) and exc.code==429:
            return jsonify(error="Demasiados intentos. Espera 15 minutos."),429
        if isinstance(exc,HTTPException):
            return jsonify(error="Solicitud no válida"),exc.code
        if isinstance(exc,PermissionError):
            return jsonify(error="Revisa el acceso, la sesión o los permisos del rol."),403
        if isinstance(exc,sqlite3.IntegrityError):
            return jsonify(error="Ya existe el registro o hay una tarea en curso."),409
        if isinstance(exc,(ValueError,KeyError,TypeError,AttributeError)):
            return jsonify(error="Comprueba los campos, el modelo y la configuración."),400
        return jsonify(error="No se pudo confirmar la operación. Revisa las conexiones."),503

    def sid():
        return hashlib.sha256(request.cookies.get(cookie,"").encode()).hexdigest()

    def account():
        with rt.control() as db:
            row=db.execute("""SELECT a.code,a.login,a.role FROM sessions s JOIN accounts a
                          ON s.code=a.code AND s.login=a.login WHERE s.id=? AND s.expires>?""",
                           (sid(),time.time())).fetchone()
        if not row:
            raise PermissionError
        return dict(row)

    def html(name):
        page=(folder/name).read_text("utf8")
        nonce=secrets.token_hex(20)
        page=page.replace("<script>",'<script nonce="'+nonce+'">')
        page=page.replace('lang="es"','lang="es" data-server="1"')
        res=Response(page,mimetype="text/html")
        res.headers["Content-Security-Policy"]=(
            "default-src 'self'; script-src 'nonce-"+nonce+"'; style-src 'self' 'unsafe-inline'; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        return res

    @app.get("/health")
    def health():
        with rt.control() as db:
            db.execute("SELECT 1 FROM tenants LIMIT 1")
        return jsonify(ok=True)

    @app.get("/")
    @app.get("/agente")
    def index():
        try:
            account()
        except PermissionError:
            return redirect("/login")
        return html("agente.html")

    @app.get("/login")
    def login_page():
        return html("login.html")

    @app.get("/api/agent/setup")
    def setup():
        return jsonify(configured=bool(rt.tenants()))

    def limit_access():
        bucket=request.headers.get("X-Real-IP",request.remote_addr) if not local else request.remote_addr
        with rt.control(True) as db:
            if db.execute("SELECT count(*) FROM attempts WHERE bucket=? AND stamp>?",
                          (bucket,time.time()-900)).fetchone()[0]>=12:
                from werkzeug.exceptions import TooManyRequests
                raise TooManyRequests()
            db.execute("INSERT INTO attempts VALUES(?,?)",(bucket,time.time()))
        return bucket

    @app.post("/api/recovery")
    def recovery():
        a=account()
        limit_access()
        args=(a["code"],a["login"])
        with rt.control() as db:
            row=db.execute("SELECT password FROM accounts WHERE code=? AND login=?",args).fetchone()
        if not row or not check_password_hash(row[0],request.get_json()["current"]):
            raise PermissionError
        key=secrets.token_urlsafe(32)
        with rt.control(True) as db:
            if not db.execute("SELECT 1 FROM accounts WHERE code=? AND login=? AND password=?",
                              (*args,row[0])).fetchone():
                raise PermissionError
            db.execute("INSERT OR REPLACE INTO recovery VALUES(?,?,?,?)",
                       (*args,hashlib.sha256(key.encode()).hexdigest(),time.time()+90*86400))
            rt.event(db,*args,"recovery-issued")
        return jsonify(key=key)

    @app.post("/api/login")
    def login():
        data=request.get_json()
        bucket=limit_access()
        code=data["code"].strip().upper()
        user=data["login"].strip().lower()
        if data.get("recover"):
            digest=hashlib.sha256(data["recovery"].strip().encode()).hexdigest()
            args=(code,user)
            with rt.control(True) as db:
                if not db.execute("DELETE FROM recovery WHERE code=? AND login=? AND digest=? AND expires>?",
                                  (*args,digest,time.time())).rowcount:
                    raise PermissionError
                hashed=rt.password_hash(user,data["password"])
                if not db.execute("UPDATE accounts SET password=? WHERE code=? AND login=?",
                                  (hashed,*args)).rowcount:
                    raise PermissionError
                db.execute("DELETE FROM sessions WHERE code=? AND login=?",args)
                rt.event(db,*args,"recovery-used")
            return jsonify(reset=True)
        if data.get("create"):
            bootstrap=Path(os.environ["FEL_BOOTSTRAP_FILE"]).read_text().strip()
            if len(bootstrap)<32 or not hmac.compare_digest(bootstrap,data["bootstrap"]):
                raise PermissionError
            rt.provision(dict(data,login=user))
        with rt.control() as db:
            row=db.execute("SELECT password FROM accounts WHERE code=? AND login=?",(code,user)).fetchone()
        if not row or not check_password_hash(row[0],data["password"]):
            raise PermissionError
        token=secrets.token_urlsafe(32)
        with rt.control(True) as db:
            if not db.execute("SELECT 1 FROM accounts WHERE code=? AND login=? AND password=?",
                              (code,user,row[0])).fetchone():
                raise PermissionError
            db.execute("DELETE FROM attempts WHERE bucket=?",(bucket,))
            db.execute("DELETE FROM sessions WHERE id=?",(sid(),))
            db.execute("INSERT INTO sessions VALUES(?,?,?,?)",
                       (hashlib.sha256(token.encode()).hexdigest(),code,user,time.time()+28800))
            rt.event(db,code,user,"login")
        res=jsonify(ok=True)
        res.set_cookie(cookie,token,secure=not local,httponly=True,samesite="Strict",max_age=28800,path="/")
        return res

    @app.post("/api/logout")
    def logout():
        with rt.control(True) as db:
            db.execute("DELETE FROM sessions WHERE id=?",(sid(),))
        res=jsonify(ok=True)
        res.delete_cookie(cookie,secure=not local,httponly=True,samesite="Strict",path="/")
        return res

    @app.post("/api/password")
    def password():
        a=account()
        data=request.get_json()
        with rt.control() as db:
            old=db.execute("SELECT password FROM accounts WHERE code=? AND login=?",
                           (a["code"],a["login"])).fetchone()[0]
        if not check_password_hash(old,data["current"]):
            raise PermissionError
        hashed=rt.password_hash(a["login"],data["password"])
        with rt.control(True) as db:
            args=(a["code"],a["login"])
            if not db.execute("UPDATE accounts SET password=? WHERE code=? AND login=? AND password=?",
                              (hashed,*args,old)).rowcount:
                raise PermissionError
            db.execute("DELETE FROM sessions WHERE code=? AND login=?",args)
            db.execute("DELETE FROM recovery WHERE code=? AND login=?",args)
            rt.event(db,*args,"password")
        return jsonify(ok=True)

    @app.get("/api/status")
    def status():
        a=account()
        c=rt.tenants()[a["code"]]
        with rt.control() as db:
            job=db.execute("""SELECT id,kind,state,created,finished,result,challenge,expires
                            FROM jobs WHERE code=? ORDER BY created DESC LIMIT 1""",(c.code,)).fetchone()
            users=[dict(x) for x in db.execute("SELECT login,role FROM accounts WHERE code=?",
                                               (c.code,))] if a["role"]=="ADMIN" else []
        result=dict(job) if job else None
        if result:
            result["result"]=json.loads(result["result"] or "null")
            if a["role"] not in ("ADMIN","OPERATOR"):
                result.pop("challenge",None)
        return jsonify(**a,users=users,worker=healthy(),job=result,calendar={
            "enabled":c.enabled,"weekday":c.weekday,"weekly":c.weekly.strftime("%H:%M"),
            "cutoff":c.cutoff,"monthly":c.monthly.strftime("%H:%M"),"overlap":c.overlap,
            "start":str(c.start or ""),"next":c.nearby(now(),True)[0].isoformat()},
            model=c.model,upload=c.upload,units=c.units,taxes=c.taxes)

    @app.post("/api/admin")
    def admin():
        a=account()
        if a["role"]!="ADMIN":
            raise PermissionError
        c=rt.tenants()[a["code"]]
        data=request.get_json()
        action=data["action"]
        if action in ("user","disable"):
            login=data["login"].strip().lower()
            if login==a["login"]:
                raise PermissionError
            if action=="user":
                if data["role"] not in ("READER","OPERATOR","REVIEWER"):
                    raise ValueError
                hashed=rt.password_hash(login,data["password"])
            with rt.control(True) as db:
                if action=="disable":
                    db.execute("DELETE FROM accounts WHERE code=? AND login=?",(c.code,login))
                else:
                    db.execute("INSERT OR REPLACE INTO accounts VALUES(?,?,?,?)",
                               (c.code,login,hashed,data["role"]))
                db.execute("DELETE FROM sessions WHERE code=? AND login=?",(c.code,login))
                db.execute("DELETE FROM recovery WHERE code=? AND login=?",(c.code,login))
        elif action=="calendar":
            if data["enabled"] and not (c.sat_authorized and c.company_id and c.upload and c.units and c.taxes):
                return jsonify(error="Verifica SAT, Odoo y los mapeos antes de activar."),400
            if not all(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",data[k]) for k in ("weekly","monthly")):
                raise ValueError
            rt.update(c,enabled=data["enabled"] is True,weekday=int(data["weekday"]),
                      weekly=data["weekly"],cutoff=int(data["cutoff"]),monthly=data["monthly"],
                      overlap=int(data["overlap"]),start=date.fromisoformat(data["start"]) if data["start"] else None)
        elif action=="gemini":
            model=data["model"].strip()
            if model:
                key=data.get("key") or c.secret("GEMINI")
                if model not in models(key):
                    raise ValueError
                rt.put_secret(c.code,"GEMINI",key)
            rt.update(c,model=model)
        elif action=="pause":
            rt.update(c,upload=False,enabled=False)
        else:
            raise ValueError
        with rt.control(True) as db:
            rt.event(db,c.code,a["login"],action)
        return jsonify(ok=True)

    @app.post("/api/upload")
    def upload():
        from .uploads import stage
        a=account()
        if a["role"] not in ("ADMIN","OPERATOR"):
            raise PermissionError
        c=rt.tenants()[a["code"]]
        if not (c.upload and c.company_id and c.units and c.taxes and c.model.startswith("gemini-")):
            return jsonify(error="Verifica Gemini, Odoo, unidades e IVA antes de importar."),400
        if not healthy():
            return jsonify(error="El procesador no responde."),503
        files=request.files.getlist("files")
        if not files or sum(len(f.stream.read()) for f in files)>20*1024*1024:
            return jsonify(error="Selecciona archivos de hasta 20 MB en total."),400
        for f in files:
            f.stream.seek(0)
        try:
            job=stage(c,files,lambda payload:rt.enqueue(c.code,a["login"],"manual",payload))
        except sqlite3.IntegrityError:
            return jsonify(error="Ya hay un trabajo activo. Espera a que termine."),409
        except Exception as exc:
            message={"receptor":"El NIT receptor no coincide con tu empresa.",
                     "conflicto":"Hay XML distintos con el mismo UUID.",
                     "tipo":"Solo se admiten facturas FEL de tipo FACT.",
                     "archivo":"El ZIP debe contener exclusivamente XML sin contraseña."}
            return jsonify(error=message.get(str(exc),"Revisa el XML, los importes y los límites del ZIP.")+" No se importó el lote."),400
        return jsonify(queued=job),202

    @app.post("/api/fel")
    @app.post("/api/agent")
    def api():
        a=account()
        data=request.get_json()
        code=a["code"]
        role="OPERATOR" if a["role"]=="ADMIN" else a["role"]
        c=rt.tenants()[code]
        if request.path=="/api/agent":
            message=data["message"].strip()
            if a["role"]=="ADMIN" and normalize(message).startswith("asigna "):
                role="REVIEWER"
            if not normalize(message).startswith(("descarga ","procesa ","reprocesa ","sincroniza ","reanuda ")):
                with database(c) as db:
                    return jsonify(respond(c,db,role,message))
            action="chat"
            payload={"message":message}
        else:
            action=data["action"]
            if action in ("list","detail","file"):
                return jsonify(authenticated(c,role,data))
            if action in ("sat","odoo","mapping"):
                if a["role"]!="ADMIN":
                    raise PermissionError
                result=authenticated(c,role,data)
                with rt.control(True) as db:
                    rt.event(db,code,a["login"],action)
                return jsonify(result)
            if action=="mfa" and role=="OPERATOR":
                rt.answer(code,a["login"],data["challenge"],data["otp"])
                return jsonify(ok=True)
            if action=="retryAuth" and role=="OPERATOR":
                if not healthy():
                    return jsonify(error="Procesador no disponible."),503
                with rt.control() as db:
                    job=db.execute("""SELECT * FROM jobs WHERE code=? ORDER BY created DESC LIMIT 1""",
                                   (code,)).fetchone()
                if not job or job["id"]!=data["id"] or job["state"]!="authorization":
                    raise ValueError
                kind=job["kind"]
                payload=json.loads(job["payload"])
                if kind=="tick":
                    kind,payload="chat",{"message":"Reanuda ejecución"}
                return jsonify(queued=rt.enqueue(code,a["login"],kind,payload)),202
            if action not in ("preview","auto","analyze","submit"):
                raise ValueError
            payload={k:data[k] for k in ("uuid","start","end") if k in data}
            payload["action"]=action
        if role!="OPERATOR":
            raise PermissionError
        if not healthy():
            return jsonify(error="El procesador no responde. Revisa su estado."),503
        if action in ("preview","auto") and not c.sat_authorized:
            return jsonify(error="Primero guarda el acceso SAT en Conexiones."),400
        if action in ("submit","auto") and not c.upload:
            return jsonify(error="Primero verifica Odoo y los mapeos."),400
        return jsonify(queued=rt.enqueue(code,a["login"],action,payload)),202

    return app


if __name__=="__main__":
    from waitress import serve
    os.umask(0o077)
    serve(create_app(),host=os.environ.get("FEL_BIND","127.0.0.1"),
          port=int(os.environ.get("FEL_PORT","8080")),threads=8,max_request_body_size=21*1024*1024)
