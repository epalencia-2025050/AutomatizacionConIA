"""Pruebas del gestor multi-compañía de cuentas Odoo (3 validaciones + cola secuencial)."""
import json
import threading
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from src.agent.accounts import AccountManager, SequentialQueueRunner
from src.gui.app import make_handler


class MemorySecretStore:
    def __init__(self):
        self.data: dict[tuple[str, str], str] = {}

    def set(self, code: str, key: str, value: str) -> None:
        self.data[(code, key)] = value

    def get(self, code: str, key: str) -> str:
        return self.data.get((code, key), "")

    def has(self, code: str, key: str) -> bool:
        return bool(self.data.get((code, key)))

    def delete(self, code: str, key: str) -> None:
        self.data.pop((code, key), None)


def _req(url: str, method: str = "GET", payload: dict | None = None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def test_crud_cuentas_caso_a_secretos_no_en_yaml_y_3_validaciones(tmp_path):
    cfg = tmp_path / "empresas.yaml"
    secrets_store = MemorySecretStore()
    mgr = AccountManager(config_path=cfg, secret_store=secrets_store)

    # 2 compañías distintas en la MISMA instancia de Odoo (Caso A)
    mgr.save_account({
        "code": "EMP_A",
        "name": "Empresa Alfa SA",
        "nit": "12027139-7",
        "url": "https://despacho.odoo.com",
        "database": "despacho_prod",
        "company_id": 1,
        "ODOO_USER": "conta@despacho.com",
        "ODOO_KEY": "super-secret-api-key-1",
        "enabled": True,
    })
    mgr.save_account({
        "code": "EMP_B",
        "name": "Empresa Beta SA",
        "nit": "5640773-4",
        "url": "https://despacho.odoo.com",
        "database": "despacho_prod",
        "company_id": 2,
        "ODOO_USER": "conta@despacho.com",
        "ODOO_KEY": "super-secret-api-key-2",
        "enabled": True,
    })

    # Las claves NUNCA aparecen en empresas.yaml ni en list_accounts()
    yaml_text = cfg.read_text("utf-8")
    assert "super-secret-api-key" not in yaml_text
    cuentas = mgr.list_accounts()
    assert len(cuentas) == 2
    assert cuentas[0]["has_odoo_key"] is True
    assert "ODOO_KEY" not in cuentas[0]

    # Pausar EMP_B
    mgr.set_enabled("EMP_B", False)
    assert next(a for a in mgr.list_accounts() if a["code"] == "EMP_B")["enabled"] is False

    # Eliminación exige las 3 validaciones conscientes
    with pytest.raises(ValueError, match="Validación 1/3"):
        mgr.delete_account("EMP_B", confirm_step1=False, confirm_step2=True, confirm_code="EMP_B")
    with pytest.raises(ValueError, match="Validación 2/3"):
        mgr.delete_account("EMP_B", confirm_step1=True, confirm_step2=False, confirm_code="EMP_B")
    with pytest.raises(ValueError, match="Validación 3/3"):
        mgr.delete_account("EMP_B", confirm_step1=True, confirm_step2=True, confirm_code="OTRO")
    assert len(mgr.list_accounts()) == 2   # sigue intacta

    # Con las 3 validaciones completas -> se elimina cuenta y sus secretos
    out = mgr.delete_account("EMP_B", confirm_step1=True, confirm_step2=True, confirm_code="EMP_B")
    assert out["deleted"] is True
    assert [a["code"] for a in mgr.list_accounts()] == ["EMP_A"]
    assert not secrets_store.has("EMP_B", "ODOO_KEY")
    assert secrets_store.has("EMP_A", "ODOO_KEY")


def test_probar_conexion_odoo(tmp_path):
    mgr = AccountManager(config_path=tmp_path / "e.yaml", secret_store=MemorySecretStore())

    def fake_connect_ok(comp, discover=False, key=None, user=None):
        assert key == "api-ok"
        return SimpleNamespace(version=19, cid=7)

    ok = mgr.test_connection({
        "code": "EMP_X", "nit": "120271397", "url": "https://despacho.odoo.com",
        "database": "db1", "ODOO_USER": "u@d.com", "ODOO_KEY": "api-ok",
    }, connect=fake_connect_ok)
    assert ok["ok"] is True
    assert ok["company_id"] == 7

    def fake_connect_fail(comp, discover=False, key=None, user=None):
        raise PermissionError("bad key")

    fail = mgr.test_connection({
        "code": "EMP_X", "nit": "120271397", "url": "https://despacho.odoo.com",
        "database": "db1", "ODOO_USER": "u@d.com", "ODOO_KEY": "bad",
    }, connect=fake_connect_fail)
    assert fail["ok"] is False
    assert "rechazadas" in fail["error"]


def test_cola_secuencial_aisla_fallos_y_continua_hasta_el_final(tmp_path):
    mgr = AccountManager(config_path=tmp_path / "e.yaml", secret_store=MemorySecretStore())
    for i, (code, nit, enabled) in enumerate([
        ("EMP_1", "120271397", True),
        ("EMP_2", "56407734", True),
        ("EMP_PAUSADA", "98978802", False),
        ("EMP_3", "7378106", True),
    ], start=1):
        mgr.save_account({
            "code": code, "name": f"Nombre {code}", "nit": nit,
            "url": "https://despacho.odoo.com", "database": "db1",
            "company_id": i, "enabled": enabled,
        })

    ejecutadas = []

    def fake_executor(comp, mode="sync", start=None, end=None, role="OPERATOR"):
        ejecutadas.append(comp.code)
        if comp.code == "EMP_2":
            raise RuntimeError("API Key expirada en EMP_2")
        return {"processed": 10, "drafts": 10}

    runner = SequentialQueueRunner(mgr, executor=fake_executor)
    res = runner.run_all(mode="sync")

    # EMP_PAUSADA se omitió; EMP_2 falló pero EMP_3 SÍ se ejecutó
    assert ejecutadas == ["EMP_1", "EMP_2", "EMP_3"]
    assert res["running"] is False
    assert res["total"] == 3
    assert res["exitosas"] == 2
    assert res["errores"] == 1
    assert res["resultados"][1]["code"] == "EMP_2"
    assert res["resultados"][1]["status"] == "error"
    assert res["resultados"][2]["status"] == "ok"


def test_api_http_accounts_y_eliminacion_3_pasos(tmp_path):
    mgr = AccountManager(config_path=tmp_path / "e.yaml", secret_store=MemorySecretStore())
    runner = SequentialQueueRunner(mgr, executor=lambda c, **k: {"ok": True})
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(None, mgr, runner))
    port = server.server_port
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    try:
        st, out = _req(f"{base}/api/accounts", "POST", {
            "action": "save", "code": "CLI_01", "name": "Cliente Uno",
            "nit": "120271397", "url": "https://despacho.odoo.com",
            "database": "db1", "company_id": 1, "ODOO_KEY": "k1",
        })
        assert st == 200 and out["code"] == "CLI_01"

        st, lst = _req(f"{base}/api/accounts")
        assert st == 200 and len(lst["accounts"]) == 1

        # Intento sin completar validación 3 -> 400
        st, err = _req(f"{base}/api/accounts", "POST", {
            "action": "delete", "code": "CLI_01",
            "confirm_step1": True, "confirm_step2": True, "confirm_code": "WRONG",
        })
        assert st == 400 and "Validación 3/3" in err["error"]

        # Intento con las 3 validaciones -> 200
        st, ok = _req(f"{base}/api/accounts", "POST", {
            "action": "delete", "code": "CLI_01",
            "confirm_step1": True, "confirm_step2": True, "confirm_code": "CLI_01",
        })
        assert st == 200 and ok["deleted"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_conexion_maestra_e_importacion_companias(tmp_path):
    store = MemorySecretStore()
    mgr = AccountManager(config_path=tmp_path / "empresas.yaml", secret_store=store)

    m = mgr.save_master({
        "url": "https://firma-maestra.odoo.com",
        "database": "firma_prod",
        "ODOO_USER": "admin@firma.gt",
        "ODOO_KEY": "MASTER_SECRET_KEY",
    })
    assert m["configured"] is True
    assert m["has_key"] is True
    assert "MASTER_SECRET_KEY" not in (tmp_path / "odoo_master.yaml").read_text("utf-8")

    # 1. Crear una empresa heredando conexión maestra (sin repetir URL/BD/Key)
    mgr.save_account({
        "code": "MANUAL_1",
        "name": "Manual S.A.",
        "nit": "120271397",
        "company_id": 1,
        "use_master": True,
    })
    assert store.get("MANUAL_1", "ODOO_KEY") == "MASTER_SECRET_KEY"

    # 2. Importar compañías desde Odoo maestro (incluye 1 existente, 2 nuevas, 1 sin NIT)
    fake_remote = lambda url, db, key, user="": [
        {"id": 1, "name": "Manual S.A.", "vat": "12027139-7"},
        {"id": 2, "name": "Comercial Norte, S.A.", "vat": "GT5640773-4"},
        {"id": 3, "name": "Servicios Sur, S.A.", "vat": "98765432"},
        {"id": 4, "name": "Empresa Sin NIT", "vat": ""},
    ]
    res = mgr.import_from_master(list_companies_fn=fake_remote)
    assert res["ok"] is True
    assert res["imported_count"] == 2
    assert res["existing_count"] == 1
    assert res["no_nit_count"] == 1
    assert len(mgr.list_accounts()) == 3
    # Todas heredaron la API Key maestra cifrada
    for acc in mgr.list_accounts():
        assert acc["url"] == "https://firma-maestra.odoo.com"
        assert acc["has_odoo_key"] is True
