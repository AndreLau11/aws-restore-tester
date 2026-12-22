"""Modelos de datos: puntos de recuperacion, validaciones, resultados y veredictos."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

OK = "OK"
WARN = "WARN"
FAIL = "FAIL"
PLAN = "PLAN"
EMOJI = {OK: "✅", WARN: "⚠️", FAIL: "❌", PLAN: "🔵"}

# Etiquetas que marcan todo recurso creado por una prueba.
TAG_MARK = "restore-test"
TAG_RUN = "restore-test-run"
TAG_TTL = "restore-test-ttl"
NAME_PREFIX = "rtest-"


@dataclass(frozen=True)
class RecoveryPoint:
    source: str            # "backup" (AWS Backup) | "native" (snapshot/AMI/backup del servicio)
    resource_type: str     # ec2 | rds | dynamodb | elasticache
    resource_id: str
    point_id: str          # ARN o identificador del punto
    created_at: datetime
    size_gb: float | None = None
    extra: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)

    def age_seconds(self, now: datetime) -> float:
        return (now - self.created_at).total_seconds()


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class Restored:
    """Recurso de prueba creado por esta ejecucion."""
    resource_type: str
    ident: str                 # id/nombre del recurso restaurado
    arn: str = ""
    tagged: bool = False


@dataclass
class ResourceResult:
    account: str
    resource_type: str
    resource_id: str
    run_id: str
    mode: str                                  # "plan" | "apply"
    point: dict[str, Any] | None = None
    rpo_seconds: float | None = None
    rpo_target_seconds: float | None = None
    rto_seconds: float | None = None
    rto_target_seconds: float | None = None
    checks: list[Check] = field(default_factory=list)
    verdict: str = FAIL
    restored_id: str = ""
    cleanup_confirmed: bool | None = None      # None = no aplica (plan o nada creado)
    cleanup_detail: str = ""
    error: str = ""
    notes: list[str] = field(default_factory=list)
    est_cost_usd: float | None = None
    started_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "n/d"
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h} h {m} min"
    if m:
        return f"{m} min {sec} s"
    return f"{sec} s"
