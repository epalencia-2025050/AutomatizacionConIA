"""Búsqueda histórica contable (RAG) sobre facturas ya contabilizadas en Odoo.

En lugar de adivinar por categorías genéricas de producto, consulta el
historial real de `account.move.line` (facturas de proveedor `posted`) para
encontrar una factura/línea parecida y asignar la misma cuenta contable
(`account_id`) y producto (`product_id`) que contabilidad ya utiliza.
"""
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from weakref import WeakKeyDictionary

from .fel import nit as clean_nit
from .matching import normalize

_INDEX_CACHE: dict[tuple[int, int], "HistoryIndex"] = {}


def _norm_move_type(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    return "out_invoice" if val in ("out_invoice", "out_refund", "emitida", "venta") else "in_invoice"


class HistoryIndex:
    """Índice en memoria O(1) + índice invertido de tokens separado por move_type."""

    def __init__(self, history_rows: list[dict]):
        self.exact_map: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
        self.unique_rows: dict[str, list[dict]] = {"in_invoice": [], "out_invoice": []}
        self.token_to_idx: dict[str, dict[str, set[int]]] = {
            "in_invoice": defaultdict(set),
            "out_invoice": defaultdict(set),
        }
        self.vendor_to_idx: dict[str, dict[str, set[int]]] = {
            "in_invoice": defaultdict(set),
            "out_invoice": defaultdict(set),
        }
        seen_unique: set[tuple] = set()

        for r in history_rows:
            acc_id = r.get("account_id")
            if not acc_id:
                continue
            mtype = _norm_move_type(r.get("move_type"))
            v_nit = r.get("vendor_nit") or ""
            d_norm = r.get("description_norm") or normalize(r.get("description") or "")
            if not d_norm:
                continue
            if "description_norm" not in r or not r["description_norm"]:
                r = dict(r, description_norm=d_norm, move_type=mtype)
            self.exact_map[(mtype, v_nit, d_norm)].append(r)

            u_key = (mtype, v_nit, int(acc_id), r.get("product_id"), d_norm)
            if u_key in seen_unique:
                continue
            seen_unique.add(u_key)
            bucket = self.unique_rows[mtype]
            idx = len(bucket)
            bucket.append(r)
            if v_nit:
                self.vendor_to_idx[mtype][v_nit].add(idx)
            for tok in d_norm.split():
                if len(tok) >= 2:
                    self.token_to_idx[mtype][tok].add(idx)

    def candidate_rows(self, move_type: str, vendor_norm: str, desc_norm: str,
                       max_pool: int = 250) -> list[dict]:
        """Pre-filtra candidatos relevantes solo del mismo move_type (compras vs ventas)."""
        mtype = _norm_move_type(move_type)
        bucket = self.unique_rows[mtype]
        if not bucket:
            return []
        counts: Counter[int] = Counter()
        t_idx = self.token_to_idx[mtype]
        for tok in desc_norm.split():
            if len(tok) < 2:
                continue
            for idx in t_idx.get(tok, ()):
                counts[idx] += 1
        if vendor_norm:
            for idx in self.vendor_to_idx[mtype].get(vendor_norm, ()):
                counts[idx] += 2
        if not counts:
            return bucket if len(bucket) <= 200 else []
        top_ids = [idx for idx, _ in counts.most_common(max_pool)]
        return [bucket[i] for i in top_ids]


def _get_index(history_rows: list[dict]) -> HistoryIndex:
    key = (id(history_rows), len(history_rows))
    cached = _INDEX_CACHE.get(key)
    if cached is not None:
        return cached
    if len(_INDEX_CACHE) > 16:
        _INDEX_CACHE.clear()
    idx = HistoryIndex(history_rows)
    _INDEX_CACHE[key] = idx
    return idx


def sync_history(db, gateway, limit: int = 2000) -> list[dict]:
    """Sincroniza líneas históricas contabilizadas de Odoo hacia SQLite."""
    if gateway is None or not hasattr(gateway, "invoice_history"):
        return load_history(db)
    try:
        rows = gateway.invoice_history(limit=limit) or []
    except Exception:
        return load_history(db)
    if not rows:
        return load_history(db)
    batch = [
        (
            int(r["line_id"]),
            int(r["move_id"]),
            r.get("move_name") or "",
            r.get("date") or "",
            _norm_move_type(r.get("move_type")),
            clean_nit(r.get("vendor_nit") or ""),
            r.get("vendor_name") or "",
            r.get("description") or "",
            normalize(r.get("description") or ""),
            r.get("product_id"),
            r.get("product_name"),
            int(r["account_id"]),
            r.get("account_code") or "",
            r.get("account_name") or "",
        )
        for r in rows
    ]
    started_tx = False
    if not getattr(db, "in_transaction", False):
        db.execute("BEGIN")
        started_tx = True
    try:
        db.executemany(
            """
            INSERT OR REPLACE INTO invoice_history(
                line_id, move_id, move_name, date, move_type, vendor_nit, vendor_name,
                description, description_norm, product_id, product_name,
                account_id, account_code, account_name
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            batch,
        )
        if started_tx:
            db.execute("COMMIT")
    except Exception:
        if started_tx and getattr(db, "in_transaction", False):
            db.execute("ROLLBACK")
        raise
    return load_history(db)


def load_history(db) -> list[dict]:
    """Carga el índice histórico local desde SQLite."""
    try:
        rows = db.execute(
            "SELECT * FROM invoice_history ORDER BY date DESC, line_id DESC"
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []


def _token_overlap(a: str, b: str) -> float:
    ta, tb = set(a.split()), set(b.split())
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / max(len(ta), len(tb))


def _score_candidate(vendor_norm: str, desc_norm: str, row: dict) -> float:
    r_desc = row.get("description_norm") or normalize(row.get("description") or "")
    if not r_desc:
        return 0.0
    seq = SequenceMatcher(None, desc_norm, r_desc).ratio()
    tok = _token_overlap(desc_norm, r_desc)
    base = 0.65 * seq + 0.35 * tok
    if vendor_norm and row.get("vendor_nit") == vendor_norm:
        base = min(1.0, base + 0.15)
    return base


def _provisional_result(fallback_account: dict | None, *,
                        move_type: str = "in_invoice",
                        confidence: float = 0.0,
                        reference_move: str = "",
                        detail: str = "") -> dict | None:
    if not fallback_account or not fallback_account.get("account_id"):
        return None
    mtype = _norm_move_type(move_type)
    default_name = "Ventas" if mtype == "out_invoice" else "Costos de Ventas"
    method_name = "provisional_ventas" if mtype == "out_invoice" else "provisional_costo_venta"
    acc_label = f"{fallback_account.get('account_code') or ''} {fallback_account.get('account_name') or default_name}".strip()
    motivo = f"{detail} — " if detail else ""
    return {
        "account_id": int(fallback_account["account_id"]),
        "account_code": fallback_account.get("account_code") or "",
        "account_name": fallback_account.get("account_name") or default_name,
        "product_id": None,
        "product_name": None,
        "method": method_name,
        "provisional": True,
        "confidence": round(confidence, 4),
        "reference_move": reference_move,
        "reason": f"{motivo}Cuenta provisional ({acc_label}) por falta de historial seguro",
    }


def match_from_history(company, vendor_nit: str, line: dict,
                       history_rows: list[dict],
                       fallback_account: dict | None = None,
                       move_type: str = "in_invoice") -> dict | None:
    """Encuentra cuenta contable y producto desde facturas históricas parecidas de Odoo.

    Separa estrictamente compras (`in_invoice`) de ventas (`out_invoice`) para
    nunca cruzar cuentas de gasto con cuentas de ingresos. Si no existe historial
    seguro, asigna la cuenta provisional correspondiente (`Costos de Ventas` para
    compras o `Ventas` para ventas).
    """
    mtype = _norm_move_type(move_type)
    desc = (line.get("description") or "").strip()
    desc_norm = normalize(desc)
    if not desc_norm:
        return _provisional_result(fallback_account, move_type=mtype, detail="Descripción vacía")
    if not history_rows:
        return _provisional_result(fallback_account, move_type=mtype, detail="Sin historial contable en Odoo")
    vendor_norm = clean_nit(vendor_nit or "")
    index = _get_index(history_rows)

    # --- Nivel 1: Coincidencia exacta O(1) (mismo tipo + mismo NIT + misma descripción) ---
    exactos = index.exact_map.get((mtype, vendor_norm, desc_norm), ())
    if exactos:
        conteo = Counter((r["account_id"], r.get("product_id")) for r in exactos)
        (acc_id, prod_id), freq = conteo.most_common(1)[0]
        if freq / len(exactos) >= 0.60:
            rep = next(
                r for r in exactos
                if r["account_id"] == acc_id and r.get("product_id") == prod_id
            )
            return {
                "account_id": int(acc_id),
                "account_code": rep.get("account_code") or "",
                "account_name": rep.get("account_name") or "",
                "product_id": prod_id,
                "product_name": rep.get("product_name"),
                "method": "historial_exacto",
                "confidence": 1.0,
                "reference_move": rep.get("move_name") or str(rep.get("move_id") or ""),
                "reason": f"Coincidencia exacta en historial ({freq}/{len(exactos)} facturas)",
            }

    # --- Nivel 2: Pre-filtrado por tipo/tokens/NIT + Top 8 precedentes + Gemini RAG ---
    scored = []
    seen_keys = set()
    for r in index.candidate_rows(mtype, vendor_norm, desc_norm):
        score = _score_candidate(vendor_norm, desc_norm, r)
        if score < 0.35:
            continue
        scored.append((score, r))
    scored.sort(key=lambda pair: (-pair[0], -(pair[1].get("line_id") or 0)))

    top_candidates: list[tuple[float, dict]] = []
    for score, r in scored:
        key = (r["account_id"], r.get("product_id"), r.get("description_norm"))
        if key in seen_keys:
            continue
        seen_keys.add(key)
        top_candidates.append((score, r))
        if len(top_candidates) >= 8:
            break

    if not top_candidates:
        return _provisional_result(fallback_account, move_type=mtype, detail="Sin factura parecida en historial")

    best_score, best_row = top_candidates[0]
    second_score = top_candidates[1][0] if len(top_candidates) > 1 else 0.0
    margin = best_score - second_score

    # Coincidencia textual muy alta del mismo proveedor sin necesidad de IA
    if (best_row.get("vendor_nit") == vendor_norm
            and best_score >= max(0.90, float(getattr(company, "confidence", 0.85)))
            and margin >= 0.08):
        return {
            "account_id": int(best_row["account_id"]),
            "account_code": best_row.get("account_code") or "",
            "account_name": best_row.get("account_name") or "",
            "product_id": best_row.get("product_id"),
            "product_name": best_row.get("product_name"),
            "method": "historial_texto",
            "confidence": round(best_score, 4),
            "reference_move": best_row.get("move_name") or str(best_row.get("move_id") or ""),
            "reason": f"Descripción muy parecida en factura {best_row.get('move_name') or best_row.get('move_id')}",
        }

    # Consulta semántica a Gemini comparando contra las facturas históricas reales
    model = getattr(company, "model", "") or ""
    api_key = ""
    if model.startswith("gemini-") and hasattr(company, "secret"):
        try:
            api_key = company.secret("GEMINI") or ""
        except Exception:
            api_key = ""
    if model.startswith("gemini-") and api_key:
        try:
            from .gemini import classify_from_history
            cand_rows = [r for _, r in top_candidates]
            ans = classify_from_history(
                api_key, model, desc, cand_rows
            )
            idx = ans["index"]
            conf = float(ans["confidence"])
            if 0 <= idx < len(cand_rows):
                pick = cand_rows[idx]
                umbral = float(getattr(company, "confidence", 0.85))
                ref = pick.get("move_name") or str(pick.get("move_id") or "")
                if conf >= umbral:
                    return {
                        "account_id": int(pick["account_id"]),
                        "account_code": pick.get("account_code") or "",
                        "account_name": pick.get("account_name") or "",
                        "product_id": pick.get("product_id"),
                        "product_name": pick.get("product_name"),
                        "method": "historial_ia",
                        "confidence": round(conf, 4),
                        "reference_move": ref,
                        "reason": ans.get("reason") or f"Basado en factura histórica {ref}",
                    }
                sugerencia = f"Sugerencia baja confianza ({round(conf*100)}%): {pick.get('account_code') or ''} {pick.get('account_name') or ''}".strip()
                provisional = _provisional_result(
                    fallback_account, move_type=mtype, confidence=conf,
                    reference_move=ref, detail=sugerencia,
                )
                if provisional is not None:
                    return provisional
                return {
                    "account_id": None,
                    "account_code": pick.get("account_code") or "",
                    "account_name": pick.get("account_name") or "",
                    "product_id": None,
                    "product_name": pick.get("product_name"),
                    "method": "historial_revisar",
                    "confidence": round(conf, 4),
                    "reference_move": ref,
                    "reason": sugerencia,
                }
        except Exception:
            return _provisional_result(fallback_account, move_type=mtype, detail="Error consultando IA")

    return _provisional_result(fallback_account, move_type=mtype, detail="Sin coincidencia segura en historial")
