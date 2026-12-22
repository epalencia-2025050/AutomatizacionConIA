"""Pruebas de soporte dual: Recibidas (Compras -> in_invoice) y Emitidas (Ventas -> out_invoice + CF)."""
from types import SimpleNamespace
import pytest

from src.agent.company import Company
from src.agent.fel import parse
from src.agent.history import match_from_history, sync_history
from src.agent.odoo import Odoo
from src.agent.store import database


def _build_fel(emisor_nit: str, receptor_nit: str, receptor_name: str, desc: str = "Servicio contable") -> bytes:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<dte:GTDocumento xmlns:dte="http://www.sat.gob.gt/dte/fel/0.2.0" Version="0.1">
  <dte:SAT ClaseDocumento="dte">
    <dte:DTE ID="DatosCertificados">
      <dte:DatosEmision ID="DatosEmision">
        <dte:DatosGenerales CodigoMoneda="GTQ" FechaHoraEmision="2026-12-15T10:00:00-06:00" Tipo="FACT"/>
        <dte:Emisor AfiliacionIVA="GEN" CodigoEstablecimiento="1" NITEmisor="{emisor_nit}" NombreComercial="EMISOR" NombreEmisor="EMISOR S.A.">
          <dte:DireccionEmisor><dte:Direccion>Ciudad</dte:Direccion><dte:CodigoPostal>01001</dte:CodigoPostal><dte:Municipio>Guatemala</dte:Municipio><dte:Departamento>Guatemala</dte:Departamento><dte:Pais>GT</dte:Pais></dte:DireccionEmisor>
        </dte:Emisor>
        <dte:Receptor IDReceptor="{receptor_nit}" NombreReceptor="{receptor_name}">
          <dte:DireccionReceptor><dte:Direccion>Ciudad</dte:Direccion><dte:CodigoPostal>01001</dte:CodigoPostal><dte:Municipio>Guatemala</dte:Municipio><dte:Departamento>Guatemala</dte:Departamento><dte:Pais>GT</dte:Pais></dte:DireccionReceptor>
        </dte:Receptor>
        <dte:Items>
          <dte:Item BienOServicio="S" NumeroLinea="1">
            <dte:Cantidad>1</dte:Cantidad>
            <dte:UnidadMedida>UNI</dte:UnidadMedida>
            <dte:Descripcion>{desc}</dte:Descripcion>
            <dte:PrecioUnitario>112.00</dte:PrecioUnitario>
            <dte:Precio>112.00</dte:Precio>
            <dte:Descuento>0.00</dte:Descuento>
            <dte:Impuestos>
              <dte:Impuesto><dte:NombreCorto>IVA</dte:NombreCorto><dte:CodigoUnidadGravable>1</dte:CodigoUnidadGravable><dte:MontoGravable>100.00</dte:MontoGravable><dte:MontoImpuesto>12.00</dte:MontoImpuesto></dte:Impuesto>
            </dte:Impuestos>
            <dte:Total>112.00</dte:Total>
          </dte:Item>
        </dte:Items>
        <dte:Totales>
          <dte:TotalImpuestos><dte:TotalImpuesto NombreCorto="IVA" TotalMontoImpuesto="12.00"/></dte:TotalImpuestos>
          <dte:GranTotal>112.00</dte:GranTotal>
        </dte:Totales>
      </dte:DatosEmision>
      <dte:Certificacion>
        <dte:NITCertificador>12521337</dte:NITCertificador>
        <dte:NombreCertificador>CERT</dte:NombreCertificador>
        <dte:NumeroAutorizacion Numero="12345" Serie="A1">AAAAAAAA-BBBB-4CCC-8DDD-EEEEEEEEEEEE</dte:NumeroAutorizacion>
        <dte:FechaHoraCertificacion>2026-12-15T10:00:02-06:00</dte:FechaHoraCertificacion>
      </dte:Certificacion>
    </dte:DTE>
  </dte:SAT>
</dte:GTDocumento>""".encode("utf-8")


def test_parse_detecta_recibida_emitida_cf_y_rechaza_tercero():
    my_nit = "120271397"

    # Recibida (Compra)
    rec = parse(_build_fel("56407734", my_nit, "MI EMPRESA S.A."), my_nit)
    assert rec["direction"] == "recibida"
    assert rec["move_type"] == "in_invoice"
    assert rec["counterparty_nit"] == "56407734"

    # Emitida a cliente con NIT (Venta)
    emi = parse(_build_fel(my_nit, "88887777", "CLIENTE CORP S.A."), my_nit)
    assert emi["direction"] == "emitida"
    assert emi["move_type"] == "out_invoice"
    assert emi["counterparty_nit"] == "88887777"
    assert emi["counterparty_name"] == "CLIENTE CORP S.A."

    # Emitida a Consumidor Final (CF)
    cf = parse(_build_fel(my_nit, "CF", "Consumidor Final"), my_nit)
    assert cf["direction"] == "emitida"
    assert cf["move_type"] == "out_invoice"
    assert cf["receiver"] == "CF"
    assert cf["counterparty_nit"] == "CF"

    # Tercero ajeno -> rechazado
    with pytest.raises(ValueError, match="receptor"):
        parse(_build_fel("11111111", "22222222", "OTRO"), my_nit)


def test_rag_separa_estrictamente_compras_de_ventas_y_usa_provisional_correcta(tmp_path):
    c = SimpleNamespace(
        code="DUAL", nit="120271397", url="https://demo.odoo.com", database="demo",
        company_id=1, folder=tmp_path / "dual", model="", confidence=0.85, secret=lambda k: "",
    )
    seed = [
        # Compra histórica del mismo texto
        {
            "line_id": 1, "move_id": 10, "move_name": "BILL/2026/001", "move_type": "in_invoice",
            "date": "2026-11-01", "vendor_nit": "56407734", "vendor_name": "PROV",
            "description": "Consultoria mensual", "account_id": 501,
            "account_code": "5.2.01.01", "account_name": "Honorarios Pagados",
        },
        # Venta histórica del mismo texto
        {
            "line_id": 2, "move_id": 20, "move_name": "INV/2026/001", "move_type": "out_invoice",
            "date": "2026-11-02", "vendor_nit": "88887777", "vendor_name": "CLI",
            "description": "Consultoria mensual", "account_id": 401,
            "account_code": "4.1.01.01", "account_name": "Ingresos por Servicios",
        },
    ]
    with database(c) as db:
        rows = sync_history(db, SimpleNamespace(invoice_history=lambda limit=2000: seed))

    fb_compra = {"account_id": 599, "account_code": "5.1.01.01", "account_name": "Costos de Ventas"}
    fb_venta = {"account_id": 499, "account_code": "4.1.01.00", "account_name": "Ventas"}

    # Compra -> debe encontrar cuenta 501 (gasto), nunca 401
    res_c = match_from_history(c, "56407734", {"description": "Consultoria mensual"}, rows,
                               fallback_account=fb_compra, move_type="in_invoice")
    assert res_c["account_id"] == 501
    assert res_c["method"] == "historial_exacto"

    # Venta -> debe encontrar cuenta 401 (ingreso), nunca 501
    res_v = match_from_history(c, "88887777", {"description": "Consultoria mensual"}, rows,
                               fallback_account=fb_venta, move_type="out_invoice")
    assert res_v["account_id"] == 401
    assert res_v["method"] == "historial_exacto"

    # Venta nueva sin historial -> provisional Ventas (499), nunca Costos de Ventas
    res_v_new = match_from_history(c, "CF", {"description": "Producto nuevo nunca vendido"}, rows,
                                   fallback_account=fb_venta, move_type="out_invoice")
    assert res_v_new["account_id"] == 499
    assert res_v_new["method"] == "provisional_ventas"
    assert res_v_new["provisional"] is True


def test_odoo_provisional_account_no_confunde_costos_con_ventas():
    gw = object.__new__(Odoo)
    gw.cid = 1
    gw.rows = lambda model, domain, fields, limit=10: [
        {"id": 510, "code": "5.1.01.01", "name": "Costos de Ventas"},
        {"id": 410, "code": "4.1.01.01", "name": "Ventas Locales"},
    ]
    acc_venta = gw.provisional_account("out_invoice")
    assert acc_venta["account_id"] == 410
    assert acc_venta["account_code"] == "4.1.01.01"

    acc_compra = gw.provisional_account("in_invoice")
    assert acc_compra["account_id"] == 510


def test_odoo_draft_crea_out_invoice_para_emitida_cf():
    my_nit = "120271397"
    raw = _build_fel(my_nit, "CF", "Consumidor Final", "Asesoría fiscal")
    doc = parse(raw, my_nit)
    doc["lines"][0]["account_id"] = 410

    import base64
    created = []
    attached = []
    gw = object.__new__(Odoo)
    gw.cid = 7
    gw.version = 19
    gw.company = Company(
        code="DEMO", nit=my_nit, url="https://demo.odoo.com", database="db",
        company_id=7, upload=True, units={"UNI": 1}, sale_taxes={"IVA": 22},
    )

    def fake_rows(model, domain, fields, limit=2):
        if model == "res.partner":
            return [{"id": 77}]  # Contacto Consumidor Final
        if model == "res.currency":
            return [{"id": 1}]
        if model == "account.move":
            if created:
                return [{"id": 9001, "state": "draft", "ref": doc["uuid"],
                         "invoice_origin": "A1-12345", "move_type": "out_invoice",
                         "invoice_date": "2026-12-15",
                         "amount_total": 112.0, "amount_tax": 12.0,
                         "partner_id": [77, "Consumidor Final"],
                         "currency_id": [1, "GTQ"], "invoice_line_ids": [1]}]
            return []
        if model == "account.move.line":
            return [{"id": 1, "name": "Asesoría fiscal", "price_total": 112.0, "tax_ids": [22],
                     "quantity": 1.0, "price_unit": 112.0, "discount": 0.0,
                     "product_uom_id": [1, "UNI"], "product_id": False}]
        if model == "ir.attachment":
            if attached:
                return [{"id": 501, "datas": base64.b64encode(raw).decode()}]
            return []
        if model == "account.tax":
            return [{"id": 22, "price_include": True, "amount": 12, "amount_type": "percent"}]
        return []

    def fake_call(model, method, args, **kwargs):
        if model == "account.move" and method == "create":
            created.append(args[0])
            return 9001
        if model == "ir.attachment" and method == "create":
            attached.append(args[0])
            return 501
        return []

    gw.rows = fake_rows
    gw.call = fake_call

    move_id = gw.draft(doc, raw, [None], lambda: None, False, attachments=None)
    assert move_id == 9001
    assert len(created) == 1
    assert created[0]["move_type"] == "out_invoice"
    assert created[0]["state"] == "draft"
    assert created[0]["partner_id"] == 77
    assert created[0]["invoice_line_ids"][0][2]["account_id"] == 410
    assert created[0]["invoice_line_ids"][0][2]["tax_ids"] == [[6, 0, [22]]]
