"""Integración local real con Chromium, HTTP y SQLite. No contacta servicios externos."""
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from secrets import token_urlsafe
import pytest
from playwright.sync_api import sync_playwright
from src.agent import company
from src.gui import app


def test_delayed_sat_form_and_received_option():
    from src.sat.invoice_search import InvoiceSearch
    import yaml
    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).exists():
            pytest.skip("Instalar Chromium")
        browser = pw.chromium.launch()
        try:
            page = browser.new_page()
            page.set_content("""<span hidden>Consulta de DTE</span>
            <script>setTimeout(()=>{
                const frame=document.createElement('iframe')
                frame.srcdoc=`<mat-select name="tipoOperacion" style="display:block"
                onclick="setTimeout(()=>document.querySelector('mat-option').hidden=false,400)">Emitidos</mat-select>
                <mat-option hidden onclick="document.querySelector('mat-select').innerText='Recibidos';this.hidden=true">Recibidos</mat-option>
                <input name="fechaEmisionIni"><input name="fechaEmisionFinal">
                <button type="submit" onclick="this.textContent='Listo'">Buscar</button>`
                document.body.append(frame)
            },2300)</script>""")
            settings={"sat":{"private":True,"timeouts":{"default_ms":3500}}}
            search=InvoiceSearch(page,settings,yaml.safe_load(Path("config/selectors.yaml").read_text("utf8")))
            assert not search._form_visible()
            search._manual_navigation("Formulario en carga")
            search.apply_filters("14/12/2026","16/12/2026")
            assert search.frame.locator("mat-select").inner_text()=="Recibidos"
            assert search.frame.locator("input").first.input_value()=="12/14/2026"
            assert search.frame.locator("button").inner_text()=="Listo"
        finally:
            browser.close()


def test_web_chat(tmp_path, monkeypatch):
    monkeypatch.setattr(company, "ROOT", tmp_path)
    monkeypatch.setenv("FEL_DATA", str(tmp_path / "data"))
    config = tmp_path / "config/empresas.yaml"
    config.parent.mkdir()
    config.write_bytes(Path("config/empresas.example.yaml").read_bytes())
    monkeypatch.setattr(app, "COMPANY_FILE", config)
    token = token_urlsafe()
    monkeypatch.setenv("FEL_EMPRESA_READER", token)
    with sync_playwright() as pw, ThreadingHTTPServer(("127.0.0.1",0), app.make_handler(None)) as server:
        if not Path(pw.chromium.executable_path).exists():
            pytest.skip("Instalar Chromium con Playwright")
        browser = pw.chromium.launch()
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            page = browser.new_page()
            url = f"http://127.0.0.1:{server.server_port}"
            page.goto(url+"/agente")
            page.locator("#connections summary").click()
            page.fill("#code", "EMPRESA")
            page.fill("#key","synthetic")
            page.click("#saveOdoo")
            assert "Falta el acceso" in page.inner_text("#odooResult")
            page.fill("#token", token)
            assert page.input_value("#key")=="synthetic"
            page.click("#saveOdoo")
            page.locator("#odooResult").filter(has_text="Tu rol").wait_for(timeout=5000)
            assert page.locator("#saveOdoo").is_enabled()
            operator=token_urlsafe()
            monkeypatch.setenv("FEL_EMPRESA_OPERATOR",operator)
            def fake_config(company, data):
                assert data["ODOO_KEY"]=="synthetic"
                return "Compañía verificada"
            monkeypatch.setattr("src.agent.web.configure",fake_config)
            page.fill("#token",operator)
            page.fill("#key","synthetic")
            page.click("#saveOdoo")
            page.locator("#odooResult").filter(has_text="Compañía verificada").wait_for(timeout=5000)
            assert page.input_value("#key")==""
            page.fill("#token",token)
            page.click("text=Próxima ejecución")
            page.locator("#output").filter(has_text="habilitado").wait_for(timeout=5000)
            assert "No" in page.inner_text("#output")
            assert page.request.get(url+"/api/status").status == 403
            page.fill("#message","Procesa las facturas pendientes")
            page.click("text=Enviar")
            page.locator("#output").filter(has_text="rol").wait_for(timeout=5000)
            assert token not in page.inner_text("#output")
        finally:
            browser.close()
            server.shutdown()


def test_download_xml_in_chromium(tmp_path):
    from types import SimpleNamespace
    from src.agent.sat import pages
    from src.sat.invoice_search import InvoiceSearch
    from src.sat.downloader import Downloader
    uid = "12345678-1234-1234-1234-123456789ABC"
    settings = {"sat":{"private": True, "timeouts":{"default_ms":2000, "download_ms":5000}}}
    selectors = {"consulta":{"resultados":{"tabla":"table", "filas":"tbody tr"}}}
    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).exists():
            pytest.skip("Instalar Chromium con Playwright")
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content(f"""<table><tbody><tr><td>{uid}</td><td>
            <a download="test.xml" href="data:application/xml,%3CGTDocumento/%3E">XML</a>
            </td></tr></tbody></table><button disabled>Siguiente</button>""")
        search = InvoiceSearch(page, settings, selectors)
        pages(SimpleNamespace(next_selector="button"), search,
              Downloader(page, settings, tmp_path), tmp_path)
        assert (tmp_path / (uid+".xml")).read_bytes() == b"<GTDocumento/>"
        browser.close()
