import copy
from pathlib import Path

import pytest

from aws_restore_tester.config import ConfigError, build_config, load_config

BASE = {"accounts": [{
    "name": "acme-prod", "account_id": "123456789012",
    "network": {"subnet_id": "subnet-0acme0000", "security_group_ids": ["sg-0acme0000"],
                "db_subnet_group": "acme-rt", "cache_subnet_group": "acme-rt"},
    "resources": [{"type": "ec2", "id": "i-0123456789abcdef0"}]}]}


def cfg(**mut):
    raw = copy.deepcopy(BASE)
    for k, v in mut.items():
        raw["accounts"][0][k] = v
    return raw


def test_config_valida_con_valores_por_omision():
    c = build_config(copy.deepcopy(BASE))
    a = c.accounts[0]
    assert (a.objectives.rto_minutes, a.objectives.rpo_hours, c.ttl_hours) == (60, 24, 6)
    assert a.resources[0].source == "auto"


def test_sin_cuentas():
    with pytest.raises(ConfigError, match="al menos una cuenta"):
        build_config({"accounts": []})


@pytest.mark.parametrize("bad", ["1234", "12345678901a", "1234567890123"])
def test_account_id_invalido(bad):
    with pytest.raises(ConfigError, match="12 digitos"):
        build_config(cfg(account_id=bad))


def test_nunca_prueba_todo_por_omision():
    with pytest.raises(ConfigError, match="resources"):
        build_config(cfg(resources=[]))


def test_tipo_y_source_invalidos():
    with pytest.raises(ConfigError, match="type"):
        build_config(cfg(resources=[{"type": "s3", "id": "x"}]))
    with pytest.raises(ConfigError, match="source"):
        build_config(cfg(resources=[{"type": "ec2", "id": "x", "source": "magia"}]))
    with pytest.raises(ConfigError, match="count_method"):
        build_config(cfg(resources=[{"type": "dynamodb", "id": "x", "count_method": "otro"}]))


@pytest.mark.parametrize("rtype,campo", [("ec2", "subnet_id"), ("rds", "db_subnet_group"),
                                         ("elasticache", "cache_subnet_group")])
def test_exige_red_de_pruebas(rtype, campo):
    raw = cfg(resources=[{"type": rtype, "id": "x"}])
    raw["accounts"][0]["network"][campo] = ""
    with pytest.raises(ConfigError, match=campo):
        build_config(raw)


def test_dynamodb_no_necesita_red():
    c = build_config(cfg(resources=[{"type": "dynamodb", "id": "orders"}], network={}))
    assert c.accounts[0].resources[0].count_tolerance_pct == 5.0


def test_objetivos_y_ttl_positivos():
    with pytest.raises(ConfigError, match="RTO/RPO"):
        build_config(cfg(objectives={"rto_minutes": 0, "rpo_hours": 24}))
    raw = copy.deepcopy(BASE)
    raw["ttl_hours"] = 0
    with pytest.raises(ConfigError, match="ttl_hours"):
        build_config(raw)


def test_nombres_de_cuenta_unicos():
    raw = copy.deepcopy(BASE)
    raw["accounts"].append(copy.deepcopy(raw["accounts"][0]))
    with pytest.raises(ConfigError, match="unicos"):
        build_config(raw)


def test_load_config_errores(tmp_path):
    with pytest.raises(ConfigError, match="no existe"):
        load_config(tmp_path / "nada.yaml")
    p = tmp_path / "mal.yaml"
    p.write_text("a: [1, 2", encoding="utf-8")
    with pytest.raises(ConfigError, match="YAML"):
        load_config(p)


def test_la_config_de_ejemplo_es_valida():
    c = load_config(Path(__file__).resolve().parent.parent / "config.example.yaml")
    assert {r.type for a in c.accounts for r in a.resources} == {"ec2", "rds", "dynamodb", "elasticache"}
    assert len(c.accounts) == 2 and c.accounts[1].role_arn
