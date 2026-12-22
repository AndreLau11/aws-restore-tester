"""La policy IAM y la plantilla CloudFormation cubren exactamente lo que la herramienta escribe, y nada mas amplio."""
import json
from pathlib import Path

import yaml

from aws_restore_tester.guard import ALLOWED_WRITES

DEPLOY = Path(__file__).resolve().parent.parent / "deploy"


def _policy():
    return json.loads((DEPLOY / "iam-policy.json").read_text(encoding="utf-8"))


def _actions(statements, effect="Allow"):
    out = set()
    for s in statements:
        if s["Effect"] == effect:
            acts = s["Action"] if isinstance(s["Action"], list) else [s["Action"]]
            out |= {a.lower() for a in acts}
    return out


def _cfn():
    class Loader(yaml.SafeLoader):
        pass

    def any_tag(loader, suffix, node):
        if isinstance(node, yaml.ScalarNode):
            return {suffix: loader.construct_scalar(node)}
        if isinstance(node, yaml.SequenceNode):
            return {suffix: loader.construct_sequence(node, deep=True)}
        return {suffix: loader.construct_mapping(node, deep=True)}
    Loader.add_multi_constructor("!", any_tag)
    return yaml.load((DEPLOY / "cloudformation.yaml").read_text(encoding="utf-8"), Loader=Loader)


def test_la_policy_cubre_todas_las_escrituras_de_la_herramienta():
    permitidas = _actions(_policy()["Statement"])
    for service, op in ALLOWED_WRITES:
        assert f"{service}:{op.replace('_', '')}" in permitidas, (service, op)


def test_la_policy_no_da_nada_que_la_herramienta_no_use():
    escrituras = {f"{s}:{o.replace('_', '')}" for s, o in ALLOWED_WRITES}
    lecturas = {"describe", "list", "get"}
    for a in _actions(_policy()["Statement"]):
        assert a in escrituras or a.split(":")[1].startswith(tuple(lecturas)) or a == "dynamodb:scan" or a == "iam:passrole", a


def test_toda_escritura_destructiva_exige_etiqueta_o_nombre_de_prueba():
    for s in _policy()["Statement"]:
        acts = {a.lower() for a in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])}
        if s["Effect"] == "Allow" and acts & {"ec2:terminateinstances", "ec2:deletevolume"}:
            assert s["Condition"]["StringEquals"]["aws:ResourceTag/restore-test"] == "true"
        if s["Effect"] == "Allow" and acts & {"rds:deletedbinstance", "dynamodb:deletetable", "elasticache:deletereplicationgroup"}:
            assert all("rtest-*" in r for r in (s["Resource"] if isinstance(s["Resource"], list) else [s["Resource"]]))


def test_solo_las_lecturas_y_startrestorejob_usan_resource_comodin():
    for s in _policy()["Statement"]:
        res = s["Resource"] if isinstance(s["Resource"], list) else [s["Resource"]]
        if s["Effect"] == "Allow" and "*" in res:
            acts = {a.lower() for a in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])}
            assert all(a.split(":")[1].startswith(("describe", "list", "get")) or a == "backup:startrestorejob" for a in acts), acts


def test_hay_un_deny_para_lo_que_no_es_de_prueba():
    deny = [s for s in _policy()["Statement"] if s["Effect"] == "Deny"]
    assert len(deny) == 1 and "StringNotEquals" in deny[0]["Condition"]
    assert _actions(deny, "Deny") == {"ec2:terminateinstances", "ec2:deletevolume", "rds:deletedbinstance",
                                      "dynamodb:deletetable", "elasticache:deletereplicationgroup"}


def test_passrole_solo_hacia_aws_backup():
    s = next(s for s in _policy()["Statement"] if s["Action"] == "iam:PassRole")
    assert s["Condition"]["StringEquals"]["iam:PassedToService"] == "backup.amazonaws.com"


def test_la_plantilla_cloudformation_es_consistente():
    t = _cfn()
    tipos = {r["Type"] for r in t["Resources"].values()}
    assert {"AWS::IAM::Role", "AWS::EC2::VPC", "AWS::EC2::SecurityGroup", "AWS::RDS::DBSubnetGroup",
            "AWS::ElastiCache::SubnetGroup"} <= tipos
    tester = t["Resources"]["RestoreTesterRole"]["Properties"]
    assert "sts:ExternalId" in json.dumps(tester["AssumeRolePolicyDocument"])
    sids = {s["Sid"] for s in tester["Policies"][0]["PolicyDocument"]["Statement"]}
    assert sids == {s["Sid"] for s in _policy()["Statement"]} - {"ConteoExactoDynamoDBSoloSiUsasCountMethodScan"}
    # la red de pruebas no tiene entrada ni internet: ni IGW ni NAT ni rutas
    assert not tipos & {"AWS::EC2::InternetGateway", "AWS::EC2::NatGateway", "AWS::EC2::Route"}
    sg = t["Resources"]["TestSecurityGroup"]["Properties"]
    assert "SecurityGroupIngress" not in sg
    assert t["Parameters"]["ExternalId"]["NoEcho"] is True
