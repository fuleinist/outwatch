"""Registry of Australian electricity distribution networks and coverage metadata."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class NetworkInfo:
    """Static metadata describing an Australian distribution network."""

    id: str
    name: str
    states: tuple[str, ...]
    collected: bool
    default_status: str
    source_url: str
    note: str


NETWORKS: tuple[NetworkInfo, ...] = (
    NetworkInfo(
        id="ausnet",
        name="AusNet Services",
        states=("VIC",),
        collected=True,
        default_status="unavailable",
        source_url="https://outagetrackerservice.ausnetservices.com.au/api/v1/outages/combinedoutage",
        note="Public JSON feed for eastern and north-eastern Victoria.",
    ),
    NetworkInfo(
        id="westernpower",
        name="Western Power",
        states=("WA",),
        collected=True,
        default_status="unavailable",
        source_url="https://www.westernpower.com.au/api/corp/outage/all-outages",
        note="Public JSON feed for the South West Interconnected System (no postcodes in feed).",
    ),
    NetworkInfo(
        id="ausgrid",
        name="Ausgrid",
        states=("NSW",),
        collected=False,
        default_status="blocked",
        source_url="https://www.ausgrid.com.au/Outages/Current-Outages",
        note="Protected map endpoint; not collected in first slice.",
    ),
    NetworkInfo(
        id="endeavour",
        name="Endeavour Energy",
        states=("NSW",),
        collected=False,
        default_status="not_collected",
        source_url="https://www.endeavourenergy.com.au/outages",
        note="Not collected in first slice; NSW postcode split pending.",
    ),
    NetworkInfo(
        id="essential",
        name="Essential Energy",
        states=("NSW",),
        collected=False,
        default_status="not_collected",
        source_url="https://www.essentialenergy.com.au/outages-and-faults/power-outages",
        note="Not collected in first slice; NSW postcode split pending.",
    ),
    NetworkInfo(
        id="energex",
        name="Energex",
        states=("QLD",),
        collected=False,
        default_status="not_collected",
        source_url="https://www.energex.com.au/outages/outage-finder/outage-finder-map/",
        note="Not collected in first slice; South East Queensland.",
    ),
    NetworkInfo(
        id="ergon",
        name="Ergon Energy",
        states=("QLD",),
        collected=False,
        default_status="not_collected",
        source_url="https://www.ergon.com.au/network/outages/outage-finder/outage-finder-map/",
        note="Not collected in first slice; regional Queensland.",
    ),
    NetworkInfo(
        id="powercor",
        name="Powercor",
        states=("VIC",),
        collected=False,
        default_status="not_collected",
        source_url="https://www.powercor.com.au/power-outages-and-emergencies/live-outage-map/",
        note="Not collected in first slice; western and central Victoria.",
    ),
    NetworkInfo(
        id="citipower",
        name="CitiPower",
        states=("VIC",),
        collected=False,
        default_status="not_collected",
        source_url="https://www.citipower.com.au/power-outages-and-emergencies/live-outage-map/",
        note="Not collected in first slice; inner Melbourne.",
    ),
    NetworkInfo(
        id="unitedenergy",
        name="United Energy",
        states=("VIC",),
        collected=False,
        default_status="not_collected",
        source_url="https://www.unitedenergy.com.au/outage-map/",
        note="Not collected in first slice; south-east Melbourne and Mornington Peninsula.",
    ),
    NetworkInfo(
        id="jemena",
        name="Jemena",
        states=("VIC",),
        collected=False,
        default_status="not_collected",
        source_url="https://outages.jemena.com.au/",
        note="Not collected in first slice; north-west Melbourne.",
    ),
    NetworkInfo(
        id="sapn",
        name="SA Power Networks",
        states=("SA",),
        collected=False,
        default_status="blocked",
        source_url="https://outage.apps.sapowernetworks.com.au/",
        note="App-backed outage portal; not collected in first slice.",
    ),
    NetworkInfo(
        id="tasnetworks",
        name="TasNetworks",
        states=("TAS",),
        collected=False,
        default_status="not_collected",
        source_url="https://www.tasnetworks.com.au/outages",
        note="Not collected in first slice; Tasmania.",
    ),
    NetworkInfo(
        id="evoenergy",
        name="Evoenergy",
        states=("ACT",),
        collected=False,
        default_status="not_collected",
        source_url="https://www.evoenergy.com.au/outages",
        note="Not collected in first slice; Australian Capital Territory.",
    ),
    NetworkInfo(
        id="powerwater",
        name="Power and Water",
        states=("NT",),
        collected=False,
        default_status="not_collected",
        source_url="https://www.powerwater.com.au/customers/power-outages",
        note="Not collected in first slice; Northern Territory.",
    ),
)

NETWORKS_BY_ID: dict[str, NetworkInfo] = {n.id: n for n in NETWORKS}

_DISTRIBUTOR_ALIASES: dict[str, str] = {
    "ausnet": "ausnet",
    "ausnet services": "ausnet",
    "powercor": "powercor",
    "powercor australia": "powercor",
    "citipower": "citipower",
    "united energy": "unitedenergy",
    "jemena": "jemena",
    "jemena electricity networks": "jemena",
    "western power": "westernpower",
    "ausgrid": "ausgrid",
    "endeavour energy": "endeavour",
    "essential energy": "essential",
    "energex": "energex",
    "ergon energy": "ergon",
    "sa power networks": "sapn",
    "tasnetworks": "tasnetworks",
    "evoenergy": "evoenergy",
    "power and water": "powerwater",
}


def get_network(network_id: str) -> NetworkInfo | None:
    """Return network metadata by id, or None if unknown."""
    return NETWORKS_BY_ID.get(network_id)


def list_networks() -> list[NetworkInfo]:
    """Return all registered distribution networks in display order."""
    return list(NETWORKS)


def collected_networks() -> list[NetworkInfo]:
    """Return networks that outwatch actively collects."""
    return [n for n in NETWORKS if n.collected]


def networks_for_state(state: str) -> list[NetworkInfo]:
    """Return all networks operating in an Australian state or territory."""
    upper = state.upper()
    return [n for n in NETWORKS if upper in n.states]


def match_distributor_name(name: str) -> str | None:
    """Resolve an upstream distributor display name to a network_id."""
    cleaned = " ".join(name.strip().lower().split())
    if cleaned in _DISTRIBUTOR_ALIASES:
        return _DISTRIBUTOR_ALIASES[cleaned]
    for alias, net_id in _DISTRIBUTOR_ALIASES.items():
        if alias in cleaned:
            return net_id
    return None
