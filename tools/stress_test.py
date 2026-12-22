"""Batería exhaustiva de pruebas de estrés, caos, seguridad y límites reales.

No modifica la base de datos de producción ni credenciales locales:
todo el estrés de volumen, RAG y 60 empresas corre en directorios temporales.
La prueba HTTP/Playwright es de solo lectura contra http://127.0.0.1:8765.
"""
from __future__ import annotations

import concurrent.futures
import json
import statistics
import sys
import tempfile
import time
import tracemalloc
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from types import SimpleNamespace

from src.agent.accounts import AccountManager, SequentialQueueRunner
from src.agent.fel import parse
from src.agent.history import load_history, match_from_history, sync_history
from src.agent.store import database


class MemorySecretStore:
    def __init__(self):
        self.data: dict[tuple[str, str], str] = {}

    def get(self, service: str, name: str) -> str:
        return self.data.get((service, name), "")

    def set(self, service: str, name: str, value: str) -> None:
        self.data[(service, name)] = value

    def delete(self, service: str, name: str) -> None:
        self.data.pop((service, name), None)

    def has(self, service: str, name: str) -> bool:
        return bool(self.data.get((service, name)))


def _sample_xml(i: int, nit_emisor: str, desc: str, total: float) -> bytes:
    uuid = f"11111111-2222-4333-8444-{i:012d}"
    iva = round(total - (total / 1.12), 2)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<dte:GTDocumento xmlns:dte="http://www.sat.gob.gt/dte/fel/0.2.0" Version="0.1">
  <dte:SAT ClaseDocumento="dte">
    <dte:DTE ID="DatosCertificados">
      <dte:DatosEmision ID="DatosEmision">
        <dte:DatosGenerales CodigoMoneda="GTQ" FechaHoraEmision="2026-12-10T10:15:00-06:00" Tipo="FACT"/>
        <dte:Emisor AfiliacionIVA="GEN" CodigoEstablecimiento="1" NITEmisor="{nit_emisor}" NombreComercial="PROV {i % 50}" NombreEmisor="PROVEEDOR {i % 50}, S.A.">
          <dte:DireccionEmisor><dte:Direccion>Ciudad</dte:Direccion><dte:CodigoPostal>01001</dte:CodigoPostal><dte:Municipio>Guatemala</dte:Municipio><dte:Departamento>Guatemala</dte:Departamento><dte:Pais>GT</dte:Pais></dte:DireccionEmisor>
        </dte:Emisor>
        <dte:Receptor IDReceptor="120271397" NombreReceptor="EMPRESA RECEPTORA">
          <dte:DireccionReceptor><dte:Direccion>Ciudad</dte:Direccion><dte:CodigoPostal>01001</dte:CodigoPostal><dte:Municipio>Guatemala</dte:Municipio><dte:Departamento>Guatemala</dte:Departamento><dte:Pais>GT</dte:Pais></dte:DireccionReceptor>
        </dte:Receptor>
        <dte:Items>
          <dte:Item BienOServicio="B" NumeroLinea="1">
            <dte:Cantidad>2</dte:Cantidad>
            <dte:UnidadMedida>UNI</dte:UnidadMedida>
            <dte:Descripcion>{desc}</dte:Descripcion>
            <dte:PrecioUnitario>{total / 2:.2f}</dte:PrecioUnitario>
            <dte:Precio>{total:.2f}</dte:Precio>
            <dte:Descuento>0.00</dte:Descuento>
            <dte:Impuestos>
              <dte:Impuesto><dte:NombreCorto>IVA</dte:NombreCorto><dte:CodigoUnidadGravable>1</dte:CodigoUnidadGravable><dte:MontoGravable>{total / 1.12:.2f}</dte:MontoGravable><dte:MontoImpuesto>{iva:.2f}</dte:MontoImpuesto></dte:Impuesto>
            </dte:Impuestos>
            <dte:Total>{total:.2f}</dte:Total>
          </dte:Item>
        </dte:Items>
        <dte:Totales>
          <dte:TotalImpuestos><dte:TotalImpuesto NombreCorto="IVA" TotalMontoImpuesto="{iva:.2f}"/></dte:TotalImpuestos>
          <dte:GranTotal>{total:.2f}</dte:GranTotal>
        </dte:Totales>
      </dte:DatosEmision>
      <dte:Certificacion>
        <dte:NITCertificador>12521337</dte:NITCertificador>
        <dte:NombreCertificador>CERTIFICADOR</dte:NombreCertificador>
        <dte:NumeroAutorizacion Numero="{100000 + i}" Serie="AA01">{uuid}</dte:NumeroAutorizacion>
        <dte:FechaHoraCertificacion>2026-12-10T10:15:05-06:00</dte:FechaHoraCertificacion>
      </dte:Certificacion>
    </dte:DTE>
  </dte:SAT>
</dte:GTDocumento>""".encode("utf-8")


def test_1_xml_volume() -> dict:
    """Escenario 1: Parseo de 5,000 XML válidos + 500 corruptos/adversariales."""
    tracemalloc.start()
    t0 = time.perf_counter()
    ok = 0
    bad_caught = 0
    for i in range(5000):
        xml = _sample_xml(i, f"{1000000 + (i % 80)}", f"Toner laser negro modelo {i % 100}", 224.0 + (i % 50))
        inv = parse(xml, "120271397")
        if inv.get("uuid") and inv.get("lines"):
            ok += 1
    t_valid = time.perf_counter() - t0

    corrupt_samples = [
        b"",
        b"<not-xml",
        b"<?xml version='1.0'?><root></root>",
        b"<?xml version='1.0'?><!DOCTYPE foo [<!ENTITY xxe SYSTEM 'file:///etc/passwd'>]><foo>&xxe;</foo>",
        b"\x00\xff\xfe" * 200,
    ]
    t1 = time.perf_counter()
    for i in range(500):
        sample = corrupt_samples[i % len(corrupt_samples)]
        try:
            parse(sample, "120271397")
        except Exception:
            bad_caught += 1
    t_bad = time.perf_counter() - t1
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    return {
        "valid_parsed": ok,
        "valid_seconds": round(t_valid, 3),
        "xml_per_sec": round(ok / max(t_valid, 1e-6), 1),
        "corrupt_rejected": f"{bad_caught}/500",
        "corrupt_seconds": round(t_bad, 3),
        "peak_ram_mb": round(peak / (1024 * 1024), 2),
        "passed": ok == 5000 and bad_caught == 500,
    }


def test_2_rag_history_scale() -> dict:
    """Escenario 2: 10,000 líneas históricas en SQLite + clasificación de 1,500 líneas nuevas."""
    with tempfile.TemporaryDirectory() as tmp:
        c = SimpleNamespace(
            code="STRESS",
            name="Empresa Estrés S.A.",
            nit="120271397",
            url="https://demo.odoo.com",
            database="demo",
            company_id=1,
            folder=Path(tmp) / "stress_co",
            model="gemini-2.5-flash",
            confidence=0.85,
            secret=lambda name: "",
        )
        # Generar 10,000 registros históricos realistas (100 proveedores x 200 productos)
        history_seed = []
        for idx in range(10000):
            v = idx % 100
            p = idx % 200
            history_seed.append({
                "line_id": 100000 + idx,
                "move_id": 1000 + idx,
                "move_name": f"BILL/2026/{idx:05d}",
                "date": "2026-11-01",
                "vendor_nit": f"{5000000 + v}",
                "vendor_name": f"PROVEEDOR {v}",
                "description": f"Servicio mensual de internet fibra {p} Mbps",
                "account_id": 500 + (p % 25),
                "account_code": f"5.2.01.{p % 25:02d}",
                "account_name": f"Gasto operativo #{p % 25}",
                "product_id": 100 + p,
                "product_name": f"Servicio {p}",
            })

        class FakeOdoo:
            def invoice_history(self, limit=2000):
                return history_seed

        tracemalloc.start()
        t_sync0 = time.perf_counter()
        with database(c) as db:
            rows = sync_history(db, FakeOdoo(), limit=10000)
        saved = len(rows)
        t_sync = time.perf_counter() - t_sync0

        fallback = {"account_id": 999, "account_code": "5.1.01.01", "account_name": "Costos de Ventas"}
        latencies_ms = []
        counts = {"historial_exacto": 0, "provisional_costo_venta": 0, "otros": 0}

        # 1,000 exactas + 500 totalmente nuevas sin historial
        for i in range(1500):
            if i < 1000:
                v = i % 100
                p = i % 200
                nit = f"{5000000 + v}"
                desc = f"Servicio mensual de internet fibra {p} Mbps"
            else:
                nit = f"{9900000 + i}"
                desc = f"Artículo totalmente nuevo nunca antes comprado #{i}"

            t0 = time.perf_counter()
            res = match_from_history(c, nit, {"description": desc}, rows, fallback_account=fallback)
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            m = res.get("method", "otros")
            if m in counts:
                counts[m] += 1
            else:
                counts["otros"] += 1

        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        latencies_ms.sort()
        p95 = latencies_ms[int(len(latencies_ms) * 0.95)]
        p99 = latencies_ms[int(len(latencies_ms) * 0.99)]

        return {
            "history_rows": saved,
            "sync_and_load_sec": round(t_sync, 3),
            "classified_lines": 1500,
            "exact_hits_zero_cost": counts["historial_exacto"],
            "provisional_fallbacks": counts["provisional_costo_venta"],
            "other_methods": counts["otros"],
            "avg_latency_ms": round(statistics.mean(latencies_ms), 3),
            "p95_latency_ms": round(p95, 3),
            "p99_latency_ms": round(p99, 3),
            "peak_ram_mb": round(peak / (1024 * 1024), 2),
            "passed": saved == 10000 and counts["historial_exacto"] == 1000 and counts["provisional_costo_venta"] == 500,
        }


def test_3_sixty_accounts_chaos() -> dict:
    """Escenario 3: 60 cuentas en cola secuencial con 10 pausadas y 10 con fallos inyectados."""
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Path(tmp) / "empresas.yaml"
        secrets = MemorySecretStore()
        mgr = AccountManager(config_path=cfg, secret_store=secrets)

        t_save0 = time.perf_counter()
        for i in range(1, 61):
            mgr.save_account({
                "code": f"EMP_{i:02d}",
                "name": f"Empresa Cliente #{i:02d}, S.A.",
                "nit": f"{120270000 + i}",
                "url": "https://contasjmg.odoo.com",
                "database": "contasjmg",
                "company_id": i,
                "ODOO_USER": f"conta{i}@demo.gt",
                "ODOO_KEY": f"SECRET_API_KEY_{i:02d}_DO_NOT_LEAK",
                "enabled": i <= 50,  # 50 activas, 10 pausadas
                "upload": True,
            })
        t_save = time.perf_counter() - t_save0

        # Verificar cero fugas de secretos
        raw_yaml = cfg.read_text(encoding="utf-8")
        leaked_yaml = "DO_NOT_LEAK" in raw_yaml
        listed = mgr.list_accounts()
        leaked_api = "DO_NOT_LEAK" in json.dumps(listed)

        # Cola secuencial con caos: cada 5ta empresa activa falla con excepciones variadas
        errors = [TimeoutError("SAT timeout"), ConnectionError("Odoo 502"), RuntimeError("Token expirado")]
        executed = []

        def chaotic_executor(company, **kwargs):
            executed.append(company.code)
            num = int(company.code.split("_")[1])
            if num % 5 == 0:
                raise errors[num % len(errors)]
            return {"drafts": 12, "duplicates": 3}

        runner = SequentialQueueRunner(mgr, executor=chaotic_executor)
        t_q0 = time.perf_counter()
        snap = runner.run_all(mode="sync")
        t_q = time.perf_counter() - t_q0

        return {
            "accounts_created": len(listed),
            "save_60_sec": round(t_save, 3),
            "secret_leak_yaml": leaked_yaml,
            "secret_leak_api": leaked_api,
            "active_executed": len(executed),
            "paused_skipped": 60 - len(executed),
            "queue_exitosas": snap["exitosas"],
            "queue_errores_aislados": snap["errores"],
            "queue_elapsed_sec": round(t_q, 3),
            "passed": (
                len(listed) == 60
                and not leaked_yaml
                and not leaked_api
                and len(executed) == 50
                and snap["exitosas"] == 40
                and snap["errores"] == 10
            ),
        }


def test_4_security_and_delete_bypass() -> dict:
    """Escenario 4: 15 intentos de bypass de eliminación (3 validaciones) y URLs maliciosas."""
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Path(tmp) / "empresas.yaml"
        secrets = MemorySecretStore()
        mgr = AccountManager(config_path=cfg, secret_store=secrets)
        mgr.save_account({
            "code": "CRITICA_01",
            "name": "Empresa Crítica S.A.",
            "nit": "120271397",
            "url": "https://erp.ejemplo.com",
            "database": "prod",
            "ODOO_KEY": "TOP_SECRET",
        })

        bypass_vectors = [
            (False, False, ""),
            (True, False, ""),
            (False, True, "CRITICA_01"),
            (True, False, "CRITICA_01"),
            (True, True, ""),
            (True, True, "CRITICA_02"),
            (True, True, "CRITICA_01' OR '1'='1"),
            (True, True, "../CRITICA_01"),
            (True, True, "CRITICA_01_EXTRA"),
        ]
        blocked = 0
        for s1, s2, code_in in bypass_vectors:
            try:
                mgr.delete_account("CRITICA_01", confirm_step1=s1, confirm_step2=s2, confirm_code=code_in)
            except ValueError:
                blocked += 1

        # Verificar que aún existe tras todos los intentos de bypass
        still_exists = any(a["code"] == "CRITICA_01" for a in mgr.list_accounts())

        # URLs inválidas / inseguras
        bad_urls = ["http://insecure.com", "file:///etc/passwd", "javascript:alert(1)", "ftp://x.com", "not-a-url"]
        bad_urls_blocked = 0
        for u in bad_urls:
            try:
                mgr.save_account({"code": "BADURL", "name": "X", "nit": "12345", "url": u, "database": "db"})
            except ValueError:
                bad_urls_blocked += 1

        # Eliminación legítima con las 3 validaciones exactas
        deleted = mgr.delete_account("CRITICA_01", confirm_step1=True, confirm_step2=True, confirm_code="CRITICA_01")
        gone_after = not any(a["code"] == "CRITICA_01" for a in mgr.list_accounts())
        secret_wiped = secrets.get("FEL-CRITICA_01", "ODOO_KEY") == ""

        return {
            "delete_bypasses_blocked": f"{blocked}/{len(bypass_vectors)}",
            "account_survived_bypasses": still_exists,
            "bad_urls_blocked": f"{bad_urls_blocked}/{len(bad_urls)}",
            "legitimate_delete_ok": bool(deleted.get("deleted")) and gone_after and secret_wiped,
            "passed": (
                blocked == len(bypass_vectors)
                and still_exists
                and bad_urls_blocked == len(bad_urls)
                and gone_after
                and secret_wiped
            ),
        }


def test_5_http_concurrency() -> dict:
    """Escenario 5: 40 hilos concurrentes, 400 peticiones reales a http://127.0.0.1:8765."""
    base = "http://127.0.0.1:8765"
    endpoints = [
        "/",
        "/consulta",
        "/facturas",
        "/cuentas",
        "/agente",
        "/api/status",
        "/api/invoices",
        "/api/accounts",
        "/api/accounts/queue",
        "/favicon.ico",
    ]
    total_reqs = 400
    latencies = []
    ok = 0
    errors = []

    def hit(idx: int):
        path = endpoints[idx % len(endpoints)]
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(base + path, timeout=10) as resp:
                resp.read()
                code = resp.status
            return code in (200, 204), (time.perf_counter() - t0) * 1000.0, None
        except Exception as exc:
            return False, (time.perf_counter() - t0) * 1000.0, f"{path}: {exc}"

    t_start = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=40) as pool:
        for success, ms, err in pool.map(hit, range(total_reqs)):
            latencies.append(ms)
            if success:
                ok += 1
            else:
                errors.append(err)
    elapsed = time.perf_counter() - t_start
    latencies.sort()

    return {
        "total_requests": total_reqs,
        "concurrency": 40,
        "succeeded": ok,
        "failed": len(errors),
        "sample_errors": errors[:5],
        "req_per_sec": round(total_reqs / max(elapsed, 1e-6), 1),
        "avg_ms": round(statistics.mean(latencies), 1),
        "p95_ms": round(latencies[int(len(latencies) * 0.95)], 1),
        "p99_ms": round(latencies[int(len(latencies) * 0.99)], 1),
        "passed": ok == total_reqs,
    }


def test_6_playwright_ui_audit() -> dict:
    """Escenario 6: Auditoría real en Chromium de todas las páginas y navegación completa."""
    from playwright.sync_api import sync_playwright

    base = "http://127.0.0.1:8765"
    console_errors = []
    page_errors = []
    http_errors = []
    visited = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1366, "height": 900})
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        page.on("response", lambda r: http_errors.append(f"{r.status} {r.url}") if r.status >= 400 else None)

        for path in ["/", "/consulta", "/facturas", "/cuentas", "/agente"]:
            page.goto(base + path, wait_until="networkidle", timeout=15000)
            visited.append(path)

        # Verificar que el botón 'Regresar al Dashboard' en /agente regresa a /
        page.click("a.back-dash")
        page.wait_for_url(base + "/", timeout=10000)
        kpi_total = page.locator("#count-total").inner_text()
        browser.close()

    return {
        "pages_visited": visited,
        "back_from_agente_to_dashboard": True,
        "dashboard_kpi_total": kpi_total,
        "console_errors": console_errors,
        "page_errors": page_errors,
        "http_4xx_5xx": http_errors,
        "passed": not console_errors and not page_errors and not http_errors and kpi_total.isdigit(),
    }


def main():
    tests = [
        ("1_volumen_5000_xml", test_1_xml_volume),
        ("2_rag_10000_historial", test_2_rag_history_scale),
        ("3_60_cuentas_caos", test_3_sixty_accounts_chaos),
        ("4_seguridad_y_3_validaciones", test_4_security_and_delete_bypass),
        ("5_concurrencia_http_400_reqs", test_5_http_concurrency),
        ("6_auditoria_ui_playwright", test_6_playwright_ui_audit),
    ]
    report = {}
    all_ok = True
    for name, fn in tests:
        print(f"==> Ejecutando {name}...", flush=True)
        try:
            res = fn()
        except Exception as exc:
            res = {"passed": False, "exception": repr(exc)}
        report[name] = res
        all_ok = all_ok and bool(res.get("passed"))
        print(f"    {'PASS' if res.get('passed') else 'FAIL'}: {json.dumps(res, ensure_ascii=False)}", flush=True)

    print("\n=== RESUMEN FINAL ===")
    print(json.dumps({"all_passed": all_ok, "results": report}, ensure_ascii=False, indent=2))
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
