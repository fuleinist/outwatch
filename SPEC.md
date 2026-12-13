# outwatch — SPEC

One normalised Australian power outage feed. Enter a postcode and see the live outages
on your distribution network, with the last update time and an honest "unknown" state
when a network feed fails.

Status: first slice. Owner: fuleinist. Started 2026-12-07.

## 1. Problem

Australian outage searches name a distributor or a suburb. Each distributor runs its own
map. Several maps fail under storm load, block bots, or demand an exact address format.
No public page answers one question for one household: is my power out, and when will it
return?

## 2. User and decision

Primary user: a household with a postcode, during or before an outage.

Decision: wait indoors, move food, or leave. The product gives one status line, the
active outage records behind it, and the age of the data.

## 3. Scope (first slice)

In scope:

- Postcode lookup. Resolve the postcode to its state and to the distribution networks
  that may serve it.
- Live collection from two networks with public JSON feeds: AusNet Services (VIC) and
  Western Power (WA).
- Normalised outage records with a stable schema.
- A SQLite snapshot store. Each collect cycle writes a snapshot.
- A stale-while-error rule. If a network fetch fails, serve the last snapshot and mark it
  stale with its age. Never show a failed fetch as "no outages".
- A coverage table that names every network and its state: live, not collected, or
  blocked.
- A dark-first, mobile-first web UI. Tier B.

Out of scope for this slice:

- Networks whose data sits behind an app-only API or an anti-bot wall. Ausgrid, Energex,
  Ergon, Powercor, United Energy, Jemena, SA Power Networks, TasNetworks and Evoenergy
  appear in the coverage table only.
- Accounts, alerts, email, push.
- Street-level maps and polygons.
- Restoration forecasting. That is the next slice (restorecast) and needs the archive.

## 4. Data sources

### 4.1 AusNet Services (VIC)

- List: `https://outagetrackerservice.ausnetservices.com.au/api/v1/outages/combinedoutage`
- Stats: `https://outagetrackerservice.ausnetservices.com.au/api/v1/outages/stats`
- Postcode index: `https://outagetrackerservice.ausnetservices.com.au/api/v1/outages/postcodes`
- Shape: `{"data": [ ... ]}`. Verified HTTP 200, about 700 records, about 650 KB.
- Fields used: `id`, `incident`, `type` (Planned or Unplanned), `cause`, `status`,
  `incidentStatus`, `statusLastUpdated`, `unplannedStartTime`, `plannedStartTime`,
  `plannedDate`, `latestEstimatedTimeToRestoration`, `actualTimeOfRestoration`,
  `latitude`, `longitude`, `nmiCount`, `categoryId`, `incidentLastUpdated`.
- The feed keeps old records. Apply the active filter in section 5.2.
- Timestamps: `YYYY-MM-DD hh:mmAM` in Australia/Melbourne. Parse as local time with
  `zoneinfo`.

### 4.2 Western Power (WA)

- List: `https://www.westernpower.com.au/api/corp/outage/all-outages`
- Shape: a bare JSON array. Verified HTTP 200, about 200 records, about 60 KB.
- Fields used: `outageId`, `outageType` (F, U, P), `startTime`, `restorationTime`,
  `onMap`, `outageUpdatedTime`, `affectedCustomers`, `areas`, `latitudeCentroid`,
  `longitudeCentroid`.
- Timestamps: `YYYYMMDDThhmmss+08:00`.
- `areas` is a list of suburb names. The feed has no postcode.

### 4.3 Postcode to network

- VIC: use the AusNet postcode index at collect time. It maps postcode and suburb to a
  distributor name, including Powercor, United Energy and CitiPower. Store it in SQLite.
- WA: postcodes 6000 to 6999 map to Western Power.
- SA: 5000 to 5999 map to SA Power Networks. Not collected.
- TAS: 7000 to 7999 map to TasNetworks. Not collected.
- ACT: 2600 to 2620 and 2900 to 2920 map to Evoenergy. Not collected.
- NT: 0800 to 0999 map to Power and Water. Not collected.
- NSW and QLD: several networks share each state. Return the state, name the networks,
  and say the split is not available yet. Do not guess a single network.
- Unknown postcode: return `unknown`, with no outage list.

## 5. Normalised model

### 5.1 Record

```
Outage:
  id: str                  # network-scoped, stable, e.g. "ausnet:INCD-123-U"
  network_id: str          # "ausnet" | "westernpower"
  network_name: str
  kind: str                # "unplanned" | "planned" | "unknown"
  status: str              # short human label, e.g. "Crews responding"
  status_raw: str          # upstream value, unchanged
  cause: str               # upstream text or ""
  suburbs: list[str]
  postcodes: list[str]     # may be empty when the feed has no postcode
  customers_affected: int | None
  started_at: str | None   # ISO 8601 with offset
  restored_at: str | None
  estimated_restore_at: str | None
  updated_at: str          # ISO 8601 with offset, upstream update time
  latitude: float | None
  longitude: float | None
  source_url: str
```

### 5.2 Active filter

AusNet:

- Unplanned: `type == "Unplanned"`, `actualTimeOfRestoration` empty, and `status` in
  {OUTAGE REPORTED, RESPONDING, IN PROGRESS, AWAITING ASSESSMENT, AWAITING
  CONSTRUCTION, CONSTRUCTION RESPONDING, DELAYED}, and `statusLastUpdated` within the
  last 72 hours.
- Planned: `type == "Planned"`, `status == "SCHEDULED"`, `incidentStatus` not
  Cancelled or Completed, and the planned start falls between now and 14 days ahead.
- Drop every other record. Record the dropped count per cycle.

Western Power:

- Keep records where `onMap` is true.
- Active: `startTime` is not in the future, and `restorationTime` is empty or in the
  future.
- Upcoming: `startTime` is in the future.
- Drop the rest.

Rule: an empty fetch is not "no outages". If a fetch fails or returns a body that does
not parse, mark the network `unavailable` and serve its last snapshot.

### 5.3 Freshness

| Age of last successful fetch | State | Colour |
|---|---|---|
| 0 to 10 minutes | live | green |
| 10 to 60 minutes | delayed | amber |
| over 60 minutes | stale | amber |
| last fetch failed | unavailable | grey |

Every status payload carries `fetched_at`, `age_seconds`, `state`, and `error`.

## 6. Storage

SQLite file `data/outwatch.db`, with:

- `snapshots(id INTEGER PK, network_id TEXT, fetched_at TEXT, ok INTEGER, error TEXT,
  raw_sha256 TEXT, record_count INTEGER)`
- `outages(snapshot_id INTEGER, payload TEXT)` — normalised record JSON per row.
- `postcodes(postcode TEXT, suburb TEXT, network_name TEXT, state TEXT)`.

Keep the last 30 snapshots per network. Delete older rows on each collect.

Also write `data/latest.json`: the current normalised payload for every network. This is
the static, inspectable copy the UI can fall back to. Path is configurable for tests.

## 7. API

The server is Python 3.12 standard library only: `http.server.ThreadingHTTPServer` plus
`json`. No third-party packages. Bind `127.0.0.1` by default, `--host` and `--port` flags.

- `GET /api/health` → `{"ok": true, "version": "0.1.0", "now": "<iso>"}`
- `GET /api/coverage` → `{"networks": [{"id", "name", "states", "status", "fetched_at",
  "age_seconds", "record_count", "source_url", "note"}]}`
- `GET /api/lookup?postcode=3082` →
  `{"postcode", "state", "networks": [{"id", "name", "collected": bool, "status"}],
  "outages": [Outage], "fetched_at", "age_seconds", "state", "warnings": [str]}`
- `GET /api/outages?network=ausnet` → `{"network", "state", "fetched_at", "outages"}`
- `GET /api/snapshots?network=ausnet&limit=10` → recent snapshot metadata.
- Static files from `static/`. `GET /` serves `static/index.html`.

Errors: 400 for a bad postcode (not four digits) or unknown network, 404 for an unknown
path, 500 only for an unexpected failure. JSON error body `{"error": "..."}`.

No network call inside a request. The API reads SQLite or `data/latest.json`. Collection
is a separate command.

## 8. Collect command

`py -3 -m outwatch collect [--offline-fixtures DIR]`

1. Fetch each network with `urllib.request`, a 20 second timeout, a browser User-Agent,
   and one retry on a 5xx or a timeout.
2. Parse and normalise. On a parse failure, record the error and keep the last snapshot.
3. Write a snapshot row and the records. Write `data/latest.json`.
4. Print one line per network: `ausnet ok 11 records 0.8s` or `ausnet ERROR <reason>`.
5. Exit 0 when at least one network succeeded. Exit 1 when all failed.

`--offline-fixtures` reads `ausnet_combined.json` and `wp_all.json` from a directory
instead of the network. Tests use this. The UI must label fixture mode as `sample data`
when the server runs with `--fixtures`.

## 9. UI (Tier B)

Tier: B, interactive dashboard. Reason: the answer is a status and a countdown, not a
spatial object. A 3D scene would add weight without adding meaning.

Lane: P. Python stdlib server plus static HTML, CSS and ES modules. No bundler. No CDN at
runtime.

Layout, dark-first, bento grid, mobile-first at 390 px:

- Header: `outwatch` wordmark, one-line pitch, coverage count.
- Hero card, one primary action above the fold on mobile: a postcode field with a
  `Check my area` button, then the status line for that postcode:
  - `Power out near you` with the count of active outages and the total customers
    affected, when at least one active unplanned record matches.
  - `No active outages reported` with the fetch time, when the network is live and the
    list is empty.
  - `Data unavailable` with the reason and the age of the last good snapshot.
  - `Not covered yet` with the network name, when the postcode resolves to a network
    that outwatch does not collect.
- Supporting cards, 3 to 6:
  1. Active outages. One row per record: suburb list, cause, customers, started, status,
     estimated restoration, last update. A text list, not a map.
  2. Planned interruptions in the next 14 days. Table with date, window and suburbs.
  3. How long the power has been out. A horizontal bar per active outage, in hours, with
     the value printed at the end of each bar. Text labels, no fake axis, no fake data.
  4. Coverage. Table of all networks with state and collection status.
  5. Data freshness. Fetch time, age, and the source URL per network.
  6. What this cannot tell you. Limits in plain words.
- Footer: source links, `Data: public network outage feeds`, last build.

Behaviour:

- Remember the last postcode in `localStorage`.
- Deep link: `#p=3082` runs the lookup on load.
- `prefers-reduced-motion` disables transitions.
- Every colour-coded state also has a text label.
- No horizontal overflow at 390 px.
- Bundle: all assets under 120 KB total, no minifier.

## 10. Acceptance criteria

1. `py -3 -m unittest discover -s tests -v` passes. At least 20 tests.
2. Adapter tests run against fixtures in `tests/fixtures/`. They assert counts, the
   active filter, field mapping, timezone parsing, and the active/inactive split.
3. `py -3 -m outwatch collect --offline-fixtures tests/fixtures` exits 0, writes
   `data/latest.json` and the SQLite rows, and prints one line per network.
4. A forced fetch error on one network leaves the other usable. The failed network is
   `unavailable` and not empty.
5. `py -3 -m outwatch serve --port 8787` then `GET /api/lookup?postcode=6000` returns
   Western Power records with a state and an age. `postcode=3082` returns AusNet
   records.
6. `GET /api/lookup?postcode=2000` (NSW) returns the state and the network names, plus
   a warning that the split is not available. No fabricated outage list.
7. `GET /api/lookup?postcode=12` returns 400.
8. The UI loads with no console error and no 404 asset.
9. At 390 px there is no horizontal scroll. The postcode action is visible without
   scrolling.
10. The coverage table lists all eleven distribution networks plus Power and Water (NT),
    with an explicit status per network.
11. No fabricated outage, no placeholder suburb, no lorem ipsum, no runtime CDN.
12. README has the sections in section 11 and a real screenshot.

## 11. README

Sections, in order: logo, H1, one-line pitch, badges, hero screenshot, `## Why this
exists`, `## Features`, `## Quick start`, `## Screenshots`, `## Data sources`,
`## How it works`, `## Limits`, `## License` (MIT).

## 12. Gates

- `py -3 -m unittest discover -s tests -v`
- `py -3 -m outwatch collect --offline-fixtures tests/fixtures`
- `py -3 -m outwatch serve --port 8787` plus curl checks on every endpoint
- `node G:\dev\clawd\agents\repo-builder\scripts\gui-audit.mjs --url http://127.0.0.1:8787 --tier B --out docs/screenshots --repo .`
- `git status --porcelain` clean after the final commit

## 13. Restoration estimates (restorecast)

Question: "how long until the power is back?" For every active unplanned outage,
outwatch answers with a restoration estimate built only from real completed outage
records for that network. The refusal rule: with fewer than 3 completed samples the
tool shows no number, only the sample count and the reason ("Not enough history for
an estimate"). No interpolation, no fitted distribution, no fabricated durations.

### Sample sources

- `feed_actual`: completed incidents recorded by the distributor feed itself. The
  AusNet combined outage feed carries unplanned incidents with an actual restoration
  time; each collect extracts them into the `outage_history` table.
- `observed_close`: episodes watched across snapshots. When an unplanned outage
  disappears from two consecutive fetches, the episode closes and the observed
  duration (last seen minus start) is stored as an `observed_close` sample.

Samples are deduplicated by network and outage id, kept only for durations between 5
minutes and 21 days, and never overwritten: an `observed_close` row never replaces an
existing `feed_actual` row.

### Cause buckets

Free-text causes map onto six fixed buckets, matched in order, with empty or
unrecognised text becoming `unknown`: `weather`, `vegetation`, `equipment`,
`third-party`, `overload`, `unknown`.

### Statistics

Per cause bucket and per network, outwatch reports the median (50th percentile) plus
an 80% range from p10 to p90 using the nearest-rank method: rank is
`ceil(pct / 100 * n)`, clamped to the first and last sorted value.

### Confidence thresholds

- `ok` at 8 or more completed samples; the label reads "Typically back in about ...".
- `early` at 3 to 7 samples; the label reads "Early estimate: about ...".
- `insufficient` below 3 samples; no number, only the sample count.

### API shape

`GET /api/estimates?network=<id>`:

- Collected network: `{"network", "network_name", "generated_at", "summary",
  "method", "sample_data"}`. The `summary` carries `total_samples`, per-cause
  `buckets` sorted by sample count, unplanned `aggregates`, the `window` (earliest
  start, latest restoration) and `sources` counts.
- Not collected (for example Ausgrid): `summary` is null plus
  `"message": "This network is not collected."`.
- Unknown network: HTTP 400 with `{"error": "Unknown network: <id>"}`.

Every outage payload (`/api/lookup`, `/api/outages`) carries an `estimate` object on
each unplanned outage: `basis` (`cause` or `network`), `cause_bucket`, `n`,
`confidence`, `median_minutes`, `p10_minutes`, `p90_minutes` (null when
insufficient), `label`, `range_label` and `note`. The cause bucket is preferred when
it holds 3 or more samples, otherwise the network aggregate is used. Planned
outages carry `estimate: null`.

### Static snapshot

`data/latest.json` gains an `estimates` block per network (the same summary shape)
and an `estimate` key on every outage item, so the fallback file and the API agree.

### Limits

- Western Power history accrues slowly: the WA adapter contributes no `feed_actual`
  samples yet, so WA samples only arrive as observed episodes across snapshots.
- Upstream cause text is often blank or free-form, so many samples land in
  `unknown`.
- An estimate is not a promise. Restoration depends on fault size, crew
  availability, weather and damage assessment, and the UI says so explicitly.
## 14. Planned interruption watch (plannedout)

Question: "will the power go off while I am home, and can I put it in my calendar?"

A household plans around a scheduled interruption. The distributor publishes the date,
the window and the suburbs. Nothing sends that window to the household calendar. Nothing
reminds them 48 hours before. The household finds out on the day, after the fridge is
already warm.

### 14.1 Scope

In scope:

- A saved watch on a postcode, with an optional label. The watch persists in SQLite.
- A calendar feed per postcode and per watch. The feed holds one event per planned
  interruption that starts in the next 14 days.
- Two reminders on every event: 48 hours before the start, and 1 hour before the start.
- A text digest that lists each watch, its next planned window and the new-event count
  since the last check.
- A watch action and a watched-addresses card in the UI.

Out of scope:

- Email, SMS and push delivery. The calendar client owns delivery.
- A public subscription server. The feed answers one request and sets no cookie.
- Accounts. A watch is a local row, not a user.
- Automatic re-collect. The existing `collect` command keeps that job.

### 14.2 Calendar format

The feed follows RFC 5545. `outwatch/ics.py` builds it by hand with no third-party
package.

- `BEGIN:VCALENDAR` with `VERSION:2.0`, `PRODID:-//fuleinist//outwatch//EN`,
  `CALSCALE:GREGORIAN` and `METHOD:PUBLISH`.
- `X-WR-CALNAME` reads `outwatch planned interruptions - <label or postcode>`.
- One `VEVENT` per planned outage. The `UID` reads
  `<network_id>-<outage_id>@outwatch.fuleinist.dev` and stays stable across collects. A
  calendar client updates the event in place instead of adding a copy.
- `DTSTAMP` is the generation time in UTC. `DTSTART` and `DTEND` are the planned start
  and the planned end, converted to UTC.
- `SUMMARY` reads `Planned power interruption - <first suburb> (and N more)`.
- `DESCRIPTION` carries the network name, the customer count, the status, the local
  window and the source URL. It never carries fabricated text.
- `LOCATION` carries the suburb list and the state.
- Each event carries two `VALARM` blocks: `TRIGGER:-P2D` and `TRIGGER:-PT1H`, both with
  `ACTION:DISPLAY` and a `DESCRIPTION`.
- An event whose start is already in the past is dropped.
- An event with no planned end uses a 4 hour window from the start. The `DESCRIPTION`
  then says `End time assumed: the feed published a start only.`
- When the postcode resolves to a network that outwatch does not collect, the calendar is
  empty and `X-WR-CALNAME` says `not collected`. The response stays 200.

Matching rule. A planned record enters the feed only when it matches the postcode.

- Keep the record when `postcodes` contains the postcode.
- Keep the record when the network publishes no postcodes, and one of its suburbs
  equals one of the postcode's resolved suburbs under `casefold()`.
- Drop every other record. The lookup list may show the whole network, but the calendar
  never does. An unmatched record is not a local interruption.

When a network publishes neither a postcode nor a suburb for its records, no record can
be matched. The feed is then empty and the note says so by name:
`<network> does not publish a suburb or postcode per outage, so no planned interruption
can be matched to this address.`

Encoding rules:

- Lines end with CRLF.
- A content line folds at 75 octets or fewer. A continuation line starts with one space.
- Backslash, semicolon, comma and newline are escaped in text values.

### 14.3 Watch record

```
Watch:
  id: int
  postcode: str            # four digits
  label: str               # user text, may be ""
  created_at: str          # ISO 8601 with offset
  last_checked_at: str | None
  last_event_count: int
```

The store keeps watches in a `watches` table. `add_watch` rejects a duplicate postcode and
label pair. `delete_watch` returns False for an unknown id.

### 14.4 API

- `GET /api/watch` returns `{"watches": [Watch plus "planned"], "now"}`. The `planned`
  object carries `count`, `next_start_at` and `next_summary`, so the UI needs one call.
- `POST /api/watch` with `{"postcode": "3666", "label": "Home"}` returns 201 with the
  Watch. A bad postcode returns 400. A duplicate returns 409.
- `DELETE /api/watch?id=N` returns 200 `{"deleted": true}`. An unknown id returns 404.
- `GET /api/calendar?postcode=3666` returns 200 with
  `Content-Type: text/calendar; charset=utf-8` and
  `Content-Disposition: attachment; filename="outwatch-planned-3666.ics"`.
- `GET /api/calendar?watch=N` returns the same body for a saved watch.
- A bad postcode returns 400 with a JSON body. An unknown watch id returns 404.

The calendar response carries `Cache-Control: no-store`.

### 14.5 CLI

- `py -3 -m outwatch calendar --postcode 3666 [--out PATH]` writes the feed and prints the
  event count. It prints to stdout when `--out` is absent.
- `py -3 -m outwatch watch add --postcode 3666 [--label Home]`
- `py -3 -m outwatch watch list`
- `py -3 -m outwatch watch remove --id 1`
- `py -3 -m outwatch digest [--out PATH]` prints one line per watch and updates
  `last_checked_at` and `last_event_count`. It exits 0. It exits 1 when no watch exists.

### 14.6 UI

Tier B stays. The planned card gains two controls above the table:

- `Watch this postcode`, a button. It saves the watch and shows the result inline.
- `Add to calendar (.ics)`, a link to `/api/calendar?postcode=<pc>`.

A new supporting card `Watched addresses` lists each watch with the postcode, the label,
the planned count, the next window and a `Remove` button. The empty state reads
`No watched addresses yet` and offers the same action.

Behaviour:

- The calendar link stays a plain anchor with a `download` attribute. No blob URL, no CDN.
- `Remove` calls DELETE and re-renders. A failed call shows the error text.
- The card never blocks the hero action.
- No console error, and no horizontal overflow at 390 px.

### 14.7 Acceptance criteria

1. `py -3 -m unittest discover -s tests -v` passes, and the suite grows by at least 14
   tests.
2. `GET /api/calendar?postcode=3666` returns 200, the calendar content type, a body that
   starts with `BEGIN:VCALENDAR` and ends with `END:VCALENDAR\r\n`, and one `VEVENT` per
   planned outage for that postcode. Every `VEVENT` carries two `VALARM` blocks with
   `TRIGGER:-P2D` and `TRIGGER:-PT1H`.
3. No `VEVENT` carries a start in the past.
4. Every content line is 75 octets or fewer before the CRLF, and every continuation line
   starts with one space.
5. `GET /api/calendar?postcode=12` returns 400. `GET /api/calendar?postcode=2000` returns
   200 with zero `VEVENT` and a calendar name that says the network is not collected.
6. `POST /api/watch` returns 201. The row survives a server restart. A duplicate returns
   409. `DELETE` removes it.
7. `py -3 -m outwatch calendar --postcode 3666 --out <tmp>` exits 0. The file passes the
   same checks as criterion 2.
8. `py -3 -m outwatch digest` exits 0 and prints one line per watch.
9. The UI shows the watch button, the calendar link and the watched-addresses card. No
   console error. No horizontal overflow at 390 px.
10. No fabricated event, no fake suburb and no placeholder text.
11. `docs/screenshots/` holds a fresh desktop capture and a fresh mobile capture from the
    visual gate.

### 14.8 Limits

- A watch is local state on this server. It is not an account and it does not sync.
- The feed publishes the planned window, not a guarantee. A crew can cancel or delay a
  window. The calendar event carries the status from the last collect.
- Planned data exists only for networks that outwatch collects. NSW and QLD return an
  empty calendar with a named reason.
- A calendar client decides when a reminder fires. A phone that is off at the trigger time
  shows the reminder later.
