"""Persistencia compartida por la aplicación web y el procesador de FEL."""
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
import json
import os
import re
import secrets
import sqlite3
import time

from cryptography.fernet import Fernet
from werkzeug.security import generate_password_hash
from .company import Company

SCHEMA = """
CREATE TABLE IF NOT EXISTS tenants(code TEXT PRIMARY KEY, nit TEXT UNIQUE, config TEXT);
CREATE TABLE IF NOT EXISTS secrets(code TEXT, name TEXT, blob BLOB, PRIMARY KEY(code,name));
CREATE TABLE IF NOT EXISTS accounts(code TEXT, login TEXT, password TEXT, role TEXT,
    PRIMARY KEY(code,login));
CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, code TEXT, login TEXT, expires REAL);
CREATE TABLE IF NOT EXISTS recovery(code TEXT, login TEXT, digest TEXT, expires REAL,
    PRIMARY KEY(code,login));
CREATE TABLE IF NOT EXISTS attempts(bucket TEXT, stamp REAL);
CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, code TEXT, actor TEXT, kind TEXT,
    payload TEXT, state TEXT, created REAL, finished REAL, result TEXT, challenge TEXT,
    expires REAL, otp BLOB);
CREATE UNIQUE INDEX IF NOT EXISTS one_job ON jobs(code) WHERE state IN ('queued','running','mfa');
CREATE TABLE IF NOT EXISTS health(name TEXT PRIMARY KEY, updated REAL);
CREATE TABLE IF NOT EXISTS events(code TEXT, actor TEXT, action TEXT, stamp REAL);
"""


def root():
    path = Path(os.environ["FEL_DATA"])
    if not path.is_absolute():
        raise RuntimeError("FEL_DATA debe ser absoluto")
    return path


@contextmanager
def control(write=False):
    db = sqlite3.connect(root()/"service.db", timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    finally:
        db.close()


@lru_cache
def cipher():
    return Fernet(Path(os.environ["FEL_MASTER_FILE"]).read_bytes().strip())


def init():
    os.environ["FEL_SERVER"] = "1"
    root().mkdir(mode=0o700,parents=True,exist_ok=True)
    cipher()
    with control() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        check=db.execute("SELECT blob FROM secrets WHERE code='' AND name='check'").fetchone()
        if not check:
            db.execute("INSERT OR IGNORE INTO secrets VALUES('','check',?)",(seal("","check","ok"),))
            check=db.execute("SELECT blob FROM secrets WHERE code='' AND name='check'").fetchone()
        unseal("","check",check[0])


def event(db, code, actor, action):
    db.execute("INSERT INTO events VALUES(?,?,?,?)",(code,actor,action,time.time()))


def tenants():
    with control() as db:
        return {r["code"]:Company.model_validate_json(r["config"]) for r in db.execute("SELECT * FROM tenants")}


def update(c, **changes):
    new = Company.model_validate({**c.model_dump(),**changes})
    with c.lock(), control(True) as db:
        row = db.execute("SELECT config FROM tenants WHERE code=?",(c.code,)).fetchone()
        if not row or Company.model_validate_json(row[0]) != c:
            raise ValueError("Configuración desactualizada")
        db.execute("UPDATE tenants SET config=? WHERE code=?",(new.model_dump_json(),c.code))


def password_hash(login, password):
    if not re.fullmatch(r"[a-zA-Z0-9_.@-]{3,100}",login) or not 12 <= len(password) <= 256:
        raise ValueError
    return generate_password_hash(password)


def provision(data):
    host = data["host"].strip().lower()
    allowed = os.environ.get("FEL_ODOO_HOSTS","").lower().split(",")
    if host not in allowed or not re.fullmatch(r"[a-z0-9.-]+",host):
        raise ValueError
    c = Company(code=data["code"].strip().upper(),nit=data["nit"].strip(),name=data["name"].strip(),
                url="https://"+host,database=data["database"].strip(),company_id=None,
                next_selector="button.mat-paginator-navigation-next",
                empty_selector=".mat-paginator-range-label:text-is('0 de 0')")
    hashed = password_hash(data["login"],data["password"])
    with control(True) as db:
        db.execute("INSERT INTO tenants VALUES(?,?,?)",(c.code,c.nit,c.model_dump_json()))
        db.execute("INSERT INTO accounts VALUES(?,?,?,'ADMIN')",(c.code,data["login"],hashed))
        event(db,c.code,data["login"],"alta")
    return c


def seal(code,name,value):
    return cipher().encrypt(json.dumps([code,name,value]).encode())


def unseal(code,name,blob):
    tenant,field,value = json.loads(cipher().decrypt(blob))
    if (tenant,field) != (code,name):
        raise PermissionError
    return value


def put_secret(code,name,value):
    if not value or len(value)>4096:
        raise ValueError
    with control(True) as db:
        db.execute("INSERT OR REPLACE INTO secrets VALUES(?,?,?)",(code,name,seal(code,name,value)))


def secret(code,name):
    with control() as db:
        row = db.execute("SELECT blob FROM secrets WHERE code=? AND name=?",(code,name)).fetchone()
        if not row:
            raise PermissionError
        return unseal(code,name,row[0])


def enqueue(code, actor, kind, payload):
    identifier = secrets.token_hex(16)
    with control(True) as db:
        db.execute("""INSERT INTO jobs(id,code,actor,kind,payload,state,created)
                    VALUES(?,?,?,?,?,'queued',?)""",
                   (identifier,code,actor,kind,json.dumps(payload),time.time()))
        event(db,code,actor,kind)
    return identifier


def wait_mfa(code,seconds):
    nonce = secrets.token_hex(16)
    expires = time.time()+min(seconds,300)
    with control(True) as db:
        if db.execute("""UPDATE jobs SET state='mfa',challenge=?,expires=? WHERE code=?
                       AND state='running'""",(nonce,expires,code)).rowcount != 1:
            raise PermissionError
    while time.time()<expires:
        time.sleep(1)
        with control(True) as db:
            row = db.execute("SELECT otp FROM jobs WHERE code=? AND challenge=?",(code,nonce)).fetchone()
            if not row:
                break
            if row[0]:
                db.execute("UPDATE jobs SET state='running',challenge=NULL,otp=NULL WHERE challenge=?",(nonce,))
                return unseal(code,nonce,row[0])
    raise PermissionError("MFA pendiente")


def answer(code,actor,challenge,otp):
    if not re.fullmatch("[0-9]{6}",otp):
        raise ValueError
    with control(True) as db:
        if db.execute("""UPDATE jobs SET otp=? WHERE code=? AND challenge=? AND state='mfa'
                   AND otp IS NULL AND expires>?""",(seal(code,challenge,otp),code,challenge,time.time())).rowcount != 1:
            raise PermissionError
        event(db,code,actor,"MFA")
