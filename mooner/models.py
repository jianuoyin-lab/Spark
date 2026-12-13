"""Data types for the standalone Spark client."""


from dataclasses import dataclass
from enum import Enum


class SparkStatus(str, Enum):
    DISCONNECTED = "disconnected"
    LOGIN_REQUIRED = "login_required"
    READY = "ready"
    VALIDATING = "validating"
    RUNNING = "running"
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"
    RATE_LIMITED = "rate_limited"


@dataclass(slots=True)
class SparkContact:
    conversation_key: str
    display_name: str
    route: str = ""
    avatar_url: str = ""
    streak_days: int = 0
    selected: bool = False


@dataclass(slots=True)
class SparkMessageTemplate:
    template_id: str
    text: str
    enabled: bool = True
