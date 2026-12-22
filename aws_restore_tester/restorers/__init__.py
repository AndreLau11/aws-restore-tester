from .base import Restorer
from .dynamodb import DynamoDbRestorer
from .ec2 import Ec2Restorer
from .elasticache import ElastiCacheRestorer
from .rds import RdsRestorer

RESTORERS: dict[str, Restorer] = {
    "ec2": Ec2Restorer(), "rds": RdsRestorer(), "dynamodb": DynamoDbRestorer(), "elasticache": ElastiCacheRestorer(),
}

__all__ = ["RESTORERS", "Restorer"]
