import boto3
import pytest
from moto import mock_aws

from aws_restore_tester.guard import ALLOWED_WRITES, AuditLog, GuardedClient, WriteBlocked, is_read


@pytest.fixture
def ec2():
    with mock_aws():
        yield boto3.client("ec2", region_name="us-east-1")


class _Falso:
    """Cliente falso: cualquier operacion es invocable (para probar el guardia sin AWS)."""

    def __getattr__(self, name):
        return lambda **kw: {"op": name}


def test_lecturas_pasan_y_se_auditan(ec2):
    a = AuditLog()
    g = GuardedClient(ec2, "ec2", False, a)
    g.describe_instances()
    g.get_paginator("describe_instances")
    assert a.count("read") == 2 and a.count("blocked") == 0


def test_simulacro_bloquea_toda_escritura_de_la_lista():
    for service, op in sorted(ALLOWED_WRITES):
        a = AuditLog()
        g = GuardedClient(_Falso(), service, False, a)
        with pytest.raises(WriteBlocked, match="simulacro"):
            getattr(g, op)()
        assert a.count("blocked") == 1 and a.count("write") == 0


def test_con_apply_permite_toda_la_lista_y_nada_mas():
    for service, op in sorted(ALLOWED_WRITES):
        a = AuditLog()
        assert GuardedClient(_Falso(), service, True, a).__getattr__(op)() == {"op": op}
        assert a.ops("write") == [f"{service}.{op}"]
    a = AuditLog()
    g = GuardedClient(_Falso(), "ec2", True, a)
    for op in ("create_vpc", "delete_snapshot", "deregister_image", "delete_security_group", "modify_instance_attribute"):
        with pytest.raises(WriteBlocked, match="lista cerrada"):
            getattr(g, op)()
    assert a.count("blocked") == 5


def test_con_apply_ejecuta_una_escritura_permitida_en_moto(ec2):
    a = AuditLog()
    g = GuardedClient(ec2, "ec2", True, a)
    ami = ec2.describe_images()["Images"][0]["ImageId"]
    assert g.run_instances(ImageId=ami, MinCount=1, MaxCount=1)["Instances"]
    assert a.ops("write") == ["ec2.run_instances"]


def test_paginar_una_escritura_no_se_permite():
    g = GuardedClient(_Falso(), "ec2", True, AuditLog())
    with pytest.raises(WriteBlocked):
        g.get_paginator("terminate_instances")


def test_las_unicas_operaciones_destructivas_son_de_recursos_de_prueba():
    borrados = {op for _, op in ALLOWED_WRITES if op.startswith(("delete", "terminate"))}
    assert borrados == {"terminate_instances", "delete_volume", "delete_db_instance", "delete_table",
                        "delete_replication_group"}


def test_is_read():
    assert is_read("dynamodb", "scan") and is_read("rds", "describe_db_instances")
    assert not is_read("dynamodb", "delete_table")
