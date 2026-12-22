from aws_restore_tester.cost import estimate
from aws_restore_tester.models import fmt_duration


def test_costos_positivos_y_ordenados():
    assert estimate("ec2", 8, 1) > 0
    assert estimate("rds", 100, 2) > estimate("rds", 100, 1)
    assert estimate("dynamodb", 10, 1) > estimate("dynamodb", 1, 1)
    assert estimate("elasticache", None, 1) > 0
    assert estimate("otro", 1, 1) == 0


def test_tarifas_sobreescribibles():
    assert estimate("ec2", 0.0001, 10, {"ec2_hour": 1.0, "ebs_gb_month": 0}) == 10.0


def test_fmt_duration():
    assert fmt_duration(None) == "n/d"
    assert fmt_duration(45) == "45 s"
    assert fmt_duration(125) == "2 min 5 s"
    assert fmt_duration(3 * 3600 + 120) == "3 h 2 min"
