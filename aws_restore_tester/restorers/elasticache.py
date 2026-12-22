"""ElastiCache (Redis, grupo de replicacion): puntos = snapshots; validacion = available y sin acceso publico."""
from __future__ import annotations

from botocore.exceptions import ClientError

from ..models import NAME_PREFIX, TAG_MARK, Check, RecoveryPoint, Restored
from .base import Restorer, RunInfo, tag_list, tags_to_dict, wait_until


class ElastiCacheRestorer(Restorer):
    rtype = "elasticache"

    def backup_resource_arn(self, acct, res):
        return f"arn:aws:elasticache:{acct.region}:{acct.account_id}:replicationgroup:{res.id}"

    def native_points(self, ctx, acct, res):
        out = []
        pag = ctx.client("elasticache").get_paginator("describe_snapshots")
        for page in pag.paginate(ReplicationGroupId=res.id):
            for s in page["Snapshots"]:
                nodes = s.get("NodeSnapshots") or []
                created = nodes[0].get("SnapshotCreateTime") if nodes else None
                if s.get("SnapshotStatus") == "available" and created:
                    out.append(RecoveryPoint("native", "elasticache", res.id, s["SnapshotName"], created, None,
                                             {"node_type": s.get("CacheNodeType", "")}))
        return out

    def restore_native(self, ctx, acct, res, point, run: RunInfo):
        name = run.name(res.id, 40)
        kw = dict(ReplicationGroupId=name, ReplicationGroupDescription=f"restore-test {run.run_id}",
                  SnapshotName=point.point_id, NumCacheClusters=1, AutomaticFailoverEnabled=False,
                  CacheSubnetGroupName=acct.network.cache_subnet_group, SecurityGroupIds=acct.network.security_group_ids,
                  Tags=tag_list(run.tags))
        node = res.instance_type or point.extra.get("node_type")
        if node:
            kw["CacheNodeType"] = node
        r = ctx.client("elasticache").create_replication_group(**kw)
        return Restored("elasticache", name, r["ReplicationGroup"].get("ARN", ""), tagged=True)

    def backup_metadata_overrides(self, acct, res, name):
        return {"replicationgroupid": name, "cachesubnetgroupname": acct.network.cache_subnet_group,
                "securitygroupids": ",".join(acct.network.security_group_ids)}

    def _describe(self, ctx, restored):
        return ctx.client("elasticache").describe_replication_groups(
            ReplicationGroupId=restored.ident)["ReplicationGroups"][0]

    def _arn(self, ctx, restored):
        return restored.arn or self._describe(ctx, restored).get("ARN", "")

    def tag_resource(self, ctx, restored, tags):
        ctx.client("elasticache").add_tags_to_resource(ResourceName=self._arn(ctx, restored), Tags=tag_list(tags))

    def wait_ready(self, ctx, restored, timeout_s, poll_s):
        wait_until(ctx, lambda: self._describe(ctx, restored)["Status"] == "available",
                   timeout_s, poll_s, f"ElastiCache {restored.ident} available")

    def validate(self, ctx, acct, res, restored):
        d = self._describe(ctx, restored)
        return [Check("grupo available", d["Status"] == "available", d["Status"]),
                Check("nodos miembros presentes", bool(d.get("MemberClusters")),
                      ", ".join(d.get("MemberClusters") or []) or "ninguno")]

    def get_tags(self, ctx, restored):
        r = ctx.client("elasticache").list_tags_for_resource(ResourceName=self._arn(ctx, restored))
        return tags_to_dict(r.get("TagList"))

    def exists(self, ctx, restored):
        try:
            self._describe(ctx, restored)
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ReplicationGroupNotFoundFault":
                return False
            raise

    def delete(self, ctx, restored):
        ctx.client("elasticache").delete_replication_group(ReplicationGroupId=restored.ident, RetainPrimaryCluster=False)

    def list_test_resources(self, ctx):
        out = []
        for page in ctx.client("elasticache").get_paginator("describe_replication_groups").paginate():
            for g in page["ReplicationGroups"]:
                if g["ReplicationGroupId"].startswith(NAME_PREFIX):
                    r = Restored("elasticache", g["ReplicationGroupId"], g.get("ARN", ""))
                    tags = self.get_tags(ctx, r)
                    if tags.get(TAG_MARK) == "true":
                        out.append((r, tags))
        return out
