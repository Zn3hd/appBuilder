"""Validated execution deadlines shared by provider adapters."""
import math
import os


def positive_seconds(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, str(default)))
    except ValueError as error:
        raise ValueError(f"{name} must be a finite positive number.") from error
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite positive number.")
    return value


def model_timeout() -> float:
    return positive_seconds("AI_WORKBENCH_TIMEOUT_SECONDS", 300)
