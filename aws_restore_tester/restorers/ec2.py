"""EC2: puntos = AMIs propias del servidor (o puntos de AWS Backup); validacion = running + status checks."""
from __future__ import annotations

from datetime import datetime, timezone

from botocore.exceptions import ClientError

from ..models import NAME_PREFIX, TAG_MARK, Check, RecoveryPoint, Restored
from .base import Restorer, RunInfo, tag_list, tags_to_dict, wait_until


class Ec2Restorer(Restorer):
    rtype = "ec2"

    def backup_resource_arn(self, acct, res):
        return f"arn:aws:ec2:{acct.region}:{acct.account_id}:instance/{res.id}"

    def native_points(self, ctx, acct, res):
        imgs = ctx.client("ec2").describe_images(
            Owners=["self"], Filters=[{"Name": "state", "Values": ["available"]}])["Images"]
        out = []
        for im in imgs:
            tags = tags_to_dict(im.get("Tags"))
            if TAG_MARK in tags:
                continue
            if res.id in (im.get("Description") or "") or tags.get("source-instance-id") == res.id:
                created = _parse(im["CreationDate"])
                size = sum(b["Ebs"].get("VolumeSize", 0) for b in im.get("BlockDeviceMappings", []) if "Ebs" in b)
                out.append(RecoveryPoint("native", "ec2", res.id, im["ImageId"], created, float(size) or None,
                                         {"name": im.get("Name", "")}))
        return out

    def _source_type(self, ctx, res) -> str:
        try:
            r = ctx.client("ec2").describe_instances(InstanceIds=[res.id])
            return r["Reservations"][0]["Instances"][0]["InstanceType"]
        except (ClientError, IndexError, KeyError):
            return "t3.micro"

    def restore_native(self, ctx, acct, res, point, run: RunInfo):
        name = run.name(res.id)
        tags = {**run.tags, "Name": name}
        spec = [{"ResourceType": rt, "Tags": tag_list(tags)} for rt in ("instance", "volume")]
        itype = res.instance_type or self._source_type(ctx, res)
        r = ctx.client("ec2").run_instances(
            ImageId=point.point_id, MinCount=1, MaxCount=1, InstanceType=itype,
            NetworkInterfaces=[{"DeviceIndex": 0, "SubnetId": acct.network.subnet_id,
                                "Groups": acct.network.security_group_ids, "AssociatePublicIpAddress": False}],
            MetadataOptions={"HttpTokens": "required", "HttpEndpoint": "enabled"},
            TagSpecifications=spec)
        return Restored("ec2", r["Instances"][0]["InstanceId"], tagged=True)

    def backup_metadata_overrides(self, acct, res, name):
        return {"subnetid": acct.network.subnet_id, "securitygroupids": ",".join(acct.network.security_group_ids),
                "associatepublicipaddress": "false"}

    def tag_resource(self, ctx, restored, tags):
        ctx.client("ec2").create_tags(Resources=[restored.ident], Tags=tag_list({**tags, "Name": restored.ident}))

    def _status(self, ctx, restored):
        r = ctx.client("ec2").describe_instance_status(InstanceIds=[restored.ident], IncludeAllInstances=True)
        return r["InstanceStatuses"][0] if r["InstanceStatuses"] else None

    def wait_ready(self, ctx, restored, timeout_s, poll_s):
        def ok():
            s = self._status(ctx, restored)
            return bool(s and s["InstanceState"]["Name"] == "running"
                        and s["InstanceStatus"]["Status"] == "ok" and s["SystemStatus"]["Status"] == "ok")
        wait_until(ctx, ok, timeout_s, poll_s, f"{restored.ident} running con status checks ok")

    def validate(self, ctx, acct, res, restored):
        s = self._status(ctx, restored)
        if not s:
            return [Check("instancia running", False, "sin estado")]
        d = ctx.client("ec2").describe_instances(InstanceIds=[restored.ident])["Reservations"][0]["Instances"][0]
        return [
            Check("estado running", s["InstanceState"]["Name"] == "running", s["InstanceState"]["Name"]),
            Check("status check de instancia", s["InstanceStatus"]["Status"] == "ok", s["InstanceStatus"]["Status"]),
            Check("status check de sistema", s["SystemStatus"]["Status"] == "ok", s["SystemStatus"]["Status"]),
            Check("sin IP publica", not d.get("PublicIpAddress"), d.get("PublicIpAddress") or "ninguna"),
        ]

    def get_tags(self, ctx, restored):
        r = ctx.client("ec2").describe_instances(InstanceIds=[restored.ident])["Reservations"][0]["Instances"][0]
        return tags_to_dict(r.get("Tags"))

    def exists(self, ctx, restored):
        try:
            r = ctx.client("ec2").describe_instances(InstanceIds=[restored.ident])
        except ClientError:
            return False
        inst = [i for rr in r["Reservations"] for i in rr["Instances"]]
        return any(i["State"]["Name"] != "terminated" for i in inst)

    def delete(self, ctx, restored):
        ec2 = ctx.client("ec2")
        d = ec2.describe_instances(InstanceIds=[restored.ident])["Reservations"][0]["Instances"][0]
        vols = [b["Ebs"]["VolumeId"] for b in d.get("BlockDeviceMappings", []) if "Ebs" in b]
        ec2.terminate_instances(InstanceIds=[restored.ident])
        self.wait_gone(ctx, restored, 600, 5)
        for v in vols:  # volumenes que no se borraron con la instancia: solo si llevan la marca de prueba
            try:
                vol = ec2.describe_volumes(VolumeIds=[v])["Volumes"][0]
            except ClientError:
                continue
            if vol["State"] == "available" and tags_to_dict(vol.get("Tags")).get(TAG_MARK) == "true":
                ec2.delete_volume(VolumeId=v)

    def list_test_resources(self, ctx):
        r = ctx.client("ec2").describe_instances(Filters=[{"Name": "tag-key", "Values": [TAG_MARK]}])
        out = []
        for rr in r["Reservations"]:
            for i in rr["Instances"]:
                if i["State"]["Name"] == "terminated":
                    continue
                tags = tags_to_dict(i.get("Tags"))
                if tags.get("Name", "").startswith(NAME_PREFIX):
                    out.append((Restored("ec2", i["InstanceId"], tagged=True), tags))
        return out


def _parse(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)
