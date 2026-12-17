"""Pruebas de Fase 2: ingesta automática de XML FEL desde buzón IMAP (sin red)."""
import imaplib
import io
import zipfile
from email.message import EmailMessage

import pytest

from src.database.repository import Repository
from src.mail.inbox_reader import InboxReader
from src.processing.xml_reader import XmlReader
from tests.fixtures_fel import XML_FEL_CERTIFICADO, UUID_ESPERADO, make_xml


XML_FEL_SEGUNDO = XML_FEL_CERTIFICADO.replace(
    UUID_ESPERADO.replace("-", ""),
    "AABBCCDD11223344556677889900AABB",
).replace(
    UUID_ESPERADO,
    "AABBCCDD-1122-3344-5566-77889900AABB",
)


def _crear_correo(asunto: str, adjuntos: list[tuple[str, bytes, str, str]]) -> bytes:
    msg = EmailMessage()
    msg["From"] = "proveedor@ejemplo.gt"
    msg["To"] = "facturas@empresa.gt"
    msg["Subject"] = asunto
    msg.set_content("Adjunto factura electrónica FEL.")
    for filename, data, maintype, subtype in adjuntos:
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return msg.as_bytes()


def _crear_zip(archivos: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for nombre, data in archivos.items():
            zf.writestr(nombre, data)
    return buf.getvalue()


class FakeIMAP:
    """Servidor IMAP simulado en memoria."""

    def __init__(self, mensajes: dict[bytes, bytes], fallar_id: bytes | None = None):
        self.mensajes = mensajes
        self.fallar_id = fallar_id
        self.logged_in = False
        self.carpetas_creadas: list[str] = []
        self.copiados: list[tuple[bytes, str]] = []
        self.flags: list[tuple[bytes, str]] = []
        self.expunged = False

    def login(self, user, pwd):
        assert user == "facturas@empresa.gt" and pwd == "secret"
        self.logged_in = True
        return "OK", [b"Logged in"]

    def select(self, carpeta):
        return "OK", [str(len(self.mensajes)).encode()]

    def create(self, carpeta):
        self.carpetas_creadas.append(carpeta)
        return "OK", [b"Created"]

    def search(self, charset, criterio):
        ids = b" ".join(self.mensajes.keys())
        return "OK", [ids]

    def fetch(self, msg_id, parts):
        if msg_id == self.fallar_id:
            raise RuntimeError("Fallo simulado de red en FETCH")
        return "OK", [(b"1 (RFC822)", self.mensajes[msg_id])]

    def copy(self, msg_id, destino):
        self.copiados.append((msg_id, destino))
        return "OK", [b"Copied"]

    def store(self, msg_id, cmd, flag):
        self.flags.append((msg_id, flag))
        return "OK", [b"Stored"]

    def expunge(self):
        self.expunged = True
        return "OK", [b"Expunged"]

    def logout(self):
        return "BYE", [b"Logout"]


def _settings(mover: bool = False) -> dict:
    return {
        "mail_inbox": {
            "activar": True,
            "imap_host": "imap.simulado.local",
            "imap_port": 993,
            "usar_ssl": True,
            "carpeta_entrada": "INBOX",
            "carpeta_procesados": "Procesados",
            "carpeta_errores": "Errores",
            "solo_no_leidos": True,
            "max_correos_por_corrida": 50,
            "mover_correos": mover,
        }
    }


def test_ingesta_xml_directo_y_zip_con_deduplicacion(monkeypatch, tmp_path):
    # Pre-registrar el primer UUID en BD para verificar deduplicación temprana
    repo = Repository(tmp_path / "test.db")
    data_existente = XmlReader().parse(make_xml(tmp_path, XML_FEL_CERTIFICADO))
    repo.insertar(data_existente, estado="VALIDADA")

    zip_bytes = _crear_zip({
        "factura_nueva.xml": XML_FEL_SEGUNDO.encode("utf-8"),
        "factura_nueva.pdf": b"%PDF-1.4 ignorado",
        "no_fel.xml": b"<otro><dato>hola</dato></otro>",
    })

    mensajes = {
        b"1": _crear_correo("Factura duplicada", [
            ("dup.xml", XML_FEL_CERTIFICADO.encode("utf-8"), "application", "xml"),
        ]),
        b"2": _crear_correo("Lote ZIP con nueva factura", [
            ("lote.zip", zip_bytes, "application", "zip"),
        ]),
        b"3": _crear_correo("Correo sin XML", [
            ("solo_pdf.pdf", b"%PDF", "application", "pdf"),
        ]),
    }

    fake = FakeIMAP(mensajes)
    monkeypatch.setattr(imaplib, "IMAP4_SSL", lambda *a, **k: fake)
    monkeypatch.setenv("INBOX_USER", "facturas@empresa.gt")
    monkeypatch.setenv("INBOX_PASS", "secret")

    downloads = tmp_path / "downloads"
    reader = InboxReader(_settings(mover=True), downloads, repo=repo)
    stats = reader.descargar_xmls()

    assert stats["correos_revisados"] == 3
    assert stats["xml_guardados"] == 1
    assert stats["duplicados_omitidos"] == 1
    assert stats["sin_xml"] == 1
    assert stats["errores"] == 0

    guardados = list(downloads.glob("*.xml"))
    assert len(guardados) == 1
    assert guardados[0].name == "AABBCCDD-1122-3344-5566-77889900AABB.xml"
    assert (b"2", "Procesados") in fake.copiados
    assert fake.expunged is True
    repo.close()


def test_aislamiento_de_error_no_detiene_el_lote(monkeypatch, tmp_path):
    mensajes = {
        b"1": b"no importa, fallara en fetch",
        b"2": _crear_correo("Factura buena", [
            ("ok.xml", XML_FEL_SEGUNDO.encode("utf-8"), "application", "xml"),
        ]),
    }
    fake = FakeIMAP(mensajes, fallar_id=b"1")
    monkeypatch.setattr(imaplib, "IMAP4_SSL", lambda *a, **k: fake)
    monkeypatch.setenv("INBOX_USER", "facturas@empresa.gt")
    monkeypatch.setenv("INBOX_PASS", "secret")

    downloads = tmp_path / "downloads"
    reader = InboxReader(_settings(mover=True), downloads)
    stats = reader.descargar_xmls()

    assert stats["correos_revisados"] == 2
    assert stats["errores"] == 1
    assert stats["xml_guardados"] == 1
    assert (b"1", "Errores") in fake.copiados
    assert (b"2", "Procesados") in fake.copiados


def test_credenciales_faltantes_lanza_error(monkeypatch, tmp_path):
    monkeypatch.delenv("INBOX_USER", raising=False)
    monkeypatch.delenv("INBOX_PASS", raising=False)
    monkeypatch.delenv("MAIL_USER", raising=False)
    monkeypatch.delenv("MAIL_PASS", raising=False)

    reader = InboxReader(_settings(), tmp_path / "downloads")
    assert reader.disponible() is False
    with pytest.raises(ValueError):
        reader.descargar_xmls()
