# app/strategies/__init__.py
from .ema_reentry import EmaReentryStrategy

REGISTRY = {
    EmaReentryStrategy.name: EmaReentryStrategy,
}

def get_strategy(name: str):
    return REGISTRY.get(name)
