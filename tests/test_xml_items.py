"""Pruebas de Fase 1: desglose de ítems FEL, impuestos y tablas de clasificación."""
import json
import pytest

from src.database.repository import Repository, normalizar_descripcion
from src.processing.models import FacturaDTE
from src.processing.xml_reader import XmlReader


XML_FACT_MULTI_ITEM_IDP = """<?xml version="1.0" encoding="UTF-8"?>
<dte:GTDocumento xmlns:dte="http://www.sat.gob.gt/dte/fel/0.2.0" Version="0.1">
  <dte:SAT ClaseDocumento="dte">
    <dte:DTE ID="DatosCertificados">
      <dte:DatosEmision ID="DatosEmision">
        <dte:DatosGenerales CodigoMoneda="GTQ" FechaHoraEmision="2026-11-10T08:30:00-06:00" Tipo="FACT"/>
        <dte:Emisor NITEmisor="56407734" NombreEmisor="GASOLINERA CENTRAL SA"/>
        <dte:Receptor IDReceptor="120271397" NombreReceptor="CLIENTE SA"/>
        <dte:Items>
          <dte:Item BienOServicio="B" NumeroLinea="1">
            <dte:Cantidad>10.0</dte:Cantidad>
            <dte:UnidadMedida>GAL</dte:UnidadMedida>
            <dte:Descripcion>Gasolina Súper 95</dte:Descripcion>
            <dte:PrecioUnitario>35.00</dte:PrecioUnitario>
            <dte:Precio>350.00</dte:Precio>
            <dte:Descuento>0.00</dte:Descuento>
            <dte:Impuestos>
              <dte:Impuesto>
                <dte:NombreCorto>IVA</dte:NombreCorto>
                <dte:CodigoUnidadGravable>1</dte:CodigoUnidadGravable>
                <dte:MontoGravable>270.535714</dte:MontoGravable>
                <dte:MontoImpuesto>32.464286</dte:MontoImpuesto>
              </dte:Impuesto>
              <dte:Impuesto>
                <dte:NombreCorto>PETROLEO</dte:NombreCorto>
                <dte:CodigoUnidadGravable>18</dte:CodigoUnidadGravable>
                <dte:MontoGravable>10.0</dte:MontoGravable>
                <dte:MontoImpuesto>47.00</dte:MontoImpuesto>
              </dte:Impuesto>
            </dte:Impuestos>
            <dte:Total>350.00</dte:Total>
          </dte:Item>
          <dte:Item BienOServicio="S" NumeroLinea="2">
            <dte:Cantidad>1</dte:Cantidad>
            <dte:UnidadMedida>UNI</dte:UnidadMedida>
            <dte:Descripcion>Servicio Exento de Ejemplo</dte:Descripcion>
            <dte:PrecioUnitario>50.00</dte:PrecioUnitario>
            <dte:Precio>50.00</dte:Precio>
            <dte:Descuento>5.00</dte:Descuento>
            <dte:Impuestos>
              <dte:Impuesto>
                <dte:NombreCorto>IVA</dte:NombreCorto>
                <dte:CodigoUnidadGravable>2</dte:CodigoUnidadGravable>
                <dte:MontoGravable>45.00</dte:MontoGravable>
                <dte:MontoImpuesto>0.00</dte:MontoImpuesto>
              </dte:Impuesto>
            </dte:Impuestos>
            <dte:Total>45.00</dte:Total>
          </dte:Item>
        </dte:Items>
        <dte:Totales>
          <dte:TotalImpuestos>
            <dte:TotalImpuesto NombreCorto="IVA" TotalMontoImpuesto="32.464286"/>
            <dte:TotalImpuesto NombreCorto="PETROLEO" TotalMontoImpuesto="47.00"/>
          </dte:TotalImpuestos>
          <dte:GranTotal>395.00</dte:GranTotal>
        </dte:Totales>
      </dte:DatosEmision>
      <dte:Certificacion>
        <dte:NumeroAutorizacion Serie="ABC12345">11111111-2222-3333-4444-555555555555</dte:NumeroAutorizacion>
      </dte:Certificacion>
    </dte:DTE>
  </dte:SAT>
</dte:GTDocumento>
"""

XML_FPEQ_SIN_IMPUESTOS = """<?xml version="1.0" encoding="UTF-8"?>
<dte:GTDocumento xmlns:dte="http://www.sat.gob.gt/dte/fel/0.2.0" Version="0.1">
  <dte:SAT ClaseDocumento="dte">
    <dte:DTE ID="DatosCertificados">
      <dte:DatosEmision ID="DatosEmision">
        <dte:DatosGenerales CodigoMoneda="GTQ" FechaHoraEmision="2026-11-10T09:00:00-06:00" Tipo="FPEQ"/>
        <dte:Emisor NITEmisor="98978802" NombreEmisor="PEQ CONTRIBUYENTE"/>
        <dte:Receptor IDReceptor="120271397" NombreReceptor="CLIENTE SA"/>
        <dte:Items>
          <dte:Item BienOServicio="S" NumeroLinea="1">
            <dte:Cantidad>2</dte:Cantidad>
            <dte:UnidadMedida>UNI</dte:UnidadMedida>
            <dte:Descripcion>Mantenimiento Preventivo</dte:Descripcion>
            <dte:PrecioUnitario>125.00</dte:PrecioUnitario>
            <dte:Precio>250.00</dte:Precio>
            <dte:Descuento>0.00</dte:Descuento>
            <dte:Total>250.00</dte:Total>
          </dte:Item>
        </dte:Items>
        <dte:Totales>
          <dte:GranTotal>250.00</dte:GranTotal>
        </dte:Totales>
      </dte:DatosEmision>
      <dte:Certificacion>
        <dte:NumeroAutorizacion Serie="FPEQ0001">AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE</dte:NumeroAutorizacion>
      </dte:Certificacion>
    </dte:DTE>
  </dte:SAT>
</dte:GTDocumento>
"""


def test_xml_reader_desglosa_items_iva_e_idp(tmp_path):
    xml = tmp_path / "gasolina.xml"
    xml.write_text(XML_FACT_MULTI_ITEM_IDP, encoding="utf-8")

    factura = XmlReader().parse(xml)
    assert isinstance(factura, FacturaDTE)
    assert factura.num_items == 2
    assert len(factura.items) == 2
    assert factura.total == pytest.approx(395.0)
    assert factura.iva == pytest.approx(32.464286)
    assert factura.otros_impuestos == pytest.approx(47.0)

    item1, item2 = factura.items
    assert item1.numero_linea == 1
    assert item1.bien_o_servicio == "B"
    assert item1.descripcion == "Gasolina Súper 95"
    assert item1.cantidad == pytest.approx(10.0)
    assert item1.codigo_iva == "1"
    assert item1.monto_iva == pytest.approx(32.464286)
    assert item1.otros_impuestos == pytest.approx(47.0)
    assert len(item1.impuestos) == 2

    assert item2.numero_linea == 2
    assert item2.bien_o_servicio == "S"
    assert item2.descuento == pytest.approx(5.0)
    assert item2.total == pytest.approx(45.0)
    assert item2.codigo_iva == "2"
    assert item2.monto_iva == pytest.approx(0.0)


def test_xml_reader_fpeq_sin_impuestos(tmp_path):
    xml = tmp_path / "fpeq.xml"
    xml.write_text(XML_FPEQ_SIN_IMPUESTOS, encoding="utf-8")

    factura = XmlReader().parse(xml)
    assert isinstance(factura, FacturaDTE)
    assert factura.tipo_documento == "FPEQ"
    assert factura.iva == 0.0
    assert factura.otros_impuestos == 0.0
    assert len(factura.items) == 1
    assert factura.items[0].codigo_iva == ""
    assert factura.items[0].total == pytest.approx(250.0)


def test_bd_persiste_items_categorias_y_reglas(tmp_path):
    xml = tmp_path / "gasolina.xml"
    xml.write_text(XML_FACT_MULTI_ITEM_IDP, encoding="utf-8")
    factura = XmlReader().parse(xml)

    repo = Repository(tmp_path / "test.db")
    fid = repo.insertar(factura, estado="VALIDADA")
    assert fid > 0

    items_bd = repo.items_por_uuid(factura.uuid)
    assert len(items_bd) == 2
    assert items_bd[0]["descripcion_norm"] == "gasolina super 95"
    assert items_bd[0]["codigo_iva"] == "1"
    assert items_bd[0]["otros_impuestos"] == pytest.approx(47.0)
    assert items_bd[0]["estado_clasificacion"] == "PENDIENTE"
    assert len(json.loads(items_bd[0]["impuestos_json"])) == 2

    # Categorías y reglas (exacta + fallback por NIT)
    cat_comb = repo.upsert_categoria("COMB", "Combustibles", cuenta_odoo_code="5.2.01.05")
    cat_gen = repo.upsert_categoria("GADM", "Gastos Administrativos", cuenta_odoo_code="5.2.01.01")
    assert len(repo.listar_categorias()) == 2

    repo.guardar_regla("5640773-4", cat_gen, descripcion="", origen="PROVEEDOR")
    repo.guardar_regla("5640773-4", cat_comb, descripcion="  GASOLINA   SUPER 95 ", origen="MANUAL")

    # Busca primero coincidencia exacta normalizada
    regla_exacta = repo.buscar_regla("56407734", "Gasolina Súper 95")
    assert regla_exacta is not None
    assert regla_exacta["categoria_id"] == cat_comb

    # Para otra descripción del mismo NIT cae al fallback de proveedor
    regla_prov = repo.buscar_regla("56407734", "Aceite de Motor")
    assert regla_prov is not None
    assert regla_prov["categoria_id"] == cat_gen

    # Asignar clasificación a un ítem
    repo.asignar_clasificacion_item(
        items_bd[0]["id"], cat_comb, confianza=1.0,
        origen="REGLA_CACHE", estado="CLASIFICADA", motivo="Coincidencia exacta"
    )
    actualizado = repo.items_por_uuid(factura.uuid)[0]
    assert actualizado["categoria_id"] == cat_comb
    assert actualizado["estado_clasificacion"] == "CLASIFICADA"
    assert normalizar_descripcion("  Árbol   de  Navidad ") == "arbol de navidad"
    repo.close()
