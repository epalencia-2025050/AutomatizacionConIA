"""Puente de ingesta por correo IMAP para el Agente FEL (src/agent/engine.py).

Permite pasar `fetch=download_from_mail` a `engine.execute()` para que el
agente multiempresa ingeste XML FEL desde un buzón IMAP en lugar de abrir
Playwright contra la Agencia Virtual SAT.
"""
from pathlib import Path

from src.agent.sat import remember
from src.mail.inbox_reader import InboxReader


def download_from_mail(company, start, end, dest: Path, *,
                       settings: dict | None = None, **_kwargs) -> list[Path]:
    """Descarga XML FEL desde IMAP y genera metadatos compatibles con engine.process()."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    cfg = settings or {"mail_inbox": getattr(company, "mail_inbox", None) or {}}
    reader = InboxReader(cfg, dest)
    reader.descargar_xmls()

    guardados: list[Path] = []
    for xml_file in sorted(dest.glob("*.xml")):
        raw = xml_file.read_bytes()
        uid = xml_file.stem.upper()
        remember(dest, uid, "xml", xml_file.name, raw)
        guardados.append(xml_file)
    return guardados
