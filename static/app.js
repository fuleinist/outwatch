const STORAGE_KEY = "outwatch:postcode";

const STATUS_LABELS = {
  live: { text: "Live", cls: "badge-live" },
  delayed: { text: "Delayed", cls: "badge-warn" },
  stale: { text: "Stale", cls: "badge-warn" },
  unavailable: { text: "Unavailable", cls: "badge-muted" },
  blocked: { text: "Blocked", cls: "badge-muted" },
  not_collected: { text: "Not collected", cls: "badge-muted" },
  not_covered: { text: "Not covered", cls: "badge-muted" },
  unknown: { text: "Unknown", cls: "badge-muted" },
};

const els = {
  form: document.getElementById("lookup-form"),
  input: document.getElementById("postcode-input"),
  formError: document.getElementById("form-error"),
  sampleBadge: document.getElementById("sample-badge"),
  coveragePill: document.getElementById("coverage-pill"),
  coverageSummary: document.getElementById("coverage-summary"),
  coverageBody: document.getElementById("coverage-body"),
  freshnessList: document.getElementById("freshness-list"),
  heroStatus: document.getElementById("hero-status"),
  statusBadge: document.getElementById("status-badge"),
  statusAge: document.getElementById("status-age"),
  statusHeadline: document.getElementById("status-headline"),
  statusDetail: document.getElementById("status-detail"),
  statusWarnings: document.getElementById("status-warnings"),
  activeCount: document.getElementById("active-count"),
  activeList: document.getElementById("active-list"),
  durationBars: document.getElementById("duration-bars"),
  plannedCount: document.getElementById("planned-count"),
  plannedList: document.getElementById("planned-list"),
  footerBuild: document.getElementById("footer-build"),
};

let lastServerNow = null;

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
    return "age unknown";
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
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleTimeString(undefined, {
    hour: "2-digit",
    minute: "2-digit",
  });
}

function badgeHtml(statusKey) {
  const info = STATUS_LABELS[statusKey] || { text: statusKey || "Unknown", cls: "badge-muted" };
  return `<span class="badge ${info.cls}">${esc(info.text)}</span>`;
}

function setSampleFlag(isSample) {
  if (els.sampleBadge) {
    els.sampleBadge.hidden = !isSample;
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

function renderCoverage(data) {
  lastServerNow = data.now || null;
  setSampleFlag(Boolean(data.sample_data));
  const nets = data.networks || [];
  const collected = nets.filter((n) => n.collected);
  const liveCount = collected.filter((n) => n.status === "live").length;

  els.coveragePill.className = `badge ${liveCount > 0 ? "badge-live" : "badge-warn"}`;
  els.coveragePill.textContent = `${collected.length} / ${nets.length} networks collected`;
  els.coverageSummary.textContent = `${liveCount} live now`;

  els.coverageBody.innerHTML = nets
    .map((n) => {
      const recText = n.collected ? String(n.record_count) : "—";
      return `<tr>
        <td><strong>${esc(n.name)}</strong><span class="net-note">${esc(n.note)}</span></td>
        <td class="mono-cell">${esc((n.states || []).join(", "))}</td>
        <td>${badgeHtml(n.status)}</td>
        <td class="mono-cell">${esc(recText)}</td>
      </tr>`;
    })
    .join("");

  if (collected.length === 0) {
    els.freshnessList.innerHTML = `<p class="empty-note">No networks configured for collection.</p>`;
    return;
  }

  els.freshnessList.innerHTML = collected
    .map((n) => {
      const fetchLine = n.fetched_at
        ? `Updated ${esc(formatTime(n.fetched_at))} (${esc(formatAge(n.age_seconds))}) · ${esc(n.record_count)} records`
        : "No successful snapshot yet";
      const errLine = n.error
        ? `<p class="freshness-error">Last error: ${esc(n.error)}</p>`
        : "";
      return `<div class="freshness-item">
        <div class="freshness-top">
          <span class="freshness-name">${esc(n.name)}</span>
          ${badgeHtml(n.status)}
        </div>
        <p class="freshness-meta">${fetchLine}</p>
        <p class="freshness-meta"><a href="${esc(n.source_url)}" target="_blank" rel="noreferrer">${esc(n.source_url)}</a></p>
        ${errLine}
      </div>`;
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
  const statusInfo = STATUS_LABELS[data.status] || STATUS_LABELS.unknown;

  els.heroStatus.className = "status-panel";
  els.statusBadge.className = `badge ${statusInfo.cls}`;
  els.statusBadge.textContent = statusInfo.text;
  els.statusAge.textContent = data.fetched_at
    ? `${formatAge(data.age_seconds)} · ${formatTime(data.fetched_at)}`
    : "";

  if (data.status === "unknown") {
    els.heroStatus.classList.add("status-not-covered");
    els.statusHeadline.textContent = "Unknown postcode";
    els.statusDetail.textContent = `Postcode ${data.postcode} did not match an Australian distribution area.`;
  } else if (data.status === "not_covered") {
    els.heroStatus.classList.add("status-not-covered");
    els.statusHeadline.textContent = "Not covered yet";
    els.statusDetail.textContent = netNames
      ? `${data.postcode} (${data.state}) maps to ${netNames}, which outwatch does not collect yet.`
      : `${data.postcode} (${data.state}) is not collected yet.`;
  } else if (data.status === "unavailable") {
    els.heroStatus.classList.add("status-unavailable");
    els.statusHeadline.textContent = "Data unavailable";
    const reason = data.error || "Upstream feed fetch failed";
    const agePart = data.fetched_at
      ? `Showing last good snapshot from ${formatTime(data.fetched_at)} (${formatAge(data.age_seconds)}).`
      : "No earlier snapshot is stored for this network.";
    els.statusDetail.textContent = `${netNames}: ${reason}. ${agePart}`;
  } else if (activeUnplanned.length > 0) {
    els.heroStatus.classList.add("status-outage");
    els.statusBadge.className = "badge badge-danger";
    els.statusBadge.textContent = `${statusInfo.text} · Outages active`;
    els.statusHeadline.textContent = "Power out near you";
    const custText =
      totalCustomers > 0
        ? `${totalCustomers.toLocaleString()} customers affected across `
        : "";
    els.statusDetail.textContent = `${custText}${activeUnplanned.length} active unplanned ${
      activeUnplanned.length === 1 ? "outage" : "outages"
    } on ${netNames} (${data.postcode}, ${data.state}).`;
  } else {
    els.heroStatus.classList.add("status-clear");
    els.statusHeadline.textContent = "No active outages reported";
    els.statusDetail.textContent = `${netNames} (${data.postcode}, ${data.state}) reported no active unplanned outages as of ${formatTime(
      data.fetched_at
    )}.`;
  }

  const warnings = data.warnings || [];
  if (warnings.length > 0) {
    els.statusWarnings.innerHTML = warnings.map((w) => `<li>${esc(w)}</li>`).join("");
    els.statusWarnings.hidden = false;
  } else {
    els.statusWarnings.innerHTML = "";
    els.statusWarnings.hidden = true;
  }
}

function renderActiveOutages(data) {
  const active = (data.outages || []).filter((o) => o.kind === "unplanned");
  els.activeCount.textContent = String(active.length);

  if (data.status === "not_covered" || data.status === "unknown") {
    els.activeList.innerHTML = `<p class="empty-note">No collected outage feed for postcode ${esc(data.postcode)}.</p>`;
    return;
  }
  if (active.length === 0) {
    const when = data.fetched_at ? ` (last checked ${formatTime(data.fetched_at)})` : "";
    els.activeList.innerHTML = `<p class="empty-note">No active unplanned outages reported${esc(when)}.</p>`;
    return;
  }

  els.activeList.innerHTML = active
    .map((o) => {
      const suburbs = (o.suburbs || []).length > 0 ? o.suburbs.join(", ") : "Area not specified";
      const cause = o.cause ? o.cause : "Cause not listed";
      const customers =
        typeof o.customers_affected === "number"
          ? o.customers_affected.toLocaleString()
          : "Not stated";
      return `<article class="outage-row">
        <div class="outage-row-top">
          <span class="outage-suburbs">${esc(suburbs)}</span>
          <span class="badge badge-danger">${esc(o.status)}</span>
        </div>
        <div class="outage-facts">
          <div><span class="fact-label">Cause</span><span class="fact-val">${esc(cause)}</span></div>
          <div><span class="fact-label">Customers</span><span class="fact-val">${esc(customers)}</span></div>
          <div><span class="fact-label">Started</span><span class="fact-val">${esc(formatTime(o.started_at))}</span></div>
          <div><span class="fact-label">Est. restore</span><span class="fact-val">${esc(formatTime(o.estimated_restore_at))}</span></div>
          <div><span class="fact-label">Last update</span><span class="fact-val">${esc(formatTime(o.updated_at))}</span></div>
        </div>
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
      const label =
        (o.suburbs || []).length > 0 ? o.suburbs.slice(0, 3).join(", ") : o.id;
      return { label, hours };
    })
    .sort((a, b) => b.hours - a.hours);

  const maxHours = Math.max(...rows.map((r) => r.hours), 1);

  els.durationBars.innerHTML = rows
    .map((r) => {
      const pct = Math.min(100, Math.max(3, Math.round((r.hours / maxHours) * 100)));
      return `<div class="bar-item">
        <div class="bar-label">${esc(r.label)}</div>
        <div class="bar-track-row">
          <div class="bar-track" aria-hidden="true">
            <div class="bar-fill" style="width: ${pct}%"></div>
          </div>
          <span class="bar-value">${r.hours.toFixed(1)} h</span>
        </div>
      </div>`;
    })
    .join("");
}

function renderPlannedOutages(data) {
  const planned = (data.outages || []).filter((o) => o.kind === "planned");
  els.plannedCount.textContent = String(planned.length);

  if (data.status === "not_covered" || data.status === "unknown") {
    els.plannedList.innerHTML = `<p class="empty-note">No collected schedule for postcode ${esc(data.postcode)}.</p>`;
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
      const windowText = `${formatClockOnly(o.started_at)} – ${formatClockOnly(o.estimated_restore_at)}`;
      const customers =
        typeof o.customers_affected === "number" ? o.customers_affected.toLocaleString() : "—";
      return `<tr>
        <td class="mono-cell">${esc(formatDateOnly(o.started_at))}</td>
        <td class="mono-cell">${esc(windowText)}</td>
        <td>${esc(suburbs)}</td>
        <td class="mono-cell">${esc(customers)}</td>
      </tr>`;
    })
    .join("");

  els.plannedList.innerHTML = `<table class="data-table">
    <thead>
      <tr>
        <th>Date</th>
        <th>Window</th>
        <th>Suburbs</th>
        <th>Cust.</th>
      </tr>
    </thead>
    <tbody>${rowsHtml}</tbody>
  </table>`;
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
  } catch (err) {
    showFormError(`Could not reach local outwatch server: ${err.message}`);
  }
}

async function init() {
  try {
    const [healthResp, covResp] = await Promise.all([
      fetch("/api/health"),
      fetch("/api/coverage"),
    ]);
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
    els.coveragePill.textContent = "Server unreachable";
  }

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

document.querySelectorAll(".chip[data-postcode]").forEach((btn) => {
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

init();
