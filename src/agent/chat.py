import json
import re
from datetime import datetime, timedelta

from .company import companies, now
from .engine import execute
from .matching import normalize
from .odoo import Odoo
from .store import audit, database, get


def chat(code, token, message):
    company = companies().get(code)
    if not company:
        raise PermissionError
    role = company.role(token)
    with database(company) as db:
        return respond(company, db, role, message.strip())


def respond(company, db, role, message):
    text = normalize(message)
    stamp = now()
    today = stamp.date()
    query = db.execute
    audit(db, role, "consulta", "")
    if "empresa " in text and not text.endswith("empresa " + normalize(company.code)):
        raise ValueError
    if text.startswith("asigna "):
        if role != "REVIEWER":
            raise PermissionError
        _, uid, index, product = message.split()
        with company.lock():
            row = query("SELECT * FROM review WHERE uuid=? AND line=? AND product IS NULL",
                        (uid.upper(), int(index))).fetchone()
            if not row or not any(p["id"] == int(product) for p in Odoo(company).catalog()):
                raise ValueError
            query("BEGIN IMMEDIATE")
            query("INSERT OR REPLACE INTO aliases VALUES(?,?,?)",
                  (row["vendor"], normalize(row["description"]), int(product)))
            query("UPDATE review SET product=? WHERE uuid=? AND line=?",
                  (int(product), uid.upper(), int(index)))
            audit(db, role, "equivalencia", f"{uid.upper()} {int(index)} {int(product)}")
            db.commit()
            return "Equivalencia guardada. Revisa el borrador existente en Odoo para aplicar el cambio."
    if text.startswith(("descarga ", "procesa ", "reprocesa ", "sincroniza ", "reanuda ")):
        if role != "OPERATOR":
            raise PermissionError
        mode = dict(descarga="download", procesa="process", reprocesa="retry",
                    sincroniza="sync", reanuda="resume")[text.split()[0]]
        if mode == "download" and "analiza" in text:
            mode = "preview"
        if mode in ("resume", "process", "retry"):
            return execute(company, mode, role=role)
        dates = re.findall(r"\b\d{2}/\d{2}/\d{4}\b", message)
        if len(dates) == 2:
            start, end = [datetime.strptime(d, "%d/%m/%Y").date() for d in dates]
        elif "esta semana" in text and not dates:
            start, end = today-timedelta(days=today.weekday()), today
        else:
            raise ValueError
        return execute(company, mode, start, end, role=role)
    if "proxima" in text or "horario" in text:
        event, kind = company.nearby(stamp, True)
        return dict(empresa=company.name or company.code, fecha=event.isoformat(), tipo=kind, habilitado=company.enabled,
                    ultima_fecha=get(db, "last"))
    if "no encontrados" in text or "productos pendientes" in text:
        items = []
        for row in query("""SELECT review.*,invoices.document FROM review JOIN invoices USING(uuid)
                            WHERE product IS NULL ORDER BY review.rowid DESC LIMIT 100"""):
            item = dict(row)
            doc = json.loads(item.pop("document"))
            item.update(doc["lines"][item["line"] - 1], supplier=doc["supplier"], currency=doc["currency"])
            items.append(item)
        return items
    if "corte" in text or "historial" in text or "reporte" in text:
        result = []
        for row in query("SELECT state,report FROM runs ORDER BY rowid DESC"):
            report = json.loads(row["report"])
            report["state"] = row["state"]
            if "corte" not in text or report["kind"] == "corte":
                result.append(report)
            if len(result) >= 20:
                break
        return result
    if "este mes" in text:
        return dict(procesadas=query("SELECT count(*) FROM invoices WHERE confirmed LIKE ?",
                                     (str(today)[:7]+"%",)).fetchone()[0])
    if "en revision" in text:
        rows = query("""SELECT series,serial,document FROM invoices WHERE state IN ('preview','local')
                        ORDER BY rowid DESC LIMIT 100""").fetchall()
        if not rows:
            return "No hay facturas en revisión en la bandeja FEL."
        return [dict(factura=r["series"]+"-"+r["serial"], proveedor=doc["supplier"],
                     fecha=doc["issued"][:10], importe=f"{doc['currency']} {doc['total']}")
                for r in rows for doc in [json.loads(r["document"])]]
    if "borrador" in text and "agente" not in text:
        pending = query("SELECT count(*) FROM invoices WHERE state IN ('preview','local')").fetchone()[0]
        local = f"En revisión en FEL · {pending}"
        if not company.company_id:
            return f"Primero verifica la conexión con Odoo.\n{local}"
        try:
            count, rows = Odoo(company).supplier_drafts(count_only="cuant" in text)
        except Exception:
            return f"No se pudo consultar Odoo. Revisa la conexión y los permisos de lectura de facturas.\n{local}"
        lines = [f"Borradores de proveedor en Odoo · {count}", local]
        if rows and len(rows) < count:
            lines.append(f"Se muestran los {len(rows)} más recientes.")
        for row in rows:
            supplier = (row.get("partner_id") or [0,"Sin proveedor"])[1]
            currency = (row.get("currency_id") or [0,""])[1]
            lines.append(f"\n#{row['id']} · {row.get('invoice_date') or 'Sin fecha'} · {supplier}"
                         f"\n{row.get('ref') or 'Sin referencia'} · {currency} {row['amount_total']}")
        return "\n".join(lines)
    if "borrador" in text or "odoo" in text or "subieron" in text:
        if "cuant" in text:
            return dict(confirmadas_en_borrador_al_crear=query(
                "SELECT count(*) FROM invoices WHERE state='draft'").fetchone()[0])
        return [dict(r) for r in query("""SELECT uuid,series,serial,move,confirmed FROM invoices
                WHERE state='draft' ORDER BY confirmed DESC LIMIT 100""")]
    raise ValueError
