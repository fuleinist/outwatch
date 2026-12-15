const STORAGE_KEY = "outwatch:postcode";

const STATUS_LABELS = {
  live: { text: "Live", cls: "state-live" },
  delayed: { text: "Delayed", cls: "state-warn" },
  stale: { text: "Stale", cls: "state-warn" },
  unavailable: { text: "Unavailable", cls: "state-muted" },
  blocked: { text: "Blocked", cls: "state-muted" },
  not_collected: { text: "Not collected", cls: "state-muted" },
  not_covered: { text: "Not covered", cls: "state-muted" },
  unknown: { text: "Unknown", cls: "state-muted" },
};

const els = {
  form: document.getElementById("lookup-form"),
  input: document.getElementById("postcode-input"),
  formError: document.getElementById("form-error"),
  sampleFlag: document.getElementById("sample-flag"),
  coverageLine: document.getElementById("coverage-line"),
  coverageSummary: document.getElementById("coverage-summary"),
  coverageBody: document.getElementById("coverage-body"),
  freshnessList: document.getElementById("freshness-list"),
  verdict: document.getElementById("verdict"),
  statusHeadline: document.getElementById("status-headline"),
  statusDetail: document.getElementById("status-detail"),
  statusState: document.getElementById("status-state"),
  statusAge: document.getElementById("status-age"),
  statusWarnings: document.getElementById("status-warnings"),
  activeCount: document.getElementById("active-count"),
  activeList: document.getElementById("active-list"),
  durationBars: document.getElementById("duration-bars"),
  plannedCount: document.getElementById("planned-count"),
  plannedList: document.getElementById("planned-list"),
  watchBtn: document.getElementById("watch-btn"),
  calendarLink: document.getElementById("calendar-link"),
  watchResult: document.getElementById("watch-result"),
  watchList: document.getElementById("watch-list"),
  watchEmpty: document.getElementById("watch-empty"),
  estimatesWindow: document.getElementById("estimates-window"),
  estimatesBody: document.getElementById("estimates-body"),
  historyWindow: document.getElementById("history-window"),
  historyBody: document.getElementById("history-body"),
  connectivityMethod: document.getElementById("connectivity-method"),
  batteryToggle: document.getElementById("battery-toggle"),
  connectivityBody: document.getElementById("connectivity-body"),
  continuityPreset: document.getElementById("continuity-preset"),
  continuityValues: document.getElementById("continuity-values"),
  continuityBuild: document.getElementById("continuity-build"),
  continuityBody: document.getElementById("continuity-body"),
  continuityMethod: document.getElementById("continuity-method"),
  footerBuild: document.getElementById("footer-build"),
};

let lastServerNow = null;
let verdictTimer = null;
let currentPostcode = null;
let connectivityRequestId = 0;

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function formatAge(seconds) {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) {
    return "Age unknown";
  }
  if (seconds < 60) return `${seconds}s ago`;
  const mins = Math.floor(seconds / 60);
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.floor(mins / 60);
  const remMins = mins % 60;
  if (hours < 24) return remMins > 0 ? `${hours}h ${remMins}m ago` : `${hours}h ago`;
  const days = Math.floor(hours / 24);
  return `${days}d ago`;
}

function formatDuration(minutes) {
  const total = Math.round(Number(minutes) || 0);
  if (total < 60) return `${total} m`;
  if (total < 1440) {
    const hours = Math.floor(total / 60);
    const remainder = total % 60;
    return remainder > 0 ? `${hours} h ${remainder} m` : `${hours} h`;
  }
  const days = Math.floor(total / 1440);
  const hours = Math.floor((total % 1440) / 60);
  return hours > 0 ? `${days} d ${hours} h` : `${days} d`;
}

function formatTime(iso) {
  if (!iso) return "Not stated";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatDateOnly(iso) {
  if (!iso) return "Not stated";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
  });
}

function formatClockOnly(iso) {
  if (!iso) return "Not stated";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleTimeString(undefined, {
    hour: "2-digit",
    minute: "2-digit",
  });
}

function statusInfo(key) {
  return STATUS_LABELS[key] || { text: key || "Unknown", cls: "state-muted" };
}

function stateHtml(key, textOverride) {
  const info = statusInfo(key);
  return `<span class="state ${info.cls}">${esc(textOverride ?? info.text)}</span>`;
}

function setSampleFlag(isSample) {
  if (els.sampleFlag) {
    els.sampleFlag.hidden = !isSample;
  }
}

function showFormError(msg) {
  els.formError.textContent = msg;
  els.formError.hidden = !msg;
}

function parseHashPostcode() {
  const hash = window.location.hash || "";
  const match = hash.match(/^#p=(\d{4})$/);
  return match ? match[1] : null;
}

function pulseVerdict() {
  els.verdict.classList.remove("is-entering");
  // Restart the entrance animation on each lookup result.
  void els.verdict.offsetWidth;
  els.verdict.classList.add("is-entering");
  window.clearTimeout(verdictTimer);
  verdictTimer = window.setTimeout(() => {
    els.verdict.classList.remove("is-entering");
  }, 320);
}

function renderCoverage(data) {
  lastServerNow = data.now || null;
  setSampleFlag(Boolean(data.sample_data));
  const nets = data.networks || [];
  const collected = nets.filter((n) => n.collected);
  const liveCount = collected.filter((n) => n.status === "live").length;

  els.coverageLine.textContent = `${collected.length} of ${nets.length} networks collecting, ${liveCount} live now`;
  els.coverageSummary.textContent = `${liveCount} live now`;

  els.coverageBody.innerHTML = nets
    .map((n) => {
      const recText = n.collected ? String(n.record_count) : "None";
      return `<tr>
        <td><strong>${esc(n.name)}</strong><span class="net-note">${esc(n.note)}</span></td>
        <td class="cell-num">${esc((n.states || []).join(", "))}</td>
        <td>${stateHtml(n.status)}</td>
        <td class="num">${esc(recText)}</td>
      </tr>`;
    })
    .join("");

  if (collected.length === 0) {
    els.freshnessList.innerHTML = `<p class="empty-note">No networks are configured for collection.</p>`;
    return;
  }

  els.freshnessList.innerHTML = collected
    .map((n) => {
      const fetchLine = n.fetched_at
        ? `Updated ${esc(formatTime(n.fetched_at))} · ${esc(formatAge(n.age_seconds))} · ${esc(
            n.record_count
          )} records`
        : "No successful snapshot yet";
      const errLine = n.error ? `<p class="feed-error">Last error: ${esc(n.error)}</p>` : "";
      return `<article class="feed">
        <div class="feed-head">
          <h3 class="feed-name">${esc(n.name)}</h3>
          ${stateHtml(n.status)}
        </div>
        <p class="feed-meta">${fetchLine}</p>
        <p class="feed-src"><a href="${esc(n.source_url)}" target="_blank" rel="noreferrer">${esc(
        n.source_url
      )}</a></p>
        ${errLine}
      </article>`;
    })
    .join("");
}

function renderHeroStatus(data) {
  const outages = data.outages || [];
  const activeUnplanned = outages.filter((o) => o.kind === "unplanned");
  const totalCustomers = activeUnplanned.reduce(
    (sum, o) => sum + (typeof o.customers_affected === "number" ? o.customers_affected : 0),
    0
  );
  const netNames = (data.networks || []).map((n) => n.name).join(", ");
  const info = statusInfo(data.status);

  let state = "idle";
  let headline = "Unknown postcode";
  let detail = "";

  if (data.status === "unknown") {
    state = "unknown";
    headline = "We do not know that postcode";
    detail = `Postcode ${data.postcode} does not match an Australian distribution area. Check the four digits and try again.`;
  } else if (data.status === "not_covered") {
    state = "not-covered";
    headline = "Not covered yet";
    detail = netNames
      ? `${data.postcode} (${data.state}) maps to ${netNames}, which outwatch does not collect yet.`
      : `${data.postcode} (${data.state}) is not collected yet.`;
  } else if (data.status === "unavailable") {
    state = "unavailable";
    headline = "Data unavailable";
    const reason = data.error || "The upstream feed fetch failed";
    const agePart = data.fetched_at
      ? `Showing the last good snapshot from ${formatTime(data.fetched_at)} (${formatAge(
          data.age_seconds
        )}).`
      : "No earlier snapshot is stored for this network.";
    detail = `${netNames}. ${reason}. ${agePart}`;
  } else if (activeUnplanned.length > 0) {
    state = "outage";
    headline = "Power is out near you";
    const custText = totalCustomers > 0 ? `${totalCustomers.toLocaleString()} customers affected across ` : "";
    detail = `${custText}${activeUnplanned.length} active unplanned ${
      activeUnplanned.length === 1 ? "outage" : "outages"
    } on ${netNames} (${data.postcode}, ${data.state}).`;
  } else {
    state = "clear";
    headline = "No outages reported";
    detail = `${netNames} (${data.postcode}, ${data.state}) reported no active unplanned outages as of ${formatTime(
      data.fetched_at
    )}.`;
  }

  els.verdict.dataset.state = state;
  els.statusHeadline.textContent = headline;
  els.statusDetail.textContent = detail;
  els.statusState.className = `state ${info.cls}`;
  els.statusState.textContent = info.text;
  els.statusAge.textContent = data.fetched_at
    ? `${formatAge(data.age_seconds)} · updated ${formatTime(data.fetched_at)}`
    : "";

  const warnings = data.warnings || [];
  if (warnings.length > 0) {
    els.statusWarnings.innerHTML = warnings.map((w) => `<li>${esc(w)}</li>`).join("");
    els.statusWarnings.hidden = false;
  } else {
    els.statusWarnings.innerHTML = "";
    els.statusWarnings.hidden = true;
  }

  pulseVerdict();
}

function renderActiveOutages(data) {
  const active = (data.outages || []).filter((o) => o.kind === "unplanned");
  els.activeCount.textContent = String(active.length);

  if (data.status === "not_covered" || data.status === "unknown") {
    els.activeList.innerHTML = `<p class="empty-note">No collected outage feed for postcode ${esc(
      data.postcode
    )}.</p>`;
    return;
  }
  if (active.length === 0) {
    const when = data.fetched_at ? ` (last checked ${formatTime(data.fetched_at)})` : "";
    els.activeList.innerHTML = `<p class="empty-note">No active unplanned outages reported${esc(
      when
    )}.</p>`;
    return;
  }

  els.activeList.innerHTML = active
    .map((o) => {
      const suburbs = (o.suburbs || []).filter(Boolean);
      const lead = suburbs.slice(0, 2);
      const rest = suburbs.slice(2);
      const place = lead.length > 0 ? lead.join(", ") : "Area not specified";
      const more =
        rest.length > 0
          ? `<p class="outage-more">Also affected: ${esc(rest.join(", "))}</p>`
          : "";
      const cause = o.cause ? o.cause : "Cause not listed";
      const customers =
        typeof o.customers_affected === "number"
          ? o.customers_affected.toLocaleString()
          : "Not stated";
      const est = o.estimate || null;
      const estimateHtml =
        est && est.label
          ? `<p class="outage-estimate">${esc(est.label)}${
              est.range_label
                ? ` <span class="estimate-range">${esc(est.range_label)}</span>`
                : ""
            }</p>`
          : "";
      return `<article class="outage">
        <div class="outage-head">
          <h3 class="outage-place">${esc(place)}</h3>
          <span class="state state-out">${esc(o.status)}</span>
        </div>
        ${more}
        <dl class="facts">
          <div><dt>Cause</dt><dd>${esc(cause)}</dd></div>
          <div><dt>Customers</dt><dd>${esc(customers)}</dd></div>
          <div><dt>Started</dt><dd>${esc(formatTime(o.started_at))}</dd></div>
          <div><dt>Estimated restore</dt><dd>${esc(formatTime(o.estimated_restore_at))}</dd></div>
          <div><dt>Last update</dt><dd>${esc(formatTime(o.updated_at))}</dd></div>
        </dl>
        ${estimateHtml}
      </article>`;
    })
    .join("");
}

function renderDurationBars(data) {
  const active = (data.outages || []).filter((o) => o.kind === "unplanned" && o.started_at);
  if (active.length === 0) {
    els.durationBars.innerHTML = `<p class="empty-note">No active unplanned outages to measure.</p>`;
    return;
  }

  const refMs = lastServerNow ? new Date(lastServerNow).getTime() : Date.now();
  const rows = active
    .map((o) => {
      const startMs = new Date(o.started_at).getTime();
      const hours = Number.isNaN(startMs) ? 0 : Math.max(0, (refMs - startMs) / 3600000);
      const label = (o.suburbs || []).length > 0 ? o.suburbs.slice(0, 3).join(", ") : o.id;
      return { label, hours };
    })
    .sort((a, b) => b.hours - a.hours);

  const maxHours = Math.max(...rows.map((r) => r.hours), 1);

  els.durationBars.innerHTML = rows
    .map((r) => {
      const ratio = Math.min(1, Math.max(0.03, r.hours / maxHours));
      return `<div class="bar">
        <span class="bar-label">${esc(r.label)}</span>
        <span class="bar-track" aria-hidden="true">
          <span class="bar-fill" style="transform: scaleX(${ratio.toFixed(3)})"></span>
        </span>
        <span class="bar-value">${r.hours.toFixed(1)} h</span>
      </div>`;
    })
    .join("");
}

function renderPlannedOutages(data) {
  const planned = (data.outages || []).filter((o) => o.kind === "planned");
  els.plannedCount.textContent = String(planned.length);

  if (data.status === "not_covered" || data.status === "unknown") {
    els.plannedList.innerHTML = `<p class="empty-note">No collected schedule for postcode ${esc(
      data.postcode
    )}.</p>`;
    return;
  }
  if (planned.length === 0) {
    els.plannedList.innerHTML = `<p class="empty-note">No scheduled interruptions in the next 14 days.</p>`;
    return;
  }

  const rowsHtml = planned
    .slice(0, 25)
    .map((o) => {
      const suburbs = (o.suburbs || []).length > 0 ? o.suburbs.join(", ") : "Area not specified";
      const windowText = `${formatClockOnly(o.started_at)} to ${formatClockOnly(
        o.estimated_restore_at
      )}`;
      const customers =
        typeof o.customers_affected === "number" ? o.customers_affected.toLocaleString() : "Not stated";
      return `<tr>
        <td class="cell-num">${esc(formatDateOnly(o.started_at))}</td>
        <td class="cell-num">${esc(windowText)}</td>
        <td>${esc(suburbs)}</td>
        <td class="num">${esc(customers)}</td>
      </tr>`;
    })
    .join("");

  els.plannedList.innerHTML = `<table class="data-table">
    <thead>
      <tr>
        <th scope="col">Date</th>
        <th scope="col">Window</th>
        <th scope="col">Suburbs</th>
        <th scope="col" class="num">Customers</th>
      </tr>
    </thead>
    <tbody>${rowsHtml}</tbody>
  </table>`;
}

function showWatchResult(message, isError = false) {
  if (!els.watchResult) {
    return;
  }
  els.watchResult.textContent = message || "";
  els.watchResult.classList.toggle("watch-result-error", Boolean(isError));
  els.watchResult.hidden = !message;
}

function syncWatchControls() {
  if (els.calendarLink && currentPostcode) {
    els.calendarLink.href = `/api/calendar?postcode=${encodeURIComponent(currentPostcode)}`;
  }
}

async function addWatch() {
  if (!currentPostcode) {
    showWatchResult("Look up a postcode first.");
    if (els.input) {
      els.input.focus();
    }
    return;
  }
  els.watchBtn.disabled = true;
  try {
    const resp = await fetch("/api/watch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ postcode: currentPostcode }),
    });
    const payload = await resp.json();
    if (!resp.ok) {
      showWatchResult(
        payload.error || `Could not save the watch (HTTP ${resp.status}).`,
        true
      );
      return;
    }
    const label = payload.label ? ` "${payload.label}"` : "";
    showWatchResult(
      `Watching ${payload.postcode}${label}. Add it to your calendar with the .ics link.`
    );
    await loadWatches();
  } catch (err) {
    showWatchResult(`Could not reach the local outwatch server: ${err.message}`, true);
  } finally {
    els.watchBtn.disabled = false;
  }
}

function watchRowHtml(watch) {
  const planned = watch.planned || {};
  const name = `${watch.postcode}${watch.label ? ` · ${watch.label}` : ""}`;
  const count = Number(planned.count) || 0;
  const countText =
    count === 1 ? "1 planned interruption" : `${count} planned interruptions`;
  const next = planned.next_start_at
    ? `next ${formatTime(planned.next_start_at)}`
    : "no window in the next 14 days";
  const summary = planned.next_summary ? ` · ${planned.next_summary}` : "";
  return `<div class="watch-row">
    <div class="watch-row-text">
      <span class="watch-name">${esc(name)}</span>
      <span class="watch-meta">${esc(countText)}, ${esc(next)}${esc(summary)}</span>
    </div>
    <button type="button" class="btn-remove" data-watch-id="${esc(watch.id)}">Remove</button>
  </div>`;
}

function renderWatches(watches) {
  if (!els.watchList) {
    return;
  }
  if (!Array.isArray(watches) || watches.length === 0) {
    els.watchList.innerHTML = `<p id="watch-empty" class="empty-note">No watched addresses yet. Look up a postcode, then use Watch this postcode above.</p>`;
    els.watchEmpty = document.getElementById("watch-empty");
    return;
  }
  els.watchList.innerHTML = watches.map(watchRowHtml).join("");
  els.watchEmpty = null;
}

async function loadWatches() {
  try {
    const resp = await fetch("/api/watch");
    const payload = await resp.json();
    if (!resp.ok) {
      els.watchList.innerHTML = `<p class="empty-note">${esc(
        payload.error || "Watch list is unavailable."
      )}</p>`;
      return;
    }
    renderWatches(payload.watches || []);
  } catch {
    els.watchList.innerHTML = `<p class="empty-note">Watch list is unavailable right now.</p>`;
  }
}

async function removeWatch(button) {
  const watchId = button.dataset.watchId;
  button.disabled = true;
  try {
    const resp = await fetch(`/api/watch?id=${encodeURIComponent(watchId)}`, {
      method: "DELETE",
    });
    const payload = await resp.json();
    if (!resp.ok) {
      showWatchResult(
        payload.error || `Could not remove the watch (HTTP ${resp.status}).`,
        true
      );
      button.disabled = false;
      return;
    }
    showWatchResult(`Removed watch ${watchId}.`);
    await loadWatches();
  } catch (err) {
    showWatchResult(`Could not reach the local outwatch server: ${err.message}`, true);
    button.disabled = false;
  }
}

const CONFIDENCE_LABELS = {
  ok: "Confident",
  early: "Early",
  insufficient: "Not enough cases",
};

function renderEstimates(summary, networkName) {
  if (els.estimatesWindow) {
    els.estimatesWindow.textContent = networkName || "";
  }
  if (!els.estimatesBody) {
    return;
  }
  const total = Number(summary && summary.total_samples) || 0;
  const buckets = (summary && summary.buckets) || [];
  if (!summary || total < 3 || buckets.length === 0) {
    const countLine =
      summary && total < 3
        ? `<p class="estimate-meta">${total} completed unplanned outage ${
            total === 1 ? "record" : "records"
          } so far.</p>`
        : "";
    els.estimatesBody.innerHTML =
      `<p class="estimate-note">Not enough completed outages yet to estimate restoration.</p>${countLine}`;
    return;
  }

  const windowInfo = summary.window || {};
  const windowText =
    windowInfo.from && windowInfo.to
      ? `Based on ${total} completed unplanned outages from ${formatDateOnly(
          windowInfo.from
        )} to ${formatDateOnly(windowInfo.to)}.`
      : `Based on ${total} completed unplanned outages.`;

  const rowsHtml = buckets
    .map((row) => {
      const thin = row.confidence === "insufficient";
      const label = CONFIDENCE_LABELS[row.confidence] || "Early";
      const median = thin ? "Not stated" : formatDuration(row.median_minutes);
      const range = thin
        ? "Not stated"
        : `${formatDuration(row.p10_minutes)} to ${formatDuration(row.p90_minutes)}`;
      return `<tr>
        <td>${esc(row.cause_bucket)}</td>
        <td class="num">${esc(row.n)}</td>
        <td class="num">${esc(median)}</td>
        <td class="num">${esc(range)}</td>
        <td>${esc(label)}</td>
      </tr>`;
    })
    .join("");

  els.estimatesBody.innerHTML = `<p class="estimate-meta">${esc(windowText)}</p>
    <div class="table-wrap">
      <table class="data-table estimate-table">
        <thead>
          <tr>
            <th scope="col">Cause</th>
            <th scope="col" class="num">Cases</th>
            <th scope="col" class="num">Median</th>
            <th scope="col" class="num">80% range</th>
            <th scope="col">Confidence</th>
          </tr>
        </thead>
        <tbody>${rowsHtml}</tbody>
      </table>
    </div>
    <p class="estimate-note">Estimate, not a promise. Distributor restoration times can move.</p>`;
}

async function loadEstimates(lookupData) {
  const collected = (lookupData.networks || []).filter((n) => n && n.collected);
  if (collected.length === 0) {
    renderEstimates(null, null);
    return;
  }
  const net = collected[0];
  try {
    const resp = await fetch(`/api/estimates?network=${encodeURIComponent(net.id)}`);
    const payload = await resp.json();
    if (!resp.ok) {
      renderEstimates(null, payload.network_name || net.name);
      return;
    }
    renderEstimates(payload.summary, payload.network_name || net.name);
  } catch {
    if (els.estimatesWindow) {
      els.estimatesWindow.textContent = "";
    }
    if (els.estimatesBody) {
      els.estimatesBody.innerHTML = `<p class="estimate-note">Estimate data is not available right now.</p>`;
    }
  }
}

function renderHistory(payload) {
  if (!els.historyBody) {
    return;
  }
  const windowDays = Number(payload && payload.window_days) || 365;
  const suburb = String((payload && payload.suburb) || "").trim();
  if (els.historyWindow) {
    els.historyWindow.textContent = suburb
      ? `${suburb} · Last ${windowDays} days`
      : `Last ${windowDays} days`;
  }

  const totals = (payload && payload.totals) || {};
  const count = Number(totals.outages) || 0;
  if (!payload || count === 0) {
    const note =
      payload && typeof payload.note === "string" && payload.note.trim()
        ? payload.note
        : "";
    const fallbackLine = suburb
      ? `No completed outages on record for ${suburb} in the last ${windowDays} days.`
      : `No completed outages on record in the last ${windowDays} days.`;
    const emptyLine = note || fallbackLine;
    els.historyBody.innerHTML = `<p class="empty-note">${esc(emptyLine)}</p>`;
    return;
  }

  const byMonth = Array.isArray(payload.by_month) ? payload.by_month : [];
  const nonZeroMonths = byMonth.filter((m) => Number(m.count) > 0);
  const zeroMonths = byMonth.filter((m) => Number(m.count) === 0).length;
  const sinceDate = payload.since ? formatDateOnly(payload.since) : "archive start";
  const zeroClause =
    zeroMonths > 0
      ? ` (${zeroMonths} ${zeroMonths === 1 ? "month" : "months"} with zero outages)`
      : "";
  const summaryLine = `${count} completed ${
    count === 1 ? "outage" : "outages"
  } on record since ${sinceDate}${zeroClause}.`;

  const statParts = [];
  if (totals.median_label) {
    statParts.push(`Median ${totals.median_label}`);
  }
  if (totals.p10_minutes !== null && totals.p10_minutes !== undefined && totals.p90_minutes !== null && totals.p90_minutes !== undefined) {
    statParts.push(
      `80% range ${formatDuration(totals.p10_minutes)} to ${formatDuration(totals.p90_minutes)}`
    );
  }
  if (totals.longest_minutes !== null && totals.longest_minutes !== undefined) {
    statParts.push(`Longest ${formatDuration(totals.longest_minutes)}`);
  }
  const statsHtml =
    statParts.length > 0
      ? `<p class="estimate-meta">${esc(statParts.join(" · "))}</p>`
      : "";

  const maxCount = Math.max(...nonZeroMonths.map((m) => Number(m.count) || 0), 1);
  const barsHtml =
    nonZeroMonths.length > 0
      ? `<div class="bar-list history-bars">${nonZeroMonths
          .map((m) => {
            const mCount = Number(m.count) || 0;
            const ratio = Math.min(1, Math.max(0.05, mCount / maxCount));
            const countText = mCount === 1 ? "1 outage" : `${mCount} outages`;
            return `<div class="bar">
              <span class="bar-label">${esc(m.month)}</span>
              <span class="bar-track" aria-hidden="true">
                <span class="bar-fill" style="transform: scaleX(${ratio.toFixed(3)})"></span>
              </span>
              <span class="bar-value">${esc(countText)}</span>
            </div>`;
          })
          .join("")}</div>`
      : "";

  const byCause = Array.isArray(payload.by_cause) ? payload.by_cause : [];
  const causeRowsHtml = byCause
    .map((row) => {
      const shareText = `${(Number(row.share || 0) * 100).toFixed(1)}%`;
      const medianText = row.median_label || "Not stated";
      return `<tr>
        <td>${esc(row.bucket)}</td>
        <td class="num">${esc(row.count)}</td>
        <td class="num">${esc(shareText)}</td>
        <td class="num">${esc(medianText)}</td>
      </tr>`;
    })
    .join("");
  const causeTableHtml =
    byCause.length > 0
      ? `<div class="table-wrap history-table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th scope="col">Cause</th>
                <th scope="col" class="num">Count</th>
                <th scope="col" class="num">Share</th>
                <th scope="col" class="num">Median</th>
              </tr>
            </thead>
            <tbody>${causeRowsHtml}</tbody>
          </table>
        </div>`
      : "";

  const confidenceHtml = payload.confidence_label
    ? `<p class="history-confidence">${esc(payload.confidence_label)}</p>`
    : "";
  const noteHtml = payload.note
    ? `<p class="estimate-note">${esc(payload.note)}</p>`
    : "";

  els.historyBody.innerHTML = `<p class="history-summary">${esc(
    summaryLine
  )}</p>${statsHtml}${barsHtml}${causeTableHtml}${confidenceHtml}${noteHtml}`;
}

async function loadHistory(postcode) {
  if (!els.historyBody) {
    return;
  }
  try {
    const resp = await fetch(`/api/history?postcode=${encodeURIComponent(postcode)}`);
    const payload = await resp.json();
    if (!resp.ok) {
      if (els.historyWindow) {
        els.historyWindow.textContent = "";
      }
      els.historyBody.innerHTML = `<p class="history-error">${esc(
        payload.error || `Suburb outage history is unavailable (HTTP ${resp.status}).`
      )}</p>`;
      return;
    }
    renderHistory(payload);
  } catch {
    if (els.historyWindow) {
      els.historyWindow.textContent = "";
    }
    els.historyBody.innerHTML = `<p class="history-error">Suburb outage history is not available right now.</p>`;
  }
}

const CONNECTIVITY_STATES = {
  up: { text: "Up", cls: "state-live", barCls: "holdover-fill-live" },
  likely_up: { text: "Likely up (estimate)", cls: "state-live", barCls: "holdover-fill-live" },
  running_on_battery: { text: "Running on battery", cls: "state-warn", barCls: "holdover-fill-warn" },
  degraded: { text: "Degraded (estimate)", cls: "state-warn", barCls: "holdover-fill-warn" },
  at_risk: { text: "At risk (estimate)", cls: "state-out", barCls: "holdover-fill-out" },
  down: { text: "Down", cls: "state-out", barCls: "holdover-fill-out" },
  battery_flat: { text: "Battery flat", cls: "state-out", barCls: "holdover-fill-out" },
  unknown: { text: "Unknown", cls: "state-muted", barCls: "holdover-fill-muted" },
};

const CONNECTIVITY_EMPTY_TEXT = "No active power outage. Nothing to check.";

function connectivityStateInfo(key) {
  return (
    CONNECTIVITY_STATES[key] || {
      text: key || "Unknown",
      cls: "state-muted",
      barCls: "holdover-fill-muted",
    }
  );
}

function connectivityChipHtml(stateKey) {
  const info = connectivityStateInfo(stateKey);
  return `<span class="state connectivity-chip ${info.cls}" data-state="${esc(
    stateKey || "unknown"
  )}">${esc(info.text)}</span>`;
}

function resetConnectivity() {
  if (els.connectivityMethod) {
    els.connectivityMethod.textContent = "";
    els.connectivityMethod.hidden = true;
  }
  if (els.connectivityBody) {
    els.connectivityBody.innerHTML = `<p class="empty-note">${esc(CONNECTIVITY_EMPTY_TEXT)}</p>`;
  }
}

function connectivityHoldoverHtml(mobile, power) {
  const remLow = mobile.remaining_low_minutes;
  const remHigh = mobile.remaining_high_minutes;
  const hasRemaining =
    remLow !== null &&
    remLow !== undefined &&
    remHigh !== null &&
    remHigh !== undefined;

  if (!hasRemaining) {
    const label = power && power.active ? "Unknown" : "Not discharging";
    return `<p class="connectivity-holdover-empty">Tower battery holdover: ${esc(label)}</p>`;
  }

  const highBound = Number(mobile.holdover_high_minutes) || 720;
  const elapsedRaw =
    mobile.elapsed_minutes !== null && mobile.elapsed_minutes !== undefined
      ? mobile.elapsed_minutes
      : power && power.elapsed_minutes;
  const elapsed = Math.max(0, Number(elapsedRaw) || 0);
  const ratio = Math.min(1, Math.max(0, elapsed / highBound));
  const info = connectivityStateInfo(mobile.state);
  const rangeText = `${formatDuration(remLow)} to ${formatDuration(remHigh)} left`;
  const elapsedText = `Elapsed ${formatDuration(elapsed)} of ${formatDuration(highBound)}`;

  return `<div class="connectivity-holdover">
    <div class="bar holdover-bar">
      <span class="bar-label">${esc(elapsedText)}</span>
      <span class="bar-track" aria-hidden="true">
        <span class="bar-fill ${info.barCls}" style="transform: scaleX(${ratio.toFixed(3)})"></span>
      </span>
      <span class="bar-value">${esc(rangeText)}</span>
    </div>
  </div>`;
}

function renderConnectivity(payload) {
  if (!els.connectivityBody) {
    return;
  }
  if (!payload || typeof payload !== "object") {
    resetConnectivity();
    return;
  }

  if (els.connectivityMethod) {
    const methodText = typeof payload.method === "string" ? payload.method.trim() : "";
    els.connectivityMethod.textContent = methodText;
    els.connectivityMethod.hidden = !methodText;
  }

  const power = payload.power || {};
  const fixed = payload.fixed_line || {};
  const mobile = payload.mobile || {};

  if (!power.active) {
    const unknownUncollected =
      fixed.state === "unknown" &&
      mobile.state === "unknown" &&
      typeof payload.note === "string" &&
      payload.note.trim();
    const emptyLine = unknownUncollected ? payload.note.trim() : CONNECTIVITY_EMPTY_TEXT;
    els.connectivityBody.innerHTML = `<p class="empty-note">${esc(emptyLine)}</p>`;
    return;
  }

  const fixedService = fixed.service ? `Fixed line (${fixed.service})` : "Fixed line (nbn)";
  const fixedSourceLabel = fixed.holdover_minutes
    ? "Source: nbn battery backup"
    : "Source: nbn power blackout";
  const fixedSourceHtml = fixed.source
    ? `<p class="connectivity-sources"><a href="${esc(
        fixed.source
      )}" target="_blank" rel="noreferrer">${esc(fixedSourceLabel)}</a></p>`
    : "";

  const mobileSources = Array.isArray(mobile.sources) ? mobile.sources.filter(Boolean) : [];
  const mobileSourceLinks = mobileSources
    .map((url, idx) => {
      const label = idx === 0 ? "Telstra tower backup" : "Mobile Network Hardening Program";
      return `<a href="${esc(url)}" target="_blank" rel="noreferrer">${esc(label)}</a>`;
    })
    .join(" · ");
  const mobileSourcesHtml = mobileSourceLinks
    ? `<p class="connectivity-sources">Sources: ${mobileSourceLinks}</p>`
    : "";
  const handsetHtml = mobile.note
    ? `<p class="connectivity-handset">${esc(mobile.note)}</p>`
    : "";

  const actions = Array.isArray(payload.actions)
    ? [...payload.actions]
        .sort((a, b) => (Number(a.priority) || 0) - (Number(b.priority) || 0))
        .slice(0, 4)
    : [];
  const actionsHtml =
    actions.length > 0
      ? `<div class="connectivity-actions-wrap">
          <h3 class="connectivity-subhead">Recommended actions</h3>
          <ol class="connectivity-actions">${actions
            .map((item) => `<li>${esc(item.text)}</li>`)
            .join("")}</ol>
        </div>`
      : "";

  const noteHtml =
    typeof payload.note === "string" && payload.note.trim()
      ? `<p class="connectivity-note">${esc(payload.note.trim())}</p>`
      : "";

  els.connectivityBody.innerHTML = `<div class="connectivity-rows">
    <article class="connectivity-row">
      <div class="connectivity-row-head">
        <h3 class="connectivity-service">${esc(fixedService)}</h3>
        ${connectivityChipHtml(fixed.state)}
      </div>
      <p class="connectivity-detail">${esc(fixed.label || "")}</p>
      ${fixedSourceHtml}
    </article>
    <article class="connectivity-row">
      <div class="connectivity-row-head">
        <h3 class="connectivity-service">Mobile</h3>
        ${connectivityChipHtml(mobile.state)}
      </div>
      <p class="connectivity-detail">${esc(mobile.label || "")}</p>
      ${connectivityHoldoverHtml(mobile, power)}
      ${handsetHtml}
      ${mobileSourcesHtml}
    </article>
  </div>${actionsHtml}${noteHtml}`;
}

async function loadConnectivity(postcode) {
  if (!els.connectivityBody) {
    return;
  }
  const reqId = ++connectivityRequestId;
  const hasBattery = Boolean(els.batteryToggle && els.batteryToggle.checked);
  const query = `/api/connectivity?postcode=${encodeURIComponent(postcode)}${
    hasBattery ? "&battery=1" : ""
  }`;
  try {
    const resp = await fetch(query);
    const payload = await resp.json();
    if (reqId !== connectivityRequestId) {
      return;
    }
    if (!resp.ok) {
      if (els.connectivityMethod) {
        els.connectivityMethod.textContent = "";
        els.connectivityMethod.hidden = true;
      }
      els.connectivityBody.innerHTML = `<p class="connectivity-error">${esc(
        payload.error || `Connectivity check is unavailable (HTTP ${resp.status}).`
      )}</p>`;
      return;
    }
    renderConnectivity(payload);
  } catch {
    if (reqId !== connectivityRequestId) {
      return;
    }
    if (els.connectivityMethod) {
      els.connectivityMethod.textContent = "";
      els.connectivityMethod.hidden = true;
    }
    els.connectivityBody.innerHTML = `<p class="connectivity-error">Connectivity check is not available right now.</p>`;
  }
}

const CONTINUITY_PRESETS = [
  { id: "generic", label: "Generic small business" },
  { id: "cafe", label: "Cafe or restaurant" },
  { id: "bakery", label: "Bakery" },
  { id: "butcher", label: "Butcher" },
  { id: "grocer", label: "Grocer" },
  { id: "pharmacy", label: "Pharmacy" },
  { id: "office", label: "Office" },
];

const CONTINUITY_MODES = {
  active: "Power is out now",
  scheduled: "Planned interruption ahead",
  clear: "No outage on record",
};

const CONTINUITY_STATE_CLASS = {
  safe: "state-live",
  on: "state-live",
  at_risk: "state-warn",
  lost: "state-out",
  off: "state-out",
  unknown: "state-muted",
};

let continuityRequestId = 0;
let continuityLoadedPreset = null;

function populateContinuityPresets() {
  if (!els.continuityPreset || els.continuityPreset.options.length > 0) {
    return;
  }
  els.continuityPreset.innerHTML = CONTINUITY_PRESETS.map(
    (preset) => `<option value="${esc(preset.id)}">${esc(preset.label)}</option>`
  ).join("");
}

function renderContinuityInputs(presetAssets) {
  if (!els.continuityValues) {
    return;
  }
  const items = Array.isArray(presetAssets) ? presetAssets : [];
  els.continuityValues.innerHTML = items
    .map((asset) => {
      const inputId = `continuity-asset-${asset.id}`;
      return `<label class="continuity-value-field" for="${esc(inputId)}">
        <span>${esc(asset.label)} (AUD)</span>
        <input
          id="${esc(inputId)}"
          type="number"
          min="0"
          step="10"
          inputmode="decimal"
          data-asset="${esc(asset.id)}"
        >
      </label>`;
    })
    .join("");
}

function collectContinuityStock() {
  if (!els.continuityValues) {
    return "";
  }
  const entries = [];
  const inputs = els.continuityValues.querySelectorAll("input[data-asset]");
  inputs.forEach((input) => {
    const raw = String(input.value || "").trim();
    if (!raw) {
      return;
    }
    const id = input.dataset.asset;
    if (id) {
      entries.push(`${id}:${raw}`);
    }
  });
  return entries.join(",");
}

function renderContinuity(payload) {
  if (!els.continuityBody || !payload || typeof payload !== "object") {
    return;
  }

  if (els.continuityMethod) {
    const methodText = typeof payload.method === "string" ? payload.method.trim() : "";
    els.continuityMethod.textContent = methodText;
    els.continuityMethod.hidden = !methodText;
  }

  const modeKey = payload.mode || "clear";
  const modeLabel = CONTINUITY_MODES[modeKey] || modeKey;
  const modeCls =
    modeKey === "active"
      ? "state-out"
      : modeKey === "scheduled"
        ? "state-warn"
        : "state-live";
  const modeHtml = `<p class="continuity-mode-line">
    <span class="state continuity-chip ${modeCls}" data-mode="${esc(modeKey)}">${esc(
    modeLabel
  )}</span>
  </p>`;

  const noteText = typeof payload.note === "string" ? payload.note.trim() : "";
  const noteHtml = noteText ? `<p class="continuity-note">${esc(noteText)}</p>` : "";

  const assets = Array.isArray(payload.assets) ? payload.assets : [];
  const rowsHtml = assets
    .map((asset) => {
      const valueText = `${(Number(asset.value_aud) || 0).toFixed(2)} AUD`;
      const holdText = asset.hold_label || "Unknown";
      const failsText = asset.fails_in_label || "Unknown";
      const stateLabel = asset.state_label || "Unknown";
      const stateCls = CONTINUITY_STATE_CLASS[asset.state] || "state-muted";
      return `<tr>
        <td>${esc(asset.label || asset.id || "Unknown")}</td>
        <td class="num">${esc(valueText)}</td>
        <td class="cell-num">${esc(holdText)}</td>
        <td class="cell-num">${esc(failsText)}</td>
        <td><span class="state ${stateCls}">${esc(stateLabel)}</span></td>
      </tr>`;
    })
    .join("");
  const tableHtml = `<div class="continuity-table-wrap">
    <table class="data-table continuity-table">
      <thead>
        <tr>
          <th scope="col">Item</th>
          <th scope="col" class="num">Value</th>
          <th scope="col">Holds for</th>
          <th scope="col">Fails in</th>
          <th scope="col">State</th>
        </tr>
      </thead>
      <tbody>${rowsHtml}</tbody>
    </table>
  </div>`;

  const risk = payload.risk || {};
  const riskBuckets = [
    { label: "Past the limit", value: Number(risk.value_lost_aud) || 0 },
    { label: "At the limit", value: Number(risk.value_at_risk_aud) || 0 },
    {
      label: "No published hold time",
      value: Number(risk.value_unquantified_aud) || 0,
    },
    {
      label: "At stake at the local median",
      value: Number(risk.value_projected_aud) || 0,
    },
  ].filter((bucket) => bucket.value > 0);
  const riskHtml =
    riskBuckets.length > 0
      ? `<dl class="continuity-risk">${riskBuckets
          .map(
            (b) =>
              `<div class="continuity-risk-row"><dt>${esc(b.label)}</dt>` +
              `<dd>${esc(`${b.value.toFixed(2)} AUD`)}</dd></div>`
          )
          .join("")}</dl>`
      : "";

  const clock = payload.outage_clock || {};
  const hasMedian =
    typeof clock.median_minutes === "number" && Number.isFinite(clock.median_minutes);
  const clockText = hasMedian
    ? `Typical completed outage here: ${formatDuration(clock.median_minutes)}`
    : clock.confidence_label || "No completed outages on record";
  const clockHtml = `<p class="continuity-clock">${esc(clockText)}</p>`;

  const actions = Array.isArray(payload.actions) ? payload.actions.slice(0, 8) : [];
  const actionsHtml =
    actions.length > 0
      ? `<div class="continuity-actions-wrap">
          <h3 class="continuity-subhead">Action list</h3>
          <ol class="continuity-actions">${actions
            .map((item) => `<li>${esc(item.text)}</li>`)
            .join("")}</ol>
        </div>`
      : "";

  const printHtml =
    `<button type="button" class="continuity-print">Print the one page plan</button>`;

  els.continuityBody.innerHTML =
    `${modeHtml}${noteHtml}${tableHtml}${riskHtml}${clockHtml}${actionsHtml}${printHtml}`;

  const printBtn = els.continuityBody.querySelector(".continuity-print");
  if (printBtn) {
    printBtn.addEventListener("click", () => {
      window.print();
    });
  }
}

async function loadContinuity(postcode, { withStock = false } = {}) {
  if (!els.continuityBody || !postcode) {
    return;
  }
  const reqId = ++continuityRequestId;
  const preset = (els.continuityPreset && els.continuityPreset.value) || "generic";
  const stock = withStock ? collectContinuityStock() : "";
  let query =
    `/api/continuity?postcode=${encodeURIComponent(postcode)}` +
    `&preset=${encodeURIComponent(preset)}`;
  if (withStock && stock) {
    query += `&stock=${encodeURIComponent(stock)}`;
  }

  try {
    const resp = await fetch(query);
    const payload = await resp.json();
    if (reqId !== continuityRequestId) {
      return;
    }
    if (!resp.ok) {
      els.continuityBody.innerHTML = `<p class="continuity-error">${esc(
        payload.error || `Continuity plan is unavailable (HTTP ${resp.status}).`
      )}</p>`;
      return;
    }
    const hasInputs = Boolean(
      els.continuityValues && els.continuityValues.querySelector("input[data-asset]")
    );
    const responsePreset = (payload.business && payload.business.preset) || preset;
    if (!hasInputs || continuityLoadedPreset !== responsePreset) {
      renderContinuityInputs(payload.preset_assets || []);
      continuityLoadedPreset = responsePreset;
    }
    renderContinuity(payload);
  } catch {
    if (reqId !== continuityRequestId) {
      return;
    }
    els.continuityBody.innerHTML =
      `<p class="continuity-error">Continuity plan is not available right now.</p>`;
  }
}

async function runLookup(postcode, updateHash = true) {
  const cleaned = String(postcode || "").trim();
  if (!/^\d{4}$/.test(cleaned)) {
    showFormError("Enter a four-digit Australian postcode (for example, 3082 or 6000).");
    return;
  }
  showFormError("");
  els.input.value = cleaned;

  try {
    localStorage.setItem(STORAGE_KEY, cleaned);
  } catch {
    // Ignore storage errors in restricted environments.
  }

  if (updateHash && window.location.hash !== `#p=${cleaned}`) {
    window.history.replaceState(null, "", `#p=${cleaned}`);
  }

  try {
    const resp = await fetch(`/api/lookup?postcode=${encodeURIComponent(cleaned)}`);
    const payload = await resp.json();
    if (!resp.ok) {
      showFormError(payload.error || `Lookup failed (HTTP ${resp.status})`);
      return;
    }
    setSampleFlag(Boolean(payload.sample_data));
    renderHeroStatus(payload);
    renderActiveOutages(payload);
    renderDurationBars(payload);
    renderPlannedOutages(payload);
    currentPostcode = cleaned;
    syncWatchControls();
    resetConnectivity();
    await loadEstimates(payload);
    await loadHistory(cleaned);
    await loadConnectivity(cleaned);
    await loadContinuity(cleaned, { withStock: false });
  } catch (err) {
    showFormError(`Could not reach the local outwatch server: ${err.message}`);
  }
}

async function init() {
  if (els.batteryToggle) {
    els.batteryToggle.checked = false;
  }
  resetConnectivity();
  try {
    const [healthResp, covResp] = await Promise.all([fetch("/api/health"), fetch("/api/coverage")]);
    if (healthResp.ok) {
      const health = await healthResp.json();
      lastServerNow = health.now || null;
      els.footerBuild.textContent = `outwatch v${health.version || "0.1.0"}`;
      setSampleFlag(Boolean(health.sample_data));
    }
    if (covResp.ok) {
      const cov = await covResp.json();
      renderCoverage(cov);
    }
  } catch {
    els.coverageLine.textContent = "Server unreachable";
  }

  await loadWatches();

  const hashPc = parseHashPostcode();
  let savedPc = null;
  try {
    savedPc = localStorage.getItem(STORAGE_KEY);
  } catch {
    savedPc = null;
  }

  const initialPc = hashPc || (savedPc && /^\d{4}$/.test(savedPc) ? savedPc : null);
  if (initialPc) {
    await runLookup(initialPc, Boolean(hashPc));
  }
}

els.form.addEventListener("submit", (event) => {
  event.preventDefault();
  runLookup(els.input.value, true);
});

document.querySelectorAll(".example[data-postcode]").forEach((btn) => {
  btn.addEventListener("click", () => {
    runLookup(btn.dataset.postcode, true);
  });
});

window.addEventListener("hashchange", () => {
  const hashPc = parseHashPostcode();
  if (hashPc) {
    runLookup(hashPc, false);
  }
});

els.watchBtn.addEventListener("click", () => {
  addWatch();
});

els.calendarLink.addEventListener("click", (event) => {
  if (!currentPostcode) {
    event.preventDefault();
    showWatchResult("Look up a postcode first.");
    if (els.input) {
      els.input.focus();
    }
  }
});

els.watchList.addEventListener("click", (event) => {
  const button = event.target.closest(".btn-remove");
  if (button) {
    removeWatch(button);
  }
});

if (els.batteryToggle) {
  els.batteryToggle.addEventListener("change", () => {
    if (currentPostcode) {
      loadConnectivity(currentPostcode);
    }
  });
}

document.addEventListener("DOMContentLoaded", () => {
  populateContinuityPresets();
});
if (document.readyState !== "loading") {
  populateContinuityPresets();
}

if (els.continuityPreset) {
  els.continuityPreset.addEventListener("change", () => {
    if (els.continuityValues) {
      els.continuityValues.innerHTML = "";
    }
    continuityLoadedPreset = null;
    if (currentPostcode) {
      loadContinuity(currentPostcode, { withStock: false });
    }
  });
}

if (els.continuityBuild) {
  els.continuityBuild.addEventListener("click", () => {
    if (currentPostcode) {
      loadContinuity(currentPostcode, { withStock: true });
    }
  });
}

init();