"""Pruebas del buscador histórico contable (RAG sobre facturas pasadas de Odoo)."""
import json
from types import SimpleNamespace

from src.agent import gemini
from src.agent.history import load_history, match_from_history, sync_history
from src.agent.store import database


def _fake_company(tmp_path, model: str = "gemini-2.5-flash", confidence: float = 0.85):
    return SimpleNamespace(
        code="EMPRESA",
        nit="120271397",
        url="https://demo.odoo.com",
        database="demo",
        company_id=1,
        folder=tmp_path / "empresa_demo",
        model=model,
        confidence=confidence,
        secret=lambda name: "fake-gemini-key",
    )


def _sample_history():
    return [
        {
            "line_id": 1001,
            "move_id": 501,
            "move_name": "BILL/2026/0010",
            "date": "2026-11-10",
            "vendor_nit": "56407734",
            "vendor_name": "TRANSPORTES RAPIDOS SA",
            "description": "Flete local zona 12",
            "product_id": 44,
            "product_name": "Servicio de Flete",
            "account_id": 214,
            "account_code": "5.2.01.14",
            "account_name": "Fletes y Acarreos",
        },
        {
            "line_id": 1002,
            "move_id": 502,
            "move_name": "BILL/2026/0015",
            "date": "2026-11-15",
            "vendor_nit": "56407734",
            "vendor_name": "TRANSPORTES RAPIDOS SA",
            "description": "Flete local zona 12",
            "product_id": 44,
            "product_name": "Servicio de Flete",
            "account_id": 214,
            "account_code": "5.2.01.14",
            "account_name": "Fletes y Acarreos",
        },
        {
            "line_id": 1003,
            "move_id": 503,
            "move_name": "BILL/2026/0020",
            "date": "2026-11-20",
            "vendor_nit": "98978802",
            "vendor_name": "MOLINO CENTRAL SA",
            "description": "Harina suave saco 50 libras",
            "product_id": 88,
            "product_name": "Harina Suave 50LB",
            "account_id": 102,
            "account_code": "5.1.01.02",
            "account_name": "Insumos de Producción",
        },
    ]


def test_sync_history_y_nivel1_exacto_sin_ia(tmp_path):
    comp = _fake_company(tmp_path, model="")
    fake_gw = SimpleNamespace(invoice_history=lambda limit=2000: _sample_history())

    with database(comp) as db:
        rows = sync_history(db, fake_gw)
        assert len(rows) == 3
        assert len(load_history(db)) == 3

        hit = match_from_history(
            comp, "5640773-4",
            {"description": "  FLETE  LOCAL ZONA 12 "},
            rows,
        )
        assert hit is not None
        assert hit["method"] == "historial_exacto"
        assert hit["account_id"] == 214
        assert hit["account_code"] == "5.2.01.14"
        assert hit["product_id"] == 44
        assert hit["confidence"] == 1.0


def test_nivel2_rag_con_gemini_elige_cuenta_de_factura_parecida(monkeypatch, tmp_path):
    comp = _fake_company(tmp_path, model="gemini-2.5-flash", confidence=0.85)
    fake_gw = SimpleNamespace(invoice_history=lambda limit=2000: _sample_history())

    def fake_request(key, path, payload=None):
        assert key == "fake-gemini-key"
        assert "gemini-2.5-flash:generateContent" in path
        return {
            "candidates": [{
                "finishReason": "STOP",
                "content": {
                    "parts": [{
                        "text": json.dumps({
                            "index": 0,
                            "confidence": 0.93,
                            "reason": "Mismo tipo de harina de producción",
                        })
                    }]
                },
            }]
        }

    monkeypatch.setattr(gemini, "request", fake_request)

    with database(comp) as db:
        rows = sync_history(db, fake_gw)
        # Proveedor distinto con descripción parecida ("Harina suave 50lb")
        hit = match_from_history(
            comp, "77777771",
            {"description": "Harina suave 50lb"},
            rows,
        )
        assert hit is not None
        assert hit["method"] == "historial_ia"
        assert hit["account_id"] == 102
        assert hit["account_code"] == "5.1.01.02"
        assert hit["product_id"] == 88
        assert hit["reference_move"] == "BILL/2026/0020"


def test_nivel2_baja_confianza_marca_para_revision_sin_asignar_cuenta(monkeypatch, tmp_path):
    comp = _fake_company(tmp_path, model="gemini-2.5-flash", confidence=0.85)
    fake_gw = SimpleNamespace(invoice_history=lambda limit=2000: _sample_history())

    def fake_low_conf(key, path, payload=None):
        return {
            "candidates": [{
                "finishReason": "STOP",
                "content": {
                    "parts": [{
                        "text": json.dumps({
                            "index": 0,
                            "confidence": 0.55,
                            "reason": "Coincidencia dudosa",
                        })
                    }]
                },
            }]
        }

    monkeypatch.setattr(gemini, "request", fake_low_conf)

    with database(comp) as db:
        rows = sync_history(db, fake_gw)
        hit = match_from_history(
            comp, "77777771",
            {"description": "Harina especial"},
            rows,
        )
        assert hit is not None
        assert hit["method"] == "historial_revisar"
        assert hit["account_id"] is None
        assert "55%" in hit["reason"]


def test_sin_historial_asigna_cuenta_provisional_costo_de_venta(tmp_path):
    comp = _fake_company(tmp_path, model="", confidence=0.85)
    fallback = {
        "account_id": 510,
        "account_code": "5.1.01.01",
        "account_name": "Costos de Ventas",
    }
    # Caso 1: historial completamente vacío
    hit1 = match_from_history(
        comp, "99999991", {"description": "Servicio nuevo nunca visto"},
        [], fallback_account=fallback,
    )
    assert hit1 is not None
    assert hit1["method"] == "provisional_costo_venta"
    assert hit1["provisional"] is True
    assert hit1["account_id"] == 510
    assert hit1["account_code"] == "5.1.01.01"

    # Caso 2: historial existe pero nada se parece a la línea
    hit2 = match_from_history(
        comp, "99999991", {"description": "Licencia software anual"},
        _sample_history(), fallback_account=fallback,
    )
    assert hit2 is not None
    assert hit2["method"] == "provisional_costo_venta"
    assert hit2["provisional"] is True
    assert hit2["account_id"] == 510
