import hmac
import os
import re
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

ROOT = Path(__file__).resolve().parents[2]
GT = ZoneInfo("America/Guatemala")


def now():
    return datetime.now(GT).replace(microsecond=0)


class Company(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    code: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,30}$")
    nit: str = Field(pattern=r"^[0-9]+[0-9K]$")
    url: str = Field(pattern=r"^https://[a-zA-Z0-9.-]+$")
    database: str = Field(min_length=1)
    name: str = ""
    company_id: int | None = Field(default=None, gt=0)
    start: date | None = None
    weekday: int = Field(default=0, ge=0, le=6)
    weekly: time = time(2)
    cutoff: int = Field(default=5, ge=1, le=28)
    monthly: time = time(2)
    overlap: int = Field(default=35, ge=1, le=365)
    retention: int = Field(default=30, ge=1)
    confidence: float = Field(default=.96, ge=.85, le=1)
    taxes: dict[str, int] = {}
    sale_taxes: dict[str, int] = {}
    units: dict[str, int] = {}
    operations: tuple[str, ...] = ("Recibidos", "Emitidos")
    model: str = ""
    enabled: bool = False
    upload: bool = False
    review_category: bool = False
    manage_products: bool = False
    sat_authorized: bool = False
    empty_selector: str = ""
    next_selector: str = ""
    logout_selector: str = ""

    @model_validator(mode="after")
    def check(self):
        if any(v <= 0 for v in [*self.units.values(), *self.taxes.values(), *self.sale_taxes.values()]):
            raise ValueError("Mapeo inválido")
        return self

    @property
    def folder(self):
        base = Path(os.environ.get("FEL_DATA") or ROOT / "var")
        if not base.is_absolute():
            raise ValueError("FEL_DATA debe ser absoluto")
        return base / ("empresa_" + self.code)

    def secret(self, name):
        if os.getenv("FEL_SERVER") == "1":
            from .runtime import secret
            return secret(self.code, name)
        key = f"FEL_{self.code}_{name}"
        value = os.getenv(key)
        if not value and os.name == "nt":
            from keyring.backends.Windows import WinVaultKeyring
            value = WinVaultKeyring().get_password("FEL." + self.code + "." + name, "agent")
        if not value:
            raise PermissionError("Credencial no disponible")
        return value

    def role(self, token):
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
            raise PermissionError
        for role in ("READER", "OPERATOR", "REVIEWER"):
            try:
                if hmac.compare_digest(self.secret(role), token):
                    return role
            except PermissionError:
                continue
        raise PermissionError

    def event(self, day):
        if day.day == self.cutoff:
            return datetime.combine(day, self.monthly, GT), "corte"
        if day.weekday() == self.weekday:
            return datetime.combine(day, self.weekly, GT), "semanal"
        return None

    def nearby(self, stamp, future=False):
        for n in range(9):
            event = self.event(stamp.date() + timedelta(days=n if future else -n))
            if event and (event[0] > stamp) == future:
                return event
        raise RuntimeError

    @contextmanager
    def lock(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        with (self.folder / "agent.lock").open("a+b") as handle:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield


def companies():
    if os.getenv("FEL_SERVER") == "1":
        from .runtime import tenants
        return tenants()
    path = ROOT / "config/empresas.yaml"
    if not path.exists():
        return {}
    items = [Company(**v) for v in yaml.safe_load(path.read_text("utf8"))]
    for keys in ([c.code for c in items], [c.nit for c in items],
                 [(c.url.lower(), c.database, c.company_id) for c in items]):
        if len(set(keys)) != len(items):
            raise ValueError("Empresa repetida")
    return {c.code: c for c in items}
