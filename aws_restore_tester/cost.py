"""Estimacion de costo de una prueba. Son tarifas de lista aproximadas (us-east-1); ajustalas en `pricing`."""
from __future__ import annotations

DEFAULT_PRICING = {
    "ec2_hour": 0.0104,            # t3.micro
    "rds_hour": 0.017,             # db.t3.micro
    "rds_gb_month": 0.115,         # gp2/gp3 aprox.
    "dynamodb_restore_gb": 0.15,   # restauracion desde backup, por GB
    "dynamodb_gb_month": 0.25,
    "elasticache_hour": 0.017,     # cache.t3.micro
    "ebs_gb_month": 0.08,
}
HOURS_PER_MONTH = 730


def estimate(rtype: str, size_gb: float | None, hours: float, pricing: dict[str, float] | None = None) -> float:
    """Costo aproximado en USD de mantener la copia de prueba `hours` horas."""
    p = {**DEFAULT_PRICING, **(pricing or {})}
    gb = size_gb or 8.0
    month_frac = hours / HOURS_PER_MONTH
    if rtype == "ec2":
        c = p["ec2_hour"] * hours + gb * p["ebs_gb_month"] * month_frac
    elif rtype == "rds":
        c = p["rds_hour"] * hours + gb * p["rds_gb_month"] * month_frac
    elif rtype == "dynamodb":
        c = gb * p["dynamodb_restore_gb"] + gb * p["dynamodb_gb_month"] * month_frac
    elif rtype == "elasticache":
        c = p["elasticache_hour"] * hours
    else:
        c = 0.0
    return round(c, 4)
