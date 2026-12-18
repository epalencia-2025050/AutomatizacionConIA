"""Lotes privados de XML FEL. Los nombres del cliente nunca se usan como rutas."""
from pathlib import Path
from uuid import uuid4
import re
import shutil
import stat
import zipfile

from .fel import parse, MAX_XML, require
from .sat import remember


def batch_path(company, batch):
    require(re.fullmatch("[a-f0-9]{32}", batch), "lote")
    return company.folder / "uploads" / batch


def stage(company, files, enqueue):
    batch = uuid4().hex
    folder = batch_path(company, batch)
    folder.mkdir(parents=True, mode=0o700)
    seen = {}
    size = count = 0

    def accept(name, raw):
        nonlocal size, count
        size += len(raw)
        count += 1
        require(size <= 50000000 and count <= 100, "límite")
        doc = parse(raw, company.nit)
        uid = doc["uuid"]
        require(doc["kind"] == "FACT", "tipo")
        if uid in seen:
            require(seen[uid] == doc["digest"], "conflicto")
            return
        seen[uid] = doc["digest"]
        (folder / (uid + ".xml")).write_bytes(raw)
        remember(folder, uid, "xml", name, raw)

    try:
        require(0 < len(files) <= 100, "cantidad")
        for file in files:
            name = file.filename or ""
            if name.lower().endswith(".xml"):
                accept(name, file.stream.read(MAX_XML+1))
                continue
            require(name.lower().endswith(".zip"), "formato")
            with zipfile.ZipFile(file.stream) as archive:
                require(len(archive.infolist()) <= 200, "cantidad")
                before = count
                for entry in archive.infolist():
                    path = Path(entry.filename.replace("\\","/"))
                    require(".." not in path.parts and not path.is_absolute()
                            and ":" not in entry.filename and not stat.S_ISLNK(entry.external_attr >> 16), "ruta")
                    if entry.is_dir():
                        continue
                    require(path.suffix.lower() == ".xml" and entry.file_size <= MAX_XML
                            and not entry.flag_bits & 1 and entry.compress_type in
                            (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED), "archivo")
                    with archive.open(entry) as stream:
                        accept(path.name, stream.read(MAX_XML+1))
                require(count > before, "vacío")
        return enqueue({"batch":batch, "duplicates":count-len(seen)})
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def load_batch(company, payload, pending):
    folder = batch_path(company, payload["batch"])
    paths = list(folder.glob("*.xml"))
    require(paths, "lote vacío")
    for file in paths:
        for source in (file, file.with_suffix(".xml.json")):
            shutil.copyfile(source, pending / source.name)
    return len(paths)
