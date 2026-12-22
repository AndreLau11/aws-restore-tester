"""Contrato comun de los restauradores y utilidades compartidas (etiquetas, nombres, AWS Backup)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timedelta
from typing import Any

from ..config import AccountConfig, ResourceConfig
from ..context import AwsContext
from ..models import NAME_PREFIX, TAG_MARK, TAG_RUN, TAG_TTL, Check, RecoveryPoint, Restored

_BACKUP_TYPES = {"ec2": "EC2", "rds": "RDS", "dynamodb": "DynamoDB", "elasticache": "ElastiCache"}


class RestoreError(RuntimeError):
    """La restauracion o la espera fallo."""


class RunInfo:
    """Datos de la ejecucion: identifica y etiqueta todo lo que se crea."""

    def __init__(self, run_id: str, ttl_hours: float, now: datetime):
        self.run_id = run_id
        self.expires = now + timedelta(hours=ttl_hours)

    @property
    def tags(self) -> dict[str, str]:
        return {TAG_MARK: "true", TAG_RUN: self.run_id, TAG_TTL: self.expires.strftime("%Y-%m-%dT%H:%M:%SZ")}

    def name(self, base: str, max_len: int = 63) -> str:
        """Nombre de prueba: prefijo + base + sufijo del run-id. Solo [a-z0-9-] (valido en todos los servicios)."""
        clean = "".join(c if c.isalnum() else "-" for c in base.lower()).strip("-")
        suffix = self.run_id.split("-")[-1]
        head = f"{NAME_PREFIX}{clean}"[: max_len - len(suffix) - 1]
        return f"{head}-{suffix}"


def tag_list(tags: dict[str, str], key: str = "Key", value: str = "Value") -> list[dict[str, str]]:
    return [{key: k, value: v} for k, v in tags.items()]


def tags_to_dict(items: list[dict[str, str]] | None) -> dict[str, str]:
    return {t["Key"]: t["Value"] for t in items or []}


def owned_by_run(tags: dict[str, str], run_id: str) -> bool:
    """Regla de oro de la limpieza: solo se borra lo que lleva la marca Y el run-id de esta ejecucion."""
    return tags.get(TAG_MARK) == "true" and tags.get(TAG_RUN) == run_id


class Restorer(ABC):
    rtype: str = ""

    # --- descubrimiento
    @abstractmethod
    def backup_resource_arn(self, acct: AccountConfig, res: ResourceConfig) -> str: ...

    @abstractmethod
    def native_points(self, ctx: AwsContext, acct: AccountConfig, res: ResourceConfig) -> list[RecoveryPoint]: ...

    def backup_points(self, ctx: AwsContext, acct: AccountConfig, res: ResourceConfig) -> list[RecoveryPoint]:
        client = ctx.client("backup")
        out: list[RecoveryPoint] = []
        token: str | None = None
        while True:
            kw: dict[str, Any] = {"ResourceArn": self.backup_resource_arn(acct, res)}
            if token:
                kw["NextToken"] = token
            r = client.list_recovery_points_by_resource(**kw)
            for p in r.get("RecoveryPoints", []):
                if p.get("Status") not in (None, "COMPLETED"):
                    continue
                size = p.get("BackupSizeBytes")
                out.append(RecoveryPoint("backup", self.rtype, res.id, p["RecoveryPointArn"], p["CreationDate"],
                                         round(size / 1024 ** 3, 3) or None if size else None,
                                         {"vault": p.get("BackupVaultName", "Default")}))
            token = r.get("NextToken")
            if not token:
                return out

    def find_points(self, ctx: AwsContext, acct: AccountConfig, res: ResourceConfig) -> list[RecoveryPoint]:
        """Puntos disponibles segun `source`, del mas reciente al mas viejo."""
        pts: list[RecoveryPoint] = []
        if res.source in ("auto", "backup"):
            pts += self.backup_points(ctx, acct, res)
        if res.source in ("auto", "native"):
            pts += self.native_points(ctx, acct, res)
        return sorted(pts, key=lambda p: p.created_at, reverse=True)

    # --- restauracion
    @abstractmethod
    def restore_native(self, ctx: AwsContext, acct: AccountConfig, res: ResourceConfig, point: RecoveryPoint,
                       run: RunInfo) -> Restored: ...

    @abstractmethod
    def backup_metadata_overrides(self, acct: AccountConfig, res: ResourceConfig, name: str) -> dict[str, str]:
        """Claves (en minusculas) que se sobreescriben en el metadata de restauracion de AWS Backup."""

    @abstractmethod
    def tag_resource(self, ctx: AwsContext, restored: Restored, tags: dict[str, str]) -> None: ...

    def restore_backup(self, ctx: AwsContext, acct: AccountConfig, res: ResourceConfig, point: RecoveryPoint,
                       run: RunInfo, timeout_s: float, poll_s: float) -> Restored:
        if not acct.backup_restore_role_arn:
            raise RestoreError("falta backup_restore_role_arn para restaurar desde AWS Backup")
        client = ctx.client("backup")
        name = run.name(res.id)
        meta = client.get_recovery_point_restore_metadata(
            BackupVaultName=point.extra.get("vault", "Default"), RecoveryPointArn=point.point_id)["RestoreMetadata"]
        over = self.backup_metadata_overrides(acct, res, name)
        merged = {k: over.get(k.lower(), v) for k, v in meta.items()}
        present = {k.lower() for k in meta}
        merged.update({k: v for k, v in over.items() if k not in present})
        job = client.start_restore_job(RecoveryPointArn=point.point_id, Metadata=merged,
                                       IamRoleArn=acct.backup_restore_role_arn, ResourceType=_BACKUP_TYPES[self.rtype])
        job_id = job["RestoreJobId"]
        waited = 0.0
        while True:
            d = client.describe_restore_job(RestoreJobId=job_id)
            st = d["Status"]
            if st == "COMPLETED":
                arn = d.get("CreatedResourceArn", "")
                restored = Restored(self.rtype, arn.split("/")[-1].split(":")[-1] or name, arn)
                self.tag_resource(ctx, restored, run.tags)
                restored.tagged = True
                return restored
            if st in ("ABORTED", "FAILED"):
                raise RestoreError(f"restore job {job_id}: {st} {d.get('StatusMessage', '')}".strip())
            if waited >= timeout_s:
                raise RestoreError(f"restore job {job_id} no termino en {int(timeout_s)} s; "
                                   f"si termina despues quedara sin etiqueta: revisalo a mano")
            ctx.sleep(poll_s)
            waited += poll_s

    # --- espera, validacion y limpieza
    @abstractmethod
    def wait_ready(self, ctx: AwsContext, restored: Restored, timeout_s: float, poll_s: float) -> None: ...

    @abstractmethod
    def validate(self, ctx: AwsContext, acct: AccountConfig, res: ResourceConfig, restored: Restored) -> list[Check]: ...

    @abstractmethod
    def get_tags(self, ctx: AwsContext, restored: Restored) -> dict[str, str]: ...

    @abstractmethod
    def delete(self, ctx: AwsContext, restored: Restored) -> None: ...

    @abstractmethod
    def exists(self, ctx: AwsContext, restored: Restored) -> bool: ...

    @abstractmethod
    def list_test_resources(self, ctx: AwsContext) -> list[tuple[Restored, dict[str, str]]]:
        """Recursos con prefijo de prueba y sus etiquetas (para el barrido de huerfanos)."""

    def wait_gone(self, ctx: AwsContext, restored: Restored, timeout_s: float, poll_s: float) -> bool:
        waited = 0.0
        while self.exists(ctx, restored):
            if waited >= timeout_s:
                return False
            ctx.sleep(poll_s)
            waited += poll_s
        return True


def wait_until(ctx: AwsContext, probe, timeout_s: float, poll_s: float, what: str):
    """Repite `probe()` hasta que devuelva algo verdadero; falla con RestoreError al agotar el tiempo."""
    waited = 0.0
    while True:
        value = probe()
        if value:
            return value
        if waited >= timeout_s:
            raise RestoreError(f"tiempo agotado esperando: {what}")
        ctx.sleep(poll_s)
        waited += poll_s
