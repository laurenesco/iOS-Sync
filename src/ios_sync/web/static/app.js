"use strict";
const view = document.getElementById("view");
const showError = (msg) => {
  document.getElementById("view").innerHTML = `<section><h2>Something went wrong</h2><p class="bad">${String(msg).replace(/[<>&]/g, "")}</p><p>Check the terminal running the server, then reload with Ctrl+F5.</p></section>`;
};
window.addEventListener("error", (e) => showError(e.message));
window.addEventListener("unhandledrejection", (e) => showError(e.reason && e.reason.message || e.reason));
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const api = async (url, opts) => {
  const r = await fetch(url, opts);
  let body = null;
  try { body = await r.json(); } catch (e) { /* not json */ }
  return { ok: r.ok, status: r.status, body };
};
const post = (url, data) => api(url, { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data || {}) });
const loading = (title, detail) => `<section><h2>${esc(title)}</h2>
  <p class="wait"><span class="spin"></span> <b>Please wait...</b> ${esc(detail)}</p></section>`;
const gb = (n) => (n == null ? "?" : (n / 1024 ** 3).toFixed(1) + " GB");

async function preflight() {
  view.innerHTML = loading("Pre-flight", "Checking the phone and reading its file list. This takes about 30-60 seconds with a full phone. Keep it unlocked.");
  const { body: p } = await api("/api/preflight");
  if (!p) { view.innerHTML = `<section><h2>Pre-flight</h2><p class="bad">The server did not answer. Check the terminal for errors and reload.</p></section>`; return; }
  view.innerHTML = `<section><h2>Pre-flight</h2>
    <p>Device: <b class="${p.device_connected ? "ok" : "bad"}">${p.device_connected ? "connected: " + esc(p.device_name) : "not connected"}</b></p>
    <p>Quality gate: <b class="${p.gate_ok ? "ok" : "bad"}">${p.gate_ok === null ? "not run" : p.gate_ok ? "pass" : "HALT"}</b></p>
    <ul>${p.gate_reasons.map((r) => `<li class="bad">${esc(r)}</li>`).join("")}</ul>
    <p>Free disk space: ${gb(p.free_disk_bytes)}</p>
    <label><input type="checkbox" id="keep" ${p.keep_originals_confirmed ? "checked" : ""}>
      Settings &gt; Photos &gt; Transfer to Mac or PC is set to <b>Keep Originals</b></label>
    <p><button id="scan">Scan and plan chunks</button></p><pre id="scanout"></pre></section>`;
  document.getElementById("keep").onchange = (e) => post("/api/preflight/confirm", { confirmed: e.target.checked });
  document.getElementById("scan").onclick = async () => {
    document.getElementById("scan").disabled = true;
    await post("/api/scan/start");
    watchScan();
  };
  watchScan(); // reattach if a scan is already running (or just finished) after a page reload
}

const fmtDur = (sec) => {
  if (sec == null) return "estimating...";
  const m = Math.floor(sec / 60), s = sec % 60;
  return m >= 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : m ? `${m} min ${s} s` : `${s} s`;
};
const num = (n) => Number(n).toLocaleString();
let scanTimer = null;

function scanResultHtml(r) {
  if (!r.ok && r.reasons) {
    return `<p class="bad">Stopped by the quality gate. Nothing was recorded.</p><ul>${r.reasons.map((x) => `<li class="bad">${esc(x)}</li>`).join("")}</ul>`;
  }
  const chunkRows = Object.entries(r.chunks || {}).sort().map(([id, n]) => `<tr><td>${esc(id)}</td><td>${n}</td></tr>`).join("");
  const errs = (r.errors || []).length ? `<p class="bad">${r.errors.length} unit(s) could not be dated and were left out:</p><pre>${esc(r.errors.slice(0, 20).join("\n"))}</pre>` : "";
  return `<p class="ok"><b>Done.</b> ${num(r.files)} files in ${num(r.units)} units, planned into ${Object.keys(r.chunks || {}).length} chunks.</p>${errs}
    <table><tr><th>Chunk</th><th>Units</th></tr>${chunkRows}</table><p>Open <b>Chunks</b> to pick one.</p>`;
}

async function watchScan() {
  const out = document.getElementById("scanout"), btn = document.getElementById("scan");
  if (!out) return;
  clearTimeout(scanTimer);
  const { body: p } = await api("/api/scan/progress");
  if (!p || p.status === "idle") { btn.disabled = false; return; }
  if (!["running", "done", "failed"].includes(p.status)) {
    btn.disabled = false;
    out.innerHTML = `<p class="bad"><b>The server does not support this page yet.</b> It is probably still running old code. Stop it (Ctrl+C in its terminal) and start it again: <code>python -m ios_sync.web</code>, then reload this page.</p>`;
    return;
  }
  if (p.status === "running") {
    btn.disabled = true;
    const known = p.total != null;
    const pct = known && p.total ? Math.round((p.done / p.total) * 100) : null;
    const step = p.phase === "listing" ? "Step 1 of 2: reading the phone's file list" : "Step 2 of 2: reading capture dates to plan chunks";
    const count = p.phase === "listing" ? `${num(p.done)} files found so far` : `${num(p.done)} of ${num(p.total)} units (${pct}%)`;
    const eta = p.phase === "dating" ? ` &middot; about ${fmtDur(p.eta_seconds)} left (rough estimate)` : "";
    out.innerHTML = `<p><b>${step}</b></p>
      <progress max="1" ${known ? `value="${p.done / (p.total || 1)}"` : ""}></progress>
      <p>${count} &middot; ${fmtDur(p.elapsed_seconds)} elapsed${eta}</p>
      <p>Please wait and do not unplug or lock the phone. You can reload this page; the scan keeps going.</p>`;
    scanTimer = setTimeout(watchScan, 1000);
    return;
  }
  btn.disabled = false;
  out.innerHTML = p.status === "failed"
    ? `<p class="bad">Scan failed: ${esc(p.error)}</p>`
    : scanResultHtml(p.result || {});
}

async function chunks() {
  view.innerHTML = loading("Chunks", "Loading...");
  const { body } = await api("/api/chunks");
  view.innerHTML = `<div id="detail"></div><section><h2>Chunks</h2><table><tr><th>Chunk</th><th>Items</th><th>Status</th><th></th></tr>
    ${body.chunks.map((c) => `<tr><td>${esc(c.chunk_id)}</td><td>${c.items}</td><td>${esc(c.status)}</td>
      <td><button data-run="${esc(c.chunk_id)}">Run</button>
      <button data-report="${esc(c.chunk_id)}">Report</button>
      <button data-del="${esc(c.chunk_id)}">Deletion</button></td></tr>`).join("")}</table></section>`;
  view.querySelectorAll("[data-run]").forEach((b) => (b.onclick = () => runChunk(b.dataset.run)));
  view.querySelectorAll("[data-report]").forEach((b) => (b.onclick = () => report(b.dataset.report)));
  view.querySelectorAll("[data-del]").forEach((b) => (b.onclick = () => deletion(b.dataset.del)));
  if (body.active_job && body.active_job.status === "running") watchJob(body.active_job.chunk_id);
}

// Show something in the panel at the top of the page and bring it into view.
function show(html) {
  const d = document.getElementById("detail");
  d.innerHTML = html;
  d.scrollIntoView({ behavior: "smooth", block: "start" });
  return d;
}

const jobLine = (j) => `${j.status}: ${j.done}/${j.total} ${(j.reasons || []).join("; ")}`;

// Follow a copy job by polling (used when the page is reloaded while a copy is running).
async function watchJob(id) {
  const base = `/api/chunks/${encodeURIComponent(id)}`;
  const { body: j } = await api(base + "/job");
  if (!j) return;
  show(`<section><h3>Copying ${esc(id)}</h3><progress id="bar" value="${j.done}" max="${j.total || 1}"></progress>
    <p id="msg">${j.total ? esc(jobLine(j)) : "Starting: checking the phone and finding this chunk's files (about a minute)..."}</p></section>`);
  if (j.status === "running") setTimeout(() => watchJob(id), 1500);
  else document.getElementById("msg").textContent = copyDone(id, j);
}

const copyDone = (id, j) => j.status === "done" && !(j.reasons || []).length
  ? `Finished ${id}: ${j.done}/${j.total} copied and verified. Next: click Report to check it, then Deletion.`
  : `${jobLine(j)} Click Report for details.`;

async function runChunk(id) {
  show(`<section><h3>Copying ${esc(id)}</h3><p class="wait"><span class="spin"></span> <b>Please wait...</b> Starting: checking the phone and finding this chunk's files. This takes about a minute with a full phone, then the bar starts moving. Keep the phone unlocked.</p></section>`);
  const r = await post(`/api/chunks/${encodeURIComponent(id)}/run`);
  if (!r.ok) { show(`<section class="bad">${esc((r.body && r.body.detail) || "Could not start the copy.")}</section>`); return; }
  show(`<section><h3>Copying ${esc(id)}</h3><progress id="bar" value="0" max="1"></progress>
    <p id="msg"><span class="spin"></span> Checking the phone and finding this chunk's files (about a minute)...</p><button id="pause">Pause</button><button id="resume">Resume</button></section>`);
  const base = `/api/chunks/${encodeURIComponent(id)}`;
  document.getElementById("pause").onclick = () => post(base + "/pause");
  document.getElementById("resume").onclick = () => post(base + "/resume");
  const es = new EventSource(base + "/events");
  const upd = (e) => {
    const j = JSON.parse(e.data);
    const bar = document.getElementById("bar");
    bar.max = j.total || 1; bar.value = j.done || 0;
    document.getElementById("msg").textContent = j.status === "done" ? copyDone(id, j) : jobLine(j);
  };
  ["start", "progress", "paused", "resumed", "problem"].forEach((k) => es.addEventListener(k, upd));
  es.addEventListener("done", (e) => { upd(e); es.close(); });
}

async function report(id) {
  show(`<section><p class="wait"><span class="spin"></span> <b>Loading report for ${esc(id)}...</b></p></section>`);
  const { body: r } = await api(`/api/chunks/${encodeURIComponent(id)}/report`);
  show(`<section><h3>Verification report: ${esc(id)}</h3>
    <p>${r.verified}/${r.total} verified. ${r.clean ? '<b class="ok">No flagged items</b>' : '<b class="bad">Flagged items</b>'}</p>
    <table>${r.flagged.map((f) => `<tr><td>${esc(f.device_path)}</td><td>${esc(f.state)}</td><td>${esc(f.reason)} ${esc(f.flags.join(", "))}</td></tr>`).join("")}</table></section>`);
}

async function deletion(id) {
  const base = `/api/chunks/${encodeURIComponent(id)}`;
  const { body: d } = await api(base + "/deletion");
  const range = d.date_range.first ? `${esc(d.date_range.first)} to ${esc(d.date_range.last)}` : "unknown";
  show(`<section><h3>Guided deletion: ${esc(id)}</h3>
    <p>${d.safe_count} item(s) safe to delete (${gb(d.safe_bytes)}). Date range: ${range}</p>
    <p><button id="rv">Re-verify now</button> <span id="rvmsg"></span></p>
    <div id="instr">${d.unlocked ? instr(d) : "<i>Delete instructions unlock after a passing re-verify.</i>"}</div>
    <div class="grid">${d.safe_items.map((i) => `<figure><img loading="lazy" src="${i.thumb}" alt=""><figcaption>${esc(i.name)}</figcaption></figure>`).join("")}</div>
    <h4>Keep on phone (${d.keep_on_phone.length})</h4>
    <ul>${d.keep_on_phone.map((i) => `<li>${esc(i.name)} (${esc(i.state)}) ${esc(i.captured || "")}</li>`).join("")}</ul></section>`);
  document.getElementById("rv").onclick = async () => {
    const r = await post(base + "/reverify");
    document.getElementById("rvmsg").textContent = r.body.passed ? "passed" : "FAILED: " + (r.body.failures || []).join("; ");
    deletion(id);
  };
}
const instr = (d) => `<ol>${d.instructions.map((s) => `<li>${esc(s)}</li>`).join("")}</ol>`;

async function events() {
  const { body } = await api("/api/events");
  view.innerHTML = `<section><h2>Event log (${body.total})</h2><table>${body.events.slice().reverse().map((e) =>
    `<tr><td>${esc(e.ts)}</td><td>${esc(e.kind)}</td><td>${esc(JSON.stringify(e.detail))}</td></tr>`).join("")}</table></section>`;
}

async function reconcile() {
  view.innerHTML = `<section><h2>Rescan and reconcile</h2><p><button id="rc">Rescan phone</button></p><pre id="rcout"></pre></section>`;
  document.getElementById("rc").onclick = async (e) => {
    e.target.disabled = true;
    document.getElementById("rcout").innerHTML = `<span class="spin"></span> Please wait... rescanning the phone and re-checking the laptop copies (about a minute). Do not unplug it.`;
    const r = await post("/api/reconcile");
    e.target.disabled = false;
    document.getElementById("rcout").textContent = (r.body && (r.body.message || JSON.stringify(r.body, null, 2))) || r.status;
  };
}

const views = { preflight, chunks, events, reconcile };
document.querySelectorAll("header a").forEach((a) => (a.onclick = () => views[a.dataset.v]().catch(showError)));
preflight().catch(showError);
