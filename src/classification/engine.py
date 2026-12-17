"""Motor de clasificación contable híbrido (Fase 3).

Orden de resolución (de menor a mayor costo):
  1. Regla fija por NIT o caché exacta (NIT + descripción normalizada) -> $0, instantáneo.
  2. Deduplicación intra-lote: si 20 facturas traen la misma descripción del mismo NIT,
     se consulta a la IA UNA sola vez y se aplica a las 20 líneas.
  3. Proveedor de IA en lotes (ej. 50 ítems por llamada) con umbral de confianza:
       - confianza >= umbral_confianza -> CLASIFICADA
       - confianza <  umbral_confianza -> REVISION_MANUAL (cuenta puente si existe)
  4. Aprendizaje continuo: cuando el contador aprueba o corrige un ítem
     (aprobar_y_aprender), se guarda la regla en BD para no volver a consultar a la IA.
"""
import logging

from src.classification.provider import (
    BatchClassifierProvider,
    ClasificacionResultado,
    NullProvider,
)
from src.database.repository import Repository, normalizar_descripcion

logger = logging.getLogger(__name__)


class HybridClassifier:
    """Clasifica líneas pendientes en factura_items combinando reglas y LLM."""

    def __init__(self, repo: Repository, settings: dict | None = None,
                 provider: BatchClassifierProvider | None = None):
        self.repo = repo
        cfg = (settings or {}).get("classification") or {}
        self.umbral_confianza = float(cfg.get("umbral_confianza", 0.85))
        self.tamano_lote_ia = max(1, int(cfg.get("tamano_lote_ia", 50)))
        self.codigo_por_revisar = (cfg.get("categoria_por_revisar") or "POR_CLASIFICAR").strip()
        self.provider: BatchClassifierProvider = provider or NullProvider()

    # ------------------------------------------------------------------
    def clasificar_pendientes(self, limite: int = 5000) -> dict[str, int]:
        """Procesa todos los ítems en estado PENDIENTE y devuelve métricas."""
        stats = {
            "total_pendientes": 0,
            "por_regla": 0,
            "por_ia": 0,
            "revision_manual": 0,
            "lotes_ia": 0,
            "errores_ia": 0,
        }
        categorias = self.repo.listar_categorias(solo_activas=True)
        mapa_codigo_id = {c["codigo"]: int(c["id"]) for c in categorias}
        cat_revisar_id = mapa_codigo_id.get(self.codigo_por_revisar)

        pendientes = self.repo.listar_items_pendientes_clasificacion(limite=limite)
        stats["total_pendientes"] = len(pendientes)
        if not pendientes:
            return stats

        # --- Capas 1 y 2: Reglas por NIT y caché exacta (NIT + descripción) ---
        grupos_sin_regla: dict[tuple[str, str], list[dict]] = {}
        for item in pendientes:
            nit = (item.get("nit_emisor") or "").strip().upper().replace("-", "")
            desc = item.get("descripcion") or ""
            regla = self.repo.buscar_regla(nit, desc)
            if regla is not None:
                self.repo.asignar_clasificacion_item(
                    item["id"],
                    categoria_id=int(regla["categoria_id"]),
                    confianza=float(regla.get("confianza", 1.0)),
                    origen=f"REGLA_{regla.get('origen', 'MANUAL')}",
                    estado="CLASIFICADA",
                    motivo="Coincidencia en memoria/reglas",
                )
                stats["por_regla"] += 1
            else:
                clave = (nit, normalizar_descripcion(desc))
                grupos_sin_regla.setdefault(clave, []).append(item)

        if not grupos_sin_regla:
            logger.info("Clasificación finalizada 100%% por reglas/caché: %s", stats)
            return stats

        # --- Capa 3: IA en lotes sobre representantes únicos ---
        representantes = [grupo[0] for grupo in grupos_sin_regla.values()]
        clave_por_rep_id = {
            grupo[0]["id"]: clave for clave, grupo in grupos_sin_regla.items()
        }
        resultados_por_clave: dict[tuple[str, str], ClasificacionResultado] = {}

        for inicio in range(0, len(representantes), self.tamano_lote_ia):
            lote = representantes[inicio:inicio + self.tamano_lote_ia]
            if isinstance(self.provider, NullProvider):
                break
            stats["lotes_ia"] += 1
            try:
                respuestas = self.provider.clasificar_lote(lote, categorias)
                for res in respuestas:
                    clave = clave_por_rep_id.get(res.item_id)
                    if clave is not None:
                        resultados_por_clave[clave] = res
            except Exception as exc:   # pylint: disable=broad-except
                stats["errores_ia"] += 1
                logger.error("Fallo lote IA (%s ítems): %s", len(lote), exc)

        # Aplicar resultados (o mandar a REVISION_MANUAL) a todos los ítems de cada grupo
        for clave, grupo in grupos_sin_regla.items():
            res = resultados_por_clave.get(clave)
            cat_id = mapa_codigo_id.get(res.categoria_codigo) if res else None
            if res and cat_id is not None and res.confianza >= self.umbral_confianza:
                for item in grupo:
                    self.repo.asignar_clasificacion_item(
                        item["id"],
                        categoria_id=cat_id,
                        confianza=res.confianza,
                        origen=f"IA_{self.provider.nombre.upper()}",
                        estado="CLASIFICADA",
                        motivo=res.motivo,
                    )
                    stats["por_ia"] += 1
            else:
                confianza = res.confianza if res else 0.0
                motivo = (
                    res.motivo if (res and res.motivo)
                    else "Sin regla previa ni clasificación IA con confianza suficiente"
                )
                destino_cat = cat_id if cat_id is not None else cat_revisar_id
                for item in grupo:
                    self.repo.asignar_clasificacion_item(
                        item["id"],
                        categoria_id=destino_cat,
                        confianza=confianza,
                        origen=f"IA_{self.provider.nombre.upper()}" if res else "PENDIENTE_IA",
                        estado="REVISION_MANUAL",
                        motivo=motivo,
                    )
                    stats["revision_manual"] += 1

        logger.info("Clasificación híbrida finalizada: %s", stats)
        return stats

    # ------------------------------------------------------------------
    def aprobar_y_aprender(self, item_id: int, categoria_id: int,
                           guardar_regla: bool = True,
                           aplicar_a_proveedor: bool = False) -> None:
        """El contador aprueba/corrige un ítem y el sistema aprende la regla."""
        item = self.repo.obtener_item(item_id)
        if item is None:
            raise ValueError(f"Ítem no encontrado: id={item_id}")

        self.repo.asignar_clasificacion_item(
            item_id,
            categoria_id=categoria_id,
            confianza=1.0,
            origen="MANUAL",
            estado="APROBADA",
            motivo="Aprobado por contabilidad",
        )
        if guardar_regla:
            desc = "" if aplicar_a_proveedor else (item.get("descripcion") or "")
            origen = "PROVEEDOR" if aplicar_a_proveedor else "MANUAL"
            self.repo.guardar_regla(
                nit_emisor=item["nit_emisor"],
                categoria_id=categoria_id,
                descripcion=desc,
                origen=origen,
                confianza=1.0,
            )
