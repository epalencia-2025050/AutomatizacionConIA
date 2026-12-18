"""Un procesador por volumen. El calendario continúa sin sesiones web."""
import json
import logging
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from .company import now
from .runtime import control, enqueue, init, tenants
from .engine import execute
from .web import authenticated
from .chat import respond
from .store import database, get


def recover():
    with control(True) as db:
        db.execute("""UPDATE jobs SET state='queued',otp=NULL,challenge=NULL,expires=NULL
                      WHERE state IN ('running','mfa')""")


def schedule(c, stamp):
    if not c.enabled:
        return
    scheduled,_ = c.nearby(stamp)
    if c.start and scheduled.date()<c.start:
        return
    with database(c) as db:
        if get(db,"event")==scheduled.isoformat():
            return
        failed = db.execute("SELECT started,state FROM runs WHERE event=? ORDER BY rowid DESC",
                            (scheduled.isoformat(),)).fetchall()
        if failed and (len(failed)>=3 or failed[0]["state"]=="authorization" or
                       (stamp-datetime.fromisoformat(failed[0]["started"])).total_seconds()<900):
            return
    try:
        enqueue(c.code,"SYSTEM","tick",{})
    except sqlite3.IntegrityError:
        pass


def run(job):
    state = "error"
    result = {"error":"Operación incompleta. Consulta el historial y las conexiones."}
    try:
        c = tenants()[job["code"]]
        data = json.loads(job["payload"])
        if job["kind"]=="tick":
            result = execute(c,"tick",role="SYSTEM")
        else:
            with control() as db:
                account = db.execute("SELECT role FROM accounts WHERE code=? AND login=?",
                                     (c.code,job["actor"])).fetchone()
            if not account or account[0] not in ("ADMIN","OPERATOR"):
                raise PermissionError
            if job["kind"]=="manual":
                result = execute(c,"manual",uid=data)
            elif job["kind"]=="chat":
                with database(c) as db:
                    result = respond(c,db,"OPERATOR",data["message"])
            else:
                result = authenticated(c,"OPERATOR",data)
        if not result:
            result = {"state":"Sin ejecución pendiente"}
        if result.get("state")=="authorization" and (result.get("errors") or [[None]])[0][0]=="SAT":
            state="authorization"
        elif "error" not in result and result.get("state") not in ("error","authorization"):
            state = "done"
    except Exception as exc:
        result = {"error":"Operación sin confirmar", "tipo":type(exc).__name__}
    finally:
        with control(True) as db:
            db.execute("""UPDATE jobs SET state=?,finished=?,result=?,otp=NULL,challenge=NULL,
                        expires=NULL,payload=? WHERE id=?""",
                       (state,time.time(),json.dumps(result),
                        job["payload"] if state=="authorization" else "{}",job["id"]))
        if job["kind"]=="manual" and "data" in locals() and "c" in locals():
            import shutil
            from .uploads import batch_path
            shutil.rmtree(batch_path(c,data["batch"]), ignore_errors=True)


def claim():
    with control(True) as db:
        job = db.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY created LIMIT 1").fetchone()
        if job:
            db.execute("UPDATE jobs SET state='running' WHERE id=?",(job["id"],))
        return job


def healthy():
    with control() as db:
        row = db.execute("SELECT updated FROM health WHERE name='worker'").fetchone()
        return bool(row and time.time()-row[0]<90)


def main():
    os.umask(0o077)
    init()
    logging.disable(logging.CRITICAL)
    recover()
    due = 0
    active = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        while True:
            if time.monotonic()>=due:
                with control(True) as db:
                    db.execute("INSERT OR REPLACE INTO health VALUES('worker',?)",(time.time(),))
                    db.execute("DELETE FROM sessions WHERE expires<?",(time.time(),))
                    db.execute("DELETE FROM attempts WHERE stamp<?",(time.time()-900,))
                for c in tenants().values():
                    try:
                        schedule(c,now())
                    except Exception as exc:
                        print("Calendario",c.code,type(exc).__name__,flush=True)
                due=time.monotonic()+25
            for task in active.copy():
                if task.done():
                    task.result()
                    active.remove(task)
            while len(active)<3:
                job = claim()
                if not job:
                    break
                active.append(pool.submit(run,job))
            time.sleep(1)


if __name__=="__main__":
    main()
