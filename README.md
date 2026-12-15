<p align="center">
  <img src="docs/logo.png" alt="outwatch logo" width="120">
</p>

# outwatch

One normalised Australian power outage feed with honest freshness and failure states.

![Python 3.12](https://img.shields.io/badge/python-3.12%20stdlib%20only-38bdf8)
![License: MIT](https://img.shields.io/badge/license-MIT-22c55e)
![Status: First Slice](https://img.shields.io/badge/status-first%20slice-f59e0b)

![outwatch dashboard showing active AusNet Services outages for postcode 3082](docs/screenshots/hero-desktop.png)

## Why this exists

Australian electricity outage maps are split across more than a dozen regional distributors. Several require an exact street address, fail under storm traffic, or hide behind app-only portals. When the lights go out, a household mostly wants to answer one question fast: is my network reporting an outage, how long has it been running, and how old is the data?

`outwatch` normalises public Australian distributor feeds into a single local SQLite store and static JSON snapshot, and treats upstream failures honestly: a failed fetch is always marked `unavailable` with the age of the last good snapshot, never shown as "no outages".

## Features

- **Postcode lookup**: maps four-digit Australian postcodes to state and distribution networks without guessing on shared states (NSW, QLD).
- **Two live public feeds**: collects AusNet Services (VIC) and Western Power (WA), applying deterministic active/upcoming filters and timezone-aware ISO 8601 timestamps.
- **Stale-while-error storage**: SQLite snapshot archive (last 30 snapshots per network) plus an inspectable `data/latest.json` fallback.
- **Explicit freshness states**: `live` (0–10 min), `delayed` (10–60 min), `stale` (>60 min), and `unavailable` (last fetch failed).
- **Zero third-party dependencies**: Python 3.12 standard library only (`urllib.request`, `sqlite3`, `zoneinfo`, `http.server`, `unittest`) and plain static HTML/CSS/ES modules with no bundler and no runtime CDN.
- **Dark control-room layout**: oversized postcode field and an answer-first verdict above the fold at 390 px, a hairline data ledger instead of card grids, text labels on every state, `localStorage` memory, and `#p=3082` deep links.
- **Restoration estimates**: per-outage median and 80% range from completed outage history, with the sample size shown; fewer than 3 completed cases shows a labelled refusal instead of a number.
- **Planned interruption watches**: save a postcode as a watch and export an RFC 5545 calendar feed where each planned interruption is one event with two reminders, 48 hours and 1 hour before it starts, plus a text digest and a watched-address list in the UI.
- **Suburb outage history**: per-suburb completed outage count, median and 80% duration range, cause breakdown, monthly trend, and recent incidents from the local archive via CLI (`outwatch history`), JSON API (`/api/history`), and UI.
- **Internet and phone check**: checks fixed-line nbn and mobile outlook during an active power outage via CLI (`outwatch connectivity`), JSON API (`/api/connectivity`), and UI, applying the honesty rule that the fixed line follows premises power and the mobile figure is an estimate from published tower battery data.

## Quick start

Requires Python 3.12+. No `pip install` needed.

```powershell
# 1. Collect from live public feeds (writes data/outwatch.db and data/latest.json)
py -3 -m outwatch collect

# Or run completely offline against the real trimmed fixtures:
py -3 -m outwatch collect --offline-fixtures tests/fixtures

# 2. Start the local server (binds 127.0.0.1:8787 by default)
py -3 -m outwatch serve --port 8787

# 3. Open http://127.0.0.1:8787/ or query the JSON API directly
curl -s http://127.0.0.1:8787/api/health
curl -s "http://127.0.0.1:8787/api/lookup?postcode=3082"
curl -s "http://127.0.0.1:8787/api/lookup?postcode=6000"
```

Run the deterministic test suite (no network calls):

```powershell
py -3 -m unittest discover -s tests -v
```

## Screenshots

### Active outages view (1440 px, postcode 3082, AusNet Services VIC)

![Active outages view for VIC postcode 3082](docs/screenshots/hero-desktop.png)

### Mobile layout at 390 px

![Mobile layout at 390 px for VIC postcode 3082](docs/screenshots/hero-mobile.png)

### Honest uncollected state (2000 NSW, multi-network warning)

![Not covered state for NSW postcode 2000 with data freshness card](docs/screenshots/not-covered.png)

### Suburb outage history (new archive, honest empty state)

The archive starts when collection starts. Until completed outages accumulate, the card
names the suburb and the archive start instead of drawing a chart.

![Suburb outage history card for postcode 3082 in the empty archive state](docs/screenshots/history-desktop.png)

![Suburb outage history card at 390 px](docs/screenshots/history-mobile.png)

### Internet and phone (connectivity check)

Fixed-line nbn follows the premises power, so it is off while the power is off. The mobile
row is an estimate from published tower battery figures, and the card says so. These two
captures come from the sample-data snapshot, so the header carries the sample-data flag.

![Internet and phone card for postcode 3082 on sample data, nbn down and mobile at risk](docs/screenshots/connectivity-desktop.png)

![Internet and phone card at 390 px](docs/screenshots/connectivity-mobile.png)

### Business continuity (power-cut plan)

Cafe preset for postcode 3082 with 2400 dollars of chilled stock and 1800 dollars of
frozen stock declared. The card shows one row per asset, the hold time, the countdown and
the ranked actions.

![Business continuity card for postcode 3082 with the cafe preset](docs/screenshots/continuity-desktop.png)

![Business continuity card at 390 px](docs/screenshots/continuity-mobile.png)

Visual gate: pass, tier B, 0 failures, 0 warnings, no console errors, no failed requests,
no horizontal overflow at 1440x900 or 390x844. The continuity card prints on one A4 page
with the controls hidden. See
[docs/screenshots/manifest.json](docs/screenshots/manifest.json).

## Data sources

| Network | State | Status | Feed / Portal |
|---|---|---|---|
| AusNet Services | VIC | Collected (live) | `https://outagetrackerservice.ausnetservices.com.au/api/v1/outages/combinedoutage` |
| Western Power | WA | Collected (live) | `https://www.westernpower.com.au/api/corp/outage/all-outages` |
| Ausgrid | NSW | Blocked | `https://www.ausgrid.com.au/Outages/Current-Outages` |
| Endeavour Energy | NSW | Not collected | `https://www.endeavourenergy.com.au/outages` |
| Essential Energy | NSW | Not collected | `https://www.essentialenergy.com.au/outages-and-faults/power-outages` |
| Energex | QLD | Not collected | `https://www.energex.com.au/outages/outage-finder/outage-finder-map/` |
| Ergon Energy | QLD | Not collected | `https://www.ergon.com.au/network/outages/outage-finder/outage-finder-map/` |
| Powercor | VIC | Not collected | `https://www.powercor.com.au/power-outages-and-emergencies/live-outage-map/` |
| CitiPower | VIC | Not collected | `https://www.citipower.com.au/power-outages-and-emergencies/live-outage-map/` |
| United Energy | VIC | Not collected | `https://www.unitedenergy.com.au/outage-map/` |
| Jemena | VIC | Not collected | `https://outages.jemena.com.au/` |
| SA Power Networks | SA | Blocked | `https://outage.apps.sapowernetworks.com.au/` |
| TasNetworks | TAS | Not collected | `https://www.tasnetworks.com.au/outages` |
| Evoenergy | ACT | Not collected | `https://www.evoenergy.com.au/outages` |
| Power and Water | NT | Not collected | `https://www.powerwater.com.au/customers/power-outages` |

AusNet's Victorian postcode index (`https://outagetrackerservice.ausnetservices.com.au/api/v1/outages/postcodes`) is also stored in SQLite during live collection to distinguish Victorian distributors.

## Business continuity

A small business can build a one page plan for a power cut. The plan counts down each
asset against its published hold time, totals the value at risk, and ranks the actions.

```powershell
py -3 -m outwatch continuity --postcode 3082 --preset cafe --stock "chilled_display:2400,freezer_half:1800"
```

The same plan is one card in the web UI, and it prints at A4.

## How it works

1. **Collection (`outwatch collect`)** fetches each enabled adapter with `urllib.request` (20 s timeout, browser User-Agent, one retry on 5xx or timeout), parses local timestamps into ISO 8601 with explicit offsets (`Australia/Melbourne` for AusNet, upstream offsets for Western Power), and applies active/upcoming filters to drop historical, restored, cancelled, and off-map records.
2. **Storage (`outwatch/store.py`)** writes a row to `snapshots` and normalised JSON rows to `outages` in `data/outwatch.db`, pruning older snapshots beyond 30 per network, and writes a static `data/latest.json` copy. If a fetch or parse fails, the error is recorded while reads continue serving the last good snapshot marked `unavailable`.
3. **Serving (`outwatch serve`)** runs `http.server.ThreadingHTTPServer` bound to `127.0.0.1`. Request handlers never contact upstream networks; they read SQLite or fall back to `data/latest.json`.
4. **Continuity (`outwatch continuity`, `GET /api/continuity`)** joins three records the
   service already holds: the active outage, the planned interruptions and the suburb
   duration history. It adds the owner's own stock values and the published food-safety
   hold times.

### Planned interruptions to your calendar

A household can save a postcode as a watch and download an RFC 5545 calendar feed. Each planned interruption becomes one event carrying two reminders: 48 hours before it starts and 1 hour before it starts.

```powershell
# Export the planned-interruption feed for one postcode to a file
py -3 -m outwatch calendar --postcode 3666 --out feed.ics

# Print one digest line per saved watch
py -3 -m outwatch digest

# Manage watches from the command line
py -3 -m outwatch watch add --postcode 3666 --label Home
py -3 -m outwatch watch list
py -3 -m outwatch watch remove --id 1
```

The same data is served over HTTP. `GET`, `POST`, and `DELETE /api/watch` manage the saved watches, and `GET /api/calendar?postcode=3666` (or `?watch=<id>`) returns the `.ics` feed. The web UI adds a "Watch this postcode" button, an "Add to calendar (.ics)" download link, and a watched-address list with per-row removal.

## Limits

- Only AusNet Services (VIC) and Western Power (WA) are collected in this first slice; all other Australian distributors appear in the coverage table with explicit `not_collected` or `blocked` status.
- Western Power's public feed does not include postcodes, so WA lookups return all current Western Power network incidents with an explicit warning.
- NSW and QLD postcodes are shared by multiple distributors; `outwatch` returns the state, candidate network names, and a split-unavailable warning rather than guessing.
- Feeds report suburb or incident-level outages rather than individual street addresses or smart-meter status.
- Restoration estimates use completed AusNet incidents and episodes outwatch observed closing; fewer than 3 cases shows no number, only the sample count.
- Suburb outage history covers only completed unplanned outages stored in the local archive (up to a 1,825-day window) and begins from when collection started.
- There is no public per-postcode carrier outage feed, so the mobile connectivity state is an estimate from published tower battery ranges, not a live carrier measurement.
- Business continuity uses published hold times, not a measurement of your fridges. It
  reports value at risk, never a probability of loss. The medicine fridge has no published
  hold time, so the plan asks you to call the supplier.
- No push alerts, email notifications, street polygons, user accounts, or promised restoration times.

## License

MIT — see [LICENSE](LICENSE).
