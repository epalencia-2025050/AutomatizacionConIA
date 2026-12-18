"""Categorías de compra y altas de productos exclusivas de la compañía local."""
import os
import re
from .fel import require
from .gemini import classify
from .matching import normalize


FIELDS = ["name","company_id","categ_id","product_tmpl_id","active","purchase_ok","uom_id","type"]


def candidates(g, line):
    name = line["description"].strip()
    codes = {line.get("code","").strip()}
    prefix = re.match(r"^([0-9]{5,}) *[|]", name)
    if prefix:
        codes.update([prefix[1],prefix[1].lstrip("0")])
    codes.discard("")
    domain = [["company_id","in",[False,g.cid]],["active","in",[True,False]]]
    alternatives = [["name","=ilike",name],["name","=ilike",name+" %"],
                    ["description_purchase","=ilike",name]]
    if codes:
        alternatives.extend([["default_code","in",list(codes)],["barcode","in",list(codes)]])
        alternatives.extend(["name","=ilike",code+"|%"] for code in codes)
    return g.rows("product.product",domain+["|"]*(len(alternatives)-1)+alternatives,FIELDS)


def choose(g, line, options):
    label = line.get("analysis")
    if label not in ("Bien","Servicio") or not options:
        return None
    choices = [dict(name=x["complete_name"],category="") for x in options]
    answer = classify(g.company.secret("GEMINI"),g.company.model,
                      [label,line["description"][:500]],choices,category=True)
    if answer["confidence"] < g.company.confidence or answer["index"] < 0:
        return None
    category = options[answer["index"]]
    if category["complete_name"].casefold() in ({"services","servicios"} if label=="Bien" else {"goods","bienes"}):
        return None
    return category


def prepare(g,line,product,options):
    if product:
        record = g.one("product.product",[["id","=",product["id"]],
                       ["company_id","in",[False,g.cid]]],FIELDS)
    else:
        hits = candidates(g,line)
        if len(hits)>1 or line.get("method") in ("ambiguo","vacío","error IA"):
            return "Coincidencia ambigua o no verificada"
        record = hits[0] if hits else None
        if record and normalize(record["name"]) != normalize(line["description"]):
            return "Código existente con otra descripción"
        if not record and line.get("method","").startswith("revisar"):
            return "Sugerencia pendiente"
    if record:
        if not record["company_id"]:
            return "Producto compartido"
        if record["company_id"][0]!=g.cid or not record["active"] or not record["purchase_ok"]:
            return "Producto no disponible"
        if record["uom_id"][0]!=g.company.units[line["unit"]]:
            return "Unidad incompatible"
        if record["categ_id"]:
            return record
    if not options:
        return "Sin categorías disponibles"
    category = choose(g,line,options)
    if not category:
        return "Categoría sin confianza suficiente"
    kind = "consu" if line["analysis"]=="Bien" else "service"
    if record:
        if record["type"]!=kind:
            return "Tipo incompatible"
        template = record["product_tmpl_id"][0]
        if g.call("product.product","search_count",[[["product_tmpl_id","=",template],
                                                      ["active","in",[True,False]]]])!=1:
            return "Plantilla con variantes"
        g.product_change(dict(categ_id=category["id"]),template)
        pid = record["id"]
    else:
        name=line["description"]
        if len(name)>500 or not normalize(name) or candidates(g,line):
            return "Revisar nombre o coincidencia"
        pid=g.product_change(dict(name=name,company_id=g.cid,purchase_ok=True,sale_ok=False,
            type=kind,is_storable=False,uom_id=g.company.units[line["unit"]],categ_id=category["id"]))
    return g.one("product.product",[["id","=",pid],["company_id","=",g.cid],
                 ["categ_id","=",category["id"]],["purchase_ok","=",True]],FIELDS)


def complete(g,doc,selected):
    require(g.company.upload and g.company.manage_products and g.version==20 and
            os.getenv("FEL_SERVER")!="1" and doc["receiver"]==g.company.nit, "empresa")
    options=g.rows("product.category",[["company_id","in",[False,g.cid]]],["complete_name"],101)
    options=[x for x in options if x["complete_name"].casefold() not in
             ("all","todos","productos no encontrados","all / expenses","todos / gastos")] if len(options)<=100 else []
    for i,(line,product) in enumerate(zip(doc["lines"],selected,strict=True)):
        if product and product.get("category"):
            line["category"]=product["category"]
            continue
        try:
            record=prepare(g,line,product,options)
        except Exception:
            record="No se confirmó el producto o la categoría"
        if isinstance(record,str):
            line["category_review"]=record
            continue
        selected[i]=dict(id=record["id"],name=record["name"],category=record["categ_id"][1])
        line.update(product_id=record["id"],product=record["name"],category=record["categ_id"][1])
        line.pop("category_review",None)
        if not product:
            line["method"]="catálogo de empresa"


def link_draft(g, mid, line_id, product_id, doc, index):
    """Solo una línea sin producto de un borrador de compra verificado."""
    require(g.company.manage_products and g.company.upload and g.version==20 and
            os.getenv("FEL_SERVER")!="1" and doc["receiver"]==g.company.nit,"empresa")
    line=doc["lines"][index]
    unit=g.company.units[line["unit"]]
    g.one("product.product",[["company_id","=",g.cid],["id","=",product_id],
          ["categ_id","!=",False],["name","=",line["description"]],["purchase_ok","=",True],
          ["uom_id","=",unit]],["id"])
    fields=["name","quantity","price_unit","price_total","discount","account_id","tax_ids","product_uom_id"]
    domain=[["id","=",line_id],["move_id","=",mid],["company_id","=",g.cid],
            ["move_id.state","=","draft"],["move_id.move_type","=","in_invoice"],
            ["move_id.ref","=",doc["uuid"]],["move_id.amount_total","=",float(doc["total"])]]
    before=g.one("account.move.line",domain+[["product_id","=",False]],fields)
    require(before["name"]==line["description"] and before["price_total"]==float(line["total"])
            and before["quantity"]==float(line["quantity"]) and before["price_unit"]==float(line["price"])
            and before["product_uom_id"][0]==unit and before["discount"]==0 and not line["discount"]
            and sorted(before["tax_ids"])==sorted(g.company.taxes[t] for t in line["taxes"]),"línea")
    values=dict(product_id=product_id,name=before["name"],quantity=before["quantity"],
                price_unit=before["price_unit"],discount=before["discount"],
                product_uom_id=unit,account_id=before["account_id"][0],
                tax_ids=[[6,0,before["tax_ids"]]])
    g.api.request("account.move.line","write",[[line_id],values],
                  {"context":{"allowed_company_ids":[g.cid],"tracking_disable":True}})
    after=g.one("account.move.line",domain+[["product_id","=",product_id]],fields)
    require(before==after,"diferencia tras vinculación")
