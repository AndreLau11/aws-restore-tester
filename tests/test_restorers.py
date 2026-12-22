"""Restauradores y ciclo completo con moto: EC2, RDS, DynamoDB (reales de moto) y ElastiCache (Stubber)."""
import sys
import types
from datetime import timedelta

import pytest
from conftest import ACCOUNT, NOW, make_config

from aws_restore_tester.models import FAIL, OK, PLAN, WARN
from aws_restore_tester.restorers.base import RunInfo
from aws_restore_tester.runner import probar_recurso


def go(world, resources, apply=True, objectives=None, **top):
    cfg = make_config(resources, objectives, **top)
    acct = cfg.accounts[0]
    acct.network.subnet_id, acct.network.security_group_ids = world.subnet, [world.sg]
    ctx = world.ctx(apply)
    run = RunInfo("rt-20261201120000-ab12", cfg.ttl_hours, ctx.now())
    return [probar_recurso(ctx, cfg, acct, r, run) for r in acct.resources], ctx


# ---------------------------------------------------------------- EC2
def test_ec2_plan_no_crea_nada(world):
    iid = world.add_instance()
    world.add_ami(iid, "bkp-1")
    antes = world.instance_states()
    [r], ctx = go(world, [{"type": "ec2", "id": iid}], apply=False)
    assert r.verdict == PLAN and r.point["source"] == "native" and r.est_cost_usd > 0
    assert world.instance_states() == antes
    assert ctx.audit.count("write") == 0 and ctx.audit.count("blocked") == 0


def test_ec2_ciclo_completo_ok_y_limpia(world):
    iid = world.add_instance()
    world.add_ami(iid, "bkp-1")
    [r], ctx = go(world, [{"type": "ec2", "id": iid}])
    assert r.verdict == OK, (r.error, r.checks, r.notes)
    assert [c.name for c in r.checks] == ["estado running", "status check de instancia",
                                          "status check de sistema", "sin IP publica"]
    assert r.cleanup_confirmed is True and r.rto_seconds is not None and r.rpo_seconds > 0
    estados = world.instance_states()
    assert estados[r.restored_id] == "terminated" and estados[iid] == "running"
    assert ctx.audit.ops("write")[0] == "ec2.run_instances" and "ec2.terminate_instances" in ctx.audit.ops("write")


def test_ec2_elige_el_punto_mas_reciente(world):
    iid = world.add_instance()
    viejo = world.add_ami(iid, "bkp-viejo")
    nuevo = world.add_ami(iid, "bkp-nuevo")
    # envejecemos el primero cambiando su fecha de creacion en el backend de moto
    from moto.ec2.models import ec2_backends
    img = ec2_backends[ACCOUNT]["us-east-1"].amis[viejo]
    img.creation_date = NOW - timedelta(days=10)
    [r], _ = go(world, [{"type": "ec2", "id": iid}], apply=False)
    assert r.point, r.error
    assert r.point["id"] == nuevo and r.point["candidatos"] == 2


def test_ec2_la_copia_nace_etiquetada_en_la_red_de_pruebas(world):
    iid = world.add_instance()
    world.add_ami(iid, "bkp-1")
    cfg = make_config([{"type": "ec2", "id": iid}])
    cfg.accounts[0].network.subnet_id, cfg.accounts[0].network.security_group_ids = world.subnet, [world.sg]
    ctx = world.ctx(True)
    run = RunInfo("rt-20261201120000-ab12", 6, ctx.now())
    from aws_restore_tester.restorers import RESTORERS
    rs = RESTORERS["ec2"]
    pts = rs.find_points(ctx, cfg.accounts[0], cfg.accounts[0].resources[0])
    restored = rs.restore_native(ctx, cfg.accounts[0], cfg.accounts[0].resources[0], pts[0], run)
    tags = rs.get_tags(ctx, restored)
    assert tags["restore-test"] == "true" and tags["restore-test-run"] == run.run_id
    assert tags["Name"].startswith("rtest-") and tags["restore-test-ttl"].endswith("Z")
    d = world.ec2.describe_instances(InstanceIds=[restored.ident])["Reservations"][0]["Instances"][0]
    assert d["SubnetId"] == world.subnet and not d.get("PublicIpAddress")
    assert d["MetadataOptions"]["HttpTokens"] == "required"
    rs.delete(ctx, restored)


def test_ec2_sin_amis_falla_con_motivo(world):
    iid = world.add_instance()
    [r], _ = go(world, [{"type": "ec2", "id": iid}])
    assert r.verdict == FAIL and "sin puntos" in r.error and r.cleanup_confirmed is None


# ---------------------------------------------------------------- RDS
def test_rds_ciclo_completo(world):
    world.add_rds()
    [r], ctx = go(world, [{"type": "rds", "id": "acme-db"}])
    assert r.verdict == OK, (r.error, r.checks)
    assert {c.name for c in r.checks} == {"instancia available", "sin acceso publico"}
    assert world.rds_ids() == ["acme-db"] and r.cleanup_confirmed is True
    assert "rds.delete_db_instance" in ctx.audit.ops("write")


def test_rds_plan(world):
    world.add_rds()
    [r], ctx = go(world, [{"type": "rds", "id": "acme-db"}], apply=False)
    assert r.verdict == PLAN and r.point["id"] == "snap-1" and world.rds_ids() == ["acme-db"]
    assert ctx.audit.count("write") == 0


@pytest.fixture
def modulo_callback(monkeypatch):
    m = types.ModuleType("validaciones_acme")
    m.ok = lambda host, port: True
    m.mal = lambda host, port: "la tabla customers esta vacia"
    def boom(host, port):
        raise RuntimeError("sin conexion")
    m.boom = boom
    monkeypatch.setitem(sys.modules, "validaciones_acme", m)


@pytest.mark.parametrize("fn,esperado,texto", [("ok", OK, "ok"), ("mal", FAIL, "customers"), ("boom", FAIL, "RuntimeError")])
def test_rds_callback_de_validacion(world, modulo_callback, fn, esperado, texto):
    world.add_rds()
    [r], _ = go(world, [{"type": "rds", "id": "acme-db", "validation_callback": f"validaciones_acme:{fn}"}])
    cb = next(c for c in r.checks if "callback" in c.name)
    assert r.verdict == esperado and texto in cb.detail
    assert r.cleanup_confirmed is True and world.rds_ids() == ["acme-db"]   # limpia aunque falle la validacion


def test_rds_callback_mal_formado_falla_y_limpia(world):
    world.add_rds()
    [r], _ = go(world, [{"type": "rds", "id": "acme-db", "validation_callback": "sin-dos-puntos"}])
    assert r.verdict == FAIL and "modulo:funcion" in r.checks[-1].detail
    assert world.rds_ids() == ["acme-db"]


# ---------------------------------------------------------------- DynamoDB
def test_dynamodb_ciclo_completo(world):
    world.add_table()
    [r], ctx = go(world, [{"type": "dynamodb", "id": "orders"}])
    assert r.verdict == OK, (r.error, r.checks)
    assert "origen=10 restaurada=10" in r.checks[1].detail
    assert world.tables() == ["orders"] and r.cleanup_confirmed is True
    assert ctx.audit.ops("write")[:2] == ["dynamodb.restore_table_from_backup", "dynamodb.tag_resource"]


def test_dynamodb_dentro_de_la_tolerancia(world):
    world.add_table(items=100)
    world.put_items("orders", range(100, 103))       # +3 % en el origen despues del backup
    [r], _ = go(world, [{"type": "dynamodb", "id": "orders", "count_tolerance_pct": 5}])
    assert r.verdict == OK


def test_dynamodb_fuera_de_la_tolerancia_falla_y_limpia(world):
    world.add_table(items=10)
    world.put_items("orders", range(10, 30))         # el origen triplico: la restauracion esta muy atras
    [r], _ = go(world, [{"type": "dynamodb", "id": "orders"}])
    assert r.verdict == FAIL and "diferencia=" in r.checks[1].detail
    assert world.tables() == ["orders"] and r.cleanup_confirmed is True


def test_dynamodb_conteo_exacto_por_scan(world):
    world.add_table(items=7)
    [r], ctx = go(world, [{"type": "dynamodb", "id": "orders", "count_method": "scan"}])
    assert r.verdict == OK and "metodo scan" in r.checks[1].detail
    assert "dynamodb.scan" not in ctx.audit.ops("write")


def test_dynamodb_origen_vacio_y_copia_vacia_es_ok(world):
    world.add_table(items=0)
    [r], _ = go(world, [{"type": "dynamodb", "id": "orders"}])
    assert r.verdict == OK


# ---------------------------------------------------------------- ElastiCache (Stubber)
def _snap_response(name="acme-sessions-snap", created=None):
    return {"Snapshots": [{"SnapshotName": name, "ReplicationGroupId": "acme-sessions", "SnapshotStatus": "available",
                           "CacheNodeType": "cache.t3.micro",
                           "NodeSnapshots": [{"SnapshotCreateTime": created or NOW - timedelta(hours=3)}]}]}


def test_elasticache_plan(world):
    world.cache_stub.add_response("describe_snapshots", _snap_response())
    [r], ctx = go(world, [{"type": "elasticache", "id": "acme-sessions"}], apply=False)
    assert r.verdict == PLAN and r.point["id"] == "acme-sessions-snap"
    assert ctx.audit.count("write") == 0


def test_elasticache_ciclo_completo(world):
    grp = {"ReplicationGroupId": "x", "Status": "available", "MemberClusters": ["x-001"], "ARN": "arn:aws:elasticache:us-east-1:123456789012:replicationgroup:x"}
    st = world.cache_stub
    st.add_response("describe_snapshots", _snap_response())
    st.add_response("create_replication_group", {"ReplicationGroup": grp})
    st.add_response("describe_replication_groups", {"ReplicationGroups": [grp]})
    st.add_response("describe_replication_groups", {"ReplicationGroups": [grp]})
    st.add_response("list_tags_for_resource", {"TagList": [
        {"Key": "restore-test", "Value": "true"}, {"Key": "restore-test-run", "Value": "rt-20261201120000-ab12"}]})
    st.add_response("delete_replication_group", {"ReplicationGroup": grp})
    st.add_client_error("describe_replication_groups", "ReplicationGroupNotFoundFault")
    [r], ctx = go(world, [{"type": "elasticache", "id": "acme-sessions"}])
    assert r.verdict == OK, (r.error, r.checks)
    assert r.cleanup_confirmed is True and ctx.audit.ops("write") == [
        "elasticache.create_replication_group", "elasticache.delete_replication_group"]
    st.assert_no_pending_responses()


def test_elasticache_no_borra_si_la_etiqueta_no_es_de_esta_corrida(world):
    grp = {"ReplicationGroupId": "x", "Status": "available", "MemberClusters": ["x-001"], "ARN": "arn:aws:elasticache:us-east-1:123456789012:replicationgroup:x"}
    st = world.cache_stub
    st.add_response("describe_snapshots", _snap_response())
    st.add_response("create_replication_group", {"ReplicationGroup": grp})
    st.add_response("describe_replication_groups", {"ReplicationGroups": [grp]})
    st.add_response("describe_replication_groups", {"ReplicationGroups": [grp]})
    st.add_response("list_tags_for_resource", {"TagList": [{"Key": "restore-test", "Value": "true"},
                                                           {"Key": "restore-test-run", "Value": "rt-OTRA-CORRIDA"}]})
    [r], ctx = go(world, [{"type": "elasticache", "id": "acme-sessions"}])
    assert r.cleanup_confirmed is False and "NO lleva" in r.cleanup_detail
    assert "elasticache.delete_replication_group" not in ctx.audit.ops("write")
    assert r.verdict == WARN
