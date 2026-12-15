"""Capa de acceso a datos: facturas, ítems, categorías, reglas y estados."""
import json
import logging
import re
import sqlite3
import unicodedata
from datetime import datetime

from src.database.connection import DatabaseConnection

logger = logging.getLogger(__name__)


def normalizar_descripcion(texto: str) -> str:
    """Normaliza una descripción de ítem para emparejamiento en caché/reglas."""
    s = (texto or "").strip().lower()
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"\s+", " ", s)
    return s


class Repository:
    """Operaciones CRUD con la máquina de estados del diseño."""

    def __init__(self, db_path):
        self.conn = DatabaseConnection(db_path).connect()

    # ------------------------------------------------------------------
    def existe_uuid(self, uuid: str) -> bool:
        """True si el UUID ya está registrado (detección de duplicados)."""
        row = self.conn.execute(
            "SELECT 1 FROM facturas WHERE uuid = ?", (uuid,)).fetchone()
        return row is not None

    def fila_por_uuid(self, uuid: str) -> dict:
        row = self.conn.execute(
            "SELECT * FROM facturas WHERE uuid = ?", (uuid,)).fetchone()
        return dict(row) if row else {}

    def estado_actual(self, uuid: str) -> str | None:
        fila = self.fila_por_uuid(uuid)
        return fila.get("estado")

    # ------------------------------------------------------------------
    def insertar(self, data, estado: str = "VALIDADA",
                 pdf_path: str | None = None) -> int:
        """Inserta la factura; si el UUID ya existe devuelve su id (sin duplicar)."""
        existente = self.conn.execute(
            "SELECT id FROM facturas WHERE uuid = ?", (data.uuid,)).fetchone()
        if existente:
            return int(existente["id"])
        cursor = self.conn.execute(
            """
            INSERT INTO facturas
                (uuid, nit_emisor, nombre_emisor, fecha_emision,
                 fecha_certificacion, numero_documento, serie, tipo_documento,
                 total, moneda, xml_path, pdf_path, estado)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (data.uuid, data.nit_emisor, data.nombre_emisor, data.fecha_emision,
             data.fecha_certificacion, data.numero_documento, data.serie,
             data.tipo_documento, data.total, data.moneda,
             data.xml_path, pdf_path, estado))
        factura_id = int(cursor.lastrowid)
        items = getattr(data, "items", None) or []
        if items:
            self.insertar_items(factura_id, data.uuid, items)
        return factura_id

    # ------------------------------------------------------------------
    # Ítems de factura, categorías contables y reglas de clasificación
    # ------------------------------------------------------------------
    def insertar_items(self, factura_id: int, uuid: str, items: list) -> int:
        """Inserta las líneas del DTE en factura_items (idempotente por línea)."""
        insertados = 0
        for item in items:
            imp_list = [
                imp.model_dump() if hasattr(imp, "model_dump") else dict(imp)
                for imp in (getattr(item, "impuestos", None) or [])
            ]
            desc = getattr(item, "descripcion", "") or ""
            cur = self.conn.execute(
                """
                INSERT OR IGNORE INTO factura_items
                    (factura_id, uuid, numero_linea, bien_o_servicio, cantidad,
                     unidad_medida, descripcion, descripcion_norm, precio_unitario,
                     descuento, monto_gravable_iva, monto_iva, codigo_iva,
                     otros_impuestos, impuestos_json, total)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (factura_id, uuid, int(getattr(item, "numero_linea", 1)),
                 getattr(item, "bien_o_servicio", "") or "",
                 float(getattr(item, "cantidad", 1.0)),
                 getattr(item, "unidad_medida", "") or "",
                 desc, normalizar_descripcion(desc),
                 float(getattr(item, "precio_unitario", 0.0)),
                 float(getattr(item, "descuento", 0.0)),
                 float(getattr(item, "monto_gravable_iva", 0.0)),
                 float(getattr(item, "monto_iva", 0.0)),
                 getattr(item, "codigo_iva", "") or "",
                 float(getattr(item, "otros_impuestos", 0.0)),
                 json.dumps(imp_list, ensure_ascii=False),
                 float(getattr(item, "total", 0.0))),
            )
            insertados += cur.rowcount
        return insertados

    def items_por_uuid(self, uuid: str) -> list[dict]:
        """Devuelve todas las líneas de una factura con su categoría/cuenta Odoo."""
        rows = self.conn.execute(
            """
            SELECT fi.*,
                   c.codigo AS categoria_codigo,
                   c.nombre AS categoria_nombre,
                   c.cuenta_odoo_code,
                   c.cuenta_odoo_id
              FROM factura_items fi
              LEFT JOIN categorias_contables c ON c.id = fi.categoria_id
             WHERE fi.uuid = ?
             ORDER BY fi.numero_linea
            """,
            (uuid,)).fetchall()
        return [dict(r) for r in rows]

    def upsert_categoria(self, codigo: str, nombre: str,
                         cuenta_odoo_code: str | None = None,
                         cuenta_odoo_id: int | None = None,
                         descripcion: str | None = None) -> int:
        """Crea o actualiza una categoría contable del catálogo del cliente."""
        self.conn.execute(
            """
            INSERT INTO categorias_contables
                (codigo, nombre, cuenta_odoo_code, cuenta_odoo_id, descripcion)
            VALUES (?,?,?,?,?)
            ON CONFLICT(codigo) DO UPDATE SET
                nombre=excluded.nombre,
                cuenta_odoo_code=COALESCE(excluded.cuenta_odoo_code, cuenta_odoo_code),
                cuenta_odoo_id=COALESCE(excluded.cuenta_odoo_id, cuenta_odoo_id),
                descripcion=COALESCE(excluded.descripcion, descripcion),
                activa=1
            """,
            (codigo.strip(), nombre.strip(), cuenta_odoo_code,
             cuenta_odoo_id, descripcion))
        row = self.conn.execute(
            "SELECT id FROM categorias_contables WHERE codigo = ?",
            (codigo.strip(),)).fetchone()
        return int(row["id"])

    def listar_categorias(self, solo_activas: bool = True) -> list[dict]:
        sql = "SELECT * FROM categorias_contables"
        if solo_activas:
            sql += " WHERE activa = 1"
        sql += " ORDER BY codigo"
        return [dict(r) for r in self.conn.execute(sql).fetchall()]

    def guardar_regla(self, nit_emisor: str, categoria_id: int,
                      descripcion: str = "", origen: str = "MANUAL",
                      confianza: float = 1.0) -> int:
        """Guarda regla fija por NIT (descripcion='') o por (NIT + descripción)."""
        nit = (nit_emisor or "").strip().upper().replace("-", "")
        desc_norm = normalizar_descripcion(descripcion)
        now = datetime.now().isoformat(timespec="seconds")
        self.conn.execute(
            """
            INSERT INTO reglas_clasificacion
                (nit_emisor, descripcion_norm, categoria_id, origen, confianza, updated_at)
            VALUES (?,?,?,?,?,?)
            ON CONFLICT(nit_emisor, descripcion_norm) DO UPDATE SET
                categoria_id=excluded.categoria_id,
                origen=excluded.origen,
                confianza=excluded.confianza,
                updated_at=excluded.updated_at
            """,
            (nit, desc_norm, int(categoria_id), origen, float(confianza), now))
        row = self.conn.execute(
            "SELECT id FROM reglas_clasificacion "
            "WHERE nit_emisor = ? AND descripcion_norm = ?",
            (nit, desc_norm)).fetchone()
        return int(row["id"])

    def buscar_regla(self, nit_emisor: str, descripcion: str = "") -> dict | None:
        """Busca primero regla exacta (NIT + descripción) y luego regla por NIT."""
        nit = (nit_emisor or "").strip().upper().replace("-", "")
        desc_norm = normalizar_descripcion(descripcion)
        if desc_norm:
            row = self.conn.execute(
                "SELECT * FROM reglas_clasificacion "
                "WHERE nit_emisor = ? AND descripcion_norm = ?",
                (nit, desc_norm)).fetchone()
            if row:
                return dict(row)
        row = self.conn.execute(
            "SELECT * FROM reglas_clasificacion "
            "WHERE nit_emisor = ? AND descripcion_norm = ''",
            (nit,)).fetchone()
        return dict(row) if row else None

    def asignar_clasificacion_item(self, item_id: int, categoria_id: int | None,
                                   confianza: float, origen: str,
                                   estado: str = "CLASIFICADA",
                                   motivo: str | None = None) -> None:
        self.conn.execute(
            """
            UPDATE factura_items
               SET categoria_id=?, confianza=?, origen_clasificacion=?,
                   estado_clasificacion=?, motivo_clasificacion=?
             WHERE id=?
            """,
            (int(categoria_id) if categoria_id is not None else None,
             float(confianza), origen, estado, motivo, int(item_id)))

    def obtener_item(self, item_id: int) -> dict | None:
        row = self.conn.execute(
            """
            SELECT fi.*, f.nit_emisor, f.nombre_emisor, f.tipo_documento
              FROM factura_items fi
              JOIN facturas f ON f.id = fi.factura_id
             WHERE fi.id = ?
            """,
            (int(item_id),)).fetchone()
        return dict(row) if row else None

    def listar_items_pendientes_clasificacion(self, limite: int = 5000) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT fi.*, f.nit_emisor, f.nombre_emisor, f.tipo_documento
              FROM factura_items fi
              JOIN facturas f ON f.id = fi.factura_id
             WHERE fi.estado_clasificacion = 'PENDIENTE'
             ORDER BY fi.id
             LIMIT ?
            """,
            (int(limite),)).fetchall()
        return [dict(r) for r in rows]

    def listar_items_revision(self, limite: int = 200) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT fi.*, f.nit_emisor, f.nombre_emisor, f.fecha_emision,
                   c.codigo AS categoria_codigo, c.nombre AS categoria_nombre
              FROM factura_items fi
              JOIN facturas f ON f.id = fi.factura_id
              LEFT JOIN categorias_contables c ON c.id = fi.categoria_id
             WHERE fi.estado_clasificacion = 'REVISION_MANUAL'
             ORDER BY fi.id
             LIMIT ?
            """,
            (int(limite),)).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    def marcar_estado(self, uuid: str, estado: str,
                      mensaje_error: str | None = None) -> None:
        """Transición de estado; los errores incrementan intentos y mensaje."""
        fecha = datetime.now().isoformat(timespec="seconds")
        if estado == "SUBIDA":
            self.conn.execute(
                "UPDATE facturas SET estado=?, fecha_carga=? WHERE uuid=?",
                (estado, fecha, uuid))
        elif estado == "ERROR":
            self.conn.execute(
                """
                UPDATE facturas
                   SET estado='ERROR',
                       mensaje_error=COALESCE(?, mensaje_error),
                       intentos=intentos+1
                 WHERE uuid=?
                """,
                (mensaje_error, uuid))
        else:
            self.conn.execute(
                "UPDATE facturas SET estado=? WHERE uuid=?", (estado, uuid))

    def actualizar_rutas(self, uuid: str, xml_path: str | None = None,
                         pdf_path: str | None = None) -> None:
        """Guarda rutas finales de los XML y PDF en disco."""
        sets, vals = [], []
        if xml_path:
            sets.append("xml_path=?"); vals.append(xml_path)
        if pdf_path:
            sets.append("pdf_path=?"); vals.append(pdf_path)
        if not sets:
            return
        vals.append(uuid)
        self.conn.execute(f"UPDATE facturas SET {', '.join(sets)} WHERE uuid=?", vals)

    # ------------------------------------------------------------------
    def listar_por_estado(self, estados: tuple[str, ...]) -> list[dict]:
        marks = ", ".join("?" * len(estados))
        return [dict(r) for r in self.conn.execute(
            f"SELECT * FROM facturas WHERE estado IN ({marks}) ORDER BY id",
            estados).fetchall()]

    def errores(self) -> list[dict]:
        return self.listar_por_estado(("ERROR",))

    def contar_pendientes_subida(self) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM facturas WHERE estado IN "
            "('VALIDADA','PENDIENTE_SUBIDA')").fetchone()
        return int(row["n"])

    def resumen(self) -> dict[str:int]:
        rows = self.conn.execute(
            "SELECT estado, COUNT(*) AS n FROM facturas GROUP BY estado").fetchall()
        return {r["estado"]: int(r["n"]) for r in rows}

    def close(self) -> None:
        self.conn.close()
