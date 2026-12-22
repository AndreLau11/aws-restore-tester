"""Configuracion YAML: cuentas, red de pruebas, recursos y objetivos RTO/RPO."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

RESOURCE_TYPES = ("ec2", "rds", "dynamodb", "elasticache")
SOURCES = ("auto", "backup", "native")


class ConfigError(ValueError):
    """Configuracion invalida."""


@dataclass
class Objectives:
    rto_minutes: float = 60.0
    rpo_hours: float = 24.0


@dataclass
class NetworkConfig:
    subnet_id: str = ""
    security_group_ids: list[str] = field(default_factory=list)
    db_subnet_group: str = ""
    cache_subnet_group: str = ""


@dataclass
class ResourceConfig:
    type: str
    id: str
    source: str = "auto"
    rto_minutes: float | None = None
    rpo_hours: float | None = None
    instance_type: str = ""           # EC2/RDS/ElastiCache: tamano de la copia de prueba
    count_tolerance_pct: float = 5.0  # DynamoDB: diferencia aceptada de items vs origen
    count_method: str = "describe"    # DynamoDB: describe | scan
    validation_callback: str = ""     # RDS: "paquete.modulo:funcion" -> f(endpoint, port) -> bool|str


@dataclass
class AccountConfig:
    name: str
    account_id: str
    region: str = "us-east-1"
    profile: str = ""
    role_arn: str = ""                # multi-cuenta: rol a asumir (STS)
    external_id: str = ""
    backup_restore_role_arn: str = ""  # rol que AWS Backup usa para restaurar
    network: NetworkConfig = field(default_factory=NetworkConfig)
    objectives: Objectives = field(default_factory=Objectives)
    resources: list[ResourceConfig] = field(default_factory=list)


@dataclass
class Config:
    accounts: list[AccountConfig]
    ttl_hours: float = 6.0
    wait_timeout_minutes: float = 90.0
    poll_seconds: float = 15.0
    output_dir: str = "evidencias"
    pricing: dict[str, float] = field(default_factory=dict)


_ACCOUNT_RE = re.compile(r"^\d{12}$")


def _need(d: dict, key: str, where: str) -> Any:
    if key not in d or d[key] in (None, ""):
        raise ConfigError(f"{where}: falta '{key}'")
    return d[key]


def build_config(raw: dict[str, Any]) -> Config:
    if not isinstance(raw, dict) or not raw.get("accounts"):
        raise ConfigError("la configuracion necesita al menos una cuenta en 'accounts'")
    accounts: list[AccountConfig] = []
    for i, a in enumerate(raw["accounts"]):
        where = f"accounts[{i}]"
        acc_id = str(_need(a, "account_id", where))
        if not _ACCOUNT_RE.match(acc_id):
            raise ConfigError(f"{where}: account_id debe tener 12 digitos")
        net = a.get("network") or {}
        obj = a.get("objectives") or {}
        acc = AccountConfig(
            name=str(_need(a, "name", where)), account_id=acc_id, region=a.get("region", "us-east-1"),
            profile=a.get("profile", "") or "", role_arn=a.get("role_arn", "") or "",
            external_id=a.get("external_id", "") or "",
            backup_restore_role_arn=a.get("backup_restore_role_arn", "") or "",
            network=NetworkConfig(
                subnet_id=net.get("subnet_id", "") or "", security_group_ids=list(net.get("security_group_ids") or []),
                db_subnet_group=net.get("db_subnet_group", "") or "",
                cache_subnet_group=net.get("cache_subnet_group", "") or ""),
            objectives=Objectives(float(obj.get("rto_minutes", 60)), float(obj.get("rpo_hours", 24))),
        )
        if acc.objectives.rto_minutes <= 0 or acc.objectives.rpo_hours <= 0:
            raise ConfigError(f"{where}: los objetivos RTO/RPO deben ser positivos")
        res_list = a.get("resources") or []
        if not res_list:
            raise ConfigError(f"{where}: sin 'resources' (la herramienta nunca prueba 'todo' por omision)")
        for j, r in enumerate(res_list):
            rw = f"{where}.resources[{j}]"
            rtype = str(_need(r, "type", rw)).lower()
            if rtype not in RESOURCE_TYPES:
                raise ConfigError(f"{rw}: type debe ser uno de {', '.join(RESOURCE_TYPES)}")
            src = r.get("source", "auto")
            if src not in SOURCES:
                raise ConfigError(f"{rw}: source debe ser uno de {', '.join(SOURCES)}")
            method = r.get("count_method", "describe")
            if method not in ("describe", "scan"):
                raise ConfigError(f"{rw}: count_method debe ser describe o scan")
            acc.resources.append(ResourceConfig(
                type=rtype, id=str(_need(r, "id", rw)), source=src,
                rto_minutes=r.get("rto_minutes"), rpo_hours=r.get("rpo_hours"),
                instance_type=r.get("instance_type", "") or "",
                count_tolerance_pct=float(r.get("count_tolerance_pct", 5.0)), count_method=method,
                validation_callback=r.get("validation_callback", "") or ""))
        _check_network(acc, rw=where)
        accounts.append(acc)
    names = [a.name for a in accounts]
    if len(set(names)) != len(names):
        raise ConfigError("los nombres de cuenta deben ser unicos")
    ttl = float(raw.get("ttl_hours", 6))
    if ttl <= 0:
        raise ConfigError("ttl_hours debe ser positivo")
    return Config(accounts=accounts, ttl_hours=ttl, wait_timeout_minutes=float(raw.get("wait_timeout_minutes", 90)),
                  poll_seconds=float(raw.get("poll_seconds", 15)), output_dir=raw.get("output_dir", "evidencias"),
                  pricing={k: float(v) for k, v in (raw.get("pricing") or {}).items()})


def _check_network(acc: AccountConfig, rw: str) -> None:
    """Sin red de pruebas configurada no se restaura: nada de caer en la VPC por defecto."""
    types = {r.type for r in acc.resources}
    n = acc.network
    if "ec2" in types and not (n.subnet_id and n.security_group_ids):
        raise ConfigError(f"{rw}: EC2 requiere network.subnet_id y network.security_group_ids")
    if "rds" in types and not (n.db_subnet_group and n.security_group_ids):
        raise ConfigError(f"{rw}: RDS requiere network.db_subnet_group y network.security_group_ids")
    if "elasticache" in types and not (n.cache_subnet_group and n.security_group_ids):
        raise ConfigError(f"{rw}: ElastiCache requiere network.cache_subnet_group y network.security_group_ids")


def load_config(path: str | Path) -> Config:
    p = Path(path)
    if not p.is_file():
        raise ConfigError(f"no existe el archivo de configuracion: {p}")
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ConfigError(f"YAML invalido: {e}") from e
    return build_config(raw)
