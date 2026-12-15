"""Pruebas de Fase 4: múltiples líneas con cuenta contable, impuestos FEL y lotes Odoo."""
import xmlrpc.client as rpc
import pytest

from src.destination.module import ResultadoEnvio
from src.destination.odoo_xmlrpc import OdooXmlrpcModule


class FakeOdooBatchServer:
    """Emula Odoo XML-RPC con soporte de account.account, batch create y fallos."""

    def __init__(self, fail_batch: bool = False):
        self.fail_batch = fail_batch
        self.moves: list[dict] = []
        self.attachments: list[dict] = []
        self.create_calls = 0
        self.accounts = [
            {"id": 101, "code": "5.1.01.02"},
            {"id": 102, "code": "5.2.01.03"},
            {"id": 103, "code": "5.2.01.05"},
        ]
        self.partners = [{"id": 50, "name": "PROVEEDOR SA", "vat": "56407734"}]

    def version(self):
        return {"server_serie": "19.3"}

    def authenticate(self, db, user, password, ua):
        return 1

    def execute_kw(self, db, uid, password, model, method, args, kwargs=None):
        args = args or []
        if model == "res.partner" and method == "search_read":
            return self.partners
        if model == "account.account" and method == "search_read":
            dom = args[0] if args else []
            if dom and len(dom[0]) == 3 and dom[0][0] == "code":
                code = dom[0][2]
                return [a for a in self.accounts if a["code"] == code]
            return self.accounts
        if model == "account.move":
            if method == "search":
                dom = args[0]
                uuid = next(f[2] for f in dom if f[0] == "ref")
                return [i + 1 for i, m in enumerate(self.moves) if m["ref"] == uuid]
            if method == "search_read":
                return [{"ref": m["ref"]} for m in self.moves]
            if method == "create":
                self.create_calls += 1
                payload = args[0]
                if isinstance(payload, list):
                    if self.fail_batch:
                        raise rpc.Fault(1, "Fallo simulado de lote")
                    ids = []
                    for vals in payload:
                        self.moves.append(vals)
                        ids.append(len(self.moves))
                    return ids
                self.moves.append(payload)
                return len(self.moves)
        if model == "ir.attachment" and method == "create":
            self.attachments.append(args[0])
            return len(self.attachments)
        raise rpc.Fault(1, f"No soportado: {model}.{method}")


def _make_module(monkeypatch, server: FakeOdooBatchServer, extra_cfg: dict | None = None):
    cfg = {
        "db": "simdb",
        "crear_partner": True,
        "publicar": False,
        "solo_xml": True,
        "tax_iva_id": 12,
        "precio_incluye_iva": False,
        **(extra_cfg or {}),
    }
    mod = OdooXmlrpcModule({
        "destination": {"habilitado": True, "url": "https://sim.odoo.com", "xmlrpc": cfg}
    })
    monkeypatch.setattr(rpc, "ServerProxy", lambda url, allow_none=None: server)
    monkeypatch.setenv("DEST_USER", "contabilidad@sim.com")
    monkeypatch.setenv("DEST_PASSWORD", "api-key-test")
    mod.login()
    return mod


def test_envio_multiple_lineas_cuentas_iva_e_idp(monkeypatch, tmp_path):
    server = FakeOdooBatchServer()
    mod = _make_module(monkeypatch, server)
    xml = tmp_path / "f1.xml"
    xml.write_bytes(b"<GTDocumento/>")
    pdf = tmp_path / "f1.pdf"
    pdf.write_bytes(b"%PDF")

    factura = {
        "uuid": "11111111-2222-3333-4444-555555555555",
        "tipo_documento": "FACT",
        "nit_emisor": "5640773-4",
        "nombre_emisor": "PROVEEDOR SA",
        "fecha_emision": "2026-11-10T08:00:00-06:00",
        "total": 450.0,
        "items": [
            {
                "numero_linea": 1,
                "descripcion": "Gasolina Súper 95",
                "cantidad": 10.0,
                "total": 350.0,
                "monto_gravable_iva": 270.535714,
                "monto_iva": 32.464286,
                "codigo_iva": "1",
                "otros_impuestos": 47.0,
                "cuenta_odoo_code": "5.2.01.05",
            },
            {
                "numero_linea": 2,
                "descripcion": "Resma Papel Carta",
                "cantidad": 2.0,
                "total": 100.0,
                "monto_gravable_iva": 89.285714,
                "monto_iva": 10.714286,
                "codigo_iva": "1",
                "otros_impuestos": 0.0,
                "cuenta_odoo_code": "5.2.01.03",
            },
        ],
    }

    res = mod.enviar(factura, xml_path=xml, pdf_path=pdf)
    assert res == ResultadoEnvio.SUBIDA
    assert len(server.moves) == 1
    move = server.moves[0]
    assert move["move_type"] == "in_invoice"

    # 3 líneas: Gasolina base + línea IDP exenta + Resma Papel Carta
    lineas = [l[2] for l in move["invoice_line_ids"]]
    assert len(lineas) == 3

    assert lineas[0]["account_id"] == 103
    assert lineas[0]["tax_ids"] == [(6, 0, [12])]
    assert lineas[0]["price_unit"] == pytest.approx(27.053571, rel=1e-4)

    assert "IDP" in lineas[1]["name"]
    assert lineas[1]["account_id"] == 103
    assert lineas[1]["tax_ids"] == [(6, 0, [])]
    assert lineas[1]["price_unit"] == pytest.approx(47.0)

    assert lineas[2]["account_id"] == 102
    assert lineas[2]["tax_ids"] == [(6, 0, [12])]
    assert lineas[2]["price_unit"] == pytest.approx(44.642857, rel=1e-4)

    # solo_xml=True => solo adjuntó el XML, omitió el PDF
    assert len(server.attachments) == 1
    assert server.attachments[0]["name"] == "f1.xml"


def test_ncre_va_como_in_refund_y_fpeq_sin_iva(monkeypatch):
    server = FakeOdooBatchServer()
    mod = _make_module(monkeypatch, server)

    ncre = {
        "uuid": "AAAAAAAA-1111-2222-3333-BBBBBBBBBBBB",
        "tipo_documento": "NCRE",
        "nit_emisor": "56407734",
        "nombre_emisor": "PROVEEDOR SA",
        "total": 112.0,
        "items": [{
            "numero_linea": 1, "descripcion": "Devolución insumo",
            "cantidad": 1.0, "total": 112.0, "monto_gravable_iva": 100.0,
            "monto_iva": 12.0, "codigo_iva": "1", "otros_impuestos": 0.0,
            "cuenta_odoo_code": "5.1.01.02",
        }],
    }
    fpeq = {
        "uuid": "CCCCCCCC-1111-2222-3333-DDDDDDDDDDDD",
        "tipo_documento": "FPEQ",
        "nit_emisor": "56407734",
        "nombre_emisor": "PROVEEDOR SA",
        "total": 250.0,
        "items": [{
            "numero_linea": 1, "descripcion": "Servicio técnico",
            "cantidad": 1.0, "total": 250.0, "monto_gravable_iva": 0.0,
            "monto_iva": 0.0, "codigo_iva": "", "otros_impuestos": 0.0,
            "cuenta_odoo_code": "5.2.01.03",
        }],
    }

    assert mod.enviar(ncre) == ResultadoEnvio.SUBIDA
    assert mod.enviar(fpeq) == ResultadoEnvio.SUBIDA

    assert server.moves[0]["move_type"] == "in_refund"
    assert server.moves[1]["move_type"] == "in_invoice"
    assert server.moves[1]["invoice_line_ids"][0][2]["tax_ids"] == [(6, 0, [])]


def test_enviar_lote_en_una_llamada_y_fallback_si_falla(monkeypatch):
    # Caso 1: lote exitoso en 1 sola llamada create()
    server_ok = FakeOdooBatchServer()
    mod_ok = _make_module(monkeypatch, server_ok)
    lote = [
        {"uuid": f"00000000-0000-0000-0000-00000000000{i}",
         "nit_emisor": "56407734", "nombre_emisor": "PROVEEDOR SA",
         "total": 100.0, "numero_documento": str(i)}
        for i in range(1, 6)
    ]
    res = mod_ok.enviar_lote(lote, tamano_lote=50)
    assert all(v == ResultadoEnvio.SUBIDA for v in res.values())
    assert len(server_ok.moves) == 5
    assert server_ok.create_calls == 1

    # Caso 2: si el lote falla, cae a 1 a 1 automáticamente sin perder facturas
    server_fb = FakeOdooBatchServer(fail_batch=True)
    mod_fb = _make_module(monkeypatch, server_fb)
    res_fb = mod_fb.enviar_lote(lote[:2], tamano_lote=50)
    assert all(v == ResultadoEnvio.SUBIDA for v in res_fb.values())
    assert len(server_fb.moves) == 2
