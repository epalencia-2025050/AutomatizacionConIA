import base64
import json
from http.client import HTTPSConnection
from urllib.parse import urlsplit
import xmlrpc.client as rpc
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256

from .fel import nit, require


def cents(amount):
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class Transport(rpc.SafeTransport):
    # El transporte estándar puede repetir un POST si la conexión se corta.
    request = rpc.SafeTransport.single_request

    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = 35
        return conn


class ApiError(ConnectionError):
    """Mensaje controlado sin detalles de la respuesta remota."""


class Json2:
    def __init__(self, company, key):
        self.host = urlsplit(company.url).hostname
        self.database = company.database
        self.key = key

    def request(self, model, method, args, kwargs):
        payload = dict(kwargs)
        if method in ("search_read", "search_count"):
            payload["domain"] = args[0]
        elif method == "fields_get":
            payload.update(allfields=args[0], attributes=["type"])
        elif method == "check_access_rights":
            method = "has_access"
            payload.update(operation=args[0], ids=[])
        elif method == "write" and ((model == "product.template" and set(args[1]) == {"categ_id"})
                                    or (model == "account.move.line" and set(args[1]) ==
                                        {"product_id","name","price_unit","quantity","discount",
                                         "product_uom_id","account_id","tax_ids"})):
            payload.update(ids=args[0], vals=args[1])
        elif method == "create" and model in ("account.move","ir.attachment","product.category","product.product"):
            if model == "account.move" and (args[0].get("state") != "draft" or
                                             args[0].get("move_type") not in ("in_invoice", "out_invoice")):
                raise PermissionError
            payload["vals_list"] = [args[0]]
        else:
            raise PermissionError
        conn = HTTPSConnection(self.host, timeout=35)
        try:
            conn.request("POST", f"/json/2/{model}/{method}", json.dumps(payload).encode(), {
                "Authorization": "Bearer "+self.key, "X-Odoo-Database":self.database,
                "Content-Type":"application/json", "User-Agent":"AgenteFEL/1.0"})
            response = conn.getresponse()
            if response.status != 200:
                reason = {401:"Odoo rechazó la clave. Revisa su vigencia y la base.",
                          403:"Odoo denegó el acceso. Revisa permisos y plan de API externa.",
                          404:"Odoo no encontró la base o el método solicitado.",
                          429:"Odoo limitó temporalmente las solicitudes."}
                raise ApiError(reason.get(response.status, f"Odoo respondió HTTP {response.status}."))
            value = json.loads(response.read(50_000_000))
            if method == "create":
                if isinstance(value, list) and len(value)==1:
                    value = value[0]
                require(type(value) is int and value>0,"ID de Odoo")
            return value
        finally:
            conn.close()


class Odoo:
    def __init__(self, company, *, discover=False, key=None, user=None):
        self.company = company
        self.cid = company.company_id
        require(self.cid is not None or discover, "Falta confirmar la compañía de Odoo")
        self.key = key or company.secret("ODOO_KEY")
        common = rpc.ServerProxy(company.url + "/xmlrpc/2/common", transport=Transport())
        self.version = int(str(common.version()["server_version_info"][0]).removeprefix("saas~"))
        require(self.version in (19,20), "versión")
        if self.version == 20:
            self.api = Json2(company,self.key)
        else:
            self.uid = common.authenticate(company.database, user or company.secret("ODOO_USER"), self.key, {})
            if not self.uid:
                raise PermissionError
            self.api = rpc.ServerProxy(company.url + "/xmlrpc/2/object", transport=Transport())
        if self.cid is None:
            vat = company.nit
            formatted = vat[:-1]+"-"+vat[-1]
            records = self.rows("res.company",[["vat","in",[vat,"GT"+vat,formatted,"GT"+formatted]]],["vat"])
            require(len(records) == 1 and nit(records[0]["vat"]) == vat, "NIT no único")
            self.cid = records[0]["id"]
        row = self.one("res.company", [["id", "=", self.cid]], ["vat"])
        require(nit(row["vat"] or "") == company.nit, "empresa")

    @staticmethod
    def list_companies(url: str, database: str, key: str, user: str = "") -> list[dict]:
        """Lista todas las compañías (res.company) visibles en una instancia maestra de Odoo."""
        clean_url = (url or "").strip().rstrip("/")
        if not clean_url.startswith("https://"):
            raise ValueError("La URL de Odoo debe iniciar con https://")
        if not (database or "").strip():
            raise ValueError("Debes indicar la base de datos de Odoo.")
        if not (key or "").strip():
            raise PermissionError("Falta la API Key de Odoo.")

        common = rpc.ServerProxy(clean_url + "/xmlrpc/2/common", transport=Transport())
        version = int(str(common.version()["server_version_info"][0]).removeprefix("saas~"))
        require(version in (19, 20), "versión")

        if version == 20:
            from types import SimpleNamespace
            api = Json2(SimpleNamespace(url=clean_url, database=database.strip()), key.strip())
            rows = api.request("res.company", "search_read", [[]], {"fields": ["id", "name", "vat"], "limit": 500})
        else:
            if not (user or "").strip():
                raise PermissionError("En Odoo 19 debes indicar el correo/usuario de Odoo.")
            uid = common.authenticate(database.strip(), user.strip(), key.strip(), {})
            if not uid:
                raise PermissionError("Credenciales de Odoo rechazadas.")
            obj = rpc.ServerProxy(clean_url + "/xmlrpc/2/object", transport=Transport())
            rows = obj.execute_kw(
                database.strip(), uid, key.strip(),
                "res.company", "search_read", [[]],
                {"fields": ["id", "name", "vat"], "limit": 500},
            )
        return [
            {
                "id": int(r["id"]),
                "name": str(r.get("name") or "").strip(),
                "vat": str(r.get("vat") or "").strip(),
                "version": version,
            }
            for r in (rows or [])
            if r.get("id")
        ]

    def product_change(self, values, template=None):
        import os
        if (os.getenv("FEL_SERVER") == "1" or not self.company.manage_products or
                not self.company.upload or self.version != 20 or not self.cid):
            raise PermissionError
        self.one("product.category", [["id","=",values["categ_id"]],
                 ["company_id","in",[False,self.cid]]], ["id"])
        options = {"context":{"allowed_company_ids":[self.cid],"tracking_disable":True}}
        if template:
            require(set(values)=={"categ_id"}, "categoría")
            self.one("product.template", [["id","=",template],["company_id","=",self.cid],
                     ["categ_id","=",False],["purchase_ok","=",True]], ["id"])
            return self.api.request("product.template","write",[[template],values],options)
        require(set(values)=={"name","company_id","purchase_ok","sale_ok","type","uom_id","categ_id","is_storable"}
                and values["company_id"]==self.cid and values["purchase_ok"] and not values["sale_ok"]
                and not values["is_storable"] and values["type"] in ("consu","service"), "producto")
        return self.api.request("product.product","create",[values],options)

    def call(self, model, method, args, **kwargs):
        if method not in ("search_read", "search_count", "fields_get", "check_access_rights") and not (
                self.company.upload and method == "create" and model in ("account.move", "ir.attachment", "product.category")):
            raise PermissionError
        if model == "product.category" and method == "create":
            require(self.company.review_category and args == [dict(company_id=self.cid, name="Productos no encontrados")], "categoría")
        if self.cid is not None:
            kwargs["context"] = {"allowed_company_ids": [self.cid], "tracking_disable": True}
        elif (model,method) != ("res.company","search_read"):
            raise PermissionError
        if isinstance(self.api,Json2):
            return self.api.request(model,method,args,kwargs)
        return self.api.execute_kw(self.company.database, self.uid, self.key, model, method, args, kwargs)

    def rows(self, model, domain, fields, limit=2):
        return self.call(model, "search_read", [domain], fields=fields, limit=limit, order="id")

    def supplier_drafts(self, count_only=False):
        domain = [["company_id","=",self.cid],["move_type","=","in_invoice"],["state","=","draft"]]
        count = self.call("account.move","search_count",[domain])
        require(type(count) is int and count >= 0, "conteo de Odoo")
        if count_only or not count:
            return count, []
        items = self.call("account.move","search_read",[domain],order="id desc",limit=100,
                          fields=["ref","invoice_date","partner_id","currency_id","amount_total"])
        return count, items

    def one(self, model, domain, fields):
        rows = self.rows(model, domain, fields)
        require(len(rows) == 1, model)
        return rows[0]

    @property
    def binary_field(self):
        return "raw" if getattr(self, "version", 19) == 20 else "datas"

    def review_category(self):
        values = dict(company_id=self.cid, name="Productos no encontrados")
        filters = [[k, "=", v] for k, v in values.items()]
        rows = self.rows("product.category", filters, ["id"])
        if not rows:
            self.call("product.category", "create", [values])
        return self.one("product.category", filters, ["id"])["id"]

    def preflight(self):
        for model, fields in {
            "account.move": ["state", "ref", "amount_total", "invoice_line_ids"],
            "account.move.line": ["product_uom_id", "discount", "tax_ids", "price_total"],
            "ir.attachment": [self.binary_field], "product.product": ["barcode", "default_code", "description_purchase"],
        }.items():
            require(set(fields) <= self.call(model, "fields_get", [fields]).keys(), model)
        for model in ("account.move", "ir.attachment"):
            require(self.call(model, "check_access_rights", ["create", False]), model)

    def catalog(self):
        result = []
        last = 0
        while True:
            page = self.rows("product.product", [["company_id", "in", [False, self.cid]],
                             ["purchase_ok", "=", True], ["id", ">", last]],
                             ["name", "default_code", "barcode", "description_purchase", "categ_id"], 4000)
            if not page:
                return result
            for p in page:
                result.append(dict(id=p["id"], name=p["name"], codes=[p["default_code"] or "",
                                   p["barcode"] or ""], description=p["description_purchase"] or "",
                                   category=(p["categ_id"] or [0, ""])[1]))
            last = page[-1]["id"]

    def invoice_history(self, limit=2000):
        """Lee líneas de facturas contabilizadas (compras y ventas) en Odoo para RAG histórico."""
        domain = [
            ["company_id", "=", self.cid],
            ["parent_state", "=", "posted"],
            ["move_id.move_type", "in", ["in_invoice", "in_refund", "out_invoice", "out_refund"]],
            ["display_type", "=", "product"],
            ["account_id", "!=", False],
        ]
        lines = self.call(
            "account.move.line", "search_read", [domain],
            fields=["name", "partner_id", "product_id", "account_id", "move_id", "move_type", "date"],
            order="id desc", limit=int(limit),
        ) or []
        if not lines:
            return []

        partner_ids = sorted({r["partner_id"][0] for r in lines if r.get("partner_id")})
        account_ids = sorted({r["account_id"][0] for r in lines if r.get("account_id")})
        partners_map = {}
        if partner_ids:
            for p in self.rows("res.partner", [["id", "in", partner_ids]], ["vat", "name"], len(partner_ids) + 1):
                partners_map[p["id"]] = (nit(p.get("vat") or ""), p.get("name") or "")
        accounts_map = {}
        if account_ids:
            for a in self.rows("account.account", [["id", "in", account_ids]], ["code", "name"], len(account_ids) + 1):
                accounts_map[a["id"]] = (a.get("code") or "", a.get("name") or "")

        result = []
        for r in lines:
            pid = r["partner_id"][0] if r.get("partner_id") else None
            p_nit, p_name = partners_map.get(pid, ("", (r["partner_id"][1] if r.get("partner_id") else "")))
            aid = r["account_id"][0]
            a_code, a_name = accounts_map.get(aid, ("", r["account_id"][1] if len(r["account_id"]) > 1 else ""))
            prod = r.get("product_id") or None
            move = r.get("move_id") or [0, ""]
            raw_mt = str(r.get("move_type") or "in_invoice")
            norm_mt = "out_invoice" if raw_mt.startswith("out_") else "in_invoice"
            result.append({
                "line_id": r["id"],
                "move_id": move[0],
                "move_name": move[1] if len(move) > 1 else "",
                "move_type": norm_mt,
                "date": r.get("date") or "",
                "vendor_nit": p_nit,
                "vendor_name": p_name,
                "description": (r.get("name") or "").strip(),
                "product_id": prod[0] if prod else None,
                "product_name": prod[1] if prod and len(prod) > 1 else None,
                "account_id": aid,
                "account_code": a_code,
                "account_name": a_name,
            })
        return result

    def provisional_account(self, move_type="in_invoice"):
        """Busca la cuenta provisional en Odoo: Costos de Ventas (compras) o Ventas (emitidas)."""
        norm_mt = "out_invoice" if str(move_type or "").startswith("out_") else "in_invoice"
        cache = getattr(self, "_provisional_account_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self._provisional_account_cache = cache
        if norm_mt in cache:
            return cache[norm_mt]

        if norm_mt == "out_invoice":
            domain = [
                "|", "|",
                ["name", "ilike", "ventas"],
                ["name", "ilike", "venta"],
                ["name", "ilike", "ingresos"],
            ]
            default_label = "Ventas"
        else:
            domain = [
                "|",
                ["name", "ilike", "costo de venta"],
                ["name", "ilike", "costos de venta"],
            ]
            default_label = "Costos de Ventas"

        try:
            rows = self.rows("account.account", domain, ["code", "name"], limit=10) or []
        except Exception:
            rows = []

        picked = None
        if rows:
            if norm_mt == "out_invoice":
                # Priorizar cuentas de ingresos (código 4.x) y evitar confundir con "Costos de Ventas" (5.x)
                income_rows = [
                    r for r in rows
                    if "costo" not in (r.get("name") or "").lower()
                    and (str(r.get("code") or "").startswith("4") or "venta" in (r.get("name") or "").lower())
                ]
                picked = income_rows[0] if income_rows else rows[0]
            else:
                picked = rows[0]

        if picked:
            cache[norm_mt] = {
                "account_id": int(picked["id"]),
                "account_code": picked.get("code") or "",
                "account_name": picked.get("name") or default_label,
            }
        else:
            cache[norm_mt] = None
        return cache[norm_mt]

    def _resolve_partner(self, doc, is_sale: bool) -> int:
        if is_sale:
            client = doc["receiver"]
            if client == "CF":
                rows = self.rows(
                    "res.partner",
                    [
                        ["company_id", "in", [False, self.cid]],
                        "|",
                        ["vat", "in", ["CF", "C/F", "C.F."]],
                        ["name", "ilike", "consumidor final"],
                    ],
                    ["id"],
                    limit=2,
                )
                require(bool(rows), "contacto Consumidor Final (CF) no encontrado en Odoo")
                return rows[0]["id"]
            vat_forms = [client, "GT" + client]
            if len(client) >= 2:
                vat_forms += [client[:-1] + "-" + client[-1], "GT" + client[:-1] + "-" + client[-1]]
            return self.one("res.partner", [["company_id", "in", [False, self.cid]],
                            ["vat", "in", vat_forms]], ["id"])["id"]
        vendor = doc["vendor"]
        return self.one("res.partner", [["company_id", "in", [False, self.cid]],
                        ["vat", "in", [vendor, "GT"+vendor, vendor[:-1]+"-"+vendor[-1], "GT"+vendor[:-1]+"-"+vendor[-1]]]], ["id"])["id"]

    def _sale_tax_id(self, tax_code: str) -> int:
        configured = getattr(self.company, "sale_taxes", None) or {}
        if tax_code in configured:
            return configured[tax_code]
        rows = self.rows(
            "account.tax",
            [
                ["company_id", "=", self.cid],
                ["type_tax_use", "=", "sale"],
                ["amount_type", "=", "percent"],
                ["amount", "=", 12],
                ["price_include", "=", True],
            ],
            ["id"],
            limit=2,
        )
        require(bool(rows), "impuesto IVA de ventas no configurado en Odoo")
        return rows[0]["id"]

    def draft(self, doc, raw, selected, reserve, previous, attachments=None):
        is_sale = doc.get("direction") == "emitida" or doc.get("move_type") == "out_invoice"
        move_type = "out_invoice" if is_sale else "in_invoice"
        expected_party_ok = (doc["vendor"] == self.company.nit) if is_sale else (doc["receiver"] == self.company.nit)
        require(self.company.upload and doc["kind"] == "FACT" and expected_party_ok
                and doc["digest"] == sha256(raw).hexdigest(), "documento")
        partner = self._resolve_partner(doc, is_sale)
        currency = self.one("res.currency", [["name", "=", doc["currency"]]], ["id"])["id"]
        origin = doc["series"] + "-" + doc["serial"]
        domain = [["company_id", "=", self.cid], ["move_type", "=", move_type], "|", ["ref", "=", doc["uuid"]],
                  "&", ["partner_id", "=", partner], "|", ["invoice_origin", "=", origin],
                  ["ref", "=", origin]]
        existing = self.rows("account.move", domain, ["ref"])
        if existing and not previous:
            return None
        vals = dict(company_id=self.cid, move_type=move_type, state="draft", auto_post="no", ref=doc["uuid"],
                    invoice_origin=origin, partner_id=partner, currency_id=currency,
                    invoice_date=doc["issued"][:10], invoice_line_ids=[])
        expected_tax = sum(doc["taxes"].values(), Decimal(0))
        tax_cache = {}
        tax_use = "sale" if is_sale else "purchase"
        if getattr(self, "version", 19) == 20:
            rounding = self.one("res.currency", [["id", "=", currency]], ["rounding"])["rounding"]
            require(rounding == 0.01, "precisión monetaria")
            method = self.one("res.company", [["id", "=", self.cid]],
                              ["tax_calculation_rounding_method"])["tax_calculation_rounding_method"]
            expected_tax = cents(expected_tax)
            require(method == "round_per_line" and
                    sum(cents(l["taxes"].get("IVA", Decimal(0))) for l in doc["lines"]) == expected_tax,
                    "redondeo IVA")
        for line, product in zip(doc["lines"], selected, strict=True):
            require(set(line["taxes"]) <= {"IVA"}, "tributo")
            tax_ids = [self._sale_tax_id(t) if is_sale else self.company.taxes[t] for t in line["taxes"]]
            for tid in tax_ids:
                if tid not in tax_cache:
                    tax_cache[tid] = self.one("account.tax", [["company_id", "=", self.cid], ["id", "=", tid],
                               ["type_tax_use", "=", tax_use]], ["price_include", "amount", "amount_type"])
                tax = tax_cache[tid]
                if getattr(self, "version", 19) == 20:
                    require(tax["amount_type"] == "percent" and tax["amount"] == 12 and
                            cents(line["total"] * 12 / 112) == cents(line["taxes"]["IVA"]), "redondeo IVA")
                require(tax["price_include"], "IVA incluido")
            require(line["unit"] in self.company.units, "unidad pendiente")
            values = dict(name=line["description"], quantity=float(line["quantity"]),
                          product_uom_id=self.company.units[line["unit"]], price_unit=float(line["price"]),
                          discount=float(100 * line["discount"] / line["gross"]) if line["gross"] else 0.,
                          tax_ids=[[6, 0, tax_ids]])
            if product:
                values["product_id"] = product["id"]
            if line.get("account_id"):
                values["account_id"] = int(line["account_id"])
            vals["invoice_line_ids"].append([0, 0, values])
        if existing:
            require(len(existing) == 1 and existing[0]["ref"] == doc["uuid"], "conflicto")
            mid = existing[0]["id"]
        else:
            require(not previous, "creación incierta")
            if self.company.manage_products and not is_sale:
                from .products import complete
                complete(self,doc,selected)
                for product, command in zip(selected,vals["invoice_line_ids"],strict=True):
                    if product:
                        command[2]["product_id"]=product["id"]
            reserve()
            mid = self.call("account.move", "create", [vals])
        move = self.one("account.move", [["id", "=", mid], ["company_id", "=", self.cid]],
                        ["state", "amount_total", "amount_tax", "invoice_line_ids", "ref",
                         "currency_id", "partner_id", "move_type", "invoice_date", "invoice_origin"])
        require(move["state"] == "draft" and move["ref"] == doc["uuid"] and move["invoice_origin"] == origin
                and move["partner_id"][0] == partner and move["currency_id"][0] == currency
                and move["move_type"] == move_type and move["invoice_date"] == vals["invoice_date"]
                and Decimal(str(move["amount_total"])) == doc["total"]
                and Decimal(str(move["amount_tax"])) == expected_tax, "diferencia Odoo")
        ids = move["invoice_line_ids"]
        rows = self.rows("account.move.line", [["id", "in", ids]],
                         ["name", "quantity", "price_unit", "price_total", "product_id", "tax_ids", "product_uom_id"],
                         len(ids)+1)
        for row, line, (_, _, expected) in zip(rows, doc["lines"], vals["invoice_line_ids"], strict=True):
            require(row["name"] == line["description"] and Decimal(str(row["price_total"])) == line["total"] and
                    Decimal(str(row["quantity"])) == line["quantity"] and
                    Decimal(str(row["price_unit"])) == line["price"] and
                    (row["product_id"] or [None])[0] == expected.get("product_id") and
                    row["product_uom_id"][0] == expected["product_uom_id"] and
                    sorted(row["tax_ids"]) == sorted(expected["tax_ids"][0][2]), "línea Odoo")
        for ext, (filename, data) in (attachments or {"xml":(doc["uuid"]+".xml", raw)}).items():
            require(ext in ("xml","pdf") and (ext != "xml" or data == raw), "adjunto")
            self.attach(mid, filename, data, ext)
        return mid

    def attach(self, mid, filename, raw, ext):
        link = dict(res_model="account.move", res_id=mid, name=filename)
        filters = [[k, "=", v] for k, v in link.items()]
        if not self.rows("ir.attachment", filters, ["name"]):
            self.call("ir.attachment", "create", [dict(**link, type="binary",
                      company_id=self.cid, **{self.binary_field: base64.b64encode(raw).decode()}, mimetype="application/"+ext)])
        attachment = self.one("ir.attachment", filters, [self.binary_field])
        content = attachment[self.binary_field]
        if isinstance(content, dict):
            content = content["content"]
        require(base64.b64decode(content) == raw, "adjunto")
