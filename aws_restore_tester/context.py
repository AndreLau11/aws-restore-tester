"""Contexto de ejecucion: clientes protegidos, reloj inyectable y asuncion de rol (multi-cuenta)."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

import boto3
from botocore.config import Config as BotoConfig

from .config import AccountConfig
from .guard import AuditLog, GuardedClient
from .models import utcnow

SERVICES = ("backup", "ec2", "rds", "dynamodb", "elasticache")


@dataclass
class AwsContext:
    region: str
    apply: bool
    account_id: str = ""
    raw_clients: dict[str, Any] = field(default_factory=dict)
    factory: Callable[[str], Any] | None = None
    audit: AuditLog = field(default_factory=AuditLog)
    now: Callable[[], datetime] = utcnow
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic
    _guarded: dict[str, GuardedClient] = field(default_factory=dict)

    @classmethod
    def from_clients(cls, clients: dict[str, Any], *, apply: bool, region: str = "us-east-1", account_id: str = "",
                     **kw: Any) -> "AwsContext":
        return cls(region=region, apply=apply, account_id=account_id, raw_clients=dict(clients), **kw)

    def client(self, service: str) -> GuardedClient:
        if service not in self._guarded:
            if service not in self.raw_clients:
                if self.factory is None:
                    raise KeyError(f"sin cliente para {service}")
                self.raw_clients[service] = self.factory(service)
            self._guarded[service] = GuardedClient(self.raw_clients[service], service, self.apply, self.audit)
        return self._guarded[service]


def build_context(account: AccountConfig, apply: bool, session_factory: Callable[..., Any] | None = None) -> AwsContext:
    """Sesion (perfil opcional) y, si hay role_arn, credenciales temporales por assume-role."""
    mk = session_factory or boto3.Session
    session = mk(profile_name=account.profile or None, region_name=account.region)
    if account.role_arn:
        params = {"RoleArn": account.role_arn, "RoleSessionName": "aws-restore-tester", "DurationSeconds": 3600}
        if account.external_id:
            params["ExternalId"] = account.external_id
        cred = session.client("sts").assume_role(**params)["Credentials"]
        session = mk(aws_access_key_id=cred["AccessKeyId"], aws_secret_access_key=cred["SecretAccessKey"],
                     aws_session_token=cred["SessionToken"], region_name=account.region)
    cfg = BotoConfig(retries={"max_attempts": 8, "mode": "standard"}, user_agent_extra="aws-restore-tester/0.1")
    return AwsContext(region=account.region, apply=apply, account_id=account.account_id,
                      factory=lambda svc: session.client(svc, config=cfg))
