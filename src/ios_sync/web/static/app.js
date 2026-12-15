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
  document.getElementById("scan").onclick = async (e) => {
    const btn = e.target, out = document.getElementById("scanout");
    btn.disabled = true;
    out.innerHTML = `<span class="spin"></span> Please wait... scanning the phone and planning chunks (about a minute). Do not unplug it.`;
    const r = await post("/api/scan");
    btn.disabled = false;
    out.textContent = JSON.stringify(r.body, null, 2);
  };
}

async function chunks() {
  view.innerHTML = loading("Chunks", "Loading...");
  const { body } = await api("/api/chunks");
  view.innerHTML = `<section><h2>Chunks</h2><table><tr><th>Chunk</th><th>Items</th><th>Status</th><th></th></tr>
    ${body.chunks.map((c) => `<tr><td>${esc(c.chunk_id)}</td><td>${c.items}</td><td>${esc(c.status)}</td>
      <td><button data-run="${esc(c.chunk_id)}">Run</button>
      <button data-report="${esc(c.chunk_id)}">Report</button>
      <button data-del="${esc(c.chunk_id)}">Deletion</button></td></tr>`).join("")}</table></section>
    <div id="detail"></div>`;
  view.querySelectorAll("[data-run]").forEach((b) => (b.onclick = () => runChunk(b.dataset.run)));
  view.querySelectorAll("[data-report]").forEach((b) => (b.onclick = () => report(b.dataset.report)));
  view.querySelectorAll("[data-del]").forEach((b) => (b.onclick = () => deletion(b.dataset.del)));
}

async function runChunk(id) {
  const d = document.getElementById("detail");
  const r = await post(`/api/chunks/${encodeURIComponent(id)}/run`);
  if (!r.ok) { d.innerHTML = `<section class="bad">${esc(r.body && r.body.detail)}</section>`; return; }
  d.innerHTML = `<section><h3>Copying ${esc(id)}</h3><progress id="bar" value="0" max="1"></progress>
    <p id="msg"></p><button id="pause">Pause</button><button id="resume">Resume</button></section>`;
  const base = `/api/chunks/${encodeURIComponent(id)}`;
  document.getElementById("pause").onclick = () => post(base + "/pause");
  document.getElementById("resume").onclick = () => post(base + "/resume");
  const es = new EventSource(base + "/events");
  const upd = (e) => {
    const j = JSON.parse(e.data);
    const bar = document.getElementById("bar");
    bar.max = j.total || 1; bar.value = j.done || 0;
    document.getElementById("msg").textContent = `${j.status}: ${j.done}/${j.total} ${(j.reasons || []).join("; ")}`;
  };
  ["start", "progress", "paused", "resumed", "problem"].forEach((k) => es.addEventListener(k, upd));
  es.addEventListener("done", (e) => { upd(e); es.close(); });
}

async function report(id) {
  const { body: r } = await api(`/api/chunks/${encodeURIComponent(id)}/report`);
  document.getElementById("detail").innerHTML = `<section><h3>Verification report: ${esc(id)}</h3>
    <p>${r.verified}/${r.total} verified. ${r.clean ? '<b class="ok">No flagged items</b>' : '<b class="bad">Flagged items</b>'}</p>
    <table>${r.flagged.map((f) => `<tr><td>${esc(f.device_path)}</td><td>${esc(f.state)}</td><td>${esc(f.reason)} ${esc(f.flags.join(", "))}</td></tr>`).join("")}</table></section>`;
}

async function deletion(id) {
  const base = `/api/chunks/${encodeURIComponent(id)}`;
  const { body: d } = await api(base + "/deletion");
  const range = d.date_range.first ? `${esc(d.date_range.first)} to ${esc(d.date_range.last)}` : "unknown";
  document.getElementById("detail").innerHTML = `<section><h3>Guided deletion: ${esc(id)}</h3>
    <p>${d.safe_count} item(s) safe to delete (${gb(d.safe_bytes)}). Date range: ${range}</p>
    <p><button id="rv">Re-verify now</button> <span id="rvmsg"></span></p>
    <div id="instr">${d.unlocked ? instr(d) : "<i>Delete instructions unlock after a passing re-verify.</i>"}</div>
    <div class="grid">${d.safe_items.map((i) => `<figure><img loading="lazy" src="${i.thumb}" alt=""><figcaption>${esc(i.name)}</figcaption></figure>`).join("")}</div>
    <h4>Keep on phone (${d.keep_on_phone.length})</h4>
    <ul>${d.keep_on_phone.map((i) => `<li>${esc(i.name)} (${esc(i.state)}) ${esc(i.captured || "")}</li>`).join("")}</ul></section>`;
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
