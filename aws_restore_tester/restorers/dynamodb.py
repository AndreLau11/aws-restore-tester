"""DynamoDB: puntos = backups on-demand (o AWS Backup); validacion = ACTIVE + conteo de items vs origen."""
from __future__ import annotations

from botocore.exceptions import ClientError

from ..models import NAME_PREFIX, TAG_MARK, Check, RecoveryPoint, Restored
from .base import Restorer, RunInfo, tag_list, tags_to_dict, wait_until


class DynamoDbRestorer(Restorer):
    rtype = "dynamodb"

    def backup_resource_arn(self, acct, res):
        return f"arn:aws:dynamodb:{acct.region}:{acct.account_id}:table/{res.id}"

    def native_points(self, ctx, acct, res):
        out = []
        kw = {"TableName": res.id, "BackupType": "ALL"}
        while True:
            r = ctx.client("dynamodb").list_backups(**kw)
            for b in r.get("BackupSummaries", []):
                if b.get("BackupStatus") == "AVAILABLE":
                    size = b.get("BackupSizeBytes")
                    out.append(RecoveryPoint("native", "dynamodb", res.id, b["BackupArn"], b["BackupCreationDateTime"],
                                             round(size / 1024 ** 3, 4) or None if size else None))
            if not r.get("LastEvaluatedBackupArn"):
                return out
            kw["ExclusiveStartBackupArn"] = r["LastEvaluatedBackupArn"]

    def restore_native(self, ctx, acct, res, point, run: RunInfo):
        name = run.name(res.id, 255)
        r = ctx.client("dynamodb").restore_table_from_backup(TargetTableName=name, BackupArn=point.point_id)
        restored = Restored("dynamodb", name, r["TableDescription"].get("TableArn", ""))
        # DynamoDB no acepta etiquetas al restaurar: se etiqueta de inmediato; si falla, no se borra nada sin marca.
        self.tag_resource(ctx, restored, run.tags)
        restored.tagged = True
        return restored

    def backup_metadata_overrides(self, acct, res, name):
        return {"targettablename": name}

    def _describe(self, ctx, name):
        return ctx.client("dynamodb").describe_table(TableName=name)["Table"]

    def tag_resource(self, ctx, restored, tags):
        arn = restored.arn or self._describe(ctx, restored.ident)["TableArn"]
        restored.arn = arn
        ctx.client("dynamodb").tag_resource(ResourceArn=arn, Tags=tag_list(tags, "Key", "Value"))

    def wait_ready(self, ctx, restored, timeout_s, poll_s):
        wait_until(ctx, lambda: self._describe(ctx, restored.ident)["TableStatus"] == "ACTIVE",
                   timeout_s, poll_s, f"tabla {restored.ident} ACTIVE")

    def _count(self, ctx, table, method) -> int:
        if method == "describe":
            return int(self._describe(ctx, table).get("ItemCount", 0))
        total = 0
        for page in ctx.client("dynamodb").get_paginator("scan").paginate(TableName=table, Select="COUNT"):
            total += page["Count"]
        return total

    def validate(self, ctx, acct, res, restored):
        d = self._describe(ctx, restored.ident)
        checks = [Check("tabla ACTIVE", d["TableStatus"] == "ACTIVE", d["TableStatus"])]
        try:
            src = self._count(ctx, res.id, res.count_method)
        except ClientError as e:
            checks.append(Check("conteo de items vs origen", False, f"no se pudo leer el origen: {e.response['Error']['Code']}"))
            return checks
        rest = self._count(ctx, restored.ident, res.count_method)
        diff = abs(src - rest) / src * 100 if src else (0.0 if rest == 0 else 100.0)
        checks.append(Check("conteo de items vs origen", diff <= res.count_tolerance_pct,
                            f"origen={src} restaurada={rest} diferencia={diff:.2f}% "
                            f"(tolerancia {res.count_tolerance_pct}%, metodo {res.count_method})"))
        return checks

    def get_tags(self, ctx, restored):
        arn = restored.arn or self._describe(ctx, restored.ident)["TableArn"]
        return tags_to_dict(ctx.client("dynamodb").list_tags_of_resource(ResourceArn=arn).get("Tags"))

    def exists(self, ctx, restored):
        try:
            self._describe(ctx, restored.ident)
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ResourceNotFoundException":
                return False
            raise

    def delete(self, ctx, restored):
        ctx.client("dynamodb").delete_table(TableName=restored.ident)

    def list_test_resources(self, ctx):
        out = []
        for page in ctx.client("dynamodb").get_paginator("list_tables").paginate():
            for t in page["TableNames"]:
                if t.startswith(NAME_PREFIX):
                    r = Restored("dynamodb", t)
                    tags = self.get_tags(ctx, r)
                    if tags.get(TAG_MARK) == "true":
                        out.append((r, tags))
        return out
