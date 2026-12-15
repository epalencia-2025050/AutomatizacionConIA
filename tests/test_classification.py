"""Pruebas de Fase 3: motor de clasificación contable híbrido (reglas + IA batch)."""
import pytest

from src.classification import (
    BatchClassifierProvider,
    ClasificacionResultado,
    HybridClassifier,
    construir_prompt_lote,
)
from src.database.repository import Repository
from src.processing.models import FacturaDTE, ItemDTE


class FakeAIProvider(BatchClassifierProvider):
    nombre = "mock"

    def __init__(self, respuestas_por_desc: dict[str, tuple[str, float, str]],
                 fallar: bool = False):
        self.respuestas = respuestas_por_desc
        self.fallar = fallar
        self.llamadas: list[list[dict]] = []

    def clasificar_lote(self, items: list[dict],
                        categorias: list[dict]) -> list[ClasificacionResultado]:
        self.llamadas.append(items)
        if self.fallar:
            raise RuntimeError("Rate limit 429 simulado")
        salida = []
        for it in items:
            clave = (it.get("descripcion") or "").strip().lower()
            if clave in self.respuestas:
                cod, conf, mot = self.respuestas[clave]
                salida.append(ClasificacionResultado(
                    item_id=it["id"],
                    categoria_codigo=cod,
                    confianza=conf,
                    motivo=mot,
                ))
        return salida


def _factura(uuid: str, nit: str, nombre: str, descripciones: list[str]) -> FacturaDTE:
    items = [
        ItemDTE(
            numero_linea=i,
            bien_o_servicio="B",
            cantidad=1.0,
            descripcion=d,
            precio_unitario=100.0,
            precio=100.0,
            total=100.0,
            codigo_iva="1",
            monto_gravable_iva=89.29,
            monto_iva=10.71,
        )
        for i, d in enumerate(descripciones, start=1)
    ]
    return FacturaDTE(
        xml_path=f"/tmp/{uuid}.xml",
        uuid=uuid,
        tipo_documento="FACT",
        fecha_emision="2026-11-10T08:00:00-06:00",
        nit_emisor=nit,
        nombre_emisor=nombre,
        total=100.0 * len(items),
        iva=10.71 * len(items),
        num_items=len(items),
        items=items,
    )


def _setup_catalogo(repo: Repository) -> dict[str, int]:
    return {
        "INSUMOS": repo.upsert_categoria("INSUMOS", "Insumos de Producción", "5.1.01.02"),
        "PAPELERIA": repo.upsert_categoria("PAPELERIA", "Papelería y Útiles", "5.2.01.03"),
        "ENERGIA": repo.upsert_categoria("ENERGIA", "Energía Eléctrica", "5.2.01.08"),
        "POR_CLASIFICAR": repo.upsert_categoria("POR_CLASIFICAR", "Gastos por Clasificar", "5.9.99.99"),
    }


def test_reglas_dedup_intralote_y_umbral_confianza(tmp_path):
    repo = Repository(tmp_path / "c1.db")
    cats = _setup_catalogo(repo)

    # Regla fija por NIT (EEGSA siempre es ENERGIA)
    repo.guardar_regla("1111111K", cats["ENERGIA"], descripcion="", origen="PROVEEDOR")

    # Insertar 3 facturas:
    # - F1: EEGSA (debe resolverse por regla, 0 IA)
    # - F2 y F3: mismo proveedor con "Resma Papel Carta" repetido + un ítem ambiguo "Varios"
    f1 = _factura("11111111-1111-1111-1111-111111111111", "1111111K", "EEGSA", ["Consumo Noviembre"])
    f2 = _factura("22222222-2222-2222-2222-222222222222", "56407734", "LIBRERIA SA", ["Resma Papel Carta", "Varios"])
    f3 = _factura("33333333-3333-3333-3333-333333333333", "56407734", "LIBRERIA SA", ["RESMA  PAPEL  CARTA"])
    for f in (f1, f2, f3):
        repo.insertar(f, estado="VALIDADA")

    provider = FakeAIProvider({
        "resma papel carta": ("PAPELERIA", 0.94, "Útiles de oficina"),
        "varios": ("PAPELERIA", 0.45, "Descripción muy ambigua"),
    })
    engine = HybridClassifier(
        repo,
        settings={"classification": {"umbral_confianza": 0.85, "tamano_lote_ia": 50}},
        provider=provider,
    )
    stats = engine.clasificar_pendientes()

    assert stats["total_pendientes"] == 4
    assert stats["por_regla"] == 1
    assert stats["por_ia"] == 2          # las 2 resmas clasificadas con 1 sola consulta
    assert stats["revision_manual"] == 1 # "Varios" quedó en revisión manual
    assert stats["lotes_ia"] == 1
    # Solo se enviaron 2 representantes únicos a la IA ("Resma Papel Carta" y "Varios")
    assert len(provider.llamadas[0]) == 2

    revision = repo.listar_items_revision()
    assert len(revision) == 1
    assert revision[0]["descripcion"] == "Varios"
    assert revision[0]["estado_clasificacion"] == "REVISION_MANUAL"

    # El contador aprueba "Varios" como INSUMOS -> el sistema aprende la regla
    engine.aprobar_y_aprender(revision[0]["id"], cats["INSUMOS"], guardar_regla=True)
    assert repo.listar_items_revision() == []

    # Nueva factura con "Varios" del mismo NIT -> ahora se resuelve 100% por regla ($0 IA)
    f4 = _factura("44444444-4444-4444-4444-444444444444", "56407734", "LIBRERIA SA", ["Varios"])
    repo.insertar(f4, estado="VALIDADA")
    stats2 = engine.clasificar_pendientes()
    assert stats2["por_regla"] == 1
    assert stats2["lotes_ia"] == 0
    repo.close()


def test_fallo_ia_aisla_errores_y_envia_a_revision_manual(tmp_path):
    repo = Repository(tmp_path / "c2.db")
    cats = _setup_catalogo(repo)
    f1 = _factura("55555555-5555-5555-5555-555555555555", "56407734", "PROV SA", ["Harina Suave 50LB"])
    repo.insertar(f1, estado="VALIDADA")

    engine = HybridClassifier(repo, provider=FakeAIProvider({}, fallar=True))
    stats = engine.clasificar_pendientes()

    assert stats["errores_ia"] == 1
    assert stats["revision_manual"] == 1
    items = repo.items_por_uuid(f1.uuid)
    assert items[0]["estado_clasificacion"] == "REVISION_MANUAL"
    assert items[0]["categoria_id"] == cats["POR_CLASIFICAR"]
    repo.close()


def test_construir_prompt_lote_contiene_catalogo_e_items():
    prompt = construir_prompt_lote(
        [{"id": 7, "nit_emisor": "123", "nombre_emisor": "ACME",
          "bien_o_servicio": "B", "descripcion": "Harina", "total": 50.0}],
        [{"codigo": "INSUMOS", "nombre": "Insumos", "descripcion": "Materia prima"}],
    )
    assert "INSUMOS" in prompt
    assert "Harina" in prompt
    assert '"item_id": 7' in prompt
