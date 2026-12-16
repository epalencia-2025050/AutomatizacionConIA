"""Acciones de la bandeja FEL, limitadas a la empresa autenticada."""
import base64
import json
import os
from datetime import date
from pathlib import Path

from .company import companies
from .engine import execute, files_for
from .odoo import Odoo, ApiError
from .store import database, audit


def configure(c, data):
    server = os.getenv("FEL_SERVER") == "1"
    if server:
        from .runtime import update, put_secret
    else:
        from .activate import update
        from keyring.backends.Windows import WinVaultKeyring
        vault = WinVaultKeyring()
    def save(key):
        value = data.get(key)
        if value:
            if server:
                put_secret(c.code,key,value)
            else:
                vault.set_password("FEL."+c.code+"."+key,"agent",value)
        c.secret(key)
    action = data["action"]
    if action == "sat":
        save("SAT_PASSWORD")
        update(c, sat_authorized=True)
        return "Contraseña de SAT guardada. El acceso se verificará al descargar."
    if action == "odoo":
        try:
            gateway = Odoo(c,discover=True,key=data.get("ODOO_KEY","").strip(),
                           user=data.get("ODOO_USER","").strip())
            gateway.rows("product.product", [["company_id","in",[False,gateway.cid]]], ["name"],1)
        except ApiError as exc:
            return {"error":str(exc)}
        except PermissionError:
            return {"error":"Ingresa una clave de API de Odoo válida para esta empresa."}
        except ValueError:
            return {"error":"No se pudo verificar una única compañía con el NIT configurado. Revisa la base y el NIT en Odoo."}
        except Exception:
            return {"error":"No se pudo confirmar la conexión con Odoo. Revisa el dominio y el acceso a la API."}
        if gateway.version==19:
            save("ODOO_USER")
        data["ODOO_KEY"]=gateway.key
        save("ODOO_KEY")
        update(c, company_id=gateway.cid)
        return f"Odoo {gateway.version} conectado. NIT y lectura de catálogo verificados. No se crearon facturas."
    if action == "mapping":
        gateway = Odoo(c)
        gateway.preflight()
        units = {}
        for pair in data["units"].split(","):
            name, number = pair.split("=")
            units[name.strip()] = gateway.one("uom.uom",[["id","=",int(number)]],["name"])["id"]
        tax = gateway.one("account.tax",[["id","=",int(data["tax"])],["company_id","=",gateway.cid],
                          ["type_tax_use","=","purchase"],["price_include","=",True]],["name"])
        update(c, units=units,taxes={"IVA":tax["id"]},upload=True)
        return "Mapeo verificado. La creación de borradores está habilitada."
    raise ValueError


def dispatch(data, token):
    c = companies().get(data["code"])
    if not c:
        raise PermissionError
    role = c.role(token)
    return authenticated(c, role, data)


def authenticated(c, role, data):
    action = data["action"]
    uid = data.get("uuid","")
    if role != "OPERATOR" and action not in ("list","detail","file"):
        raise PermissionError
    with database(c) as db:
        if action == "list":
            page = max(0,int(data.get("page",0)))
            rows = db.execute("""SELECT uuid,series,serial,state,move,
                    json_extract(document,'$.supplier') AS supplier,
                    json_extract(document,'$.issued') AS issued,
                    json_extract(document,'$.currency') AS currency,
                    json_extract(document,'$.total') AS total FROM invoices
                    ORDER BY rowid DESC LIMIT 30 OFFSET ?""",(page*30,))
            audit(db,role,"list","")
            return dict(items=[dict(r) for r in rows], count=db.execute("SELECT COUNT(*) FROM invoices").fetchone()[0],
                        company=c.name or c.code,role=role,sat=c.sat_authorized,odoo=bool(c.company_id),
                        upload=c.upload,model=c.model,scheduled=c.enabled,url=c.url)
        if action in ("detail","file"):
            row = db.execute("SELECT * FROM invoices WHERE uuid=?",(uid,)).fetchone()
            if not row:
                raise ValueError
            path = Path(row["path"]).resolve()
            if not path.is_relative_to((c.folder/"temp").resolve()):
                raise PermissionError
            audit(db,role,action,uid)
            if action=="file":
                name, raw = files_for(path,row["digest"])[data["ext"]]
                return dict(name=name,content=base64.b64encode(raw).decode())
            doc = json.loads(row["document"])
            return dict(doc,state=row["state"],move=row["move"],available=path.is_file())
    if action in ("preview","auto"):
        if not c.sat_authorized:
            return {"error":"Configura la contraseña de SAT en Conexiones antes de descargar."}
        return execute(c,action,date.fromisoformat(data["start"]),date.fromisoformat(data["end"]),role=role)
    if action in ("submit","analyze"):
        if action=="submit" and not c.upload:
            return {"error":"Primero verifica Odoo y sus unidades e impuestos."}
        return execute(c,action,uid=uid,role=role)
    return configure(c,data)
