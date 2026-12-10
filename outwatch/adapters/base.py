"""Network adapter protocol and shared parse result container."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from outwatch.normalize import Outage


@dataclass(frozen=True)
class ParseResult:
    """Normalised outages plus raw and dropped record counts for a collect cycle."""

    outages: list[Outage]
    raw_count: int
    dropped_count: int


class NetworkAdapter(Protocol):
    """Protocol implemented by every distribution-network adapter."""

    network_id: str
    network_name: str
    source_url: str
    fixture_filename: str

    def fetch(self) -> tuple[bytes, Any]:
        """Fetch raw bytes and decoded JSON payload from the upstream endpoint."""

    def parse(
        self, payload: Any, now: datetime | None = None
    ) -> list[Outage]:
        """Parse and filter a decoded JSON payload into normalised Outage records."""

    def parse_with_stats(
        self, payload: Any, now: datetime | None = None
    ) -> ParseResult:
        """Parse a decoded JSON payload and return records plus drop counts."""

    def history_samples(self, payload: Any) -> list[dict[str, Any]]:
        """Return completed-outage history samples; no history by default."""
        return []
