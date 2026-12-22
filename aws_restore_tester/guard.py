"""Cliente envuelto que impone el simulacro y una lista cerrada de escrituras.

  1. Lecturas (describe_/list_/get_ y scan/query de DynamoDB) siempre pasan.
  2. Escrituras: solo las de ``ALLOWED_WRITES`` y solo con ``apply=True``.
     Sin ``apply`` se bloquean con ``WriteBlocked``; con ``apply`` cualquier operacion
     fuera de la lista tambien se rechaza.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

READ_PREFIXES = ("describe_", "list_", "get_")
READ_EXTRA = frozenset({("dynamodb", "scan"), ("dynamodb", "query")})

ALLOWED_WRITES = frozenset({
    ("backup", "start_restore_job"),
    ("ec2", "run_instances"), ("ec2", "create_tags"), ("ec2", "terminate_instances"), ("ec2", "delete_volume"),
    ("rds", "restore_db_instance_from_db_snapshot"), ("rds", "add_tags_to_resource"), ("rds", "delete_db_instance"),
    ("dynamodb", "restore_table_from_backup"), ("dynamodb", "tag_resource"), ("dynamodb", "delete_table"),
    ("elasticache", "create_replication_group"), ("elasticache", "add_tags_to_resource"),
    ("elasticache", "delete_replication_group"),
})

_PASSTHROUGH = {"meta", "exceptions", "can_paginate", "get_waiter", "waiter_names", "close"}


class WriteBlocked(RuntimeError):
    """Se intento una escritura no permitida (simulacro o fuera de la lista cerrada)."""


@dataclass
class AuditLog:
    entries: list[tuple[str, str, str]] = field(default_factory=list)  # (servicio, operacion, read|write|blocked)

    def add(self, service: str, op: str, kind: str) -> None:
        self.entries.append((service, op, kind))

    def count(self, kind: str) -> int:
        return sum(1 for _, _, k in self.entries if k == kind)

    def ops(self, kind: str) -> list[str]:
        return [f"{s}.{o}" for s, o, k in self.entries if k == kind]


def is_read(service: str, op: str) -> bool:
    return op.startswith(READ_PREFIXES) or (service, op) in READ_EXTRA


def _snake(camel: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", camel).lower()


class GuardedClient:
    def __init__(self, inner: Any, service: str, apply: bool, audit: AuditLog):
        self._inner, self._service, self._apply, self._audit = inner, service, apply, audit

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._inner, name)
        if name in _PASSTHROUGH or name.startswith("_") or not callable(attr):
            return attr
        if name == "get_paginator":
            def paginator(op: str):
                if not is_read(self._service, _snake(op) if op[0].isupper() else op):
                    raise WriteBlocked(f"{self._service}.{op}: solo se paginan lecturas")
                self._audit.add(self._service, op, "read")
                return attr(op)
            return paginator
        if is_read(self._service, name):
            def read(*a, **k):
                self._audit.add(self._service, name, "read")
                return attr(*a, **k)
            return read

        def write(*a, **k):
            if (self._service, name) not in ALLOWED_WRITES:
                self._audit.add(self._service, name, "blocked")
                raise WriteBlocked(f"{self._service}.{name} no esta en la lista cerrada de escrituras")
            if not self._apply:
                self._audit.add(self._service, name, "blocked")
                raise WriteBlocked(f"{self._service}.{name} bloqueado: simulacro (usa --apply)")
            self._audit.add(self._service, name, "write")
            return attr(*a, **k)
        return write
