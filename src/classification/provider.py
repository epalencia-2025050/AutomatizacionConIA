"""Interfaz desacoplada para proveedores de clasificación por IA (OpenAI / Gemini)."""
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class ClasificacionResultado:
    """Sugerencia de categoría contable devuelta por el proveedor de IA."""

    item_id: int
    categoria_codigo: str
    confianza: float
    motivo: str = ""


class BatchClassifierProvider(ABC):
    """Contrato común para clasificar lotes de ítems con cualquier LLM."""

    nombre: str = "base"

    @abstractmethod
    def clasificar_lote(self, items: list[dict],
                        categorias: list[dict]) -> list[ClasificacionResultado]:
        """Clasifica un lote de ítems (máx ~50) contra el catálogo contable."""


class NullProvider(BatchClassifierProvider):
    """Proveedor por defecto cuando aún no se configura API de IA.

    Permite operar con Reglas + Caché sin costos ni errores; los ítems
    nuevos pasan automáticamente a REVISION_MANUAL.
    """

    nombre = "none"

    def clasificar_lote(self, items: list[dict],
                        categorias: list[dict]) -> list[ClasificacionResultado]:
        return []


def construir_prompt_lote(items: list[dict], categorias: list[dict]) -> str:
    """Construye un prompt compacto con salida JSON estricta para cualquier LLM."""
    catalogo = [
        {
            "codigo": c["codigo"],
            "nombre": c["nombre"],
            "descripcion": c.get("descripcion") or "",
        }
        for c in categorias
    ]
    payload_items = [
        {
            "item_id": it["id"],
            "nit_emisor": it.get("nit_emisor") or "",
            "proveedor": it.get("nombre_emisor") or "",
            "bien_o_servicio": it.get("bien_o_servicio") or "",
            "descripcion": it.get("descripcion") or "",
            "total": it.get("total") or 0.0,
        }
        for it in items
    ]
    return (
        "Eres un asistente contable experto en Guatemala (FEL SAT).\n"
        "Clasifica cada ítem en UNA categoría del catálogo proporcionado.\n"
        "Si la descripción es demasiado ambigua, asigna confianza baja (< 0.70).\n"
        "Responde EXCLUSIVAMENTE un arreglo JSON válido con objetos:\n"
        '{"item_id": int, "categoria_codigo": str, "confianza": float (0.0-1.0), "motivo": str}\n\n'
        f"CATALOGO:\n{json.dumps(catalogo, ensure_ascii=False)}\n\n"
        f"ITEMS:\n{json.dumps(payload_items, ensure_ascii=False)}"
    )
