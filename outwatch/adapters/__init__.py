"""Adapter registry for collected Australian distribution networks."""

from __future__ import annotations

from outwatch.adapters.ausnet import AusNetAdapter
from outwatch.adapters.base import NetworkAdapter, ParseResult
from outwatch.adapters.westernpower import WesternPowerAdapter

__all__ = [
    "AusNetAdapter",
    "NetworkAdapter",
    "ParseResult",
    "WesternPowerAdapter",
    "default_adapters",
]


def default_adapters() -> list[NetworkAdapter]:
    """Return the active adapters in collection order."""
    return [AusNetAdapter(), WesternPowerAdapter()]
