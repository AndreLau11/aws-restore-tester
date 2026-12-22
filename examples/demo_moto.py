"""Demo sin cuenta real: corre el ciclo completo contra AWS simulado (moto) y genera la evidencia de ejemplo.

    python examples/demo_moto.py            # escribe examples/evidencias-ejemplo/
    python examples/demo_moto.py --out X    # otra carpeta

Todo es ficticio (Acme Corp, cuenta 123456789012). Las duraciones de espera (RTO) son simuladas con un reloj falso.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

for k in list(os.environ):
    if k.startswith("AWS_"):
        del os.environ[k]
os.environ.update(AWS_ACCESS_KEY_ID="testing", AWS_SECRET_ACCESS_KEY="testing", AWS_SESSION_TOKEN="testing",
                  AWS_DEFAULT_REGION="us-east-1", AWS_EC2_METADATA_DISABLED="true",
                  AWS_CONFIG_FILE=os.devnull, AWS_SHARED_CREDENTIALS_FILE=os.devnull)

import boto3  # noqa: E402
from moto import mock_aws  # noqa: E402

from aws_restore_tester.config import build_config  # noqa: E402
from aws_restore_tester.context import AwsContext  # noqa: E402
from aws_restore_tester.evidence import build_acta, quarter_of, render_summary, write_evidence  # noqa: E402
from aws_restore_tester.restorers import RESTORERS  # noqa: E402
from aws_restore_tester.runner import run_all  # noqa: E402

REGION = "us-east-1"
ACCOUNT = "123456789012"
SIMULATED_WAIT = {"ec2": 7 * 60, "rds": 21 * 60, "dynamodb": 95}   # segundos que "tarda" cada restauracion


class Clock:
    def __init__(self):
        self.t = 0.0
        self.start = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(hours=7)

    def now(self):
        return self.start + timedelta(seconds=self.t)

    def sleep(self, s):
        self.t += s

    def monotonic(self):
        return self.t


def main(out: Path | None = None, verbose: bool = True) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    out = out or Path(__file__).resolve().parent / "evidencias-ejemplo"
    with mock_aws():
        ec2, rds, ddb = (boto3.client(s, region_name=REGION) for s in ("ec2", "rds", "dynamodb"))
        vpc = ec2.create_vpc(CidrBlock="198.51.100.0/24")["Vpc"]["VpcId"]
        sub_a = ec2.create_subnet(VpcId=vpc, CidrBlock="198.51.100.0/26", AvailabilityZone="us-east-1a")["Subnet"]["SubnetId"]
        sub_b = ec2.create_subnet(VpcId=vpc, CidrBlock="198.51.100.64/26", AvailabilityZone="us-east-1b")["Subnet"]["SubnetId"]
        sg = ec2.create_security_group(GroupName="acme-restore-test", Description="sin reglas de entrada", VpcId=vpc)["GroupId"]
        rds.create_db_subnet_group(DBSubnetGroupName="acme-restore-test", DBSubnetGroupDescription="pruebas", SubnetIds=[sub_a, sub_b])
        ami = ec2.describe_images()["Images"][0]["ImageId"]
        iid = ec2.run_instances(ImageId=ami, MinCount=1, MaxCount=1, SubnetId=sub_a)["Instances"][0]["InstanceId"]
        ec2.create_image(InstanceId=iid, Name="acme-web-01-diario", Description=f"Created by CreateImage({iid})")
        rds.create_db_instance(DBInstanceIdentifier="acme-orders-db", DBInstanceClass="db.t3.micro", Engine="postgres",
                               MasterUsername="admin", MasterUserPassword="ejemplo-no-real-123", AllocatedStorage=50)
        rds.create_db_snapshot(DBInstanceIdentifier="acme-orders-db", DBSnapshotIdentifier="acme-orders-db-diario")
        for name in ("acme-orders", "acme-sessions"):
            ddb.create_table(TableName=name, KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
                             AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}], BillingMode="PAY_PER_REQUEST")
            for k in range(40):
                ddb.put_item(TableName=name, Item={"id": {"S": f"item-{k}"}})
            ddb.create_backup(TableName=name, BackupName=f"{name}-diario")
        for k in range(40, 90):   # acme-sessions creció mucho despues del backup: el conteo no cuadra
            ddb.put_item(TableName="acme-sessions", Item={"id": {"S": f"item-{k}"}})

        cfg = build_config({
            "poll_seconds": 15, "wait_timeout_minutes": 90,
            "accounts": [{
                "name": "acme-prod", "account_id": ACCOUNT, "region": REGION,
                "network": {"subnet_id": sub_a, "security_group_ids": [sg], "db_subnet_group": "acme-restore-test"},
                "objectives": {"rto_minutes": 30, "rpo_hours": 24},
                "resources": [
                    {"type": "ec2", "id": iid, "source": "native", "rto_minutes": 15},
                    {"type": "rds", "id": "acme-orders-db", "source": "native", "rto_minutes": 20},   # tardara 21 min: advertencia
                    {"type": "dynamodb", "id": "acme-orders", "source": "native"},
                    {"type": "dynamodb", "id": "acme-sessions", "source": "native"},                  # conteo fuera de tolerancia
                ]}]})
        clock = Clock()
        for rtype, secs in SIMULATED_WAIT.items():       # simula la espera real de cada servicio
            rs = RESTORERS[rtype]
            original = rs.wait_ready

            def waiting(ctx, restored, timeout_s, poll_s, _o=original, _s=secs):
                ctx.sleep(_s)
                _o(ctx, restored, timeout_s, poll_s)
            rs.wait_ready = waiting   # type: ignore[method-assign]

        def factory(acct, apply):
            return AwsContext.from_clients({"ec2": ec2, "rds": rds, "dynamodb": ddb,
                                            "backup": boto3.client("backup", region_name=REGION)},
                                           apply=apply, region=REGION, account_id=ACCOUNT, now=clock.now,
                                           sleep=clock.sleep, monotonic=clock.monotonic)

        plan_id, plan, _ = run_all(cfg, factory, False, run_id="rt-demo-plan")
        run_id, results, ctxs = run_all(cfg, factory, True, run_id="rt-demo-0001")
        for rtype in SIMULATED_WAIT:
            RESTORERS[rtype].__dict__.pop("wait_ready", None)
        audit = "Auditoria de escrituras: " + ", ".join(
            f"{sum(c.audit.count(k) for c in ctxs)} {k}" for k in ("write", "blocked")) + "."
        run_dir = write_evidence(out, run_id, results, audit)
        (out / f"acta-{quarter_of(clock.now())}.md").write_text(build_acta(out, quarter_of(clock.now())),
                                                               encoding="utf-8", newline="\n")
        if verbose:
            print(render_summary(plan_id, plan))
            print(render_summary(run_id, results, audit))
            print(f"Evidencia en {run_dir}")
        leftovers = [t for t in ddb.list_tables()["TableNames"] if t.startswith("rtest-")]
        return 0 if not leftovers else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path)
    sys.exit(main(ap.parse_args().out))
