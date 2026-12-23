from datetime import date, datetime, timedelta
import json
from pathlib import Path
from hashlib import sha256
from uuid import uuid4

from .company import now
from src.sat.authentication import SatAccessBlocked
from .fel import parse, require, MAX_XML
from .matching import match, normalize
from .odoo import Odoo, cents
from .sat import download, original_name, SatStepError
from .gemini import categories
from .history import load_history, match_from_history, sync_history
from .store import database, get, save, audit

CATEGORY = "Productos no encontrados"


def window(company, db, stamp):
    event, kind = company.nearby(stamp)
    first = get(db, "first")
    end = event.date()
    initial = company.start or end - timedelta(days=end.weekday()+7)
    if not first:
        save(db, "first", initial)
        first = str(initial)
    last = get(db, "last")
    start = max(date.fromisoformat(first), date.fromisoformat(last)-timedelta(days=company.overlap)
                if last else date.fromisoformat(first))
    return event, kind, start, end


def files_for(file, digest):
    result = {}
    for ext in ("xml","pdf"):
        path = file.with_suffix("."+ext)
        meta = path.with_suffix("."+ext+".json")
        if ext == "pdf" and not (path.exists() and meta.exists()):
            continue
        require(not path.is_symlink() and path.stat().st_size <= 25_000_000, "archivo")
        info = json.loads(meta.read_text("utf8")) if meta.exists() else {}
        data = path.read_bytes()
        require(sha256(data).hexdigest() == (digest if ext=="xml" else info["digest"]), "archivo alterado")
        result[ext] = (original_name(info.get("name",path.name),file.stem,ext), data)
    return result


def process(company, db, file, gateway, products, report, preview=False,
            history_rows=None, fallback_account=None):
    with file.open("rb") as stream:
        raw = stream.read(MAX_XML+1)
    doc = parse(raw, company.nit)
    uid = doc["uuid"]
    require(file.stem.upper() == uid, "UUID SAT")
    source = report
    if file.parent.parent.name != report["run"]:
        row = db.execute("SELECT report FROM runs WHERE id=?", (file.parent.parent.name,)).fetchone()
        source = json.loads(row[0]) if row else {}
    if source.get("start") and source.get("end"):
        require(source["start"] <= doc["issued"][:10] <= source["end"], "fuera de período")
        require(("Recibidos" if doc["direction"]=="recibida" else "Emitidos") in company.operations,
                "operación no solicitada")
    query = db.execute
    saved = query("SELECT * FROM invoices WHERE uuid=?", (uid,)).fetchone()
    if saved:
        require(saved["digest"] == doc["digest"], "XML distinto")
        if saved["state"] in ("draft", "duplicate") or (
                saved["state"] == "local" and not company.upload and not preview):
            report["duplicates"] += 1
            return
    else:
        query("""INSERT INTO invoices(uuid,vendor,series,serial,digest,path,document,state)
              VALUES(?,?,?,?,?,?,?,'pending')""", (uid, doc["vendor"], doc["series"],
              doc["serial"], doc["digest"], str(file), json.dumps(doc, default=str)))
    attachments = files_for(file,doc["digest"])
    doc["files"] = {ext:part[0] for ext,part in attachments.items()}
    if company.upload and not preview and not (saved and saved["reserved"]):
        reason = None
        if doc["kind"]!="FACT":
            reason = "Tipo DTE pendiente de configuración: "+doc["kind"]
        elif set(doc["taxes"])-{"IVA"}:
            reason = "Tributo sin mapeo compatible en Odoo."
        elif getattr(gateway,"version",None)==20 and doc["taxes"] and any(
                cents(l["total"]*12/112)!=cents(l["taxes"]["IVA"])
                for l in doc["lines"] if "IVA" in l["taxes"]):
            reason = "El IVA de Odoo por línea difiere del XML."
        if reason:
            report.setdefault("warnings",[]).append([uid,reason])
            query("UPDATE invoices SET document=?,path=?,state='preview' WHERE uuid=?",
                  (json.dumps(doc,default=str),str(file),uid))
            report["processed"]+=1
            return
    labels = [None] * len(doc["lines"])
    if company.model.startswith("gemini-"):
        try:
            labels = categories(company, doc["lines"])
        except Exception:
            report.setdefault("warnings", []).append([uid, "Gemini sin respuesta válida"])
    report["processed"] += 1
    move_type = doc.get("move_type") or ("out_invoice" if doc.get("direction") == "emitida" else "in_invoice")
    party_nit = doc.get("counterparty_nit") or doc["vendor"]
    if isinstance(fallback_account, dict) and ("in_invoice" in fallback_account or "out_invoice" in fallback_account):
        active_fallback = fallback_account.get(move_type)
    else:
        active_fallback = fallback_account

    aliases = dict(query("SELECT description,product FROM aliases WHERE vendor=?", (party_nit,)))
    prod_by_id = {p["id"]: p for p in products}
    selected = []
    for i, line in enumerate(doc["lines"], 1):
        product, reason = match(company, line, products, aliases)
        hist = match_from_history(
            company, party_nit, line, history_rows or [],
            fallback_account=active_fallback,
            move_type=move_type,
        )
        if hist and hist.get("account_id"):
            line.update(
                account_id=hist["account_id"],
                account_code=hist.get("account_code") or "",
                account_name=hist.get("account_name") or "",
                history_ref=hist.get("reference_move") or "",
                history_method=hist.get("method") or "",
                history_reason=hist.get("reason") or "",
                provisional=bool(hist.get("provisional", False)),
            )
            if not product and hist.get("product_id"):
                product = prod_by_id.get(hist["product_id"]) or {
                    "id": hist["product_id"],
                    "name": hist.get("product_name") or "",
                    "category": None,
                }
                reason = hist.get("method") or "historial"
            elif reason in ("pendiente", "vacío"):
                reason = hist.get("method") or "historial"
        elif hist and hist.get("method") == "historial_revisar":
            line["history_suggestion"] = hist.get("reason") or ""

        line.update(analysis=labels[i-1], category=product.get("category") if product else None,
                    product=product["name"] if product else None,
                    product_id=product["id"] if product else None, method=reason)
        selected.append(product)
        if product:
            report["matched"] += 1
            query("UPDATE review SET product=? WHERE uuid=? AND line=?", (product["id"], uid, i))
        else:
            report[CATEGORY] += 1
            query("INSERT OR REPLACE INTO review VALUES(?,?,?,?,?,NULL)",
                  (uid, i, doc["vendor"], line["description"], reason))
    query("UPDATE invoices SET document=?,path=? WHERE uuid=?", (json.dumps(doc,default=str),str(file),uid))
    state, move = "preview" if preview else "local", None
    if report["kind"]=="manual" and not all(labels):
        state="preview"
        report.setdefault("warnings",[]).append([uid,"En revisión. Gemini no completó el análisis."])
    elif company.upload and not preview:
        require(doc["kind"] == "FACT", "tipo DTE pendiente")
        if company.review_category and None in selected and getattr(gateway, "version", None) == 20:
            try:
                doc["review_category_id"] = gateway.review_category()
                query("UPDATE invoices SET document=? WHERE uuid=?", (json.dumps(doc, default=str), uid))
            except Exception:
                report.setdefault("warnings", []).append([uid, "Categoría disponible solo en revisión local"])
        def reserve():
            query("UPDATE invoices SET reserved=1,document=? WHERE uuid=?", (json.dumps(doc,default=str),uid))
        move = gateway.draft(doc, raw, selected, reserve, bool(saved and saved["reserved"]), attachments)
        if company.manage_products and move:
            for i,line in enumerate(doc["lines"],1):
                if line.get("category_review"):
                    report.setdefault("warnings",[]).append([uid,i,line["category_review"]])
                elif line.get("method")=="catálogo de empresa":
                    report["matched"]+=1
                    report[CATEGORY]-=1
                    query("UPDATE review SET product=? WHERE uuid=? AND line=?",(line["product_id"],uid,i))
        state = "draft" if move else "duplicate"
        report["drafts" if move else "duplicates"] += 1
    query("UPDATE invoices SET state=?,move=?,confirmed=? WHERE uuid=?",
          (state, move, now().isoformat(), uid))


def execute(company, mode="sync", start=None, end=None, *, role="OPERATOR",
            clock=None, fetch=download, connect=Odoo, uid=None):
    if role not in ("SYSTEM", "OPERATOR") or mode not in (
            "tick", "resume", "sync", "download", "process", "retry", "preview", "submit", "analyze", "recover", "auto","manual","resume_auto"):
        raise PermissionError
    if mode in ("auto","resume_auto") and not company.upload:
        raise PermissionError
    if mode=="manual" and not (company.upload and company.model.startswith("gemini-")):
        raise PermissionError
    stamp = clock or now()
    with company.lock(), database(company) as db:
        db.execute("UPDATE runs SET state='interrupted' WHERE state='running'")
        event = None
        kind = mode
        if mode=="resume_auto":
            import re
            require(re.fullmatch("[a-f0-9]{32}",uid or ""), "ejecución")
            source=db.execute("SELECT report FROM runs WHERE id=? AND state IN ('error','interrupted')",(uid,)).fetchone()
            require(source, "origen")
            prior=json.loads(source[0])
            require(prior["kind"]=="auto" and prior["company"]==company.code, "origen")
            start,end=date.fromisoformat(prior["start"]),date.fromisoformat(prior["end"])
        if mode in ("tick", "resume"):
            if mode == "tick" and not company.enabled:
                return
            scheduled, kind, start, end = window(company, db, stamp)
            event = scheduled.isoformat()
            if get(db, "event") == event or start > end:
                return {"state": "sin ejecución pendiente"}
            failed = db.execute("SELECT started,state FROM runs WHERE event=? ORDER BY started DESC",
                                (event,)).fetchall()
            if mode == "tick" and failed and (len(failed) >= 3 or failed[0]["state"] == "authorization" or
                           stamp - datetime.fromisoformat(failed[0][0]) < timedelta(minutes=15)):
                return
        if mode in ("tick", "resume", "sync", "download","preview","auto"):
            require(start and end and start <= end <= stamp.date(), "fechas")
        run = uuid4().hex
        report = dict(company=company.code, run=run, started=stamp.isoformat(), kind=kind,
                      start=str(start or ""), end=str(end or ""), downloaded=0, processed=0,
                      drafts=0, duplicates=0, matched=0, errors=[], next=company.nearby(stamp, True)[0].isoformat())
        report[CATEGORY] = 0
        db.execute("INSERT INTO runs VALUES(?,?,?,'running',?)",
                   (run, stamp.isoformat(), event, json.dumps(report)))
        audit(db, role, mode, run)
        temp = company.folder / "temp"
        folder = temp / str(stamp.date()) / run
        pending = folder / "pendientes"
        state = "error"
        stage = "storage"
        try:
            for name in ("pendientes", "procesados", "errores"):
                (folder / name).mkdir(parents=True)
            if mode in ("tick", "resume", "sync", "download","preview","auto"):
                stage = "SAT"
                try:
                    fetch(company, start, end, pending, mode != "tick")
                except SatStepError as exc:
                    if not any(pending.glob("*.xml")):
                        raise
                    report["errors"].append(["SAT",str(exc)+" Se procesan los XML recuperados sin cerrar el período."])
                report["downloaded"] = len(list(pending.glob("*.xml")))
                report["pdf"] = len(list(pending.glob("*.pdf")))
                if report["pdf"] < report["downloaded"]:
                    report.setdefault("warnings", []).append("Faltan PDF o no se pudo verificar su UUID")
            stage = "Odoo"
            if mode=="resume_auto":
                import shutil
                source_folder=temp/date.fromisoformat(prior["started"][:10]).isoformat()/uid/"pendientes"
                require(source_folder.resolve().is_relative_to(temp.resolve()),"origen")
                for xml in source_folder.glob("*.xml"):
                    for ext in (".xml",".pdf",".xml.json",".pdf.json"):
                        part=xml.with_suffix(ext)
                        if part.is_file() and not part.is_symlink():
                            shutil.copyfile(part,pending/part.name)
                report["source_run"]=uid
                report["downloaded"]=len(list(pending.glob("*.xml")))
                report["pdf"]=len(list(pending.glob("*.pdf")))
                require(report["downloaded"]>0,"lote vacío")
                report.setdefault("warnings",[]).append("Recuperación local. No se confirmó la cobertura del período SAT.")
            paths = list(temp.glob("*/*/pendientes/*.xml"))
            if mode in ("retry", "sync", "tick", "resume"):
                paths += list(temp.glob("*/*/errores/*.xml"))
                if company.upload:
                    paths += [Path(row[0]) for row in db.execute(
                        "SELECT path FROM invoices WHERE state='local'")]
            if mode in ("retry","sync","tick","resume","process"):
                # Una vista previa fallida nunca autoriza envíos posteriores.
                previews={r[0] for r in db.execute(
                    "SELECT id FROM runs WHERE json_extract(report,'$.kind') IN ('preview','analyze','recover')")}
                paths=[f for f in paths if f.parent.parent.name not in previews]
            if mode=="recover":
                stage="Recuperación local"
                from .sat import recover_batch
                recover_batch(company,db,uid,pending)
                report["recovered"]=len(list(pending.glob("*.xml")))
                report["source_run"]=uid
                report["warnings"]=["Recuperación local de XML. PDF y análisis de IA pendientes."]
                company=company.model_copy(update={"model":"","upload":False})
            if mode=="manual":
                from .uploads import load_batch
                report["downloaded"]=load_batch(company,uid,pending)
                report["duplicates"]=uid["duplicates"]
            if mode in ("download","preview","recover","auto","manual","resume_auto"):
                paths = list(pending.glob("*.xml"))
            if mode in ("submit","analyze"):
                row = db.execute("SELECT path,state FROM invoices WHERE uuid=?", (uid,)).fetchone()
                require(row and row["state"] in ("preview","local") and (mode=="analyze" or company.upload), "documento")
                paths = [Path(row["path"])]
            preview = mode in ("preview","analyze","recover")
            gateway = None
            products = []
            history_rows = load_history(db)
            fallback_account = None
            def _load_fallbacks(gw):
                if not hasattr(gw, "provisional_account"):
                    return None
                fb = {}
                for mt in ("in_invoice", "out_invoice"):
                    try:
                        fb[mt] = gw.provisional_account(mt)
                    except TypeError:
                        fb[mt] = gw.provisional_account() if mt == "in_invoice" else None
                    except Exception:
                        fb[mt] = None
                return fb

            if preview and company.company_id and paths and mode!="recover":
                try:
                    gw_preview = connect(company)
                    products = gw_preview.catalog()
                    history_rows = sync_history(db, gw_preview)
                    fallback_account = _load_fallbacks(gw_preview)
                except Exception:
                    report.setdefault("warnings", []).append("Catálogo de Odoo no disponible")
            elif paths and not preview and mode != "download":
                gateway = connect(company)
                products = gateway.catalog()
                history_rows = sync_history(db, gateway)
                fallback_account = _load_fallbacks(gateway)
            if gateway and company.upload:
                gateway.preflight()
            attempted = set()
            for file in dict.fromkeys(paths):
                require(file.resolve().is_relative_to(temp.resolve()), "archivo")
                target = "procesados"
                try:
                    if mode == "download":
                        require(file.stat().st_size <= MAX_XML and
                                parse(file.read_bytes(), company.nit)["uuid"] == file.stem, "archivo")
                        continue
                    if file.stem in attempted:
                        raise RuntimeError("Reintento diferido")
                    process(company, db, file, gateway, products, report, preview,
                            history_rows=history_rows, fallback_account=fallback_account)
                except Exception as exc:
                    attempted.add(file.stem)
                    review = {"res.partner":"Proveedor sin coincidencia única por NIT.",
                              "redondeo IVA":"El cálculo por línea difiere del IVA declarado.",
                              "unidad pendiente":"Unidad sin equivalencia en Odoo."}
                    held = False
                    if isinstance(exc, ValueError) and str(exc) in review and company.upload and not preview:
                        result = db.execute("UPDATE invoices SET state='preview' WHERE uuid=? AND reserved=0 AND state IN ('pending','preview','local')",
                                            (file.stem,))
                        if result.rowcount:
                            report.setdefault("warnings", []).append([file.stem, review[str(exc)]])
                            held = True
                    if not held:
                        reason = {"fuera de período":"La fecha del XML no corresponde al período consultado.",
                                  "operación no solicitada":"El XML no corresponde a la operación solicitada.",
                                  "impuestos":"El impuesto declarado no concuerda con las líneas.",
                                  "total":"El total no coincide con la suma de las líneas.",
                                  "línea":"Revisa cantidad, precio, descuento y total de línea.",
                                  "receptor":"El receptor no corresponde a esta empresa."}.get(str(exc),type(exc).__name__)
                        report["errors"].append([file.stem, reason])
                        target = "errores" if mode not in ("submit","analyze") else file.parent.name
                dest = file.parent.parent / target / file.name
                if dest != file:
                    for ext in (".pdf",".xml.json",".pdf.json"):
                        companion = file.with_suffix(ext)
                        if companion.exists():
                            companion.replace(dest.with_suffix(ext))
                    file.replace(dest)
                db.execute("UPDATE invoices SET path=? WHERE path=?", (str(dest), str(file)))
            stage = "retention"
            for file in temp.glob("*/*/procesados/*.xml"):
                if date.fromisoformat(file.parents[2].name) < stamp.date()-timedelta(days=company.retention):
                    if db.execute("SELECT 1 FROM invoices WHERE uuid=? AND state='draft'",
                                  (file.stem,)).fetchone():
                        for ext in (".pdf",".xml.json",".pdf.json",".xml"):
                            file.with_suffix(ext).unlink(missing_ok=True)
            state = "error" if report["errors"] else ("local" if preview or (not company.upload and mode!="download") else "ok")
        except Exception as exc:
            state = "authorization" if isinstance(exc, PermissionError) else "error"
            reason = type(exc).__name__
            if isinstance(exc, SatAccessBlocked):
                report["blocked"] = True
                reason = str(exc)
            elif isinstance(exc, SatStepError):
                reason = str(exc)
            elif stage == "SAT" and isinstance(exc, PermissionError):
                reason = ("SAT no confirmó el acceso. Comprueba el inicio de sesión y el segundo factor en Agencia Virtual."
                          if company.sat_authorized else "Activa el acceso SAT en Conexiones.")
            report["errors"].append([stage, reason])
        if stage == "SAT":
            report["downloaded"] = len(list(pending.glob("*.xml")))
            report["pdf"] = len(list(pending.glob("*.pdf")))
        report.update(state=state, finished=now().isoformat())
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE runs SET state=?,report=? WHERE id=?", (state, json.dumps(report), run))
        if event and state in ("ok", "local"):
            save(db, "last", end)
            save(db, "event", event)
        db.commit()
        return report
