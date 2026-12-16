from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import re
from lxml import etree
from src.processing.xml_reader import _normaliza_uuid

MAX_XML = 10_000_000


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def node(parent, name):
    items = parent.findall("{*}" + name)
    require(len(items) == 1, name)
    return items[0]


def value(parent, name, default=None):
    if default is not None and parent.find("{*}" + name) is None:
        return default
    text = (node(parent, name).text or "").strip()
    require(0 < len(text) <= 4096, name)
    return text


def number(text):
    require(re.fullmatch(r"\d{1,16}(\.\d{1,10})?", text), "importe")
    return Decimal(text)


def nit(text):
    return re.sub(r"[\s-]", "", text.upper()).removeprefix("GT")


def envelope(raw, receiver):
    require(0 < len(raw) <= MAX_XML, "tamaño")
    root = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, no_network=True,
                                                load_dtd=False, huge_tree=False))
    require(not root.getroottree().docinfo.doctype and
            etree.QName(root).localname == "GTDocumento", "estructura")
    dte = node(node(root, "SAT"), "DTE")
    namespace = etree.QName(root).namespace
    require(namespace and namespace.startswith("http://www.sat.gob.gt/dte/fel/"), "FEL")
    require(all(etree.QName(el).namespace == namespace for el in dte.iter()
                if isinstance(el.tag, str) and etree.QName(el).localname in {
                    "DatosEmision", "Emisor", "Receptor", "Items", "Item", "Total",
                    "DatosGenerales", "Certificacion", "NumeroAutorizacion", "GranTotal"
                }), "namespace")
    body = node(dte, "DatosEmision")
    auth = node(node(dte, "Certificacion"), "NumeroAutorizacion")
    general = node(body, "DatosGenerales")
    vendor = node(body, "Emisor")
    client = nit(node(body, "Receptor").get("IDReceptor", ""))
    require(client == receiver, "receptor")
    uuid = _normaliza_uuid(auth.text or "")
    require(uuid, "UUID")
    return uuid, body, auth, general, vendor, client


def parse(raw, receiver):
    uuid, body, auth, general, vendor, client = envelope(raw, receiver)
    series = auth.get("Serie", "").strip().upper()
    serial = (auth.get("Numero") or general.get("Numero") or "").strip()
    vat = nit(vendor.get("NITEmisor", ""))
    name = (vendor.get("NombreEmisor") or vendor.get("NombreComercial") or "").strip()
    currency = general.get("CodigoMoneda", "")
    require(uuid and series and serial and vat and name and
            re.fullmatch("[A-Z]{3}", currency) and general.get("Tipo"), "cabecera")
    issued = datetime.fromisoformat(general.get("FechaHoraEmision", ""))
    totals = node(body, "Totales")
    total = number(value(totals, "GranTotal"))
    taxes = {}
    lines = []
    for item in node(body, "Items").findall("{*}Item"):
        qty = number(value(item, "Cantidad"))
        unit = number(value(item, "PrecioUnitario"))
        gross = number(value(item, "Precio"))
        discount = number(value(item, "Descuento", "0"))
        amount = number(value(item, "Total"))
        require(qty > 0 and abs(qty * unit - gross) <= Decimal(".000001")
                and gross - discount == amount, "línea")
        detail = {}
        for tax in item.findall("{*}Impuestos/{*}Impuesto"):
            key = value(tax, "NombreCorto")
            require(key not in detail, "impuesto repetido")
            detail[key] = number(value(tax, "MontoImpuesto"))
            taxes[key] = taxes.get(key, 0) + detail[key]
        lines.append(dict(description=value(item, "Descripcion"), quantity=qty,
                          code=value(item, "CodigoProducto", ""), unit=value(item, "UnidadMedida", ""),
                          price=unit, gross=gross, discount=discount, taxes=detail,
                          subtotal=amount-sum(detail.values()), total=amount))
    declared = totals.findall("{*}TotalImpuestos/{*}TotalImpuesto")
    require(lines and sum(x["total"] for x in lines) == total, "total")
    summary = {x.get("NombreCorto"): number(x.get("TotalMontoImpuesto", "")) for x in declared}
    require(len(declared) == len(taxes) and summary.keys() == taxes.keys(), "impuestos")
    for key, stated in summary.items():
        actual = taxes[key]
        if actual != stated:
            # Comparar solo a la precisión declarada, sin reescribir importes.
            require(key == "IVA" and stated.as_tuple().exponent <= -4
                    and actual.quantize(stated, rounding=ROUND_HALF_UP) == stated
                    and actual.quantize(Decimal(".01"), rounding=ROUND_HALF_UP) ==
                        stated.quantize(Decimal(".01"), rounding=ROUND_HALF_UP), "impuestos")
    return dict(uuid=uuid, series=series, serial=serial, vendor=vat, supplier=name,
                receiver=client, issued=issued.isoformat(), kind=general.get("Tipo"),
                currency=currency, total=total, subtotal=total-sum(summary.values()),
                taxes=summary, line_taxes=taxes, lines=lines, digest=sha256(raw).hexdigest())
