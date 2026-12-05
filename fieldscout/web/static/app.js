/* FieldScout web app — vanilla JS, no build step. */
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const STAGE_LABELS = [
  ["profile", "Profile"], ["discover", "Discover"], ["research", "Research"], ["qualify", "Qualify"],
  ["rank", "Rank"], ["compose", "Write"], ["export", "Export"],
];
const state = { meta: null, runId: null, run: null, lastEvent: 0, tab: "prospects", companies: [], selected: null, timer: null, tick: 0 };

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" }, ...opts,
    body: opts.body && typeof opts.body !== "string" ? JSON.stringify(opts.body) : opts.body,
  });
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try { const j = await res.json(); msg = j.detail || msg; } catch { /* keep status text */ }
    throw new Error(msg);
  }
  return res.json();
}

function toast(msg, kind = "info", ms = 4200) {
  const t = $("#toast");
  t.innerHTML = msg; t.dataset.kind = kind; t.hidden = false;
  clearTimeout(t._h); t._h = setTimeout(() => (t.hidden = true), ms);
}

const fmtTime = (iso) => iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
const fmtDate = (iso) => iso ? new Date(iso).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "";
const host = (u) => { try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return u || ""; } };

/* ------------------------------------------------------------------ meta & setup */
async function loadMeta() {
  const m = (state.meta = await api("/api/meta"));
  $("#org").textContent = m.organisation ? `for ${m.organisation}` : "";
  $("#industryList").innerHTML = m.industries.map((i) => `<option value="${esc(i.name)}">`).join("");
  $("#cityList").innerHTML = m.cities.map((c) => `<option value="${esc(c)}">`).join("");
  $("#targetInput").value = m.default_target;
  const pill = $("#modePill");
  pill.dataset.live = String(!m.test_mode);
  pill.textContent = m.test_mode ? `Test mode: sends go to ${m.test_email || "you (set TEST_EMAIL)"}` : "Live mode: sends go to businesses";
  const h = m.health;
  const rows = [
    ["Mistral key (research)", h.llm], ["Email via " + (h.email_provider === "smtp" ? "SMTP" : "Composio"), h.email_provider === "smtp" ? h.smtp : h.composio],
    ["LinkedIn browser session", h.linkedin_session], ["Google Sheets service account", h.google_sheets],
    ["Sender name", h.sender_name], ["Test email address", h.test_email], ["Test LinkedIn profile", h.test_linkedin],
  ];
  $("#setupList").innerHTML = rows.map(([k, ok]) =>
    `<li><span>${esc(k)}</span><span class="stamp ${ok ? "stamp-ok" : "stamp-warn"}">${ok ? "Ready" : "Not set"}</span></li>`).join("");
  const seq = (m.sequence || []).map((s) => `day ${s.day}: ${s.channel === "email" ? "email" : "LinkedIn"} ${s.kind.replace(/_/g, " ")}`);
  $("#sequenceNote").textContent = `Sequence: ${seq.join(", ")}. Follow-ups stop as soon as someone replies, opts out or bounces.`;
  if (!h.llm) $("#commandHint").innerHTML = "Add <code>MISTRAL_API_KEY</code> to <code>.env</code> before starting a run.";
  document.body.dataset.role = m.role;
  $("#signOut").hidden = !m.auth;
  if (m.role === "viewer") pill.textContent = m.readonly ? "Read-only showcase" : "Read-only access";
}

async function loadRuns(selectId) {
  const runs = await api("/api/runs");
  $("#runSelect").innerHTML = `<option value="">Past runs</option>` + runs.map((r) =>
    `<option value="${r.id}">#${r.id} ${esc(r.industry)} in ${esc(r.city)} (${esc(r.status)})</option>`).join("");
  const fromHash = Number(new URLSearchParams(location.hash.slice(1)).get("run"));
  const id = selectId || fromHash || (runs[0] && runs[0].id);
  if (id) openRun(id); else { $("#emptyState").hidden = false; $("#runView").hidden = true; }
}

/* ------------------------------------------------------------------ run view */
function openRun(id) {
  state.runId = Number(id); state.lastEvent = 0; state.selected = null; state.companies = [];
  $("#log").innerHTML = ""; closeDrawer();
  history.replaceState(null, "", `#run=${id}`);
  $("#runSelect").value = String(id);
  $("#emptyState").hidden = true; $("#runView").hidden = false;
  $("#dlXlsx").href = `/api/runs/${id}/download/xlsx`;
  $("#dlCsv").href = `/api/runs/${id}/download/csv`;
  clearTimeout(state.timer);
  poll(true);
}

async function poll(force = false) {
  if (!state.runId) return;
  try {
    const run = (state.run = await api(`/api/runs/${state.runId}`));
    renderTicket(run);
    const evs = await api(`/api/runs/${state.runId}/events?after=${state.lastEvent}`);
    if (evs.length) { appendLog(evs); state.lastEvent = evs[evs.length - 1].id; }
    const running = run.status === "running";
    state.tick++;
    if (force || !running || state.tick % 3 === 0 || evs.some((e) => e.stage === "outreach")) await refreshTab();
    state.timer = setTimeout(poll, running ? 2000 : 8000);
  } catch (e) {
    toast(esc(e.message), "error");
    state.timer = setTimeout(poll, 10000);
  }
}

function renderTicket(run) {
  $("#runTitle").textContent = `${run.industry} in ${run.city}`;
  const c = run.counts, u = run.usage || {};
  const statusText = {
    queued: "Queued", running: `Working: ${STAGE_LABELS.find(([k]) => k === run.stage)?.[1] || run.stage}`,
    done: "Finished", failed: `Failed: ${run.error || "see Activity"}`, stopped: "Stopped. Resume to continue where it left off.",
  }[run.status] || run.status;
  const took = run.started_at && run.finished_at ? Math.round((new Date(run.finished_at) - new Date(run.started_at)) / 60000) : null;
  $("#runStatus").textContent = [statusText, `run #${run.id}`, `target ${run.target}`,
    u.calls ? `${u.calls} model calls, about $${Number(u.cost_usd).toFixed(2)}` : null, took !== null ? `${took} min` : null].filter(Boolean).join(", ");
  $("#stopBtn").hidden = run.status !== "running";
  $("#resumeBtn").hidden = !["stopped", "failed"].includes(run.status);
  const msgs = c.messages || {};
  const counts = {
    profile: "targeting profile", discover: `${c.found} found`, research: `${c.researched} researched`,
    qualify: `${c.qualified} kept, ${c.dropped} rejected`, rank: `${c.ranked} ranked`,
    compose: `${Object.values(msgs).reduce((a, b) => a + b, 0)} messages`, export: "XLSX, CSV, Sheet",
  };
  const order = STAGE_LABELS.map(([k]) => k);
  const cur = run.stage === "done" ? order.length : order.indexOf(run.stage);
  $("#stages").innerHTML = STAGE_LABELS.map(([k, label], i) => {
    let st = i < cur || run.status === "done" ? "done" : i === cur ? "active" : "todo";
    if (i === cur && run.status === "failed") st = "failed";
    if (i === cur && run.status === "stopped") st = "todo";
    return `<li class="stage" data-state="${st}" ${st === "active" ? 'aria-current="step"' : ""}>
      <span class="stage-num">${i + 1}</span><span class="stage-name">${label}</span><span class="stage-count">${esc(counts[k])}</span></li>`;
  }).join("");
  $("#progressBar").style.width = `${Math.round((run.progress || 0) * 100)}%`;
  $("#countRanked").textContent = c.ranked || "";
  $("#countDropped").textContent = c.dropped || "";
  $("#countSent").textContent = msgs.sent || "";
}

function appendLog(evs) {
  const log = $("#log");
  const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 20;
  log.insertAdjacentHTML("beforeend", evs.map((e) =>
    `<li data-level="${esc(e.level)}"><time>${fmtTime(e.ts)}</time><span class="log-stage">${esc(e.stage || "")}</span><span>${esc(e.message)}</span></li>`).join(""));
  if (atBottom) log.scrollTop = log.scrollHeight;
}

/* ------------------------------------------------------------------ tabs */
async function refreshTab() {
  if (state.tab === "prospects") await renderProspects();
  if (state.tab === "outreach") await renderOutreach();
  if (state.tab === "rejected") await renderRejected();
}

function selectTab(name) {
  state.tab = name;
  $$(".tab").forEach((t) => t.setAttribute("aria-selected", String(t.dataset.tab === name)));
  $$("[role=tabpanel]").forEach((p) => (p.hidden = p.id !== `panel-${name}`));
  refreshTab();
}

async function renderProspects() {
  const rows = (state.companies = await api(`/api/runs/${state.runId}/companies?view=ranked`));
  const tb = $("#prospectTable tbody");
  const empty = $("#prospectEmpty");
  if (!rows.length) {
    tb.innerHTML = "";
    empty.hidden = false;
    empty.textContent = state.run?.status === "running"
      ? "Ranked businesses appear here once research and qualification finish. Follow progress in Activity."
      : "No ranked businesses in this run yet.";
    return;
  }
  empty.hidden = true;
  tb.innerHTML = rows.map((c) => {
    const p = c.contact;
    const sites = [c.n_sites ? `${c.n_sites} site${c.n_sites > 1 ? "s" : ""}` : "", c.workers_est ? `about ${c.workers_est} workers` : ""].filter(Boolean).join(", ");
    return `<tr data-id="${c.id}" tabindex="0" ${state.selected === c.id ? 'aria-current="true"' : ""}>
      <td class="num"><span class="rank">${c.rank ?? ""}</span></td>
      <td><span class="biz-name">${esc(c.name)}</span><span class="biz-sub">${esc(c.sub_type || "")}${c.website ? `, ${esc(host(c.website))}` : ""}</span>
        <span class="stamp ${c.verified ? "stamp-ok" : "stamp-bad"}">${c.verified ? "Business verified" : "Not verified"}</span></td>
      <td>${esc(sites || "unknown")}</td>
      <td>${p ? `${esc(p.name)}<span class="biz-sub">${esc(p.title || "")}</span><span class="stamp ${p.verified ? "stamp-ok" : "stamp-warn"}">${p.verified ? "Person verified" : "Check this person"}</span>` : '<span class="biz-sub">No named person found</span>'}</td>
      <td>${esc(c.first_channel || "")}</td>
      <td><span class="prio prio-${esc(c.priority)}">${esc(c.priority || "")}</span></td>
      <td class="num">${c.score != null ? Math.round(c.score) : ""}</td>
      <td><label class="toggle" onclick="event.stopPropagation()"><input type="checkbox" data-check="${c.id}" ${c.checked_by_human ? "checked" : ""} aria-label="I checked ${esc(c.name)}"> ${c.checked_by_human ? "Yes" : "No"}</label></td>
      <td><span class="status status-${esc(c.outreach_status)}">${esc(outreachLabel(c))}</span></td>
    </tr>`;
  }).join("");
}

function outreachLabel(c) {
  return ({ not_started: "Not started", in_sequence: `In sequence, ${c.sent} sent`, replied: "Replied", opted_out: "Opted out",
    bounced: "Bounced", finished: "Sequence finished", paused: "Paused" })[c.outreach_status] || c.outreach_status;
}

async function renderOutreach() {
  const rows = await api(`/api/outreach?run_id=${state.runId}`);
  $("#outreachEmpty").hidden = rows.length > 0;
  $("#outreachTable tbody").innerHTML = rows.map((m) => `<tr data-id="${m.company_id}">
      <td class="num">${m.rank ?? ""}</td><td>${esc(m.company)}</td>
      <td>${m.step}: ${esc(m.kind.replace(/_/g, " "))}</td><td>${m.channel === "email" ? "Email" : "LinkedIn"}</td>
      <td><span class="status status-${esc(m.status)}">${esc(m.status)}</span>${m.test_mode ? ' <span class="stamp stamp-warn">test</span>' : ""}</td>
      <td>${esc(m.sent_to || "")}${m.test_mode && m.intended_to ? `<span class="biz-sub">intended for ${esc(m.intended_to)}</span>` : ""}</td>
      <td>${esc(fmtDate(m.sent_at || m.scheduled_for))}</td>
      <td>${m.evidence ? `<a href="/api/evidence?path=${encodeURIComponent(m.evidence)}" target="_blank" rel="noopener" onclick="event.stopPropagation()">Screenshot</a>` : ""}${m.error ? `<span class="biz-sub">${esc(m.error)}</span>` : ""}</td>
    </tr>`).join("");
}

async function renderRejected() {
  const rows = await api(`/api/runs/${state.runId}/companies?view=dropped`);
  $("#rejectedTable tbody").innerHTML = rows.length ? rows.map((c) => `<tr data-id="${c.id}">
      <td><span class="biz-name">${esc(c.name)}</span>${c.website ? `<span class="biz-sub">${esc(host(c.website))}</span>` : ""}</td>
      <td>${esc(c.sub_type || "")}</td><td>${esc(c.drop_reason || "")}</td></tr>`).join("")
    : `<tr><td colspan="3" class="table-empty">Nothing rejected yet.</td></tr>`;
}

/* ------------------------------------------------------------------ drawer */
async function openDrawer(id) {
  state.selected = Number(id);
  $$("#prospectTable tbody tr").forEach((tr) => tr.toggleAttribute("aria-current", Number(tr.dataset.id) === state.selected));
  const c = await api(`/api/companies/${id}`);
  const d = $("#drawer");
  d.hidden = false;
  $("#drawerBody").innerHTML = drawerHtml(c);
  $("#drawerBody .drawer-close").focus();
}

function closeDrawer() {
  $("#drawer").hidden = true; state.selected = null;
  $$("#prospectTable tbody tr[aria-current]").forEach((tr) => tr.removeAttribute("aria-current"));
}

function drawerHtml(c) {
  const v = c.verification || {}, s = c.signals || {};
  const link = c.website || c.maps_url;
  const checks = [
    ["Website is live", v.website_live], ["Website shows this business name", v.name_on_website],
    ["Located in the target city", v.in_city_confirmed], ["Mapped on OpenStreetMap", v.on_openstreetmap],
    ["Has a LinkedIn company page", v.linkedin_company_page],
  ];
  const people = c.contacts.map((p) => `<div class="person">
      <span class="person-name">${esc(p.name)}</span><span class="person-role" data-role="${esc(p.role)}">${p.role === "primary" ? "Contact first" : p.role === "backup" ? "Backup" : ""}</span>
      <div class="biz-sub">${esc(p.title || "")}</div>
      <span class="stamp ${p.verified ? "stamp-ok" : "stamp-warn"}">${p.verified ? "Verified" : "Check by hand"}</span>
      <div class="biz-sub">${esc(p.verification_note || "")}</div>
      ${p.linkedin_url ? `<div><a href="${esc(p.linkedin_url)}" target="_blank" rel="noopener">LinkedIn profile</a></div>` : ""}
      ${p.email ? `<div>${esc(p.email)}</div>` : ""}
      ${p.source_url && p.source_url !== p.linkedin_url ? `<div class="biz-sub">Found on <a href="${esc(p.source_url)}" target="_blank" rel="noopener">${esc(host(p.source_url))}</a></div>` : ""}
    </div>`).join("") || "<p>No named decision-maker could be traced to a source, so none is listed. Use the generic email or phone below.</p>";
  const msgs = c.messages.map((m) => {
    const sent = m.status === "sent";
    return `<div class="msg" data-msg="${m.id}">
      <div class="msg-head"><strong>Step ${m.step}: ${m.channel === "email" ? "Email" : "LinkedIn"} ${esc(m.kind.replace(/_/g, " "))}</strong>
        <span class="status status-${esc(m.status)}">${esc(m.status)}${m.scheduled_for && !sent ? ` for ${esc(fmtDate(m.scheduled_for))}` : ""}${sent ? ` ${esc(fmtDate(m.sent_at))}` : ""}</span></div>
      ${m.channel === "email" ? `<input value="${esc(m.subject || "")}" aria-label="Subject" data-field="subject" ${sent ? "readonly" : ""}>` : ""}
      <textarea aria-label="Message text" data-field="body" ${sent ? "readonly" : ""}>${esc(m.body)}</textarea>
      <div class="msg-tools"><span>${m.channel === "linkedin" ? `${m.body.length} characters` : `to ${esc(m.intended_to || "no address found")}`}</span>
        ${sent ? "" : `<button class="btn" data-save="${m.id}" type="button">Save edit</button>`}</div>
    </div>`;
  }).join("") || "<p>No messages drafted yet.</p>";
  const sources = (c.sources || []).map((x) => `<li><span class="src-kind">${esc((x.kind || "").split(":")[0].replace(/_/g, " "))}:</span>
      <a href="${esc(x.url)}" target="_blank" rel="noopener">${esc(host(x.url))}</a> ${x.note ? `<span class="biz-sub">${esc(x.note)}</span>` : ""}</li>`).join("");
  return `
    <button class="btn drawer-close" type="button" data-close>Close</button>
    <p class="biz-sub">Rank ${c.rank ?? "not ranked"}, score ${c.score != null ? Math.round(c.score) : "n/a"}, priority ${esc(c.priority || "n/a")}</p>
    <h2>${esc(c.name)}</h2>
    ${link ? `<a href="${esc(link)}" target="_blank" rel="noopener">${esc(host(link))}</a>` : ""}
    <p>${esc(c.why || c.description || "")}</p>
    <dl class="facts">
      <dt>Type</dt><dd>${esc(c.sub_type || "")}</dd>
      <dt>Sites</dt><dd>${esc(c.sites_note || c.n_sites || "unknown")}</dd>
      <dt>Hands-on workers</dt><dd>${c.workers_est ? `about ${c.workers_est}` : "unknown"} <span class="biz-sub">${esc(c.workers_method || "")}</span></dd>
      <dt>We could record</dt><dd>${esc((c.tasks || []).join("; "))}</dd>
      <dt>First channel</dt><dd>${esc(c.first_channel || "")}</dd>
      <dt>Email</dt><dd>${esc((c.emails || []).join(", ") || "none found")}</dd>
      <dt>Phone</dt><dd>${esc((c.phones || []).join(", ") || "none found")}</dd>
      ${s.branches_quote ? `<dt>From their site</dt><dd>“${esc(s.branches_quote)}”</dd>` : ""}
    </dl>
    <label class="toggle" style="margin-top:1rem"><input type="checkbox" data-check="${c.id}" ${c.checked_by_human ? "checked" : ""}> I checked this business and person are real</label>
    ${c.edited_by_hand && c.edited_by_hand !== "No" ? `<p class="biz-sub">Edited by hand: ${esc(c.edited_by_hand.replace(/^Yes: /, ""))}</p>` : ""}

    <h3>Why the agent trusts it</h3>
    <p><span class="stamp ${v.company_verified ? "stamp-ok" : "stamp-bad"}">${v.company_verified ? "Business verified" : "Not verified"}</span> ${esc(v.note || "")}</p>
    <ul class="checklist">${checks.map(([k, ok]) => `<li data-ok="${!!ok}">${esc(k)}</li>`).join("")}</ul>

    <h3>People</h3>${people}

    <h3>Outreach</h3>
    <p class="biz-sub">Status: ${esc(outreachLabel({ ...c, sent: c.messages.filter((m) => m.status === "sent").length }))}.
      ${state.meta?.test_mode ? `Test mode is on, so sends go to ${esc(state.meta.test_email || "TEST_EMAIL")} and ${esc(state.meta.test_linkedin ? "your test LinkedIn profile" : "TEST_LINKEDIN_URL")}.` : "Live mode: sends go to this business."}</p>
    <div class="drawer-actions">
      <button class="btn btn-primary" type="button" data-send="${c.id}" ${c.outreach_status !== "not_started" ? "disabled" : ""}>Send first email and LinkedIn note</button>
      <button class="btn" type="button" data-mark="replied">Mark as replied</button>
      <button class="btn btn-danger" type="button" data-mark="opted_out">Mark as not interested</button>
    </div>
    ${msgs}

    <h3>Sources</h3><ul class="sources">${sources || "<li>None</li>"}</ul>`;
}

/* ------------------------------------------------------------------ events */
document.addEventListener("click", async (e) => {
  const t = e.target.closest("button, tr[data-id], [data-tab]");
  if (!t) return;
  try {
    if (t.matches("[data-tab]")) return selectTab(t.dataset.tab);
    if (t.matches("tr[data-id]")) return openDrawer(t.dataset.id);
    if (t.matches("[data-close]")) return closeDrawer();
    if (t.id === "stopBtn") { await api(`/api/runs/${state.runId}/stop`, { method: "POST" }); return toast("Stopping after the current step."); }
    if (t.id === "resumeBtn") { await api(`/api/runs/${state.runId}/resume`, { method: "POST" }); toast("Resumed."); return poll(true); }
    if (t.id === "modePill") { await loadMeta(); return $("#setupDialog").showModal(); }
    if (t.id === "sheetBtn") {
      t.disabled = true; toast("Writing the Google Sheet…");
      const r = await api(`/api/runs/${state.runId}/export`, { method: "POST", body: { sheets: true } });
      t.disabled = false;
      return r.sheet_url ? toast(`Google Sheet ready: <a href="${esc(r.sheet_url)}" target="_blank" rel="noopener">open it</a>`, "info", 12000)
        : toast(`Sheet not written: ${esc(r.sheet_error || "unknown error")}`, "error", 9000);
    }
    if (t.id === "followupBtn") { await api("/api/followups", { method: "POST", body: { run_id: state.runId } }); return toast("Checking replies and sending due follow-ups. Watch Activity."); }
    if (t.dataset.save) {
      const box = t.closest(".msg"); const body = {};
      $$("[data-field]", box).forEach((f) => (body[f.dataset.field] = f.value));
      await api(`/api/messages/${t.dataset.save}`, { method: "PATCH", body });
      return toast("Edit saved. The row is now marked as edited by hand.");
    }
    if (t.dataset.send) {
      t.disabled = true;
      await api(`/api/companies/${t.dataset.send}/outreach`, { method: "POST", body: { channels: ["email", "linkedin"] } });
      toast("Sending the first email and LinkedIn note. Follow-ups are scheduled.");
      setTimeout(() => openDrawer(t.dataset.send), 6000);
      return;
    }
    if (t.dataset.mark && state.selected) {
      await api(`/api/companies/${state.selected}/mark`, { method: "POST", body: { status: t.dataset.mark } });
      toast(t.dataset.mark === "replied" ? "Marked as replied. Follow-ups stopped." : "Marked as not interested. Follow-ups stopped.");
      return openDrawer(state.selected);
    }
  } catch (err) { toast(esc(err.message), "error", 8000); }
});

document.addEventListener("change", async (e) => {
  const cb = e.target.closest("[data-check]");
  if (cb) {
    try {
      await api(`/api/companies/${cb.dataset.check}`, { method: "PATCH", body: { checked_by_human: cb.checked } });
      $$(`[data-check="${cb.dataset.check}"]`).forEach((x) => (x.checked = cb.checked));
      toast(cb.checked ? "Marked as checked by you." : "Unmarked.");
      if (state.tab === "prospects") renderProspects();
    } catch (err) { toast(esc(err.message), "error"); }
  }
  if (e.target.id === "runSelect" && e.target.value) openRun(e.target.value);
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !$("#drawer").hidden) closeDrawer();
  if (e.key === "Enter" && e.target.matches("tr[data-id]")) openDrawer(e.target.dataset.id);
});

$("#newRunForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = $("#startBtn"); btn.disabled = true;
  try {
    const r = await api("/api/runs", { method: "POST", body: { industry: $("#industryInput").value, city: $("#cityInput").value, target: Number($("#targetInput").value) } });
    toast(`Run #${r.id} started.`);
    await loadRuns(r.id);
    selectTab("activity");
  } catch (err) { toast(esc(err.message), "error", 8000); }
  btn.disabled = false;
});

$("#outreachForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const channels = $$("#outreachForm input[type=checkbox]:checked").map((x) => x.value);
  if (!channels.length) return toast("Pick email, LinkedIn or both.", "error");
  try {
    await api(`/api/runs/${state.runId}/outreach`, { method: "POST", body: { top: Number($("#outreachTop").value), channels } });
    toast("Outreach started. Sends appear below as they happen.");
  } catch (err) { toast(esc(err.message), "error", 8000); }
});

loadMeta().then(() => loadRuns()).catch((e) => toast(esc(e.message), "error", 10000));
