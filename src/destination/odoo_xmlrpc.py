"""Módulo destino Odoo vía API XML-RPC (Fase 5, mejora #1).

Odoo incluye en TODAS las versiones una API XML-RPC:
  <instancia>/xmlrpc/2/common  -> versión + authenticate(db, user, password)
  <instancia>/xmlrpc/2/object  -> create/search/print sobre los modelos

Ventajas sobre el módulo por navegador (src/destination/odoo.py):
 - No depende de la UI: no se rompe al cambiar de versión Odoo (16/17/18)
 - Confirmación 100% verificable: el registro existe con ref=UUID
 - Anti-duplicados real: busca ref=UUID ANTES de crear
 - Una factura se procesa en <1 s sin render de pantallas

Credenciales: .env con DEST_USER, DEST_PASSWORD y (self-hosted) DEST_DB.
Sin API Key de pago: la contraseña del usuario sirve directamente.
"""
import base64
import logging
import os
import xmlrpc.client as rpc
from pathlib import Path

from src.destination.module import (DestinationModule, NoConfiguradoError,
                                    ResultadoEnvio)

logger = logging.getLogger(__name__)

MIMETYPES = {".xml": "application/xml", ".pdf": "application/pdf"}


class OdooXmlrpcModule(DestinationModule):
    """Plug-in de destino que registra facturas de proveedor en Odoo."""

    name = "odoo-xmlrpc"

    def __init__(self, settings: dict):
        self.dest = settings.get("destination") or {}
        self.cfg = (self.dest.get("xmlrpc") or {})
        self.url = (self.dest.get("url") or "").strip().rstrip("/")
        self.db = (self.cfg.get("db") or os.getenv("DEST_DB", "")).strip()
        self.uid: int | None = None
        self._password = ""
        self.common: rpc.ServerProxy | None = None
        self.models: rpc.ServerProxy | None = None
        # Cachés en memoria para evitar miles de consultas repetidas por XML-RPC
        self._cache_partners: dict[str, int] = {}
        self._cache_cuentas: dict[str, int] = {}
        self._cache_uuids: set[str] = set()

    # ------------------------------------------------------------------
    def configurado(self) -> bool:
        return bool(self.url) and bool(self.db)

    # ------------------------------------------------------------------
    def login(self) -> None:
        """Autentica con email+password del usuario (sin API Key)."""
        user = os.getenv("DEST_USER", "")
        password = os.getenv("DEST_PASSWORD", "")
        if not self.url or not self.db:
            raise NoConfiguradoError(
                "Odoo XML-RPC sin configurar: llenar settings.yaml "
                "(destination.url + destination.xmlrpc.db) ")
        if not user or not password:
            raise ValueError("DEST_USER y DEST_PASSWORD deben ir en .env")

        self.common = rpc.ServerProxy(f"{self.url}/xmlrpc/2/common",
                                      allow_none=True)
        try:
            version = self.common.version()
            logger.info("Odoo %s detectado en %s",
                        version.get("server_serie", "?"), self.url)
        except Exception as exc:
            raise ConnectionError(f"No se alcanzó {self.url}: {exc}") from exc

        uid = self.common.authenticate(self.db, user, password, {})
        if not uid:
            raise PermissionError(
                "Login Odoo XML-RPC rechazado (usuario/contraseña/BD)")
        self.uid = int(uid)
        self._password = password
        self.models = rpc.ServerProxy(f"{self.url}/xmlrpc/2/object",
                                      allow_none=True)
        logger.info("Autenticado en Odoo (uid=%s, bd=%s)", uid, self.db)

    # ------------------------------------------------------------------
    def _kw(self, model: str, method: str, args: list,
            kwargs: dict | None = None):
        return self.models.execute_kw(self.db, self.uid, self._password,
                                      model, method, args, kwargs or {})

    def precargar_catalogos(self) -> None:
        """Pre-carga proveedores y cuentas contables en memoria para lotes grandes."""
        if self.uid is None:
            self.login()
        try:
            partners = self._kw(
                "res.partner", "search_read",
                [[["vat", "!=", False]]],
                {"fields": ["id", "name", "vat"], "limit": 10000},
            ) or []
            for p in partners:
                pid = int(p["id"])
                vat = (p.get("vat") or "").strip().upper().replace("-", "")
                if vat:
                    self._cache_partners[vat] = pid
                if p.get("name"):
                    self._cache_partners[f"NAME:{p['name'].strip().lower()}"] = pid
        except Exception as exc:
            logger.debug("No se precargaron partners: %s", exc)

        try:
            cuentas = self._kw(
                "account.account", "search_read",
                [[]],
                {"fields": ["id", "code"], "limit": 5000},
            ) or []
            for c in cuentas:
                code = (c.get("code") or "").strip()
                if code:
                    self._cache_cuentas[code] = int(c["id"])
        except Exception as exc:
            logger.debug("No se precargaron cuentas contables: %s", exc)

    def _resolver_partner(self, factura: dict) -> int:
        """Busca el proveedor por NIT (con y sin guión) o nombre; lo crea si falta."""
        nit = (factura.get("nit_emisor") or "").strip()
        nit_norm = nit.upper().replace("-", "")
        nombre = (factura.get("nombre_emisor") or "").strip()
        if not nit and not nombre:
            raise ValueError("La factura no trae emisor (NIT ni nombre)")

        if nit_norm and nit_norm in self._cache_partners:
            return self._cache_partners[nit_norm]
        if nombre and f"NAME:{nombre.lower()}" in self._cache_partners:
            return self._cache_partners[f"NAME:{nombre.lower()}"]

        dominio = [
            "|", "|",
            ["vat", "=", nit],
            ["vat", "=", nit.replace("-", "")],
            ["name", "=", nombre],
        ]
        filas = self._kw("res.partner", "search_read", [dominio],
                         {"fields": ["id", "name"], "limit": 1})
        if filas:
            pid = int(filas[0]["id"])
            if nit_norm:
                self._cache_partners[nit_norm] = pid
            if nombre:
                self._cache_partners[f"NAME:{nombre.lower()}"] = pid
            return pid

        if not self.cfg.get("crear_partner", True):
            raise ValueError(f"Proveedor no encontrado en Odoo (NIT={nit})")
        nuevo = self._kw("res.partner", "create",
                         [{"name": nombre or f"Proveedor FEL {nit}",
                           "vat": nit}])
        pid = int(nuevo) if nuevo and not isinstance(nuevo, list) else int(nuevo[0])
        if nit_norm:
            self._cache_partners[nit_norm] = pid
        if nombre:
            self._cache_partners[f"NAME:{nombre.lower()}"] = pid
        logger.info("Proveedor creado en Odoo: %s (id=%s)", nombre, pid)
        return pid

    def _resolver_cuenta(self, cuenta_id: int | None = None,
                         cuenta_code: str | None = None) -> int | None:
        """Resuelve account_id en Odoo por ID directo o código de cuenta."""
        if cuenta_id:
            return int(cuenta_id)
        code = (cuenta_code or "").strip()
        if not code:
            return None
        if code in self._cache_cuentas:
            return self._cache_cuentas[code]
        try:
            filas = self._kw(
                "account.account", "search_read",
                [[["code", "=", code]]],
                {"fields": ["id", "code"], "limit": 1},
            ) or []
            if filas:
                aid = int(filas[0]["id"])
                self._cache_cuentas[code] = aid
                return aid
        except Exception as exc:
            logger.debug("No se pudo resolver cuenta %r: %s", code, exc)
        return None

    def _construir_lineas(self, factura: dict) -> list[tuple]:
        """Construye invoice_line_ids con desglose por ítem, cuenta e impuestos FEL."""
        items = factura.get("items") or []
        uuid = (factura.get("uuid") or "").strip()
        if not items:
            return [(0, 0, {
                "name": (f"FEL {factura.get('numero_documento')}"
                         f" / {uuid[:8]}"),
                "quantity": 1.0,
                "price_unit": float(factura.get("total") or 0.0),
            })]

        tax_iva_id = self.cfg.get("tax_iva_id")
        tax_exento_id = self.cfg.get("tax_exento_id")
        precio_incluye_iva = bool(self.cfg.get("precio_incluye_iva", False))
        tipo_doc = (factura.get("tipo_documento") or "").strip().upper()
        lineas: list[tuple] = []

        for item in items:
            cantidad = float(item.get("cantidad") or 1.0)
            if cantidad <= 0:
                cantidad = 1.0
            total_linea = float(item.get("total") or 0.0)
            monto_gravable = float(item.get("monto_gravable_iva") or 0.0)
            monto_iva = float(item.get("monto_iva") or 0.0)
            otros_imp = float(item.get("otros_impuestos") or 0.0)
            codigo_iva = str(item.get("codigo_iva") or "").strip()
            desc = (item.get("descripcion") or "").strip() or f"Línea {item.get('numero_linea', 1)}"

            account_id = self._resolver_cuenta(
                cuenta_id=item.get("cuenta_odoo_id"),
                cuenta_code=item.get("cuenta_odoo_code"),
            )

            es_gravado_iva = (
                tipo_doc not in ("FPEQ", "RDON", "RECI")
                and codigo_iva == "1"
                and monto_iva > 0
            )

            linea_vals: dict = {"name": desc, "quantity": cantidad}
            if account_id is not None:
                linea_vals["account_id"] = account_id

            if es_gravado_iva and tax_iva_id:
                base_total = (
                    (monto_gravable + monto_iva) if precio_incluye_iva
                    else (monto_gravable if monto_gravable > 0 else total_linea - monto_iva - otros_imp)
                )
                linea_vals["price_unit"] = round(base_total / cantidad, 6)
                linea_vals["tax_ids"] = [(6, 0, [int(tax_iva_id)])]
                lineas.append((0, 0, linea_vals))

                # Si hay IDP / PETROLEO u otro impuesto no sujeto a IVA, va en línea separada exenta
                if otros_imp > 0:
                    linea_idp: dict = {
                        "name": f"IDP / Otros impuestos - {desc}",
                        "quantity": 1.0,
                        "price_unit": round(otros_imp, 6),
                        "tax_ids": [(6, 0, [int(tax_exento_id)])] if tax_exento_id else [(6, 0, [])],
                    }
                    if account_id is not None:
                        linea_idp["account_id"] = account_id
                    lineas.append((0, 0, linea_idp))
            else:
                # Exento (codigo_iva=2), Pequeño Contribuyente (FPEQ) o sin tax_iva_id configurado
                linea_vals["price_unit"] = round(total_linea / cantidad, 6)
                if not es_gravado_iva:
                    linea_vals["tax_ids"] = (
                        [(6, 0, [int(tax_exento_id)])] if tax_exento_id else [(6, 0, [])]
                    )
                lineas.append((0, 0, linea_vals))

        return lineas

    def _construir_vals_move(self, factura: dict) -> dict:
        """Arma el diccionario de valores para account.move (in_invoice o in_refund)."""
        uuid = (factura.get("uuid") or "").strip()
        partner_id = self._resolver_partner(factura)
        fecha_raw = str(factura.get("fecha_emision") or "").strip()
        fecha_odoo = fecha_raw[:10] if len(fecha_raw) >= 10 else None
        tipo_doc = (factura.get("tipo_documento") or "").strip().upper()
        move_type = "in_refund" if tipo_doc == "NCRE" else "in_invoice"

        vals: dict = {
            "move_type": move_type,
            "ref": uuid,                     # referencia = FEL UUID
            "partner_id": partner_id,
            "invoice_date": fecha_odoo,
            "invoice_line_ids": self._construir_lineas(factura),
        }
        if vals["invoice_date"] in ("", "None", None):
            vals.pop("invoice_date", None)
        if self.cfg.get("publicar", False):
            vals["state"] = "posted"   # opcional: contabilizada directa
        return vals

    # ------------------------------------------------------------------
    def enviar(self, factura: dict, xml_path=None, pdf_path=None) -> ResultadoEnvio:
        """Crea una factura de proveedor DRAFT con ref=UUID y adjunta XML/PDF.

        Deduplicación: si ya existe account.move con ref=UUID, no se crea
        nada y se confirma (SUBIDA) — nunca hay duplicados.
        """
        if not self.configurado():
            raise NoConfiguradoError("Odoo XML-RPC sin url/db configuradas")
        if self.uid is None:
            self.login()

        uuid = (factura.get("uuid") or "").strip()
        if not uuid:
            return ResultadoEnvio.ERROR

        try:
            # --- anti-duplicados: buscar antes de crear ---
            if uuid in self._cache_uuids:
                return ResultadoEnvio.SUBIDA
            existentes = self._kw("account.move", "search",
                                  [[["ref", "=", uuid]]], {"limit": 1})
            if existentes:
                self._cache_uuids.add(uuid)
                logger.info("UUID=%s ya está registrado (id=%s): no duplica",
                            uuid, existentes[0])
                return ResultadoEnvio.SUBIDA

            vals = self._construir_vals_move(factura)
            move_id = self._kw("account.move", "create", [vals])
            move_id = int(move_id[0] if isinstance(move_id, list) else move_id)
            self._cache_uuids.add(uuid)
            logger.info("Factura creada en Odoo: account.move id=%s (UUID=%s, %s líneas)",
                        move_id, uuid, len(vals["invoice_line_ids"]))

            # --- adjuntos (XML siempre; PDF sólo si solo_xml es False) ---
            solo_xml = bool(self.cfg.get("solo_xml", False))
            adjuntos = (xml_path,) if solo_xml else (xml_path, pdf_path)
            for archivo in adjuntos:
                if archivo and Path(str(archivo)).exists():
                    try:
                        self._adjuntar(move_id, Path(archivo))
                    except Exception as exc:   # pylint: disable=broad-except
                        logger.warning("Factura id=%s creada, pero falló adjunto %s: %s",
                                       move_id, Path(str(archivo)).name, exc)

            return self.verificar(uuid) and ResultadoEnvio.SUBIDA \
                or ResultadoEnvio.SIN_CONFIRMACION

        except rpc.Fault as exc:
            logger.error("Odoo rechazó la factura (UUID=%s): %s", uuid, exc)
            return ResultadoEnvio.ERROR
        except Exception as exc:   # pylint: disable=broad-except
            logger.exception("Fallo de envío XML-RPC (UUID=%s): %s", uuid, exc)
            return ResultadoEnvio.ERROR

    def enviar_lote(self, facturas: list[dict],
                    tamano_lote: int | None = None) -> dict[str, ResultadoEnvio]:
        """Crea facturas en lotes de N registros en Odoo con fallback 1 a 1."""
        if not self.configurado():
            raise NoConfiguradoError("Odoo XML-RPC sin url/db configuradas")
        if self.uid is None:
            self.login()
        self.precargar_catalogos()

        lote_size = max(1, int(tamano_lote or self.cfg.get("tamano_lote", 50)))
        resultados: dict[str, ResultadoEnvio] = {}
        solo_xml = bool(self.cfg.get("solo_xml", False))

        # Pre-verificar UUIDs ya existentes en Odoo en una sola consulta
        uuids_solic = [str(f.get("uuid") or "").strip() for f in facturas if f.get("uuid")]
        if uuids_solic:
            try:
                exist = self._kw(
                    "account.move", "search_read",
                    [[["ref", "in", uuids_solic]]],
                    {"fields": ["ref"]},
                ) or []
                for row in exist:
                    if row.get("ref"):
                        self._cache_uuids.add(str(row["ref"]))
            except Exception as exc:
                logger.debug("No se pudo pre-verificar UUIDs en lote: %s", exc)

        pendientes: list[dict] = []
        for f in facturas:
            uuid = (f.get("uuid") or "").strip()
            if not uuid:
                continue
            if uuid in self._cache_uuids:
                resultados[uuid] = ResultadoEnvio.SUBIDA
            else:
                pendientes.append(f)

        for inicio in range(0, len(pendientes), lote_size):
            bloque = pendientes[inicio:inicio + lote_size]
            vals_bloque: list[dict] = []
            facturas_validas: list[dict] = []
            for f in bloque:
                uuid = f["uuid"].strip()
                try:
                    vals_bloque.append(self._construir_vals_move(f))
                    facturas_validas.append(f)
                except Exception as exc:
                    logger.error("Error preparando factura UUID=%s: %s", uuid, exc)
                    resultados[uuid] = ResultadoEnvio.ERROR

            if not vals_bloque:
                continue

            try:
                ids_creados = self._kw("account.move", "create", [vals_bloque])
                if not isinstance(ids_creados, list):
                    ids_creados = [ids_creados]
                for f, move_id in zip(facturas_validas, ids_creados):
                    uuid = f["uuid"].strip()
                    self._cache_uuids.add(uuid)
                    adjuntos = (f.get("xml_path"),) if solo_xml else (f.get("xml_path"), f.get("pdf_path"))
                    for archivo in adjuntos:
                        if archivo and Path(str(archivo)).exists():
                            try:
                                self._adjuntar(int(move_id), Path(str(archivo)))
                            except Exception as exc:
                                logger.warning("Fallo adjunto en lote move=%s: %s", move_id, exc)
                    resultados[uuid] = ResultadoEnvio.SUBIDA
            except Exception as exc:
                logger.warning("Fallo creación en lote (%s facturas): %s — reintentando 1 a 1",
                               len(facturas_validas), exc)
                for f in facturas_validas:
                    uuid = f["uuid"].strip()
                    resultados[uuid] = self.enviar(f, f.get("xml_path"), f.get("pdf_path"))

        return resultados

    def _adjuntar(self, move_id: int, archivo: Path) -> None:
        self._kw("ir.attachment", "create", [{
            "name": archivo.name,
            "type": "binary",
            "datas": base64.b64encode(archivo.read_bytes()).decode("ascii"),
            "mimetype": MIMETYPES.get(archivo.suffix.lower(),
                                      "application/octet-stream"),
            "res_model": "account.move",
            "res_id": move_id,
        }])

    # ------------------------------------------------------------------
    def verificar(self, uuid: str) -> bool:
        """Confirmación verificable: el registro existe con ref = UUID."""
        if not uuid or self.uid is None:
            return False
        try:
            ids = self._kw("account.move", "search",
                           [[["ref", "=", uuid]]], {"limit": 1})
            return bool(ids)
        except Exception as exc:   # pylint: disable=broad-except
            logger.error("No se pudo verificar UUID=%s en Odoo: %s", uuid, exc)
            return False
