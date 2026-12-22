"""RDS (instancia): puntos = snapshots del servicio (o AWS Backup); validacion = available + consulta opcional."""
from __future__ import annotations

import importlib

from botocore.exceptions import ClientError

from ..models import NAME_PREFIX, TAG_MARK, Check, RecoveryPoint, Restored
from .base import Restorer, RunInfo, tag_list, tags_to_dict, wait_until


def load_callback(spec: str):
    """'paquete.modulo:funcion' -> callable(endpoint, port) que devuelve True/False o un texto de error."""
    mod, _, fn = spec.partition(":")
    if not mod or not fn:
        raise ValueError("validation_callback debe tener la forma 'modulo:funcion'")
    return getattr(importlib.import_module(mod), fn)


class RdsRestorer(Restorer):
    rtype = "rds"

    def backup_resource_arn(self, acct, res):
        return f"arn:aws:rds:{acct.region}:{acct.account_id}:db:{res.id}"

    def native_points(self, ctx, acct, res):
        out = []
        pag = ctx.client("rds").get_paginator("describe_db_snapshots")
        for page in pag.paginate(DBInstanceIdentifier=res.id):
            for s in page["DBSnapshots"]:
                if s.get("Status") == "available" and s.get("SnapshotCreateTime"):
                    out.append(RecoveryPoint("native", "rds", res.id, s["DBSnapshotIdentifier"], s["SnapshotCreateTime"],
                                             float(s.get("AllocatedStorage") or 0) or None,
                                             {"type": s.get("SnapshotType", "")}))
        return out

    def restore_native(self, ctx, acct, res, point, run: RunInfo):
        name = run.name(res.id)
        kw = dict(DBInstanceIdentifier=name, DBSnapshotIdentifier=point.point_id,
                  DBSubnetGroupName=acct.network.db_subnet_group, VpcSecurityGroupIds=acct.network.security_group_ids,
                  PubliclyAccessible=False, MultiAZ=False, CopyTagsToSnapshot=False, DeletionProtection=False,
                  Tags=tag_list(run.tags))
        if res.instance_type:
            kw["DBInstanceClass"] = res.instance_type
        r = ctx.client("rds").restore_db_instance_from_db_snapshot(**kw)
        return Restored("rds", name, r["DBInstance"].get("DBInstanceArn", ""), tagged=True)

    def backup_metadata_overrides(self, acct, res, name):
        return {"dbinstanceidentifier": name, "dbsubnetgroupname": acct.network.db_subnet_group,
                "vpcsecuritygroupids": ",".join(acct.network.security_group_ids), "publiclyaccessible": "false",
                "multiaz": "false"}

    def _describe(self, ctx, restored):
        return ctx.client("rds").describe_db_instances(DBInstanceIdentifier=restored.ident)["DBInstances"][0]

    def _arn(self, ctx, restored):
        return restored.arn or self._describe(ctx, restored)["DBInstanceArn"]

    def tag_resource(self, ctx, restored, tags):
        ctx.client("rds").add_tags_to_resource(ResourceName=self._arn(ctx, restored), Tags=tag_list(tags))

    def wait_ready(self, ctx, restored, timeout_s, poll_s):
        wait_until(ctx, lambda: self._describe(ctx, restored)["DBInstanceStatus"] == "available",
                   timeout_s, poll_s, f"RDS {restored.ident} available")

    def validate(self, ctx, acct, res, restored):
        d = self._describe(ctx, restored)
        ep = d.get("Endpoint") or {}
        checks = [Check("instancia available", d["DBInstanceStatus"] == "available", d["DBInstanceStatus"]),
                  Check("sin acceso publico", not d.get("PubliclyAccessible", False),
                        str(d.get("PubliclyAccessible", False)).lower())]
        if res.validation_callback:
            try:
                out = load_callback(res.validation_callback)(ep.get("Address", ""), ep.get("Port"))
                ok = out is True
                checks.append(Check("consulta de prueba (callback)", ok, "ok" if ok else str(out)))
            except Exception as e:  # el callback es codigo del usuario: cualquier error es un fallo de validacion
                checks.append(Check("consulta de prueba (callback)", False, f"{type(e).__name__}: {e}"))
        return checks

    def get_tags(self, ctx, restored):
        r = ctx.client("rds").list_tags_for_resource(ResourceName=self._arn(ctx, restored))
        return tags_to_dict(r.get("TagList"))

    def exists(self, ctx, restored):
        try:
            self._describe(ctx, restored)
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "DBInstanceNotFound":
                return False
            raise

    def delete(self, ctx, restored):
        ctx.client("rds").delete_db_instance(DBInstanceIdentifier=restored.ident, SkipFinalSnapshot=True,
                                             DeleteAutomatedBackups=True)

    def list_test_resources(self, ctx):
        out = []
        for page in ctx.client("rds").get_paginator("describe_db_instances").paginate():
            for d in page["DBInstances"]:
                if d["DBInstanceIdentifier"].startswith(NAME_PREFIX):
                    r = Restored("rds", d["DBInstanceIdentifier"], d["DBInstanceArn"])
                    tags = self.get_tags(ctx, r)
                    if tags.get(TAG_MARK) == "true":
                        out.append((r, tags))
        return out
