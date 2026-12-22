"""Gestor seguro de cuentas multi-compañía de Odoo y cola secuencial (1 -> 60).

Características:
 - Soporta múltiples compañías en la misma instancia de Odoo (Caso A) o
   instancias independientes (Caso B), guardando credenciales en almacén
   seguro (Windows Credential Manager / Fernet) y NUNCA en texto plano.
 - Pausar / Activar en 1 clic conservando historial fiscal.
 - Eliminación segura protegida por 3 validaciones conscientes en backend.
 - Botón / acción 'Probar conexión' antes de guardar.
 - Ejecutor secuencial de todas las cuentas activas con aislamiento total de
   fallos: si una cuenta falla, se registra el error y continúa con la siguiente.
"""
import logging
import os
import secrets
import threading
from datetime import date
from pathlib import Path

import yaml

from .company import ROOT, Company, now
from .engine import execute
from .fel import nit as clean_nit
from .odoo import ApiError, Odoo

logger = logging.getLogger(__name__)

SECRET_KEYS = (
    "ODOO_USER", "ODOO_KEY", "SAT_PASSWORD",
    "GEMINI", "CLAUDE", "READER", "OPERATOR", "REVIEWER",
)


class DefaultSecretStore:
    """Almacén seguro de credenciales (Fernet en servidor o WinVault en Windows)."""

    def _is_server(self) -> bool:
        return os.getenv("FEL_SERVER") == "1"

    def set(self, code: str, key: str, value: str) -> None:
        if not value:
            return
        if self._is_server():
            from .runtime import put_secret
            put_secret(code, key, value)
        elif os.name == "nt":
            from keyring.backends.Windows import WinVaultKeyring
            WinVaultKeyring().set_password(f"FEL.{code}.{key}", "agent", value)
        else:
            os.environ[f"FEL_{code}_{key}"] = value

    def get(self, code: str, key: str) -> str:
        env_val = os.getenv(f"FEL_{code}_{key}")
        if env_val:
            return env_val
        if self._is_server():
            try:
                from .runtime import secret
                return secret(code, key) or ""
            except Exception:
                return ""
        if os.name == "nt":
            try:
                from keyring.backends.Windows import WinVaultKeyring
                return WinVaultKeyring().get_password(f"FEL.{code}.{key}", "agent") or ""
            except Exception:
                return ""
        return ""

    def has(self, code: str, key: str) -> bool:
        return bool(self.get(code, key))

    def delete(self, code: str, key: str) -> None:
        os.environ.pop(f"FEL_{code}_{key}", None)
        if os.name == "nt" and not self._is_server():
            try:
                from keyring.backends.Windows import WinVaultKeyring
                WinVaultKeyring().delete_password(f"FEL.{code}.{key}", "agent")
            except Exception:
                pass


class AccountManager:
    """CRUD seguro de cuentas Odoo en config/empresas.yaml + secretos cifrados."""

    def __init__(self, config_path: Path | None = None, secret_store=None):
        self.config_path = Path(config_path) if config_path else (ROOT / "config/empresas.yaml")
        self.master_path = self.config_path.with_name("odoo_master.yaml")
        self.secrets = secret_store or DefaultSecretStore()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Conexión Maestra de Odoo (1 cuenta maestra -> N compañías)
    # ------------------------------------------------------------------
    def _load_master_raw(self) -> dict:
        if not self.master_path.exists():
            return {}
        data = yaml.safe_load(self.master_path.read_text("utf-8"))
        return dict(data) if isinstance(data, dict) else {}

    def _save_master_raw(self, data: dict) -> None:
        self.master_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.master_path.with_suffix(".yaml.tmp")
        tmp.write_text(
            yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        tmp.replace(self.master_path)

    def get_master(self) -> dict:
        """Devuelve la configuración maestra de Odoo sin exponer credenciales."""
        raw = self._load_master_raw()
        url = str(raw.get("url") or "").strip()
        database = str(raw.get("database") or "").strip()
        has_key = self.secrets.has("MASTER", "ODOO_KEY")
        has_user = self.secrets.has("MASTER", "ODOO_USER")
        return {
            "configured": bool(url and database and has_key),
            "url": url,
            "database": database,
            "has_user": has_user,
            "has_key": has_key,
        }

    def save_master(self, data: dict) -> dict:
        """Guarda la conexión maestra de Odoo (URL y BD en YAML, claves cifradas)."""
        url = str(data.get("url") or "").strip().rstrip("/")
        database = str(data.get("database") or "").strip()
        if not url.startswith("https://"):
            raise ValueError("La URL maestra de Odoo debe iniciar con https://")
        if not database:
            raise ValueError("Debes indicar la base de datos maestra de Odoo.")

        odoo_user = str(data.get("ODOO_USER") or "").strip()
        odoo_key = str(data.get("ODOO_KEY") or "").strip()

        with self._lock:
            self._save_master_raw({"url": url, "database": database})
            if odoo_user:
                self.secrets.set("MASTER", "ODOO_USER", odoo_user)
            if odoo_key:
                self.secrets.set("MASTER", "ODOO_KEY", odoo_key)
        return self.get_master()

    def test_master(self, data: dict | None = None, list_companies_fn=Odoo.list_companies) -> dict:
        """Prueba la conexión maestra listando cuántas compañías son visibles en Odoo."""
        payload = data or {}
        saved = self._load_master_raw()
        url = str(payload.get("url") or saved.get("url") or "").strip().rstrip("/")
        database = str(payload.get("database") or saved.get("database") or "").strip()
        odoo_user = str(payload.get("ODOO_USER") or "").strip() or self.secrets.get("MASTER", "ODOO_USER")
        odoo_key = str(payload.get("ODOO_KEY") or "").strip() or self.secrets.get("MASTER", "ODOO_KEY")
        try:
            comps = list_companies_fn(url, database, odoo_key, odoo_user)
            return {
                "ok": True,
                "count": len(comps),
                "companies": [{"id": c["id"], "name": c["name"], "vat": c["vat"]} for c in comps],
                "message": f"Conexión maestra exitosa: {len(comps)} compañías encontradas en Odoo.",
            }
        except ApiError as exc:
            return {"ok": False, "error": str(exc)}
        except PermissionError as exc:
            return {"ok": False, "error": str(exc) or "Credenciales maestras de Odoo rechazadas."}
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            return {"ok": False, "error": "No se pudo conectar al Odoo maestro. Revisa URL, base de datos y API Key."}

    def import_from_master(self, list_companies_fn=Odoo.list_companies) -> dict:
        """Importa automáticamente las compañías (res.company) desde el Odoo maestro."""
        import re as _re

        saved = self._load_master_raw()
        url = str(saved.get("url") or "").strip().rstrip("/")
        database = str(saved.get("database") or "").strip()
        odoo_user = self.secrets.get("MASTER", "ODOO_USER")
        odoo_key = self.secrets.get("MASTER", "ODOO_KEY")
        if not (url and database and odoo_key):
            raise ValueError("Primero guarda la conexión maestra de Odoo (URL, base de datos y API Key).")

        remote = list_companies_fn(url, database, odoo_key, odoo_user)
        existing = self.list_accounts()
        existing_cids = {
            (a["url"].lower(), a["database"], a["company_id"])
            for a in existing if a.get("company_id") is not None
        }
        existing_nits = {a["nit"] for a in existing}
        used_codes = {a["code"] for a in existing}

        imported = []
        skipped_existing = []
        skipped_no_nit = []

        for comp in remote:
            cid = int(comp["id"])
            name = str(comp.get("name") or f"Compañía {cid}").strip()
            raw_vat = str(comp.get("vat") or "").strip()
            nit_val = clean_nit(raw_vat) if raw_vat else ""

            if (url.lower(), database, cid) in existing_cids or (nit_val and nit_val in existing_nits):
                skipped_existing.append({"id": cid, "name": name})
                continue
            if not nit_val or len(nit_val) < 5:
                skipped_no_nit.append({"id": cid, "name": name, "vat": raw_vat})
                continue

            # Generar código único limpio en mayúsculas (2-20 chars)
            base_slug = _re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_")[:12] or f"EMP_{cid}"
            code = base_slug if len(base_slug) >= 2 else f"EMP_{cid:02d}"
            if code in used_codes:
                code = f"{base_slug[:10]}_{cid}"
            while code in used_codes:
                code = f"EMP_{cid}_{len(used_codes)}"

            self.save_account({
                "code": code,
                "name": name,
                "nit": nit_val,
                "company_id": cid,
                "use_master": True,
                "enabled": True,
                "upload": False,
            })
            used_codes.add(code)
            existing_nits.add(nit_val)
            existing_cids.add((url.lower(), database, cid))
            imported.append({"code": code, "name": name, "nit": nit_val, "company_id": cid})

        return {
            "ok": True,
            "total_remote": len(remote),
            "imported_count": len(imported),
            "existing_count": len(skipped_existing),
            "no_nit_count": len(skipped_no_nit),
            "imported": imported,
            "skipped_no_nit": skipped_no_nit,
            "message": (
                f"Importación completada: {len(imported)} nuevas, "
                f"{len(skipped_existing)} ya existían, {len(skipped_no_nit)} sin NIT en Odoo."
            ),
        }

    def _load_raw(self) -> list[dict]:
        if not self.config_path.exists():
            return []
        data = yaml.safe_load(self.config_path.read_text("utf-8"))
        return list(data) if isinstance(data, list) else []

    def _save_raw(self, items: list[dict]) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.config_path.with_suffix(".yaml.tmp")
        tmp.write_text(
            yaml.safe_dump(items, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        tmp.replace(self.config_path)

    # ------------------------------------------------------------------
    def list_accounts(self) -> list[dict]:
        """Lista todas las cuentas sin exponer jamás contraseñas ni API keys."""
        salida = []
        for raw in self._load_raw():
            try:
                c = Company(**raw)
            except Exception:
                continue
            salida.append({
                "code": c.code,
                "name": c.name or c.code,
                "nit": c.nit,
                "url": c.url,
                "database": c.database,
                "company_id": c.company_id,
                "enabled": c.enabled,
                "upload": c.upload,
                "model": c.model,
                "has_odoo_key": self.secrets.has(c.code, "ODOO_KEY"),
                "has_odoo_user": self.secrets.has(c.code, "ODOO_USER"),
                "has_sat_password": self.secrets.has(c.code, "SAT_PASSWORD"),
            })
        return salida

    def get_companies(self) -> list[Company]:
        return [Company(**raw) for raw in self._load_raw()]

    # ------------------------------------------------------------------
    def save_account(self, data: dict) -> dict:
        """Agrega o actualiza una cuenta validando unicidad y guardando secretos cifrados."""
        code = str(data.get("code") or "").strip().upper()
        name = str(data.get("name") or "").strip() or code
        nit_val = clean_nit(str(data.get("nit") or ""))
        use_master = bool(data.get("use_master", False))
        master = self._load_master_raw()
        url = str(data.get("url") or "").strip().rstrip("/")
        database = str(data.get("database") or "").strip()
        if use_master or (not url and not database and master.get("url") and master.get("database")):
            url = url or str(master.get("url") or "").strip().rstrip("/")
            database = database or str(master.get("database") or "").strip()
            use_master = True
        cid_raw = data.get("company_id")
        company_id = int(cid_raw) if cid_raw not in (None, "") else None
        enabled = bool(data.get("enabled", True))
        upload = bool(data.get("upload", False))
        model = str(data.get("model") or "").strip()

        with self._lock:
            items = self._load_raw()
            existing_idx = next((i for i, it in enumerate(items) if it.get("code") == code), None)
            base = dict(items[existing_idx]) if existing_idx is not None else {}
            base.update({
                "code": code,
                "name": name,
                "nit": nit_val,
                "url": url,
                "database": database,
                "enabled": enabled,
                "upload": upload,
                "model": model,
            })
            if company_id is not None:
                base["company_id"] = company_id
            elif "company_id" not in base:
                base.pop("company_id", None)

            # Validar estrictamente con Pydantic Company
            validated = Company(**base)

            # Verificar unicidad contra otras cuentas
            for idx, other in enumerate(items):
                if idx == existing_idx:
                    continue
                if other.get("nit") == validated.nit:
                    raise ValueError(f"Ya existe otra cuenta registrada con el NIT {validated.nit}.")
                if (validated.company_id is not None
                        and (other.get("url") or "").lower() == validated.url.lower()
                        and other.get("database") == validated.database
                        and other.get("company_id") == validated.company_id):
                    raise ValueError(
                        f"Ya existe otra cuenta con la compañía Odoo ID={validated.company_id} en esa base."
                    )

            entry = validated.model_dump(mode="json", exclude_none=True)
            if existing_idx is not None:
                items[existing_idx] = entry
            else:
                items.append(entry)

            # Guardar credenciales cifradas (nunca en empresas.yaml)
            for secret_name in ("ODOO_USER", "ODOO_KEY", "SAT_PASSWORD", "GEMINI"):
                val = str(data.get(secret_name) or "").strip()
                if not val and use_master and secret_name in ("ODOO_USER", "ODOO_KEY"):
                    val = self.secrets.get("MASTER", secret_name)
                if val:
                    self.secrets.set(validated.code, secret_name, val)

            # Generar tokens de rol seguros si es cuenta nueva
            if existing_idx is None:
                for role_key in ("READER", "OPERATOR", "REVIEWER"):
                    if not self.secrets.has(validated.code, role_key):
                        self.secrets.set(validated.code, role_key, secrets.token_urlsafe(32))

            self._save_raw(items)
            return {
                "code": validated.code,
                "name": validated.name or validated.code,
                "nit": validated.nit,
                "enabled": validated.enabled,
                "created": existing_idx is None,
            }

    # ------------------------------------------------------------------
    def set_enabled(self, code: str, enabled: bool) -> dict:
        """Pausa o activa una cuenta sin borrar su historial ni credenciales."""
        code = (code or "").strip().upper()
        with self._lock:
            items = self._load_raw()
            for it in items:
                if it.get("code") == code:
                    it["enabled"] = bool(enabled)
                    self._save_raw(items)
                    return {"code": code, "enabled": bool(enabled)}
            raise ValueError(f"Cuenta no encontrada: {code}")

    # ------------------------------------------------------------------
    def test_connection(self, data: dict, connect=Odoo) -> dict:
        """Prueba credenciales contra Odoo antes de guardar sin crear registros."""
        code = str(data.get("code") or "TEST_CONN").strip().upper()
        nit_val = clean_nit(str(data.get("nit") or ""))
        use_master = bool(data.get("use_master", False))
        master = self._load_master_raw()
        url = str(data.get("url") or "").strip().rstrip("/")
        database = str(data.get("database") or "").strip()
        if use_master or (not url and not database and master.get("url") and master.get("database")):
            url = url or str(master.get("url") or "").strip().rstrip("/")
            database = database or str(master.get("database") or "").strip()
            use_master = True
        cid_raw = data.get("company_id")
        company_id = int(cid_raw) if cid_raw not in (None, "") else None
        odoo_user = str(data.get("ODOO_USER") or "").strip()
        odoo_key = str(data.get("ODOO_KEY") or "").strip()
        if use_master:
            odoo_user = odoo_user or self.secrets.get("MASTER", "ODOO_USER")
            odoo_key = odoo_key or self.secrets.get("MASTER", "ODOO_KEY")

        try:
            temp = Company(
                code=code, nit=nit_val, url=url, database=database,
                company_id=company_id,
            )
            gw = connect(temp, discover=(company_id is None), key=odoo_key or None, user=odoo_user or None)
            return {
                "ok": True,
                "version": getattr(gw, "version", None),
                "company_id": getattr(gw, "cid", company_id),
                "message": f"Conexión exitosa con Odoo {getattr(gw, 'version', '')} (compañía ID={getattr(gw, 'cid', company_id)}).",
            }
        except ApiError as exc:
            return {"ok": False, "error": str(exc)}
        except PermissionError:
            return {"ok": False, "error": "Credenciales de Odoo rechazadas (usuario o API Key inválidos)."}
        except ValueError as exc:
            return {"ok": False, "error": f"Validación fallida: {exc}"}
        except Exception:
            return {"ok": False, "error": "No se pudo conectar con Odoo. Revisa URL, base de datos y acceso API."}

    # ------------------------------------------------------------------
    def delete_account(self, code: str, *,
                       confirm_step1: bool = False,
                       confirm_step2: bool = False,
                       confirm_code: str = "") -> dict:
        """Elimina una cuenta SOLO tras pasar las 3 validaciones conscientes."""
        code = (code or "").strip().upper()
        if not confirm_step1:
            raise ValueError("Validación 1/3 requerida: debes confirmar que deseas eliminar esta cuenta.")
        if not confirm_step2:
            raise ValueError("Validación 2/3 requerida: debes confirmar que comprendes que se borrarán sus credenciales de forma irreversible.")
        if (confirm_code or "").strip().upper() != code:
            raise ValueError(f"Validación 3/3 fallida: escribe exactamente '{code}' para confirmar la eliminación.")

        with self._lock:
            items = self._load_raw()
            restantes = [it for it in items if it.get("code") != code]
            if len(restantes) == len(items):
                raise ValueError(f"Cuenta no encontrada: {code}")
            self._save_raw(restantes)

        # Limpiar todas las credenciales asociadas a la cuenta eliminada
        for secret_key in SECRET_KEYS:
            self.secrets.delete(code, secret_key)

        logger.warning("Cuenta eliminada definitivamente tras 3 validaciones: %s", code)
        return {"code": code, "deleted": True}


class SequentialQueueRunner:
    """Ejecuta en cola secuencial todas las cuentas activas (1 -> N) sin detenerse por errores."""

    def __init__(self, manager: AccountManager, executor=execute):
        self.manager = manager
        self.executor = executor
        self._lock = threading.Lock()
        self._state = {
            "running": False,
            "started": None,
            "finished": None,
            "total": 0,
            "current_index": 0,
            "current_code": "",
            "current_name": "",
            "exitosas": 0,
            "errores": 0,
            "resultados": [],
        }

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._state, resultados=list(self._state["resultados"]))

    def run_all(self, mode: str = "sync", start: date | None = None,
                end: date | None = None) -> dict:
        """Recorre secuencialmente todas las cuentas activas; aísla fallos por cuenta."""
        activas = [c for c in self.manager.get_companies() if c.enabled]
        with self._lock:
            if self._state["running"]:
                raise RuntimeError("Ya hay una corrida secuencial en progreso.")
            self._state.update({
                "running": True,
                "started": now().isoformat(),
                "finished": None,
                "total": len(activas),
                "current_index": 0,
                "current_code": "",
                "current_name": "",
                "exitosas": 0,
                "errores": 0,
                "resultados": [],
            })

        try:
            for idx, comp in enumerate(activas, start=1):
                with self._lock:
                    self._state["current_index"] = idx
                    self._state["current_code"] = comp.code
                    self._state["current_name"] = comp.name or comp.code
                try:
                    rep = self.executor(comp, mode=mode, start=start, end=end, role="OPERATOR")
                    entry = {
                        "code": comp.code,
                        "name": comp.name or comp.code,
                        "status": "ok",
                        "report": rep,
                    }
                    with self._lock:
                        self._state["exitosas"] += 1
                        self._state["resultados"].append(entry)
                except Exception as exc:   # pylint: disable=broad-except
                    logger.error("Cuenta %s (%s/%s) falló: %s — continuando con la siguiente",
                                 comp.code, idx, len(activas), exc)
                    entry = {
                        "code": comp.code,
                        "name": comp.name or comp.code,
                        "status": "error",
                        "error": str(exc) or type(exc).__name__,
                    }
                    with self._lock:
                        self._state["errores"] += 1
                        self._state["resultados"].append(entry)
        finally:
            with self._lock:
                self._state["running"] = False
                self._state["finished"] = now().isoformat()
                self._state["current_code"] = ""
                self._state["current_name"] = ""

        return self.snapshot()

    def start_background(self, mode: str = "sync", start: date | None = None,
                         end: date | None = None) -> dict:
        with self._lock:
            if self._state["running"]:
                raise RuntimeError("Ya hay una corrida secuencial en progreso.")
        t = threading.Thread(
            target=self.run_all,
            kwargs={"mode": mode, "start": start, "end": end},
            daemon=True,
        )
        t.start()
        return {"started": True, "message": "Cola secuencial de cuentas iniciada en segundo plano."}
