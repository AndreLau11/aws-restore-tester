"""Evidencia (MD/JSON/manifiesto/acta), CLI y asuncion de rol."""
import json
from pathlib import Path

import boto3
import pytest
import yaml
from conftest import ACCOUNT, NOW, make_config
from moto import mock_aws
from test_restorers import go

from aws_restore_tester import cli
from aws_restore_tester.config import AccountConfig
from aws_restore_tester.context import build_context
from aws_restore_tester.evidence import (
    build_acta,
    quarter_of,
    render_markdown,
    render_summary,
    sha256_file,
    verify_manifest,
    write_evidence,
)
from aws_restore_tester.models import OK


@pytest.fixture
def resultados(world):
    world.add_table(items=10)
    world.add_rds()
    res, ctx = go(world, [{"type": "dynamodb", "id": "orders"}, {"type": "rds", "id": "acme-db"}])
    return res


# ---------------------------------------------------------------- evidencia
def test_reporte_md_trae_lo_exigido(resultados):
    md = render_markdown(resultados[0], "Auditoria de escrituras: 4 write, 0 blocked.")
    for esperado in ("✅", "A.8.13", "A.5.30", "RPO (antiguedad del punto)", "RTO (restaurar y quedar validado)",
                     "conteo de items vs origen", "eliminado y confirmado", "restore-test-run=", "Auditoria de escrituras"):
        assert esperado in md, esperado


def test_se_escribe_md_json_resumen_y_manifiesto(resultados, tmp_path):
    d = write_evidence(tmp_path, "rt-20261201120000-ab12", resultados, "audit")
    nombres = {p.name for p in d.iterdir()}
    assert {"resumen.md", "manifest.json"} <= nombres and len([n for n in nombres if n.endswith(".json")]) == 3
    js = json.loads(next(d.glob("*dynamodb*.json")).read_text(encoding="utf-8"))
    assert js["verdict"] == OK and js["cleanup_confirmed"] is True and js["rto_seconds"] is not None
    m = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    assert m["algorithm"] == "SHA-256" and set(m["files"]) == nombres - {"manifest.json"}
    assert m["files"]["resumen.md"] == sha256_file(d / "resumen.md") and len(m["files"]["resumen.md"]) == 64
    assert verify_manifest(d) == []


def test_el_manifiesto_detecta_manipulacion(resultados, tmp_path):
    d = write_evidence(tmp_path, "rt-x-1", resultados)
    f = next(d.glob("*dynamodb*.md"))
    f.write_text(f.read_text(encoding="utf-8").replace("✅", "❌"), encoding="utf-8")
    (d / "intruso.md").write_text("extra", encoding="utf-8")
    (d / "resumen.md").unlink()
    problemas = " | ".join(verify_manifest(d))
    assert "no coincide" in problemas and "intruso.md" in problemas and "falta resumen.md" in problemas
    assert verify_manifest(tmp_path / "no-hay") == ["falta manifest.json"]


def test_resumen_con_veredictos(resultados):
    s = render_summary("rt-x", resultados)
    assert "✅ 2" in s and "dynamodb" in s and "rds" in s


def test_acta_trimestral(resultados, tmp_path):
    write_evidence(tmp_path, "rt-x-1", resultados)
    q = quarter_of(NOW)
    acta = build_acta(tmp_path, q)
    assert f"Acta trimestral de pruebas de restauracion - {q}" in acta and "Pruebas: 2" in acta
    assert "Ninguna: todas las pruebas del trimestre cumplieron" in acta and "A.8.13" in acta
    assert "Pruebas: 0" in build_acta(tmp_path, "1999-Q1")


def test_acta_lista_acciones_para_lo_que_fallo(world, tmp_path):
    world.add_table(items=10)
    world.put_items("orders", range(10, 40))
    res, _ = go(world, [{"type": "dynamodb", "id": "orders"}])
    write_evidence(tmp_path, "rt-x-2", res)
    acta = build_acta(tmp_path, quarter_of(NOW))
    assert "❌" in acta and "`orders`" in acta and "exito pleno 0%" in acta


def test_acta_ignora_simulacros(world, tmp_path):
    world.add_table()
    res, _ = go(world, [{"type": "dynamodb", "id": "orders"}], apply=False)
    write_evidence(tmp_path, "rt-x-3", res)
    assert "Pruebas: 0" in build_acta(tmp_path, quarter_of(NOW))


def test_acta_trimestre_invalido(tmp_path):
    with pytest.raises(ValueError, match="AAAA-Qn"):
        build_acta(tmp_path, "2026-T4")


# ---------------------------------------------------------------- CLI
@pytest.fixture
def cfg_file(tmp_path, world):
    raw = {"output_dir": str(tmp_path / "ev"), "poll_seconds": 1,
           "accounts": [{"name": "acme-prod", "account_id": ACCOUNT, "network": {},
                         "resources": [{"type": "dynamodb", "id": "orders", "source": "native"}]}]}
    p = tmp_path / "config.yaml"
    p.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return p


def test_cli_sin_apply_es_simulacro_y_no_escribe(world, cfg_file, tmp_path, capsys):
    world.add_table()
    held = []
    code = cli.main(["run", "--config", str(cfg_file)], context_factory=world.factory(held))
    out = capsys.readouterr().out
    assert code == 0 and "SIMULACRO" in out and "🔵 1" in out
    assert world.tables() == ["orders"] and held[0].audit.count("write") == 0
    assert (tmp_path / "ev").is_dir()      # la evidencia del plan tambien queda


def test_cli_apply_crea_limpia_y_deja_evidencia(world, cfg_file, tmp_path, capsys):
    world.add_table()
    code = cli.main(["run", "--config", str(cfg_file), "--apply"], context_factory=world.factory())
    out = capsys.readouterr().out
    assert code == 0 and "APLICADO" in out and "Evidencia:" in out
    assert world.tables() == ["orders"]
    run_dir = next((tmp_path / "ev").iterdir())
    assert cli.main(["verify-manifest", str(run_dir)]) == 0
    assert "Integridad OK" in capsys.readouterr().out


def test_cli_codigos_de_salida(world, cfg_file, capsys):
    # sin backup -> FAIL -> 1
    assert cli.main(["run", "--config", str(cfg_file), "--apply", "--no-files"], context_factory=world.factory()) == 1
    # RPO imposible -> WARN -> 2
    world.add_table()
    raw = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    raw["accounts"][0]["objectives"] = {"rto_minutes": 60, "rpo_hours": 0.0001}
    cfg_file.write_text(yaml.safe_dump(raw), encoding="utf-8")
    assert cli.main(["run", "--config", str(cfg_file), "--apply", "--no-files"], context_factory=world.factory()) == 2


def test_cli_config_invalida_da_3(tmp_path, capsys):
    p = tmp_path / "c.yaml"
    p.write_text("accounts: []", encoding="utf-8")
    assert cli.main(["run", "--config", str(p)]) == 3
    assert "error de configuracion" in capsys.readouterr().err
    assert cli.main(["run", "--config", str(tmp_path / "no.yaml")]) == 3


def test_cli_verify_manifest_detecta_cambios(resultados, tmp_path, capsys):
    d = write_evidence(tmp_path, "rt-x-9", resultados)
    next(d.glob("*.md")).write_text("alterado", encoding="utf-8")
    assert cli.main(["verify-manifest", str(d)]) == 1


def test_cli_acta(resultados, tmp_path, capsys):
    write_evidence(tmp_path, "rt-x-8", resultados)
    q = quarter_of(NOW)
    assert cli.main(["acta", "--dir", str(tmp_path), "--quarter", q, "--write"]) == 0
    assert (tmp_path / f"acta-{q}.md").is_file()
    assert cli.main(["acta", "--dir", str(tmp_path), "--quarter", "mal"]) == 3
    assert cli.main(["acta"]) == 3


def test_cli_sweep_simulacro(world, cfg_file, capsys):
    world.add_table()
    assert cli.main(["sweep", "--config", str(cfg_file)], context_factory=world.factory()) == 0
    assert capsys.readouterr().out.startswith("[]")


def test_cli_errores_de_aws_dan_1(world, cfg_file, capsys):
    from botocore.exceptions import ClientError

    def mala(acct, apply):
        raise ClientError({"Error": {"Code": "ExpiredToken", "Message": "x"}}, "AssumeRole")
    # run_all atrapa el fallo de la cuenta y lo vuelve un resultado FAIL (exit 1)
    assert cli.main(["run", "--config", str(cfg_file), "--no-files"], context_factory=mala) == 1


def test_cli_version(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--version"])
    assert e.value.code == 0 and "0.1.0" in capsys.readouterr().out


# ---------------------------------------------------------------- multi-cuenta (assume-role)
def test_build_context_asume_rol_con_credenciales_temporales():
    with mock_aws():
        acct = AccountConfig(name="acme-staging", account_id=ACCOUNT, region="us-east-1",
                             role_arn=f"arn:aws:iam::{ACCOUNT}:role/AcmeRestoreTesterRole", external_id="ejemplo")
        ctx = build_context(acct, apply=False)
        assert ctx.client("dynamodb").list_tables()["TableNames"] == []
        assert ctx.audit.count("read") == 1 and ctx.account_id == ACCOUNT


def test_build_context_sin_rol_no_llama_a_sts():
    llamadas = []

    class Sesion:
        def __init__(self, **kw):
            llamadas.append(("session", kw))

        def client(self, name, **kw):
            llamadas.append(("client", name))
            return boto3.client(name, region_name="us-east-1")
    ctx = build_context(AccountConfig(name="a", account_id=ACCOUNT, profile="perfil-de-prueba"), False, Sesion)
    with mock_aws():
        ctx.client("ec2")
    assert ("client", "sts") not in llamadas and llamadas[0][1]["profile_name"] == "perfil-de-prueba"


def test_ejemplo_de_config_yaml_existe():
    assert Path(__file__).resolve().parent.parent.joinpath("config.example.yaml").is_file()
    assert make_config() is not None
