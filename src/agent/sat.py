from datetime import timedelta, date
import logging
import os
import zipfile
import json
import re
from hashlib import sha256
from tempfile import TemporaryDirectory
from pathlib import Path
from threading import get_ident
from contextlib import contextmanager
from uuid import uuid4
import yaml
from src.sat.authentication import SatAuthentication
from src.sat.browser import BrowserManager
from src.sat.downloader import Downloader
from src.sat.invoice_search import InvoiceSearch
from src.processing.xml_reader import _normaliza_uuid
from .company import ROOT
from .fel import require, envelope, MAX_XML


class SatStepError(RuntimeError):
    """Solo recibe mensajes definidos por la aplicación, sin texto del portal."""


@contextmanager
def step(message):
    try:
        yield
    except (PermissionError, SatStepError):
        raise
    except Exception as exc:
        logging.getLogger(__name__).warning("SAT step falló: %s", type(exc).__name__)
        raise SatStepError(message) from exc


def original_name(name, uid, ext):
    name = re.split(r"[/\\]", str(name))[-1]
    if not re.fullmatch(r"[\w .()-]{1,180}\." + ext, name, re.I):
        return uid+"."+ext
    return name


def recover_batch(company, db, run_id, dest):
    """Recuperar un lote archivado sin inventar la lista de UUID del portal."""
    require(re.fullmatch("[0-9a-f]{32}", run_id or ""), "ejecución")
    row = db.execute("SELECT started,report FROM runs WHERE id=? AND state='error'",(run_id,)).fetchone()
    require(row is not None, "ejecución")
    report = json.loads(row["report"])
    first, last = date.fromisoformat(report["start"]), date.fromisoformat(report["end"])
    folder = company.folder/"temp"/date.fromisoformat(row["started"][:10]).isoformat()/run_id/"errores"
    archives = list(folder.glob("*.lote"))
    require(len(archives)==1 and archives[0].resolve().is_relative_to(company.folder.resolve()), "lote")
    archive = archives[0]
    with zipfile.ZipFile(archive) as z:
        expected = set()
        for item in z.infolist():
            if item.is_dir():
                continue
            ids = re.findall(r"(?i)[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}",Path(item.filename).name)
            require(len(ids)==1, "UUID de archivo")
            expected.add(ids[0].upper())
    require(expected, "lote vacío")
    with TemporaryDirectory(dir=dest) as staging:
        unpack(archive,expected,company.nit,Path(staging))
        for path in Path(staging).glob("*.xml"):
            uid,_,_,general,_,_ = envelope(path.read_bytes(),company.nit)
            require(first <= date.fromisoformat(general.get("FechaHoraEmision","")[:10]) <= last,
                    "fecha de emisión")
            info = json.loads(path.with_suffix(".xml.json").read_text("utf8"))
            require(uid in info["name"].upper(),"nombre de archivo")
        for path in Path(staging).iterdir():
            path.replace(dest/path.name)


def remember(dest, uid, ext, name, data):
    info = {"name":original_name(name, uid, ext), "digest":sha256(data).hexdigest()}
    (dest / f"{uid}.{ext}.json").write_text(json.dumps(info), encoding="utf8")


def unpack(archive, expected, receiver, dest, suggested="", allow_extra=False):
    require(archive.stat().st_size <= 100_000_000, "Descarga excesiva")
    with TemporaryDirectory(dir=dest) as staging:
        found = set()
        def accept(raw, name):
            # Verificar identidad de lote aquí. Cada línea e impuesto se valida
            # por documento en el motor, sin descartar los otros XML.
            uid = envelope(raw, receiver)[0]
            require((allow_extra or uid in expected) and uid not in found, "UUID de lote")
            (Path(staging) / (uid+".xml")).write_bytes(raw)
            remember(Path(staging), uid, "xml", name, raw)
            found.add(uid)
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as z:
                entries = [f for f in z.infolist() if not f.is_dir()]
                count_ok = len(entries) >= len(expected) if allow_extra else len(entries) == len(expected)
                require(count_ok and
                        sum(f.file_size for f in entries) <= 200_000_000, "Tamaño de lote")
                for f in entries:
                    require(f.filename.lower().endswith(".xml") and f.file_size <= MAX_XML, "Entrada ZIP")
                    with z.open(f) as stream:
                        accept(stream.read(MAX_XML+1), f.filename)
        else:
            require(archive.stat().st_size <= MAX_XML, "XML excesivo")
            accept(archive.read_bytes(), suggested)
        require(expected <= found if allow_extra else found == expected, "Lote incompleto")
        for path in Path(staging).iterdir():
            path.replace(dest / path.name)
    return found


def pdf_files(download, dest, expected):
    tmp = dest / (uuid4().hex+".pdf.part")
    download.save_as(str(tmp))
    require(not download.failure() and tmp.stat().st_size <= 100_000_000, "PDF")
    seen = set()
    def accept(name, raw):
        ids = {_normaliza_uuid(x) for x in re.findall(
            r"(?i)[a-f0-9]{8}-?(?:[a-f0-9]{4}-?){3}[a-f0-9]{12}", Path(name).name)}
        if not ids and len(expected) == 1:
            ids = expected
        require(len(ids) == 1 and ids <= expected and not ids & seen and
                raw.startswith(b"%PDF-") and b"%%EOF" in raw[-1024:] and len(raw) <= 25_000_000, "PDF sin verificar")
        uid, = ids
        seen.add(uid)
        (dest / (uid+".pdf")).write_bytes(raw)
        remember(dest, uid, "pdf", name, raw)
    if zipfile.is_zipfile(tmp):
        with zipfile.ZipFile(tmp) as z:
            entries = [f for f in z.infolist() if not f.is_dir()]
            require(len(entries) <= len(expected) and sum(f.file_size for f in entries) <= 200_000_000, "ZIP PDF")
            for f in entries:
                require(f.file_size <= 25_000_000, "PDF excesivo")
                accept(f.filename, z.read(f))
    else:
        accept(download.suggested_filename, tmp.read_bytes())
    require(seen == expected, "PDF incompleto")
    tmp.unlink()


def optional_pdf(downloader, button, dest, expected):
    if button is None:
        return
    try:
        pdf_files(downloader._click_and_capture(button), dest, expected)
    except Exception:
        # Conservar el lote pendiente de identificación. El XML sigue disponible.
        (dest / "pdf.warning").touch()


def batch(company, dom, downloader, dest, expected):
    boxes = dom.locator("mat-row mat-checkbox input[type=checkbox]")
    require(boxes.count() == len(expected), "Casillas SAT")
    if not boxes.first.is_checked():
        dom.locator("mat-header-cell mat-checkbox label").click(timeout=5000)
    require(all(boxes.nth(i).is_checked() for i in range(len(expected))), "Selección SAT")
    button = dom.locator(".iconDownload i.fa-file-code-o")
    download = downloader._click_and_capture(button)
    archive = dest / (uuid4().hex + ".part")
    download.save_as(str(archive))
    require(not download.failure(), "Descarga SAT")
    try:
        found = unpack(archive, expected, company.nit, dest, download.suggested_filename, allow_extra=True)
    except Exception as exc:
        archive.replace(dest.parent / "errores" / (archive.stem+".lote"))
        raise SatStepError("SAT entregó un lote, pero no coincidieron los archivos, UUID o receptores. Se conservó el original para revisión.") from exc
    archive.unlink()
    pdf = dom.locator(".iconDownload i.fa-file-pdf-o")
    if pdf.count() == 1 and pdf.is_visible():
        optional_pdf(downloader, pdf, dest, found)
    if boxes.first.is_checked():
        dom.locator("mat-header-cell mat-checkbox label").click(timeout=5000)
    return found


class TemporaryBrowser(BrowserManager):
    @property
    def has_saved_session(self):
        return False

    def save_state(self):
        pass


def empty_confirmed(dom, company):
    if company.empty_selector:
        try:
            if dom.locator(company.empty_selector).first.is_visible():
                return True
        except Exception:
            pass
    try:
        lbl = dom.locator(".mat-paginator-range-label").first
        if lbl.is_visible() and re.search(r"\b0\s*(?:de|of)\s*0\b", lbl.inner_text() or "", re.I):
            return True
    except Exception:
        pass
    try:
        if dom.get_by_text(re.compile(r"no se encontraron|sin registros|0 registros|no existen datos", re.I)).first.is_visible():
            return True
    except Exception:
        pass
    try:
        if dom.locator("mat-table, table").first.is_visible() and dom.locator("mat-row, tbody tr").count() == 0:
            return True
    except Exception:
        pass
    return False


def result_total(dom):
    label = dom.locator(".mat-paginator-range-label, .mat-mdc-paginator-range-label").first
    if label.is_visible() is True:
        text = label.inner_text()
        if isinstance(text,str):
            m = re.search(r"\b(?:de|of)\s+([0-9]+)\s*$",text,re.I)
            if m:
                return int(m[1])
    return None


def pages(company, search, downloader, dest):
    seen = set()
    visited = set()
    dom = search._frame_activo() or search.page
    while True:
        rows = search.read_results()
        if not rows:
            require(not seen and empty_confirmed(dom, company), "consulta sin confirmar")
            return
        fingerprint = tuple(row["uuid"] for row in rows)
        if fingerprint in visited:
            raise SatStepError("La paginación SAT repitió una página. Período sin confirmar.")
        visited.add(fingerprint)
        total = result_total(dom)
        if not any(row["links"].get("xml") for row in rows):
            expected = {_normaliza_uuid(row["uuid"] or "") for row in rows}
            require(None not in expected and len(expected) == len(rows), "Tabla SAT")
            if not (expected <= seen):
                require(not seen & expected, "Tabla SAT")
                found = batch(company, dom, downloader, dest, expected)
                seen.update(found)
            individual = []
        else:
            individual = rows
        for row in individual:
            uuid = _normaliza_uuid(row["uuid"] or "")
            require(uuid and uuid not in seen and row["links"].get("xml"), "tabla SAT")
            seen.add(uuid)
            download = downloader._click_and_capture(row["links"]["xml"])
            tmp = dest / (uuid + ".part")
            download.save_as(str(tmp))
            require(not download.failure() and tmp.stat().st_size, "descarga")
            tmp.replace(dest / (uuid + ".xml"))
            path = dest / (uuid + ".xml")
            require(path.stat().st_size <= MAX_XML, "XML excesivo")
            remember(dest, uuid, "xml", download.suggested_filename, path.read_bytes())
            optional_pdf(downloader, row["links"].get("pdf"), dest, {uuid})
        if total is not None and total == len(seen):
            return
        following = dom.locator(company.next_selector or ".mat-paginator-navigation-next, .mat-mdc-paginator-navigation-next")
        if following.count()!=1 or not following.is_visible():
            raise SatStepError("No se pudo verificar la última página de SAT. Período sin confirmar.")
        if following.is_disabled():
            if total is not None and len(seen)!=total:
                raise SatStepError("Los UUID descargados no coinciden con el total de SAT.")
            return
        following.click()
        dom.get_by_text(rows[0]["uuid"], exact=True).first.wait_for(state="hidden", timeout=30000)


@contextmanager
def private_logs():
    thread = get_ident()
    loggers = [logging.getLogger(cls.__module__) for cls in
               (InvoiceSearch, SatAuthentication, BrowserManager, Downloader)]
    def other_thread(record):
        return record.thread != thread
    for logger in loggers:
        logger.addFilter(other_thread)
    try:
        yield
    finally:
        for logger in loggers:
            logger.removeFilter(other_thread)


@private_logs()
def download(company, start, end, dest, interactive):
    if not company.sat_authorized:
        raise PermissionError
    server = os.getenv("FEL_SERVER") == "1"
    if server:
        interactive = False
    settings, selectors = [yaml.safe_load((ROOT / f"config/{name}.yaml").read_text("utf8"))
                           for name in ("settings", "selectors")]
    settings["sat"].update(private=True, headless=not interactive, portada_url="", consulta_dte_url="")
    settings["run"]["headless"] = not interactive
    with TemporaryBrowser(not interactive, dest / uuid4().hex) as browser:
        auth = SatAuthentication(settings, selectors, browser)
        if server:
            from .runtime import wait_mfa
            auth.web_mfa = lambda seconds: wait_mfa(company.code, seconds)
        auth.credentials = lambda: (company.nit, company.secret("SAT_PASSWORD"))
        with step("No se completó el acceso a la Agencia Virtual. Comprueba la sesión y el segundo factor."):
            page = auth.login()
        try:
            search = InvoiceSearch(page, settings, selectors, auth=auth)
            with step("No se abrió Consultar DTE. Comprueba el acceso a Servicios Tributarios → FEL → Consultar DTE."):
                search.open_module()
            ops = tuple(getattr(company, "operations", ("Recibidos", "Emitidos")) or ("Recibidos",))
            for op_idx, op in enumerate(ops):
                cur_start = start
                while cur_start <= end:
                    stop = min(cur_start + timedelta(days=59), end)
                    with step(f"No se pudo aplicar el filtro {op} o validar las fechas de emisión."):
                        search.apply_filters(cur_start.strftime("%d/%m/%Y"), stop.strftime("%d/%m/%Y"), op)
                    with step("No se pudieron verificar los resultados o la descarga de SAT. Revisa el período antes de reintentar."):
                        pages(company, search, Downloader(page, settings, dest, search._frame_activo()), dest)
                    cur_start = stop + timedelta(days=1)
                    if cur_start <= end or op_idx + 1 < len(ops):
                        with step("No se pudo reabrir Consultar DTE para el siguiente período."):
                            page.reload()
                            search = InvoiceSearch(page, settings, selectors, auth=auth)
                            search.open_module()
        finally:
            if company.logout_selector:
                page.locator(company.logout_selector).click(timeout=5000)
