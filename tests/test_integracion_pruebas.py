"""Pruebas de integración combinada (Brayan + palencia) en rama Pruebas."""
import imaplib
import json
from email.message import EmailMessage

from src.agent import gemini
from src.agent.mail_source import download_from_mail
from src.classification import GeminiBatchProvider, HybridClassifier
from src.database.repository import Repository
from src.processing.models import FacturaDTE, ItemDTE
from tests.fixtures_fel import UUID_ESPERADO, XML_FEL_CERTIFICADO


def test_gemini_batch_provider_clasifica_lote_en_hybrid_classifier(monkeypatch, tmp_path):
    repo = Repository(tmp_path / "integ.db")
    cat_ins = repo.upsert_categoria("INSUMOS", "Insumos", "5.1.01.02")
    repo.upsert_categoria("POR_CLASIFICAR", "Por clasificar", "5.9.99.99")

    f = FacturaDTE(
        xml_path=str(tmp_path / "f.xml"),
        uuid="11111111-2222-3333-4444-555555555555",
        tipo_documento="FACT",
        fecha_emision="2026-12-17T08:00:00-06:00",
        nit_emisor="56407734",
        nombre_emisor="MOLINO SA",
        total=200.0,
        iva=21.43,
        num_items=1,
        items=[ItemDTE(
            numero_linea=1, bien_o_servicio="B", cantidad=1.0,
            descripcion="Harina Suave 50LB", precio_unitario=200.0,
            precio=200.0, total=200.0, codigo_iva="1",
            monto_gravable_iva=178.57, monto_iva=21.43,
        )],
    )
    repo.insertar(f, estado="VALIDADA")
    item_id = repo.items_por_uuid(f.uuid)[0]["id"]

    def fake_gemini_request(key, path, payload=None):
        assert key == "fake-key"
        assert "gemini-2.5-flash:generateContent" in path
        return {
            "candidates": [{
                "finishReason": "STOP",
                "content": {
                    "parts": [{
                        "text": json.dumps([{
                            "item_id": item_id,
                            "categoria_codigo": "INSUMOS",
                            "confianza": 0.96,
                            "motivo": "Materia prima directa",
                        }])
                    }]
                },
            }]
        }

    monkeypatch.setattr(gemini, "request", fake_gemini_request)
    provider = GeminiBatchProvider(api_key="fake-key", model="gemini-2.5-flash")
    engine = HybridClassifier(repo, provider=provider)
    stats = engine.clasificar_pendientes()

    assert stats["por_ia"] == 1
    assert stats["revision_manual"] == 0
    item_db = repo.items_por_uuid(f.uuid)[0]
    assert item_db["categoria_id"] == cat_ins
    assert item_db["origen_clasificacion"] == "IA_GEMINI"
    assert item_db["estado_clasificacion"] == "CLASIFICADA"
    repo.close()


def test_mail_source_genera_xml_y_metadatos_para_agente(monkeypatch, tmp_path):
    msg = EmailMessage()
    msg["From"] = "facturas@prov.gt"
    msg["To"] = "compras@empresa.gt"
    msg["Subject"] = "Factura FEL"
    msg.set_content("Adjunto XML")
    msg.add_attachment(
        XML_FEL_CERTIFICADO.encode("utf-8"),
        maintype="application", subtype="xml", filename="factura.xml",
    )
    raw_msg = msg.as_bytes()

    class FakeIMAP:
        def login(self, u, p): return "OK", [b"ok"]
        def select(self, c): return "OK", [b"1"]
        def search(self, ch, cr): return "OK", [b"1"]
        def fetch(self, mid, parts): return "OK", [(b"1 (RFC822)", raw_msg)]
        def store(self, mid, cmd, fl): return "OK", [b"ok"]
        def logout(self): return "BYE", [b"bye"]

    monkeypatch.setattr(imaplib, "IMAP4_SSL", lambda *a, **k: FakeIMAP())
    monkeypatch.setenv("INBOX_USER", "compras@empresa.gt")
    monkeypatch.setenv("INBOX_PASS", "pwd")

    dest = tmp_path / "pendientes"
    settings = {"mail_inbox": {"activar": True, "imap_host": "imap.sim.local"}}
    archivos = download_from_mail(object(), None, None, dest, settings=settings)

    assert len(archivos) == 1
    assert archivos[0].name == f"{UUID_ESPERADO}.xml"
    meta_file = archivos[0].with_suffix(".xml.json")
    assert meta_file.exists()
    meta = json.loads(meta_file.read_text("utf-8"))
    assert "digest" in meta and meta["name"] == f"{UUID_ESPERADO}.xml"
