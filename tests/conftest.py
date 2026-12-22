"""Fixtures: entorno aislado (sin perfiles reales), mundo simulado con moto + Stubber (Backup, ElastiCache)."""
from __future__ import annotations

import functools
import os
from datetime import datetime, timedelta, timezone

import boto3
import pytest
from botocore.stub import Stubber
from moto import mock_aws

from aws_restore_tester.config import build_config
from aws_restore_tester.context import AwsContext

REGION = "us-east-1"
ACCOUNT = "123456789012"
# moto fecha sus recursos con la hora real: el reloj falso arranca 1 h despues (RPO ~1 h, nunca negativo)
NOW = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(hours=1)


@pytest.fixture(autouse=True)
def aislar_aws(monkeypatch, tmp_path):
    """Ningun test puede tocar perfiles ni credenciales reales de la maquina."""
    for k in list(os.environ):
        if k.startswith("AWS_"):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "no-existe-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "no-existe-credenciales"))
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")


@functools.lru_cache(maxsize=1)
def default_ami() -> str:
    """Una AMI base de moto; se resuelve una vez por proceso (listarlas todas tarda unos segundos)."""
    with mock_aws():
        return boto3.client("ec2", region_name=REGION).describe_images()["Images"][0]["ImageId"]


class FakeClock:
    """Reloj determinista: sleep() avanza el tiempo; `step` hace avanzar monotonic en cada lectura (para simular RTO largos)."""

    def __init__(self, step: float = 0.0):
        self.t = 0.0
        self.step = step

    def now(self) -> datetime:
        return NOW + timedelta(seconds=self.t)

    def sleep(self, s: float) -> None:
        self.t += s

    def monotonic(self) -> float:
        self.t += self.step
        return self.t


def make_config(resources: list[dict] | None = None, objectives: dict | None = None, **top):
    acct = {"name": "acme-prod", "account_id": ACCOUNT, "region": REGION,
            "backup_restore_role_arn": f"arn:aws:iam::{ACCOUNT}:role/AcmeBackupRestore",
            "network": {"subnet_id": "subnet-0acme0000", "security_group_ids": ["sg-0acme0000"],
                        "db_subnet_group": "acme-restore-test", "cache_subnet_group": "acme-restore-test"},
            "objectives": objectives or {"rto_minutes": 60, "rpo_hours": 24},
            "resources": [{"source": "native", **r} for r in (resources or [{"type": "ec2", "id": "i-0123456789abcdef0"}])]}
    return build_config({"accounts": [acct], "poll_seconds": 1, "wait_timeout_minutes": 10, **top})


class World:
    """EC2/RDS/DynamoDB reales de moto, Backup y ElastiCache con Stubber; reloj falso."""

    def __init__(self, step: float = 0.0):
        self.clock = FakeClock(step)
        self.ec2 = boto3.client("ec2", region_name=REGION)
        self.rds = boto3.client("rds", region_name=REGION)
        self.ddb = boto3.client("dynamodb", region_name=REGION)
        self.backup = boto3.client("backup", region_name=REGION)
        self.cache = boto3.client("elasticache", region_name=REGION)
        self.backup_stub = Stubber(self.backup)
        self.cache_stub = Stubber(self.cache)
        vpc = self.ec2.create_vpc(CidrBlock="198.51.100.0/24")["Vpc"]["VpcId"]
        self.subnet = self.ec2.create_subnet(VpcId=vpc, CidrBlock="198.51.100.0/26", AvailabilityZone="us-east-1a")["Subnet"]["SubnetId"]
        subnet_b = self.ec2.create_subnet(VpcId=vpc, CidrBlock="198.51.100.64/26", AvailabilityZone="us-east-1b")["Subnet"]["SubnetId"]
        self.sg = self.ec2.create_security_group(GroupName="rt-sg", Description="pruebas", VpcId=vpc)["GroupId"]
        self.rds.create_db_subnet_group(DBSubnetGroupName="acme-restore-test", DBSubnetGroupDescription="pruebas",
                                        SubnetIds=[self.subnet, subnet_b])
        self.ami = default_ami()

    # --- datos de prueba
    def add_instance(self, name="web-01") -> str:
        r = self.ec2.run_instances(ImageId=self.ami, MinCount=1, MaxCount=1, SubnetId=self.subnet,
                                   TagSpecifications=[{"ResourceType": "instance", "Tags": [{"Key": "Name", "Value": name}]}])
        return r["Instances"][0]["InstanceId"]

    def add_ami(self, instance_id: str, name: str) -> str:
        return self.ec2.create_image(InstanceId=instance_id, Name=name,
                                     Description=f"Created by CreateImage({instance_id})")["ImageId"]

    def add_rds(self, ident="acme-db", snapshots=("snap-1",)) -> None:
        self.rds.create_db_instance(DBInstanceIdentifier=ident, DBInstanceClass="db.t3.micro", Engine="postgres",
                                    MasterUsername="admin", MasterUserPassword="ejemplo-no-real-123", AllocatedStorage=20)
        for s in snapshots:
            self.rds.create_db_snapshot(DBInstanceIdentifier=ident, DBSnapshotIdentifier=s)

    def add_table(self, name="orders", items=10, backup=True) -> None:
        self.ddb.create_table(TableName=name, KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
                              AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
                              BillingMode="PAY_PER_REQUEST")
        self.put_items(name, range(items))
        if backup:
            self.ddb.create_backup(TableName=name, BackupName=f"{name}-bkp")

    def put_items(self, name, ids) -> None:
        for k in ids:
            self.ddb.put_item(TableName=name, Item={"id": {"S": f"item-{k}"}})

    # --- consultas
    def instance_states(self) -> dict[str, str]:
        out = {}
        for rr in self.ec2.describe_instances()["Reservations"]:
            for i in rr["Instances"]:
                out[i["InstanceId"]] = i["State"]["Name"]
        return out

    def tables(self) -> list[str]:
        return self.ddb.list_tables()["TableNames"]

    def rds_ids(self) -> list[str]:
        return [d["DBInstanceIdentifier"] for d in self.rds.describe_db_instances()["DBInstances"]]

    def ctx(self, apply: bool = False) -> AwsContext:
        return AwsContext.from_clients(
            {"ec2": self.ec2, "rds": self.rds, "dynamodb": self.ddb, "backup": self.backup, "elasticache": self.cache},
            apply=apply, region=REGION, account_id=ACCOUNT, now=self.clock.now, sleep=self.clock.sleep,
            monotonic=self.clock.monotonic)

    def factory(self, apply_ctx_holder: list | None = None):
        def make(acct, apply):
            c = self.ctx(apply)
            if apply_ctx_holder is not None:
                apply_ctx_holder.append(c)
            return c
        return make


@pytest.fixture
def world():
    with mock_aws():
        w = World()
        w.backup_stub.activate()
        w.cache_stub.activate()
        yield w


@pytest.fixture
def slow_world():
    """Mundo donde cada lectura del reloj suma 400 s (RTO medido muy alto)."""
    with mock_aws():
        w = World(step=400.0)
        w.backup_stub.activate()
        w.cache_stub.activate()
        yield w
