# outwatch â€” SPEC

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
- `outages(snapshot_id INTEGER, payload TEXT)` â€” normalised record JSON per row.
- `postcodes(postcode TEXT, suburb TEXT, network_name TEXT, state TEXT)`.

Keep the last 30 snapshots per network. Delete older rows on each collect.

Also write `data/latest.json`: the current normalised payload for every network. This is
the static, inspectable copy the UI can fall back to. Path is configurable for tests.

## 7. API

The server is Python 3.12 standard library only: `http.server.ThreadingHTTPServer` plus
`json`. No third-party packages. Bind `127.0.0.1` by default, `--host` and `--port` flags.

- `GET /api/health` â†’ `{"ok": true, "version": "0.1.0", "now": "<iso>"}`
- `GET /api/coverage` â†’ `{"networks": [{"id", "name", "states", "status", "fetched_at",
  "age_seconds", "record_count", "source_url", "note"}]}`
- `GET /api/lookup?postcode=3082` â†’
  `{"postcode", "state", "networks": [{"id", "name", "collected": bool, "status"}],
  "outages": [Outage], "fetched_at", "age_seconds", "state", "warnings": [str]}`
- `GET /api/outages?network=ausnet` â†’ `{"network", "state", "fetched_at", "outages"}`
- `GET /api/snapshots?network=ausnet&limit=10` â†’ recent snapshot metadata.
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

## 15. Suburb outage history (outagepostmortem)

Question: "how often does my suburb lose power, for how long, and why?"

The archive already exists. `collect` writes a completed-outage row for every unplanned
incident that the AusNet feed reports as restored (`feed_actual`). It also closes an
episode when an outage disappears from two consecutive snapshots (`observed_close`).
Nothing reads that table for a household decision yet.

### 15.1 Scope

In scope:

- One summary per suburb: count, median duration, p10 and p90 duration, longest
  duration, and the top cause bucket.
- A cause breakdown by the six fixed buckets.
- A month breakdown across the window, with zero-count months included.
- A short list of the most recent completed outages.
- A confidence label that reuses the existing thresholds.
- One API route, one CLI command, one UI card.

Out of scope:

- Geocoding, radius search, or a map.
- A prediction for the next outage.
- Cross-network aggregation into a single "risk score".
- Any write path. The history view is read-only.

### 15.2 Module `outwatch/history.py`

No third-party package. The module is pure: it takes samples, a suburb, a window and a
reference time. It never reads the clock.

```
normalise_suburb(name: str) -> str
suburb_history(
    samples: list[dict],
    *,
    suburb: str,
    days: int,
    now: datetime,
) -> dict
```

Match rule. A sample matches when any entry in its `suburbs` list equals the query
after `normalise_suburb` on both sides. `normalise_suburb` case-folds, collapses
internal whitespace to one space, strips the ends, and strips a trailing full stop. A
sample with an empty `suburbs` list never matches.

Window rule. A sample is in the window when its `started_at` parses to a time at or
after `now - days`. A sample with an unparseable `started_at` is excluded and counted in
`excluded_unparsed`. A sample with a duration outside 5 minutes to 21 days is excluded
and counted in `excluded_duration`.

### 15.3 Payload

```
{
  "postcode": "3082",
  "suburb": "Reservoir",
  "networks": [{"id": "ausnet", "name": "AusNet Services", "collected": true}],
  "window_days": 365,
  "since": "<iso>",
  "generated_at": "<iso>",
  "sample_data": false,
  "confidence": "ok",              # insufficient | early | ok
  "confidence_label": "Typical duration from 12 completed outages",
  "totals": {
    "outages": 12,
    "median_minutes": 95,
    "p10_minutes": 30,
    "p90_minutes": 240,
    "longest_minutes": 420,
    "median_label": "1 h 35 m",
    "top_cause": "weather"
  },
  "by_cause": [
    {"bucket": "weather", "count": 6, "share": 0.5, "median_minutes": 120,
     "median_label": "2 h"}
  ],
  "by_month": [
    {"month": "2026-01", "count": 2, "median_minutes": 60}
  ],
  "recent": [
    {"outage_id": "ausnet:INCD-1-U", "started_at": "<iso>",
     "duration_minutes": 90, "duration_label": "1 h 30 m",
     "cause_bucket": "weather", "cause": "Storm", "source": "feed_actual",
     "suburbs": ["Reservoir"]}
  ],
  "excluded_unparsed": 0,
  "excluded_duration": 0,
  "note": "<one sentence>"
}
```

Rules:

- `confidence` uses `confidence_for` from `estimate.py`. At `insufficient` the three
  duration fields and `median_label` are null. `by_cause` still lists the buckets that
  hold samples, with a null median.
- `by_cause` is sorted by count descending, then by bucket name. `share` is the count
  divided by `totals.outages`, rounded to 3 decimals. An empty cause string becomes
  `unknown` through `bucket_cause`.
- `by_month` holds one row per calendar month from the month of `since` to the month of
  `now`, ascending. A month with no sample carries `count: 0` and a null median.
- `recent` holds at most 5 completed outages, newest start first.
- `note` is a plain sentence that names the suburb and the window, and states the
  archive start when the first sample is later than `since`.

### 15.4 API

`GET /api/history?postcode=3082[&suburb=Reservoir][&days=365][&network=ausnet]`

- `postcode` is required and must be four digits. Otherwise 400.
- `days` defaults to 365. A value of 0 or below, or a non-integer, returns 400. A value
  above 1825 is clamped to 1825.
- `suburb` defaults to the first suburb that `lookup_postcode` resolves for the postcode.
  When nothing resolves, the response is 200 with zero totals and a note that names the
  missing mapping. It never returns a fabricated suburb.
- `network` is optional. When it is present and is not a collected network, the response
  is 200 with zero totals and the reason `not collected`. An unknown id returns 400.
- `sample_data` mirrors the server fixture flag.
- The handler reads SQLite through the existing store. It makes no network call.

### 15.5 CLI

`py -3 -m outwatch history --postcode 3082 [--suburb Reservoir] [--days 365] [--json] [--db PATH]`

- The text report prints one line per fact: suburb, window, sample count, confidence,
  median, p10 to p90, longest, and one line per cause bucket.
- `--json` prints the API payload.
- Exit 0 on success. Exit 1 when the postcode is invalid or the mapping is missing.

### 15.6 UI

Tier B stays. One new supporting card after "Restoration estimates":

- Heading `Suburb outage history`, with the window in the corner.
- A summary line: `<n> completed outages on record since <date>`.
- A month bar list. One bar per month with a count above zero, with the count and the
  month printed as text at the end of the bar. No bar is drawn for a zero month, but the
  zero months appear in the printed summary sentence.
- A cause table: bucket, count, share and median. A text fallback for the bars.
- The confidence label and the note.
- Empty state: `No completed outages on record for <suburb> in the last <n> days.` It
  must not draw a chart.

The card loads with the lookup. A failed history call leaves the rest of the page usable
and shows one inline error line.

### 15.7 Acceptance criteria

1. `py -3 -m unittest discover -s tests -v` passes, with at least 14 new tests.
2. `suburb_history` is pure: the same inputs return the same payload twice.
3. A sample with an empty `suburbs` list never matches.
4. Case and whitespace variants match. `Reservoir`, `reservoir` and ` RESERVOIR ` are
   one suburb.
5. Each confidence band is asserted: 2 samples, 5 samples and 9 samples.
6. `by_month` includes a zero month between two non-zero months.
7. `GET /api/history?postcode=3082` returns 200 and the payload keys above.
8. `GET /api/history?postcode=12` returns 400. `days=0` returns 400. `days=9999`
   clamps to 1825.
9. A not-collected postcode returns 200 with zero totals and a named reason.
10. `py -3 -m outwatch history --postcode 3082` exits 0 and prints the summary.
11. The UI shows the card, the confidence label and the empty state. No console error.
12. No horizontal overflow at 390 px. The visual gate passes at tier B.
13. No fabricated outage and no placeholder suburb.

## 16. Connectivity check (towerdown)

Question: "the power is out, so is my internet and mobile also down, and for how long
will the mobile link hold?"

A household decides between two plans: wait at home, or move somewhere with coverage.
The answer turns on two different things. The fixed line follows the premises power. The
mobile link follows the tower battery and the handset charge.

### 16.1 Honesty rule (read this first)

There is no public per-postcode carrier outage feed. The nbn outage endpoints return 404.
The Telstra status endpoints close the connection. The Optus endpoint returns 503. Do not
scrape a map, do not invent a carrier status and do not present a model output as a
measurement.

This feature reports two things, and labels each one:

- The **fixed line** is a documented dependency rule. Fixed-line nbn needs premises power,
  so the service stops when the power stops. That is a rule with a citation.
- The **mobile link** is an estimate from published tower battery figures. Every state
  carries its range and its source URL. The word "estimate" appears in the label.

Every payload carries `method` and `sources`. The UI prints the method line under the
card heading.

### 16.2 Module `outwatch/connectivity.py`

No third-party package. The module is pure. It never reads the clock, never opens a
socket and never touches the store.

```
HOLDOVER = {
    "mobile_low_minutes": 180,    # Telstra: 3 to 12 hours of battery backup
    "mobile_high_minutes": 720,
    "nbn_battery_minutes": 300,   # nbn fibre guide: about 5 hours including reserve
}

SOURCES = {
    "nbn_power": "https://www.nbnco.com.au/learn/what-happens-in-a-power-blackout",
    "nbn_battery": "https://www.nbnco.com.au/learn/network-technology/fibre-to-the-premises-explained-fttp/battery-back-up-information",
    "nbn_guide": "https://www.nbnco.com.au/content/dam/nbnco/documents/nbn-fibre-user-guide.pdf",
    "mobile_battery": "https://www.telstra.com.au/exchange/-mobile-networks-explained--why-your-mobile-signal-and-coverage-",
    "mobile_hardening": "https://www.infrastructure.gov.au/media-communications/phone/mobile-network-hardening-program",
}

assess_connectivity(
    *,
    postcode: str,
    state: str,
    outages: list[dict],
    now: datetime,
    has_battery_backup: bool = False,
) -> dict
```

Rules:

- `outages` holds normalised outage records, the same shape the lookup route returns.
  Only `kind == "unplanned"` records count. A planned record never raises a connectivity
  alarm.
- The assessment uses the earliest `started_at` among the active unplanned records. That
  is when the premises lost power.
- An unparseable or missing `started_at` makes the power duration unknown. Both states
  then become `unknown`. The reason names the missing start time.
- `elapsed_minutes` is `now - started_at` in whole minutes, floored at 0.
- `has_battery_backup` is the household's own declaration. It defaults to False.

### 16.3 Fixed-line state

| Condition | `state` | `label` |
|---|---|---|
| No active unplanned outage | `up` | `Your power is on, so your nbn service is on.` |
| Power out, no battery declared | `down` | `Your nbn service is off while the power is off.` |
| Power out, battery declared, elapsed under 300 min | `running_on_battery` | `Your nbn battery has about N minutes left.` |
| Power out, battery declared, elapsed at or over 300 min | `battery_flat` | `Your nbn battery is likely flat by now.` |
| Start time unknown | `unknown` | `The start time is missing, so the nbn state is unknown.` |

`remaining_minutes` is `max(0, 300 - elapsed_minutes)` when a battery is declared, and
null otherwise. `holdover_minutes` is 300 when a battery is declared, else null.

### 16.4 Mobile state

| Condition | `state` | `label` |
|---|---|---|
| No active unplanned outage | `up` | `Your power is on, so the mobile network is not affected by a power cut.` |
| Elapsed under 180 min | `likely_up` | `Mobile towers near you usually hold about 3 to 12 hours.` |
| Elapsed 180 to 720 min | `degraded` | `Tower backup is part used. Coverage may drop.` |
| Elapsed over 720 min | `at_risk` | `Tower batteries are likely flat. Expect no coverage.` |
| Start time unknown | `unknown` | `The start time is missing, so the mobile state is unknown.` |

`remaining_low_minutes` is `max(0, 180 - elapsed)` and `remaining_high_minutes` is
`max(0, 720 - elapsed)`. Both are null when the start time is unknown.

The handset is a separate line, always present: `Your phone needs its own charge. A
power cut also stops the charger.` It is not a state, it is a fixed note.

### 16.5 Actions

`actions` is an ordered list of `{"priority": int, "text": str}`. Emit only the rules
that fire:

1. Power out and fixed line `down`: `Your internet is already off. Use mobile data.`
2. Mobile `degraded` or `at_risk`: `Charge your phone now. Tower backup is finite.`
3. Fixed line `down` or `battery_flat`: `A landline over nbn will not work. Use a mobile for 000.`
4. Mobile `at_risk`: `If you need coverage, move towards a town or a major road.`
5. No active outage: no action. The list is empty.
6. Unknown start time: one action, `Check the outage start time on your network map, then run this again.`

Priority is 1 for the highest. Sort ascending.

### 16.6 Payload

```
{
  "postcode": "3082",
  "state": "VIC",
  "generated_at": "<iso>",
  "sample_data": false,
  "method": "Fixed line follows premises power. Mobile is an estimate from published tower battery figures.",
  "power": {
    "active": true,
    "outages": 1,
    "started_at": "<iso>" | null,
    "estimated_restore_at": "<iso>" | null,
    "elapsed_minutes": 185
  },
  "fixed_line": {
    "service": "nbn",
    "state": "down",
    "label": "<from the table>",
    "remaining_minutes": null,
    "holdover_minutes": null,
    "source": "https://www.nbnco.com.au/learn/what-happens-in-a-power-blackout"
  },
  "mobile": {
    "state": "degraded",
    "label": "<from the table>",
    "elapsed_minutes": 185,
    "holdover_low_minutes": 180,
    "holdover_high_minutes": 720,
    "remaining_low_minutes": 0,
    "remaining_high_minutes": 535,
    "note": "<the handset line>",
    "sources": ["<telstra url>", "<hardening url>"]
  },
  "actions": [{"priority": 1, "text": "<text>"}],
  "sources": {"<key>": "<url>"},
  "note": "<one sentence that names the postcode and the reason for the state>"
}
```

### 16.7 API

`GET /api/connectivity?postcode=3082[&battery=1]`

- A postcode that is not four digits returns 400 `{"error": "Invalid postcode"}`.
- `battery=1` sets `has_battery_backup` true. Any other value is false.
- The handler reads the same lookup path the existing routes use. It makes no network
  call.
- A postcode on a network that outwatch does not collect returns 200. `power.active` is
  false, both states are `unknown`, and the note names the missing network. Never invent
  an outage.
- A postcode with no resolved suburb still returns 200 with `power.active: false`.
- Register the route in `do_GET` next to `/api/history`. An unknown `/api/` path still
  returns the existing 404 body.

### 16.8 CLI

`py -3 -m outwatch connectivity --postcode 3082 [--battery] [--json] [--db PATH]`

- Text mode prints one line per fact: postcode and state, power status, fixed-line state
  and label, mobile state and label, the remaining range, then one line per action.
- `--json` prints the payload.
- Exit 0 on success. Exit 1 on an invalid postcode.

### 16.9 UI

Tier B stays. One new supporting card after `Suburb outage history`, heading
`Internet and phone`, with the method line under it in small text.

- Two rows, one per service. Each row: a name, a state chip with a text label, and the
  detail line. The state chip carries a text label, never colour alone.
- A holdover bar for the mobile row. The bar shows elapsed time against the 12 hour high
  bound, with the remaining range printed as text at the end. No fake axis.
- The action list, up to four lines, as a plain list.
- The empty state, when `power.active` is false: `No active power outage. Nothing to
  check.` No bar, no alarm colour.
- The card loads with the lookup. A failed call leaves the rest of the page usable and
  shows one inline error line.
- The battery toggle is one checkbox, `I have an nbn battery or a UPS`. It re-runs the
  call. It defaults to off and does not persist.

### 16.10 Acceptance criteria

1. `py -3 -m unittest discover -s tests -v` passes, with at least 14 new tests.
2. `assess_connectivity` is pure: the same inputs return an equal payload twice.
3. The fixed-line table is asserted at all five states.
4. The mobile table is asserted at 2 hours, 6 hours and 20 hours, plus the unknown case.
5. A planned outage alone never sets `power.active` true.
6. `elapsed_minutes` is floored at 0 for a future start time.
7. `GET /api/connectivity?postcode=12` returns 400.
8. `GET /api/connectivity?postcode=6000` returns 200 with the payload keys above.
9. A not-collected postcode returns 200, both states `unknown`, and a named reason.
10. `py -3 -m outwatch connectivity --postcode 3082` exits 0 and prints both states.
    An invalid postcode exits 1.
11. The UI shows the card, both chips and the action list. The empty state shows no bar.
    No console error. No horizontal overflow at 390 px.
12. The visual gate passes at tier B and `docs/screenshots/` gains a fresh capture.
13. Every number in the payload traces to a key in `SOURCES`.
14. No fabricated carrier outage and no invented protection window.

## 17. Small business continuity plan (outageproof)

Question: "the power is out, or will go out on Thursday, so what do I do with my stock,
in what order, and what will it cost?"

A household can wait out a power cut. A small business cannot. A cafe loses its chilled
display in four hours. A butcher loses a cold room. A pharmacy loses a vaccine fridge.
The owner needs a countdown and a decision, not an article.

This section reuses three records that outwatch already holds: the active unplanned
outage, the planned interruptions for the next 14 days, and the completed outage
durations for the suburb. It adds one thing: the owner's own equipment and stock values.

### 17.1 Honesty rule (read this first)

The hold times are published food-safety rules, not measurements of this business. The
plan states the rule, the source URL, and the assumption. It never presents a countdown
as a temperature reading.

- Never invent a loss probability. The plan reports value at risk, not expected loss.
- Never invent a hold time. An asset with no published hold time reports `unknown`, and
  its value goes into a separate bucket. It does not disappear.
- Never claim the food is still safe. After the hold time the plan says discard.
- Every hold time carries a `source` URL from the `SOURCES` table.

At build time the handoff must verify each URL. The confirmed 200 set is:
`foodstandards.gov.au/food-standards-code`, `foodauthority.nsw.gov.au` (root),
`healthdirect.gov.au/food-safety`, and the health.gov.au Strive for 5 page.
`foodsafety.gov/food-safety-charts/food-safety-during-power-outage` answers a script
with 403. That is a bot wall on a published page. Keep it as the freezer source and say
so in the README limits.

### 17.2 Module `outwatch/continuity.py`

No third-party package. The module is pure. It never reads the clock, never opens a
socket, and never touches the store.

```
HOLD_MINUTES = {
    "chilled_display": 240,      # 2 hour / 4 hour rule
    "cold_room": 240,            # same rule, applied to the food
    "freezer_full": 2880,        # 48 h
    "freezer_half": 1440,        # 24 h
    "hot_holding": 240,          # 2 hour / 4 hour rule
    "medicine_fridge": None,     # no published hold time, see 17.5
    "pos": 0,                    # direct power dependency
    "it_uplink": 0,              # direct power dependency
    "lights": 0,                 # direct power dependency
    "security_alarm": 0,         # direct power dependency
}

SOURCES = {
    "fsanz_code": "https://www.foodstandards.gov.au/food-standards-code",
    "nsw_food": "https://www.foodauthority.nsw.gov.au/",
    "healthdirect": "https://www.healthdirect.gov.au/food-safety",
    "freezer": "https://www.foodsafety.gov/food-safety-charts/food-safety-during-power-outage",
    "vaccine": "https://www.health.gov.au/resources/publications/national-vaccine-storage-guidelines-strive-for-5",
}
```

`ASSETS` is an ordered dict of asset definitions. Each entry has:

- `id`, `label`, `category` (`cold_chain` or `dependency`), `hold_minutes`,
  `source_key`, `rule` (one short sentence), `note` (optional short sentence).

Labels and rules:

| id | label | category | hold | rule |
|---|---|---|---|---|
| `chilled_display` | Chilled display | cold_chain | 240 | Above 5 Â°C for more than 4 hours, discard the food. |
| `cold_room` | Cold room | cold_chain | 240 | Above 5 Â°C for more than 4 hours, discard the food. |
| `freezer_full` | Freezer, full | cold_chain | 2880 | A full freezer holds about 48 hours if the door stays shut. |
| `freezer_half` | Freezer, half full | cold_chain | 1440 | A half full freezer holds about 24 hours if the door stays shut. |
| `hot_holding` | Hot holding | cold_chain | 240 | Below 60 Â°C for more than 4 hours, discard the food. |
| `medicine_fridge` | Medicine fridge | cold_chain | None | No published hold time. Keep the door shut and call the supplier. |
| `pos` | Point of sale and card terminal | dependency | 0 | The terminal stops when the power stops. |
| `it_uplink` | Internet and phone line | dependency | 0 | The service stops when the premises power stops. |
| `lights` | Lighting | dependency | 0 | The lights stop when the power stops. |
| `security_alarm` | Security alarm | dependency | 0 | Check the alarm after the power returns. |

`PRESETS` maps a preset id to a label and an ordered asset list:

| preset | label | assets |
|---|---|---|
| `generic` | Generic small business | `chilled_display`, `freezer_half`, `pos` |
| `cafe` | Cafe or restaurant | `chilled_display`, `freezer_half`, `hot_holding`, `pos`, `lights` |
| `bakery` | Bakery | `chilled_display`, `freezer_full`, `hot_holding`, `pos`, `lights` |
| `butcher` | Butcher | `cold_room`, `chilled_display`, `freezer_full`, `pos` |
| `grocer` | Grocer | `chilled_display`, `freezer_full`, `pos` |
| `pharmacy` | Pharmacy | `chilled_display`, `medicine_fridge`, `pos` |
| `office` | Office | `it_uplink`, `pos`, `lights` |

The preset only supplies default lines. A stock entry for an asset outside the preset
adds that line. An unknown asset id is an error.

Main entry point:

```
assess_continuity(
    *,
    postcode: str,
    state: str,
    preset: str,
    stock: dict[str, float],
    outages: list[dict],
    planned: list[dict],
    history_totals: dict | None,
    now: datetime,
) -> dict
```

Rules:

- `outages` holds normalised outage records, the same shape the lookup route returns.
  Only `kind == "unplanned"` records count. A planned record never sets the mode.
- `planned` holds planned records from `planned_outages_for_postcode`. The first record
  whose start is at or after `now` sets `next_planned`. The list is already sorted.
- `history_totals` is the `totals` block from `suburb_history`. It may be `None`.
- `stock` maps an asset id to a non-negative value in AUD. A missing asset has value 0.
- `now` must be timezone-aware. A naive value is treated as UTC.

### 17.3 Mode

| Condition | `mode` |
|---|---|
| One or more active unplanned outages | `active` |
| No active unplanned outage and a planned start in the future | `scheduled` |
| Neither | `clear` |

`active` wins over `scheduled`. A business cannot prepare for Thursday while it has no
power today.

`power` block, always present:

```
{"active": bool, "outages": int, "started_at": str|null,
 "elapsed_minutes": int|null, "estimated_restore_at": str|null}
```

`elapsed_minutes` is `now` minus the earliest parseable `started_at`, in whole minutes,
floored at 0. A missing or unparseable start makes it null.

`next_planned` block, or null:

```
{"starts_at": str, "ends_at": str|null, "minutes_to_start": int, "summary": str}
```

`minutes_to_start` is floored at 0. `summary` is `ics.summary_text(record)`.

### 17.4 Per-asset state

For `active` mode, `fails_in_minutes = hold_minutes - elapsed_minutes`.
For `scheduled` mode, `fails_in_minutes = minutes_to_start + hold_minutes`.
For `clear` mode, `fails_in_minutes = hold_minutes`.

`hold_minutes` may be null. Then `fails_in_minutes` is null.

Cold-chain state:

| Condition | `state` | `state_label` |
|---|---|---|
| `hold_minutes` is null | `unknown` | `No published hold time` |
| `active` mode, start time unknown | `unknown` | `Start time missing` |
| `fails_in_minutes` > 0 and no published planned duration | `safe` | `Safe for now` |
| `fails_in_minutes` == 0 | `at_risk` | `At the limit` |
| `fails_in_minutes` < 0 | `lost` | `Past the limit, discard` |

`fails_in_minutes` is always the time until the asset passes its limit. In `scheduled`
mode that value is positive for every known hold, because the power is still on. A
positive value alone would leave `at_risk` unreachable before the event. So in
`scheduled` mode a cold-chain line is `at_risk` when the planned record publishes an
`ends_at` and the published duration is at least the hold time. Otherwise it is `safe`.
The state then answers "will this survive the planned interruption".
`fails_in_minutes` still answers "when does it pass the limit".

Dependency state, where `hold_minutes` is 0:

| Condition | `state` | `state_label` |
|---|---|---|
| `mode` is `active` | `off` | `Off` |
| `mode` is not `active` | `on` | `On` |

A dependency asset ignores `fails_in_minutes` for its state. Keep the field, set it to 0
in `active` mode and to `hold` (0) otherwise.

Every asset line carries: `id`, `label`, `category`, `value_aud`, `hold_minutes`,
`hold_label`, `fails_in_minutes`, `fails_in_label`, `state`, `state_label`, `rule`,
`source`.

A dependency line carries `source: null`. Its stop is a wiring fact, not a published hold
time, so it must not cite a food-safety page. Every cold-chain line carries a URL from
`SOURCES`. That split is what acceptance criterion 19 checks.

`hold_label` and `fails_in_label` use `format_duration` from `outwatch.estimate`. A null
value gives `Unknown`. A negative value is written with a leading minus, using the
absolute value for the rest of the label.

### 17.5 Risk block

```
{
  "value_lost_aud": 0,
  "value_at_risk_aud": 2400.0,
  "value_unquantified_aud": 1800.0,
  "value_projected_aud": 4200.0,
  "currency": "AUD",
  "basis": "Owner-declared stock values. No loss probability is modelled."
}
```

- `value_lost_aud` sums `value_aud` where `state` is `lost`.
- `value_at_risk_aud` sums `value_aud` where `state` is `at_risk`.
- `value_unquantified_aud` sums `value_aud` where `state` is `unknown`. This bucket keeps
  the medicine fridge visible instead of hiding it.
- `value_projected_aud` sums `value_aud` where `hold_minutes` is not null and
  `history_totals["median_minutes"]` is not null and the median exceeds `hold_minutes`.
  It answers "what is at stake if this runs as long as the local median". It is 0 when
  the history is missing or the confidence is `insufficient`.

All four are floats rounded to 2 decimals.

### 17.6 Actions

`actions` is an ordered list of `{"priority": int, "when": str, "text": str, "why": str}`.
`when` is one of `now`, `before_start`, `at_start`, `after`. Emit only the rules that
fire. Sort by priority ascending, then keep the first 8.

1. `medicine_fridge` present, any mode: priority 1, `now`:
   `Do not throw out vaccines. Keep the door shut, label the stock and call your vaccine provider.`
   Why: `No published hold time exists, so the supplier decides, not this tool.`
2. `active` and any cold-chain `lost`: priority 1, `now`:
   `Discard chilled food that has been above 5 Â°C for more than 4 hours. Do not taste it.`
   Why: `2 hour / 4 hour rule.`
3. `active` and any cold-chain `at_risk` or `lost`: priority 2, `now`:
   `Keep every fridge and freezer door shut. Each opening loses the cold air you have left.`
   Why: `The hold time assumes the door stays shut.`
4. `active` and `pos` is `off`: priority 2, `now`:
   `Card payments are down. Switch to cash, and write orders on paper.`
   Why: `The terminal needs mains power.`
5. `active` and any cold-chain `safe`: priority 3, `now`:
   `Move the highest value chilled stock into the coldest unit you have.`
   Why: `The coldest unit buys the most time.`
6. `scheduled` and `minutes_to_start` <= 1440: priority 2, `before_start`:
   `Chill the stock down now, and freeze water bottles for the display.`
   Why: `A colder start buys the full hold time.`
7. `scheduled` and `minutes_to_start` <= 120: priority 3, `before_start`:
   `Stop chilled deliveries, and sell down the display.`
   Why: `Stock you do not receive is stock you cannot lose.`
8. `scheduled`, any: priority 4, `at_start`:
   `Print this plan before the power goes off. The printer needs power too.`
   Why: `The plan is useless on a dead screen.`
9. `clear` and any cold-chain asset: priority 5, `now`:
   `Check each fridge thermometer today, and write the reading on the plan.`
   Why: `A plan is only useful when the baseline is known.`
10. `clear`, any: priority 6, `now`:
    `Keep one torch, one thermometer and a cash float on the premises.`
    Why: `The three items the plan assumes.`

An invalid or missing history never changes the action list. History only feeds the risk
block and the note.

### 17.7 Timeline

`timeline` is an ordered list of `{"at_minutes": int, "at_label": str, "text": str}`.

- `active`: start at `elapsed_minutes` with `text: "Now"`. Add one entry per cold-chain
  asset with a known hold, at `elapsed_minutes + hold_minutes`, text
  `f"{label}: past the limit"`. Sort ascending and keep the first 6.
- `scheduled`: start at 0 with `text: "Now"`. Add one entry at `minutes_to_start` with
  `text: "Power off"`. Add one entry per cold-chain asset with a known hold, at
  `minutes_to_start + hold_minutes`. Sort ascending and keep the first 8.
- `clear`: empty list.

`at_label` is `format_duration(at_minutes)`.

### 17.8 Payload

```
{
  "postcode": "3082",
  "state": "VIC",
  "generated_at": "<iso>",
  "sample_data": false,
  "mode": "active",
  "method": "Hold times are published food-safety rules. Stock values are yours.",
  "business": {"preset": "cafe", "label": "Cafe or restaurant", "assets": 5},
  "preset_assets": [{"id": "chilled_display", "label": "Chilled display"}],
  "power": {...},
  "next_planned": {...} | null,
  "outage_clock": {
    "median_minutes": 190,
    "p90_minutes": 400,
    "confidence": "ok",
    "confidence_label": "Typical duration from 12 completed outages",
    "window_days": 365
  },
  "assets": [...],
  "risk": {...},
  "actions": [...],
  "timeline": [...],
  "sources": {"<key>": "<url>"},
  "note": "<one sentence>"
}
```

`outage_clock` is null-valued when `history_totals` is missing:
`{"median_minutes": null, "p90_minutes": null, "confidence": "insufficient",
"confidence_label": "No completed outages on record", "window_days": 365}`.

`preset_assets` lists every asset id and label of the chosen preset, in preset order. The
UI builds one value input per entry without a second route.

`note` is one sentence. It names the postcode, the mode, and the largest exposure.
Examples:

- active: `Postcode 3082 has no power for 185 minutes. 2400 dollars of chilled stock is past its limit.`
- scheduled: `Postcode 3082 has a planned interruption in 3 days. 1800 dollars of frozen stock is exposed.`
- clear: `Postcode 3082 has no outage on record. The typical completed outage here lasts 3 hours 10 minutes.`

Write money as a plain number and the word dollars. Do not embed a currency symbol in a
sentence that may be read aloud.

### 17.9 API

`GET /api/continuity?postcode=3082[&preset=cafe][&stock=chilled_display:2400,freezer_half:1800]`

- An invalid postcode returns 400 `{"error": "Invalid postcode"}`.
- An unknown preset returns 400 `{"error": "Unknown preset: <value>"}`.
- A malformed stock entry returns 400 `{"error": "Invalid stock entry: <token>"}`.
  A token is malformed when it has no colon, when the asset id is unknown, when the value
  is not a number, or when the value is negative or above 1,000,000.
- `preset` defaults to `generic`. An empty value is `generic`.
- `stock` defaults to an empty map. Whitespace around tokens is ignored. A repeated asset
  keeps the last value.
- The handler calls `build_lookup_payload` once, `planned_outages_for_postcode` once, and
  `build_history_payload` once with `days=365`. It makes no network call.
- A postcode on a network that outwatch does not collect returns 200. `mode` is `clear`,
  `outage_clock.median_minutes` is null, and the note names the missing network.
- Register the route in `do_GET` next to `/api/connectivity`.

`build_continuity_payload(ctx, postcode, preset, stock) -> dict` raises `ValueError` for
each 400 case, so the handler answers 400 with the message.

### 17.10 CLI

`py -3 -m outwatch continuity --postcode 3082 [--preset cafe] [--stock "chilled_display:2400,freezer_half:1800"] [--json] [--db PATH]`

- Text mode prints, in order: one header line with the postcode, state and preset, one
  mode line, one power line, one clock line, then one aligned line per asset, then the
  risk totals, then one numbered line per action, then the note.
- A missing asset value prints `0` dollars, not `Unknown`.
- `--json` prints the payload.
- Exit 0 on success. Exit 1 on an invalid postcode, an unknown preset, or a malformed
  stock entry. Write the reason to stderr.

### 17.11 UI

Tier B stays. One new supporting card after `Internet and phone`, heading
`Business continuity`, with the method line under it in small text.

- One preset select. It lists every `PRESETS` label, default `Generic small business`.
- One number input per asset in the selected preset, labelled with the asset label and
  the unit `AUD`. Changing the preset rebuilds the inputs and clears the values.
- One primary button, `Build the plan`. It calls the route and renders the result.
- The result shows: a mode chip with a text label, the power line, the clock line, the
  asset table, the risk line, and the action list.
- The asset table has a header row: `Item`, `Value`, `Holds for`, `Fails in`, `State`.
  Every row prints the state as text, never colour alone. On mobile the table stacks into
  one block per asset.
- The risk line prints all four buckets that are above zero, each with its label:
  `Past the limit`, `At the limit`, `No published hold time`, `At stake at the local
  median`. A bucket at zero is hidden.
- One secondary link, `Print the one page plan`. It opens the print dialog. The print
  stylesheet hides the rest of the page and prints the card at A4, one page.
- The empty state, when `mode` is `clear`: `No outage on record for this postcode. This is
  the standing plan.` The standing actions still show.
- The card loads only when the button is pressed. It never blocks the lookup.
- A failed call shows one inline error line and leaves the rest of the page usable.

### 17.12 Acceptance criteria

1. `py -3 -m unittest discover -s tests -v` passes, with at least 20 new tests.
2. `assess_continuity` is pure. The same inputs return an equal payload twice.
3. The cold-chain state table is asserted at all four states, for both `active` and
   `scheduled` mode.
4. A dependency asset reports `off` in `active` mode and `on` otherwise.
5. `medicine_fridge` reports `unknown`, and its value lands in `value_unquantified_aud`.
6. `value_projected_aud` is 0 when the history confidence is `insufficient`.
7. A planned outage never sets `mode` to `active`.
8. `active` beats `scheduled` when both are present.
9. `stock` parsing rejects a missing colon, an unknown asset, a negative value, and a
   value above 1,000,000.
10. `GET /api/continuity?postcode=12` returns 400.
11. `GET /api/continuity?postcode=3082&preset=nope` returns 400.
12. `GET /api/continuity?postcode=3082&stock=pos:abc` returns 400.
13. `GET /api/continuity?postcode=3082&preset=cafe` returns 200 with every key in 17.8.
14. `py -3 -m outwatch continuity --postcode 3082 --preset cafe` exits 0 and prints both
    the asset lines and the action list. `--json` prints valid JSON.
15. An invalid postcode on the CLI exits 1.
16. The UI builds a plan for a preset, shows the table, and shows the actions. No console
    error. No horizontal overflow at 390 px.
17. The print view fits one A4 page and hides the rest of the page.
18. The visual gate passes at tier B, and `docs/screenshots/` gains a fresh capture.
19. Every cold-chain hold time in the payload traces to a key in `SOURCES`. A dependency
    line carries `source: null`.
20. The README gains a `Business continuity` section and one new limits bullet.
21. `preset_assets` lists every asset of the chosen preset, in preset order, with the
    payload's asset lines using the same ids.
