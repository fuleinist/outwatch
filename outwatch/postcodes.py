"""Australian postcode validation and resolution to state and candidate networks."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

from outwatch.networks import match_distributor_name

POSTCODE_RE = re.compile(r"^\d{4}$")

# Built-in fallback for well-known Victorian postcodes when the AusNet postcode
# index has not been fetched into SQLite (for example in offline fixture mode).
# Live `outwatch collect` populates SQLite with the full AusNet postcode table.
_VIC_SEED_DISTRIBUTORS: dict[str, tuple[str, str]] = {
    "3000": ("CitiPower", "MELBOURNE"),
    "3004": ("CitiPower", "MELBOURNE"),
    "3006": ("CitiPower", "SOUTHBANK"),
    "3030": ("Powercor", "WERRIBEE"),
    "3046": ("Jemena", "GLENROY"),
    "3074": ("AusNet Services", "THOMASTOWN"),
    "3082": ("AusNet Services", "MILL PARK"),
    "3090": ("AusNet Services", "PLENTY"),
    "3091": ("AusNet Services", "YARRAMBAT"),
    "3093": ("AusNet Services", "LOWER PLENTY"),
    "3094": ("AusNet Services", "MONTMORENCY"),
    "3095": ("AusNet Services", "ELTHAM"),
    "3113": ("AusNet Services", "WARRANDYTE"),
    "3136": ("AusNet Services", "CROYDON"),
    "3138": ("AusNet Services", "MOOROOLBARK"),
    "3141": ("CitiPower", "SOUTH YARRA"),
    "3153": ("AusNet Services", "BAYSWATER"),
    "3199": ("United Energy", "FRANKSTON"),
    "3220": ("Powercor", "GEELONG"),
    "3350": ("Powercor", "BALLARAT"),
    "3550": ("Powercor", "BENDIGO"),
    "3608": ("AusNet Services", "NAGAMBIE"),
    "3664": ("AusNet Services", "AVENEL"),
    "3666": ("AusNet Services", "BALMATTUM"),
    "3672": ("AusNet Services", "BENALLA"),
    "3690": ("AusNet Services", "WODONGA"),
    "3714": ("AusNet Services", "ALEXANDRA"),
    "3718": ("AusNet Services", "MOLESWORTH"),
    "3722": ("AusNet Services", "MANSFIELD"),
    "3723": ("AusNet Services", "BONNIE DOON"),
    "3750": ("AusNet Services", "WOLLERT"),
    "3777": ("AusNet Services", "HEALESVILLE"),
    "3783": ("AusNet Services", "GEMBROOK"),
    "3818": ("AusNet Services", "DROUIN"),
    "3824": ("AusNet Services", "TRAFALGAR"),
    "3835": ("AusNet Services", "ERICA"),
    "3862": ("AusNet Services", "STRATFORD"),
    "3871": ("AusNet Services", "THORPDALE"),
    "3909": ("AusNet Services", "LAKES ENTRANCE"),
    "3922": ("AusNet Services", "COWES"),
    "3962": ("AusNet Services", "TOORA"),
}


class PostcodeLookupStore(Protocol):
    """Minimal store interface required for VIC postcode lookups."""

    def lookup_postcode(self, postcode: str) -> list[tuple[str, str, str]]:
        """Return list of (suburb, network_name, state) rows for a postcode."""


@dataclass(frozen=True)
class PostcodeResolution:
    """Result of resolving a four-digit Australian postcode."""

    postcode: str
    state: str
    network_ids: list[str]
    suburbs: list[str]
    warnings: list[str]


def is_valid_postcode(postcode: str) -> bool:
    """Return True if postcode is exactly four ASCII digits."""
    return bool(POSTCODE_RE.fullmatch(postcode))


def postcode_to_state(postcode: str) -> str:
    """Map a four-digit Australian postcode to its state/territory or 'unknown'."""
    if not is_valid_postcode(postcode):
        return "unknown"
    num = int(postcode)
    if 800 <= num <= 999:
        return "NT"
    if (2600 <= num <= 2620) or (2900 <= num <= 2920):
        return "ACT"
    if 2000 <= num <= 2999:
        return "NSW"
    if 3000 <= num <= 3999:
        return "VIC"
    if 4000 <= num <= 4999:
        return "QLD"
    if 5000 <= num <= 5999:
        return "SA"
    if 6000 <= num <= 6999:
        return "WA"
    if 7000 <= num <= 7999:
        return "TAS"
    return "unknown"


def _resolve_vic(
    postcode: str, store: PostcodeLookupStore | None
) -> PostcodeResolution:
    rows = store.lookup_postcode(postcode) if store is not None else []
    network_ids: list[str] = []
    suburbs: list[str] = []
    if rows:
        for suburb, network_name, _state in rows:
            if suburb and suburb not in suburbs:
                suburbs.append(suburb)
            net_id = match_distributor_name(network_name)
            if net_id and net_id not in network_ids:
                network_ids.append(net_id)
        if network_ids:
            return PostcodeResolution(
                postcode=postcode,
                state="VIC",
                network_ids=network_ids,
                suburbs=suburbs,
                warnings=[],
            )

    seeded = _VIC_SEED_DISTRIBUTORS.get(postcode)
    if seeded is not None:
        dist_name, suburb = seeded
        net_id = match_distributor_name(dist_name)
        return PostcodeResolution(
            postcode=postcode,
            state="VIC",
            network_ids=[net_id] if net_id else [],
            suburbs=[suburb],
            warnings=[],
        )

    return PostcodeResolution(
        postcode=postcode,
        state="VIC",
        network_ids=["ausnet", "powercor", "citipower", "unitedenergy", "jemena"],
        suburbs=[],
        warnings=[
            "Victoria is shared by five distributors and the postcode index has not "
            "been synced for this postcode yet."
        ],
    )


def resolve_postcode(
    postcode: str, store: PostcodeLookupStore | None = None
) -> PostcodeResolution:
    """Resolve a validated postcode into state, candidate networks, and warnings."""
    state = postcode_to_state(postcode)
    if state == "VIC":
        return _resolve_vic(postcode, store)
    if state == "WA":
        return PostcodeResolution(
            postcode=postcode,
            state="WA",
            network_ids=["westernpower"],
            suburbs=[],
            warnings=[
                "Western Power does not publish postcodes per outage; showing all "
                "current Western Power network records."
            ],
        )
    if state == "SA":
        return PostcodeResolution(postcode, "SA", ["sapn"], [], [])
    if state == "TAS":
        return PostcodeResolution(postcode, "TAS", ["tasnetworks"], [], [])
    if state == "ACT":
        return PostcodeResolution(postcode, "ACT", ["evoenergy"], [], [])
    if state == "NT":
        return PostcodeResolution(postcode, "NT", ["powerwater"], [], [])
    if state == "NSW":
        return PostcodeResolution(
            postcode=postcode,
            state="NSW",
            network_ids=["ausgrid", "endeavour", "essential"],
            suburbs=[],
            warnings=[
                "NSW is shared by Ausgrid, Endeavour Energy, and Essential Energy; "
                "postcode-to-network split is not available yet."
            ],
        )
    if state == "QLD":
        return PostcodeResolution(
            postcode=postcode,
            state="QLD",
            network_ids=["energex", "ergon"],
            suburbs=[],
            warnings=[
                "QLD is shared by Energex and Ergon Energy; postcode-to-network "
                "split is not available yet."
            ],
        )
    return PostcodeResolution(
        postcode=postcode,
        state="unknown",
        network_ids=[],
        suburbs=[],
        warnings=["Postcode is outside known Australian residential ranges."],
    )
