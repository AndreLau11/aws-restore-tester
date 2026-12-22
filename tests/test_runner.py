"""Ciclo del runner: objetivos RTO/RPO, limpieza siempre, AWS Backup, multi-cuenta y barrido de huerfanos."""
from datetime import timedelta

import pytest
from conftest import ACCOUNT, NOW, make_config
from test_restorers import go

from aws_restore_tester.config import build_config
from aws_restore_tester.models import FAIL, OK, WARN, Restored
from aws_restore_tester.restorers import RESTORERS
from aws_restore_tester.restorers.base import RunInfo
from aws_restore_tester.runner import run_all, safe_cleanup, sweep_orphans

RUN = "rt-20261201120000-ab12"


# ---------------------------------------------------------------- objetivos
def test_rpo_por_encima_del_objetivo_es_advertencia(world):
    world.add_table()
    [r], _ = go(world, [{"type": "dynamodb", "id": "orders"}], objectives={"rto_minutes": 60, "rpo_hours": 0.001})
    assert r.verdict == WARN and "RPO por encima del objetivo" in r.notes and r.cleanup_confirmed is True


def test_rto_por_encima_del_objetivo_es_advertencia(slow_world):
    slow_world.add_table()
    [r], _ = go(slow_world, [{"type": "dynamodb", "id": "orders"}], objectives={"rto_minutes": 1, "rpo_hours": 24})
    assert r.verdict == WARN and "RTO por encima del objetivo" in r.notes and r.rto_seconds > 60


def test_objetivos_por_recurso_pisan_los_de_la_cuenta(world):
    world.add_table()
    [r], _ = go(world, [{"type": "dynamodb", "id": "orders", "rpo_hours": 0.0001, "rto_minutes": 5}])
    assert r.rto_target_seconds == 300 and r.rpo_target_seconds == pytest.approx(0.36)
    assert r.verdict == WARN


# ---------------------------------------------------------------- limpieza siempre
def test_si_la_validacion_explota_igual_se_limpia(world, monkeypatch):
    iid = world.add_instance()
    world.add_ami(iid, "bkp-1")

    def boom(*a, **k):
        raise RuntimeError("fallo inesperado")
    monkeypatch.setattr(RESTORERS["ec2"], "validate", boom)
    [r], _ = go(world, [{"type": "ec2", "id": iid}])
    assert r.verdict == FAIL and "fallo inesperado" in r.error
    assert r.cleanup_confirmed is True and world.instance_states()[r.restored_id] == "terminated"


def test_si_la_espera_agota_el_tiempo_igual_se_limpia(world, monkeypatch):
    world.add_rds()

    def nunca(*a, **k):
        from aws_restore_tester.restorers.base import RestoreError
        raise RestoreError("tiempo agotado esperando: available")
    monkeypatch.setattr(RESTORERS["rds"], "wait_ready", nunca)
    [r], _ = go(world, [{"type": "rds", "id": "acme-db"}])
    assert r.verdict == FAIL and "tiempo agotado" in r.error
    assert world.rds_ids() == ["acme-db"] and r.cleanup_confirmed is True


def test_limpieza_no_confirmada_si_sigue_existiendo(world, monkeypatch):
    world.add_table()
    monkeypatch.setattr(RESTORERS["dynamodb"], "delete", lambda ctx, restored: None)   # el borrado "no hace nada"
    [r], _ = go(world, [{"type": "dynamodb", "id": "orders"}])
    assert r.cleanup_confirmed is False and "sigue existiendo" in r.cleanup_detail
    assert r.verdict == WARN and "limpieza no confirmada" in r.notes


def test_fallo_al_borrar_se_reporta_sin_romper(world, monkeypatch):
    world.add_table()

    def mal(ctx, restored):
        raise RuntimeError("AccessDenied")
    monkeypatch.setattr(RESTORERS["dynamodb"], "delete", mal)
    [r], _ = go(world, [{"type": "dynamodb", "id": "orders"}])
    assert r.cleanup_confirmed is False and "AccessDenied" in r.cleanup_detail


# ---------------------------------------------------------------- proteccion: solo lo propio
def _ec2_prueba(world, run_id):
    iid = world.add_instance()
    world.add_ami(iid, "bkp-1")
    cfg = make_config([{"type": "ec2", "id": iid}])
    acct = cfg.accounts[0]
    acct.network.subnet_id, acct.network.security_group_ids = world.subnet, [world.sg]
    ctx = world.ctx(True)
    rs = RESTORERS["ec2"]
    pts = rs.find_points(ctx, acct, acct.resources[0])
    return iid, ctx, rs.restore_native(ctx, acct, acct.resources[0], pts[0], RunInfo(run_id, 6, ctx.now()))


def test_no_borra_recursos_de_otra_corrida(world):
    _, ctx, restored = _ec2_prueba(world, "rt-20261201120000-aaaa")
    ok, detalle = safe_cleanup(ctx, RESTORERS["ec2"], restored, RunInfo("rt-20261201120000-bbbb", 6, ctx.now()), 10, 1)
    assert ok is False and "NO lleva" in detalle
    assert world.instance_states()[restored.ident] == "running"
    assert "ec2.terminate_instances" not in ctx.audit.ops("write")


def test_no_borra_un_recurso_sin_etiqueta(world):
    iid = world.add_instance("web-prod-01")
    ctx = world.ctx(True)
    ok, detalle = safe_cleanup(ctx, RESTORERS["ec2"], Restored("ec2", iid), RunInfo(RUN, 6, ctx.now()), 10, 1)
    assert ok is False and world.instance_states()[iid] == "running"
    assert "terminate_instances" not in " ".join(ctx.audit.ops("write"))


def test_no_borra_si_no_puede_leer_las_etiquetas(world):
    ctx = world.ctx(True)
    ok, detalle = safe_cleanup(ctx, RESTORERS["ec2"], Restored("ec2", "i-noexiste"), RunInfo(RUN, 6, ctx.now()), 10, 1)
    assert ok is False and "no se borro nada" in detalle


# ---------------------------------------------------------------- AWS Backup (Stubber)
def _rp(arn, age_h, size=2 * 1024 ** 3):
    return {"RecoveryPointArn": arn, "CreationDate": NOW - timedelta(hours=age_h), "Status": "COMPLETED",
            "BackupVaultName": "Default", "BackupSizeBytes": size}


TABLE_ARN = f"arn:aws:dynamodb:us-east-1:{ACCOUNT}:table/orders"
RP_NEW = f"arn:aws:backup:us-east-1:{ACCOUNT}:recovery-point:rp-nuevo"


def _backup_ok(world, created_table="rtest-restaurada", final_status="COMPLETED"):
    st = world.backup_stub
    st.add_response("list_recovery_points_by_resource", {"RecoveryPoints": [_rp(RP_NEW, 2)]})
    st.add_response("get_recovery_point_restore_metadata", {"RestoreMetadata": {"targetTableName": "orders-old", "x": "y"}})
    st.add_response("start_restore_job", {"RestoreJobId": "job-1"},
                    {"RecoveryPointArn": RP_NEW, "Metadata": {"targetTableName": "rtest-orders-ab12", "x": "y"},
                     "IamRoleArn": f"arn:aws:iam::{ACCOUNT}:role/AcmeBackupRestore", "ResourceType": "DynamoDB"})
    st.add_response("describe_restore_job", {"Status": "RUNNING"})
    st.add_response("describe_restore_job", {"Status": final_status, "StatusMessage": "sin permisos de KMS",
                                             "CreatedResourceArn": f"arn:aws:dynamodb:us-east-1:{ACCOUNT}:table/{created_table}"})


def test_restaura_desde_aws_backup_y_limpia(world):
    world.add_table(items=10, backup=False)
    world.add_table("rtest-restaurada", items=10, backup=False)      # lo que "crea" el restore job
    _backup_ok(world)
    [r], ctx = go(world, [{"type": "dynamodb", "id": "orders", "source": "backup"}])
    assert r.verdict == OK, (r.error, r.checks)
    assert r.point["source"] == "backup" and r.point["size_gb"] == 2.0
    assert r.cleanup_confirmed is True and world.tables() == ["orders"]
    assert ctx.audit.ops("write")[0] == "backup.start_restore_job"
    world.backup_stub.assert_no_pending_responses()


def test_auto_prefiere_el_punto_mas_reciente_entre_backup_y_nativo(world):
    world.add_table(items=3)      # backup nativo recien creado (~0 h), mas nuevo que el punto de AWS Backup (5 h)
    world.backup_stub.add_response("list_recovery_points_by_resource", {"RecoveryPoints": [_rp(RP_NEW, 5)]})
    [r], _ = go(world, [{"type": "dynamodb", "id": "orders", "source": "auto"}], apply=False)
    assert r.point["source"] == "native" and r.point["candidatos"] == 2


def test_restore_job_fallido_es_fail_y_no_deja_nada(world):
    world.add_table()
    _backup_ok(world, final_status="FAILED")
    [r], ctx = go(world, [{"type": "dynamodb", "id": "orders", "source": "backup"}])
    assert r.verdict == FAIL and "FAILED" in r.error and "KMS" in r.error
    assert r.cleanup_confirmed is None and ctx.audit.ops("write") == ["backup.start_restore_job"]


def test_restore_job_que_no_termina_avisa_del_huerfano(world):
    world.add_table()
    st = world.backup_stub
    st.add_response("list_recovery_points_by_resource", {"RecoveryPoints": [_rp(RP_NEW, 2)]})
    st.add_response("get_recovery_point_restore_metadata", {"RestoreMetadata": {"targetTableName": "orders-old"}})
    st.add_response("start_restore_job", {"RestoreJobId": "job-1"})
    for _ in range(10):
        st.add_response("describe_restore_job", {"Status": "RUNNING"})
    [r], _ = go(world, [{"type": "dynamodb", "id": "orders", "source": "backup"}], wait_timeout_minutes=0.05)
    assert r.verdict == FAIL and "no termino" in r.error and "sin etiqueta" in r.error


def test_sin_rol_de_restauracion_no_restaura(world):
    world.add_table()
    world.backup_stub.add_response("list_recovery_points_by_resource", {"RecoveryPoints": [_rp(RP_NEW, 2)]})
    cfg = make_config([{"type": "dynamodb", "id": "orders", "source": "backup"}])
    cfg.accounts[0].backup_restore_role_arn = ""
    ctx = world.ctx(True)
    from aws_restore_tester.runner import probar_recurso
    r = probar_recurso(ctx, cfg, cfg.accounts[0], cfg.accounts[0].resources[0], RunInfo(RUN, 6, ctx.now()))
    assert r.verdict == FAIL and "backup_restore_role_arn" in r.error and ctx.audit.count("write") == 0


def test_error_al_descubrir_puntos_se_reporta(world):
    world.backup_stub.add_client_error("list_recovery_points_by_resource", "AccessDeniedException")
    [r], _ = go(world, [{"type": "dynamodb", "id": "orders", "source": "backup"}])
    assert r.verdict == FAIL and "AccessDeniedException" in r.error


# ---------------------------------------------------------------- multi-cuenta
def test_un_fallo_en_una_cuenta_no_detiene_a_las_demas(world):
    world.add_table()
    raw = {"accounts": [
        {"name": "acme-a", "account_id": "111111111111", "resources": [{"type": "dynamodb", "id": "orders", "source": "native"}]},
        {"name": "acme-b", "account_id": ACCOUNT, "resources": [{"type": "dynamodb", "id": "orders", "source": "native"}]}],
        "poll_seconds": 1}
    cfg = build_config(raw)

    def factory(acct, apply):
        if acct.name == "acme-a":
            raise RuntimeError("AssumeRole denegado")
        return world.ctx(apply)

    run_id, results, ctxs = run_all(cfg, factory, True)
    assert [r.verdict for r in results] == [FAIL, OK] and "AssumeRole denegado" in results[0].error
    assert run_id.startswith("rt-") and results[1].run_id == run_id and len(ctxs) == 1


def test_filtrar_por_cuenta(world):
    world.add_table()
    cfg = make_config([{"type": "dynamodb", "id": "orders"}])
    _, results, _ = run_all(cfg, world.factory(), False, only_accounts=["otra"])
    assert results == []


# ---------------------------------------------------------------- barrido de huerfanos
@pytest.fixture
def huerfanos(world):
    """Tres copias de prueba: vencida, vigente y sin TTL; mas un servidor de produccion con nombre parecido."""
    iid = world.add_instance()
    world.add_ami(iid, "bkp-1")
    cfg = make_config([{"type": "ec2", "id": iid}])
    acct = cfg.accounts[0]
    acct.network.subnet_id, acct.network.security_group_ids = world.subnet, [world.sg]
    ctx = world.ctx(True)
    rs = RESTORERS["ec2"]
    pt = rs.find_points(ctx, acct, acct.resources[0])[0]
    made = {}
    for label, ttl in (("vencida", -1), ("vigente", 5)):
        made[label] = rs.restore_native(ctx, acct, acct.resources[0], pt, RunInfo(f"rt-20261201120000-{label[:4]}", ttl, ctx.now())).ident
    sin_ttl = rs.restore_native(ctx, acct, acct.resources[0], pt, RunInfo("rt-20261201120000-sinT", 5, ctx.now())).ident
    world.ec2.delete_tags(Resources=[sin_ttl], Tags=[{"Key": "restore-test-ttl"}])
    made["sin_ttl"] = sin_ttl
    # parecido a una copia de prueba, pero SIN la etiqueta: nunca debe tocarse
    sin_marca = world.add_instance("rtest-web-parecido-0000")
    # con la etiqueta pero sin prefijo en el nombre: tampoco
    sin_prefijo = world.add_instance("web-con-etiqueta")
    world.ec2.create_tags(Resources=[sin_prefijo], Tags=[{"Key": "restore-test", "Value": "true"},
                                                         {"Key": "restore-test-ttl", "Value": "2000-01-01T00:00:00Z"}])
    return made, sin_marca, sin_prefijo


def test_barrido_en_simulacro_solo_lista(world, huerfanos):
    made, _, _ = huerfanos
    ctx = world.ctx(False)
    rows = {r["id"]: r["action"] for r in sweep_orphans(ctx, ["ec2"])}
    assert rows[made["vencida"]] == "se_borraria" and rows[made["vigente"]] == "vigente" and rows[made["sin_ttl"]] == "omitido"
    assert world.instance_states()[made["vencida"]] == "running" and ctx.audit.count("write") == 0


def test_barrido_con_apply_borra_solo_las_vencidas_y_propias(world, huerfanos):
    made, sin_marca, sin_prefijo = huerfanos
    ctx = world.ctx(True)
    rows = {r["id"]: r for r in sweep_orphans(ctx, ["ec2"])}
    assert rows[made["vencida"]]["action"] == "borrado"
    st = world.instance_states()
    assert st[made["vencida"]] == "terminated"
    assert st[made["vigente"]] == "running" and st[made["sin_ttl"]] == "running"
    assert st[sin_marca] == "running" and st[sin_prefijo] == "running"
    assert sin_marca not in rows and sin_prefijo not in rows


def test_barrido_de_tablas(world):
    world.add_table()
    ctx = world.ctx(True)
    rs = RESTORERS["dynamodb"]
    cfg = make_config([{"type": "dynamodb", "id": "orders"}])
    acct = cfg.accounts[0]
    pt = rs.find_points(ctx, acct, acct.resources[0])[0]
    t = rs.restore_native(ctx, acct, acct.resources[0], pt, RunInfo("rt-20261201120000-old1", -2, ctx.now()))
    world.ddb.create_table(TableName="rtest-sin-marca", KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
                           AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}], BillingMode="PAY_PER_REQUEST")
    rows = sweep_orphans(ctx, ["dynamodb"])
    assert [(r["id"], r["action"]) for r in rows] == [(t.ident, "borrado")]
    assert sorted(world.tables()) == ["orders", "rtest-sin-marca"]


def test_barrido_de_rds(world):
    world.add_rds()
    ctx = world.ctx(True)
    rs = RESTORERS["rds"]
    cfg = make_config([{"type": "rds", "id": "acme-db"}])
    acct = cfg.accounts[0]
    pt = rs.find_points(ctx, acct, acct.resources[0])[0]
    acct.network.security_group_ids = [world.sg]
    t = rs.restore_native(ctx, acct, acct.resources[0], pt, RunInfo("rt-20261201120000-old2", -2, ctx.now()))
    rows = sweep_orphans(ctx, ["rds"])
    assert [(r["id"], r["action"]) for r in rows] == [(t.ident, "borrado")]
    assert world.rds_ids() == ["acme-db"]


def test_barrido_reporta_errores_sin_romper(world):
    world.cache_stub.add_client_error("describe_replication_groups", "AccessDenied")
    rows = sweep_orphans(world.ctx(True), ["elasticache"])
    assert rows[0]["action"] == "error"
