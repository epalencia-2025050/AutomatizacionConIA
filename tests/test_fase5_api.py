"""Pruebas de Fase 5: integración en Orchestrator y API JSON de revisión/chatbot."""
import json
import threading
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen

from src.database.repository import Repository
from src.gui.app import Dashboard, make_handler
from src.processing.models import FacturaDTE, ItemDTE


def _req(url: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = Request(url, data=data, headers=headers, method=method)
    with urlopen(req, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def test_api_categorias_revision_y_resumen(monkeypatch, tmp_path):
    db_path = tmp_path / "f5.db"
    repo = Repository(db_path)

    # Insertar factura con 1 ítem pendiente de revisión
    factura = FacturaDTE(
        xml_path=str(tmp_path / "f.xml"),
        uuid="11111111-2222-3333-4444-555555555555",
        tipo_documento="FACT",
        fecha_emision="2026-11-10T08:00:00-06:00",
        nit_emisor="56407734",
        nombre_emisor="PROVEEDOR PRUEBA SA",
        total=150.0,
        iva=16.07,
        num_items=1,
        items=[ItemDTE(
            numero_linea=1,
            bien_o_servicio="B",
            cantidad=1.0,
            descripcion="Producto Ambiguo",
            precio_unitario=150.0,
            precio=150.0,
            total=150.0,
            codigo_iva="1",
            monto_gravable_iva=133.93,
            monto_iva=16.07,
        )],
    )
    repo.insertar(factura, estado="VALIDADA")
    item_id = repo.items_por_uuid(factura.uuid)[0]["id"]
    repo.asignar_clasificacion_item(
        item_id, None, confianza=0.40, origen="PENDIENTE_IA",
        estado="REVISION_MANUAL", motivo="Descripción ambigua",
    )
    repo.close()

    # Levantar servidor Dashboard apuntando a la BD temporal
    dashboard = Dashboard()
    monkeypatch.setattr(type(dashboard.orchestrator), "db_path", property(lambda self: db_path))

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(dashboard))
    port = server.server_port
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    try:
        # 1. Crear categoría vía POST /api/categorias
        st, out = _req(f"{base}/api/categorias", "POST", {
            "codigo": "INSUMOS",
            "nombre": "Insumos de Producción",
            "cuenta_odoo_code": "5.1.01.02",
        })
        assert st == 200
        cat_id = out["id"]

        # 2. Consultar resumen para dashboard / chatbot
        st, resumen = _req(f"{base}/api/resumen")
        assert st == 200
        assert resumen["items_pendientes_revision"] == 1
        assert resumen["categorias_activas"] == 1
        assert resumen["facturas_por_estado"]["VALIDADA"] == 1

        # 3. Consultar cola de revisión
        st, rev = _req(f"{base}/api/revision")
        assert st == 200
        assert len(rev["items"]) == 1
        assert rev["items"][0]["id"] == item_id

        # 4. Aprobar ítem y verificar que entrena la regla en BD
        st, appr = _req(f"{base}/api/revision/aprobar", "POST", {
            "item_id": item_id,
            "categoria_id": cat_id,
            "guardar_regla": True,
        })
        assert st == 200

        st, resumen2 = _req(f"{base}/api/resumen")
        assert resumen2["items_pendientes_revision"] == 0

        repo_check = Repository(db_path)
        regla = repo_check.buscar_regla("56407734", "Producto Ambiguo")
        assert regla is not None
        assert regla["categoria_id"] == cat_id
        repo_check.close()
    finally:
        server.shutdown()
        server.server_close()
