"""Lector de buzón de correo (IMAP) para ingesta automática de XML FEL.

Diseñado para ejecutarse en la madrugada (diario o cada hora) sin
intervención humana:
 - Extrae adjuntos .xml directos y .xml contenidos dentro de .zip.
 - Filtra únicamente documentos FEL (nodo GTDocumento) e ignora PDFs u
   otros adjuntos innecesarios.
 - Deduplica por UUID antes de escribir a disco cuando se provee un
   Repository.
 - Aísla errores por correo: un mensaje corrupto nunca detiene el lote.
"""
import email
import hashlib
import imaplib
import io
import logging
import os
import re
import zipfile
from email.header import decode_header
from pathlib import Path

logger = logging.getLogger(__name__)

UUID_RE = re.compile(
    r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-"
    r"[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}|[0-9A-Fa-f]{32}"
)
MAX_XML_BYTES = 10 * 1024 * 1024   # 10 MB de protección por archivo


def _decodificar_nombre(nombre: str | None) -> str:
    if not nombre:
        return ""
    partes = decode_header(nombre)
    salida = []
    for texto, charset in partes:
        if isinstance(texto, bytes):
            salida.append(texto.decode(charset or "utf-8", errors="replace"))
        else:
            salida.append(texto)
    return "".join(salida).strip()


def _extraer_uuid_rapido(xml_bytes: bytes) -> str:
    """Extrae y normaliza el UUID FEL desde el bloque NumeroAutorizacion o texto."""
    texto = xml_bytes.decode("utf-8", errors="ignore")
    m = re.search(r"NumeroAutorizacion[^>]*>\s*([0-9A-Fa-f-]{32,36})\s*<", texto)
    candidato = m.group(1) if m else ""
    if not candidato:
        m2 = UUID_RE.search(texto)
        candidato = m2.group(0) if m2 else ""
    hexa = re.sub(r"[-\s]", "", candidato).upper()
    if len(hexa) == 32 and re.fullmatch(r"[0-9A-F]{32}", hexa):
        return f"{hexa[:8]}-{hexa[8:12]}-{hexa[12:16]}-{hexa[16:20]}-{hexa[20:32]}"
    return ""


def _es_xml_fel(xml_bytes: bytes) -> bool:
    """Verificación rápida de que el XML corresponde a un DTE FEL de Guatemala."""
    if not xml_bytes or len(xml_bytes) > MAX_XML_BYTES:
        return False
    cabecera = xml_bytes[:4096]
    return b"GTDocumento" in cabecera or b"GTDocumento" in xml_bytes


class InboxReader:
    """Descarga adjuntos XML FEL desde una casilla IMAP hacia downloads_dir."""

    def __init__(self, settings: dict, downloads_dir: Path, repo=None):
        self.cfg = (settings.get("mail_inbox") or {})
        self.downloads_dir = Path(downloads_dir)
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        self.repo = repo

    def disponible(self) -> bool:
        if not self.cfg.get("activar", False):
            return False
        user, pwd = self._credenciales()
        return bool(self.cfg.get("imap_host") and user and pwd)

    def _credenciales(self) -> tuple[str, str]:
        user = (os.getenv("INBOX_USER") or os.getenv("MAIL_USER") or "").strip()
        pwd = (os.getenv("INBOX_PASS") or os.getenv("MAIL_PASS") or "").strip()
        return user, pwd

    # ------------------------------------------------------------------
    def _conectar(self):
        host = (self.cfg.get("imap_host") or "").strip()
        port = int(self.cfg.get("imap_port", 993))
        usar_ssl = bool(self.cfg.get("usar_ssl", True))
        timeout = int(self.cfg.get("timeout_s", 30))
        user, pwd = self._credenciales()
        if not host or not user or not pwd:
            raise ValueError(
                "Faltan credenciales o imap_host para mail_inbox "
                "(INBOX_USER / INBOX_PASS en .env y mail_inbox.imap_host en settings.yaml)."
            )
        conn = (
            imaplib.IMAP4_SSL(host, port, timeout=timeout)
            if usar_ssl
            else imaplib.IMAP4(host, port, timeout=timeout)
        )
        conn.login(user, pwd)
        return conn

    # ------------------------------------------------------------------
    def descargar_xmls(self) -> dict[str, int]:
        """Lee el buzón configurado y guarda los XML FEL nuevos en downloads_dir."""
        stats = {
            "correos_revisados": 0,
            "xml_guardados": 0,
            "duplicados_omitidos": 0,
            "sin_xml": 0,
            "errores": 0,
        }
        carpeta = self.cfg.get("carpeta_entrada", "INBOX")
        criterio = "UNSEEN" if self.cfg.get("solo_no_leidos", True) else "ALL"
        limite = int(self.cfg.get("max_correos_por_corrida", 500))
        mover = bool(self.cfg.get("mover_correos", False))
        carpeta_ok = self.cfg.get("carpeta_procesados", "Procesados")
        carpeta_err = self.cfg.get("carpeta_errores", "Errores")

        conn = self._conectar()
        try:
            status, _ = conn.select(carpeta)
            if status != "OK":
                raise RuntimeError(f"No se pudo abrir la carpeta IMAP {carpeta!r}")

            if mover:
                self._asegurar_carpeta(conn, carpeta_ok)
                self._asegurar_carpeta(conn, carpeta_err)

            status, data = conn.search(None, criterio)
            if status != "OK" or not data or not data[0]:
                logger.info("Buzón %s sin correos para criterio %s", carpeta, criterio)
                return stats

            msg_ids = data[0].split()[:limite]
            logger.info("Buzón %s: %s correos encontrados (límite %s)",
                        carpeta, len(msg_ids), limite)

            for msg_id in msg_ids:
                stats["correos_revisados"] += 1
                try:
                    guardados, dups = self._procesar_mensaje(conn, msg_id)
                    stats["xml_guardados"] += guardados
                    stats["duplicados_omitidos"] += dups
                    if guardados == 0 and dups == 0:
                        stats["sin_xml"] += 1
                    else:
                        if mover:
                            self._mover_mensaje(conn, msg_id, carpeta_ok)
                        else:
                            conn.store(msg_id, "+FLAGS", "\\Seen")
                except Exception as exc:   # pylint: disable=broad-except
                    stats["errores"] += 1
                    logger.error("Error procesando correo id=%s: %s", msg_id, exc)
                    if mover:
                        try:
                            self._mover_mensaje(conn, msg_id, carpeta_err)
                        except Exception:
                            pass

            if mover:
                try:
                    conn.expunge()
                except Exception:
                    pass
        finally:
            try:
                conn.logout()
            except Exception:
                pass

        logger.info("Ingesta de correo finalizada: %s", stats)
        return stats

    # ------------------------------------------------------------------
    def _procesar_mensaje(self, conn, msg_id: bytes) -> tuple[int, int]:
        """Descarga los XML FEL de un correo. Devuelve (guardados, duplicados)."""
        status, msg_data = conn.fetch(msg_id, "(RFC822)")
        if status != "OK" or not msg_data:
            raise RuntimeError(f"FETCH falló para correo {msg_id!r}")

        raw_email = None
        for parte in msg_data:
            if isinstance(parte, tuple) and len(parte) >= 2:
                raw_email = parte[1]
                break
        if not raw_email:
            return 0, 0

        msg = email.message_from_bytes(raw_email)
        guardados = 0
        duplicados = 0

        for part in msg.walk():
            if part.get_content_maintype() == "multipart":
                continue
            filename = _decodificar_nombre(part.get_filename())
            if not filename:
                continue
            ext = Path(filename).suffix.lower()
            if ext not in (".xml", ".zip"):
                continue

            payload = part.get_payload(decode=True)
            if not payload:
                continue

            candidatos_xml = (
                self._extraer_xmls_de_zip(payload) if ext == ".zip"
                else [(filename, payload)]
            )
            for nombre_xml, contenido in candidatos_xml:
                if not _es_xml_fel(contenido):
                    continue
                resultado = self._guardar_xml(nombre_xml, contenido)
                if resultado == "guardado":
                    guardados += 1
                elif resultado == "duplicado":
                    duplicados += 1

        return guardados, duplicados

    def _extraer_xmls_de_zip(self, zip_bytes: bytes) -> list[tuple[str, bytes]]:
        salida: list[tuple[str, bytes]] = []
        try:
            with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
                for info in zf.infolist():
                    if info.is_dir() or "__MACOSX" in info.filename:
                        continue
                    if not info.filename.lower().endswith(".xml"):
                        continue
                    if info.file_size > MAX_XML_BYTES:
                        logger.warning("XML en ZIP excede %s bytes: %s",
                                       MAX_XML_BYTES, info.filename)
                        continue
                    salida.append((Path(info.filename).name, zf.read(info.filename)))
        except zipfile.BadZipFile:
            logger.warning("Adjunto .zip inválido o corrupto; omitido")
        return salida

    def _guardar_xml(self, nombre_original: str, contenido: bytes) -> str:
        uuid = _extraer_uuid_rapido(contenido)
        if uuid and self.repo is not None:
            try:
                if self.repo.existe_uuid(uuid):
                    return "duplicado"
            except Exception:
                pass

        if uuid:
            nombre_final = f"{uuid}.xml"
        else:
            digest = hashlib.sha256(contenido).hexdigest()[:16].upper()
            nombre_final = f"MAIL_{digest}.xml"

        destino = self.downloads_dir / nombre_final
        if destino.exists():
            return "duplicado"
        destino.write_bytes(contenido)
        logger.debug("XML guardado desde correo (%s) -> %s",
                     nombre_original, destino.name)
        return "guardado"

    # ------------------------------------------------------------------
    @staticmethod
    def _asegurar_carpeta(conn, carpeta: str) -> None:
        try:
            conn.create(carpeta)
        except Exception:
            pass

    @staticmethod
    def _mover_mensaje(conn, msg_id: bytes, destino: str) -> None:
        status, _ = conn.copy(msg_id, destino)
        if status == "OK":
            conn.store(msg_id, "+FLAGS", "\\Deleted")
