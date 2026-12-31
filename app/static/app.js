// Briefhour UI — vanilla JS. All email content is untrusted: always go through esc().
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (c) => "$" + ((c || 0) / 100).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const hrs = (t) => ((t || 0) / 10).toFixed(1);
// one icon set (Lucide), served from our own sprite
const ic = (n) => `<svg class="ic" aria-hidden="true"><use href="/static/icons.svg#${n}"/></svg>`;
let menuN = 0;   // less-used row actions sit behind a "more" button; the items keep their own data attributes and handlers
const menu = (label, items) => items.trim() ? `<button type="button" class="icon" popovertarget="mn${++menuN}" aria-label="${esc(label)}" title="More">${ic("ellipsis")}</button><span class="menu" id="mn${menuN}" popover>${items}</span>` : "";
const figs = (list) => list.map(([v, l]) => `<span class="fig"><b>${v}</b>${l ? " " + l : ""}</span>`).join(" ");
const today = () => new Date().toLocaleDateString("en-CA");
const localDate = (iso) => (iso ? new Date(iso).toLocaleDateString("en-CA") : today());
const firstOfMonth = () => { const d = new Date(); return new Date(d.getFullYear(), d.getMonth(), 1).toLocaleDateString("en-CA"); };

let clients = [];
let emails = [];
let folderList = [];
let selFolder = "";
let AI = { enabled: false };
const issueTags = (list) => (list || []).map((i) => `<div class="issue-line">${ic("triangle-alert")}${esc(i.message)}</div>`).join("");
const savedMsg = (msg, r) => r?.issues?.length ? toast(`${msg}. Client rules: ${r.issues.map((i) => i.message).join("; ")}`, 7000) : toast(msg);
let ME = null;
const can = (p) => !!ME && ME.perms.includes(p);
let current = null; // email detail
let selTenths = null;

function toast(msg, ms = 2200) {
  const t = $("#toast"); t.textContent = msg; t.classList.remove("hidden");
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.add("hidden"), ms);
}

async function api(path, opts = {}) {
  const o = { ...opts, headers: { ...(opts.headers || {}) } };
  if (opts.bg) { o.headers["X-Background"] = "1"; delete o.bg; }
  if (o.body && !(o.body instanceof FormData)) { o.headers["Content-Type"] = "application/json"; o.body = JSON.stringify(o.body); }
  const r = await fetch(path, o);
  if (r.status === 401 && !path.startsWith("/api/login")) { showAuth("login"); throw new Error("login required"); }
  if (!r.ok) {
    let m = r.statusText, code = null;
    try { const j = await r.json(); m = j.detail || m; code = j.code; } catch {}
    if (r.status === 403 && (code === "password_change" || code === "mfa_enroll")) showAuth(code);
    throw new Error(m);
  }
  return r.headers.get("content-type")?.includes("json") ? r.json() : r.text();
}

// ---------- tabs ----------
$$("nav button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
function showTab(name) {
  $$("nav button").forEach((b) => { const on = b.dataset.tab === name; b.classList.toggle("active", on); if (on) { b.setAttribute("aria-current", "page"); $("#pageTitle").textContent = b.textContent.trim(); } else b.removeAttribute("aria-current"); });
  document.body.dataset.tab = name;
  $$(".tab").forEach((t) => t.classList.toggle("active", t.id === "tab-" + name));
  Promise.resolve(({ inbox: () => { loadFolders(); return loadEmails(); }, time: loadTimeTab, clients: renderClients, invoices: loadInvoices, reports: loadReports, settings: loadSettings })[name]?.()).catch(() => {});
}

// ---------- clients cache / selects ----------
async function loadClients() {
  clients = await api("/api/clients");
  const opts = clients.filter((c) => c.active).map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
  for (const id of ["#fClient", "#tClient", "#expClient"]) { const s = $(id), v = s.value; s.innerHTML = `<option value="">All clients</option>` + opts; s.value = v; }
  const ic = $("#iClient"), v = ic.value; ic.innerHTML = opts; if (v) ic.value = v; fillMatters($("#iMatter"), ic.value, true);
}
const clientById = (id) => clients.find((c) => c.id == id);
function fillMatters(sel, clientId, allLabel = false, value = "") {
  const c = clientById(clientId);
  sel.innerHTML = `<option value="">${allLabel ? "All matters" : "— no matter —"}</option>` +
    (c?.matters || []).filter((m) => m.active).map((m) => `<option value="${m.id}">${esc(m.name)}${m.number ? " (" + esc(m.number) + ")" : ""}</option>`).join("");
  sel.value = value || "";
}
function clientOptions(value) {
  return `<option value="">— unassigned —</option>` + clients.filter((c) => c.active || c.id == value)
    .map((c) => `<option value="${c.id}" ${c.id == value ? "selected" : ""}>${esc(c.name)}</option>`).join("");
}

// ---------- folders ----------
const FICON = { inbox: "inbox", sent: "send", drafts: "file-pen", junk: "octagon-alert", trash: "trash-2", archive: "archive", system: "folder", other: "folder" };
const FORDER = { inbox: 0, sent: 1, other: 2, archive: 3, drafts: 4, junk: 5, trash: 6, system: 7 };

async function loadFolders(bg = false) {
  try { folderList = await api("/api/folders", { bg }); } catch { return; }
  // build a tree from "/"-separated paths; parents that the server didn't list become plain containers
  const root = { children: new Map() };
  for (const f of folderList) {
    let node = root, acc = [];
    for (const part of f.path.split("/")) {
      acc.push(part);
      if (!node.children.has(part)) node.children.set(part, { name: part, path: acc.join("/"), children: new Map(), f: null });
      node = node.children.get(part);
    }
    node.f = f;
  }
  const sumNew = (n) => (n.f?.new || 0) + [...n.children.values()].reduce((a, c) => a + sumNew(c), 0);
  const rank = (n) => (n.f ? FORDER[n.f.special] ?? 2 : 2);
  const render = (node, depth) => [...node.children.values()]
    .sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name))
    .map((n) => {
      const f = n.f || {}, kids = n.children.size ? `<ul>${render(n, depth + 1)}</ul>` : "";
      const count = f.new || (!n.children.size ? 0 : 0);
      const redundant = f.client_name && f.map_source !== "manual" && n.path.toLowerCase().includes(f.client_name.toLowerCase());
      const tag = f.client_name && !redundant ? `<div class="ftag">${esc(f.client_name)}${f.matter_name ? " · " + esc(f.matter_name) : ""}${f.map_source === "manual" ? " (manual)" : ""}</div>` : "";
      const childNew = n.children.size ? sumNew(n) - (f.new || 0) : 0;
      return `<li><div class="frow ${selFolder === n.path ? "sel" : ""} ${f.id !== undefined && f.syncing === false ? "nosync" : ""}" data-path="${esc(n.path)}" title="${esc(n.path)}${f.syncing === false ? " (not synced)" : ""}">
        <span class="ficon">${f.client_id ? '<span class="cdot"></span>' : ic(FICON[f.special] || "folder")}</span>
        <span class="fname">${esc(n.name)}</span>
        ${count ? `<span class="count">${count}</span>` : childNew ? `<span class="count muted">${childNew}</span>` : ""}
        ${f.id ? `<button class="gear" data-fid="${f.id}" title="Map to client / sync" aria-label="Map ${esc(n.name)} to a client">${ic("sliders-horizontal")}</button>` : ""}
      </div>${tag}${kids}</li>`;
    }).join("");
  const totalNew = folderList.reduce((a, f) => a + (f.new || 0), 0);
  $("#folderTree").innerHTML = `<li><div class="frow ${selFolder === "" ? "sel" : ""}" data-path=""><span class="ficon">${ic("mail")}</span><span class="fname">All mail</span>${totalNew ? `<span class="count">${totalNew}</span>` : ""}</div></li>` + render(root, 0);
  const fs = $("#fFolder"), v = fs.value;
  fs.innerHTML = `<option value="">All folders</option>` + folderList.filter((f) => f.total || f.syncing)
    .map((f) => `<option value="${esc(f.path)}">${esc(f.path)}${f.new ? ` (${f.new})` : ""}</option>`).join("");
  fs.value = v;
}
$("#folderTree").addEventListener("click", (ev) => {
  const g = ev.target.closest(".gear");
  if (g) { ev.stopPropagation(); return openFolderDlg(+g.dataset.fid); }
  const row = ev.target.closest(".frow");
  if (!row) return;
  selFolder = row.dataset.path; $("#fFolder").value = selFolder;
  $$(".frow").forEach((r) => r.classList.toggle("sel", r === row));
  loadEmails();
});
$("#fFolder").addEventListener("change", () => { selFolder = $("#fFolder").value; loadEmails(); loadFolders(); });
$("#folderRefresh").onclick = async () => {
  try { const r = await api("/api/folders/refresh", { method: "POST" }); toast(`${r.folders} folders`); } catch (err) { toast(err.message, 4000); }
  loadFolders();
};

function openFolderDlg(fid) {
  const f = folderList.find((x) => x.id === fid); if (!f) return;
  const dlg = $("#folderDlg"), form = $("#folderForm");
  $("#folderTitle").textContent = f.path;
  $("#folderInfo").textContent = f.map_source === "pattern" ? "Mapped automatically from the folder name. Choosing a client here overrides it."
    : f.map_source === "manual" ? "Mapped manually." : "Not mapped. Emails filed here will be tagged with the client you choose.";
  form.client_id.innerHTML = clientOptions(f.client_id);
  fillMatters(form.matter_id, f.client_id, false, f.matter_id || "");
  form.client_id.onchange = () => fillMatters(form.matter_id, form.client_id.value);
  form.sync.checked = !!f.syncing;
  dlg.onclose = async () => {
    const v = dlg.returnValue; if (v !== "ok" && v !== "clear") return;
    const body = v === "clear" ? { clear_mapping: true } : { client_id: +form.client_id.value || null, matter_id: +form.matter_id.value || null };
    if (v === "ok" && form.sync.checked !== !!f.syncing) body.sync = form.sync.checked;
    try { const r = await api(`/api/folders/${fid}`, { method: "PATCH", body }); toast(r.retagged ? `Saved · re-tagged ${r.retagged} emails` : "Saved"); }
    catch (err) { toast(err.message, 4000); }
    await loadClients(); loadFolders(); loadEmails();
  };
  dlg.returnValue = ""; dlg.showModal();
}

// ---------- inbox ----------
["#fStatus", "#fClient"].forEach((s) => $(s).addEventListener("change", loadEmails));
$("#fQ").addEventListener("input", () => { clearTimeout(loadEmails._t); loadEmails._t = setTimeout(loadEmails, 250); });

async function loadEmails(bg = false) {
  if (bg instanceof Event) bg = false;
  const p = new URLSearchParams({ status: $("#fStatus").value, q: $("#fQ").value });
  if (selFolder) p.set("folder", selFolder);
  if ($("#fClient").value) p.set("client_id", $("#fClient").value);
  emails = await api("/api/emails?" + p, { bg });
  $("#emailList").innerHTML = emails.length ? emails.map((e) => `
    <li data-id="${e.id}" class="${current?.id === e.id ? "sel" : ""}">
      <div class="l1"><span class="who">${e.direction === "out" ? "To: " + esc((e.to_addrs || "").split(",")[0]) : esc(e.from_name || e.from_addr)}</span>
        <span class="muted small">${new Date(e.sent_at).toLocaleDateString()}</span></div>
      <div class="subj">${esc(e.subject || "(no subject)")}</div>
      <div class="snip">${e.direction === "out" ? '<span class="tag out">sent</span> ' : ""}${e.client_name ? `<span class="tag">${esc(e.client_name)}</span>` : '<span class="tag none">unassigned</span>'} ${esc(e.snippet)}</div>
    </li>`).join("") : `<li class="none"><div class="empty">${ic("inbox")}<p>Nothing here.</p></div></li>`;
}
$("#emailList").addEventListener("click", (ev) => { const li = ev.target.closest("li[data-id]"); if (li) openEmail(+li.dataset.id); });

async function openEmail(id) {
  current = await api("/api/emails/" + id);
  selTenths = current.suggested_tenths;
  $$("#emailList li").forEach((li) => li.classList.toggle("sel", +li.dataset.id === id));
  $(".inbox").classList.add("show-detail");
  renderDetail();
}

function renderDetail() {
  const e = current;
  const remember = e.counterparties.flatMap((a) => [a, "@" + a.split("@")[1]]).filter((v, i, a) => a.indexOf(v) === i);
  const chips = [1, 2, 3, 4, 5, 6, 8, 10, 15, 20].map((t) =>
    `<button type="button" class="chip ${t === e.suggested_tenths ? "sug" : ""} ${t === selTenths ? "on" : ""}" data-t="${t}">${hrs(t)}</button>`).join("");
  $("#detail").innerHTML = `
    <button class="ghost back" id="back">${ic("arrow-left")}Inbox</button>
    <h2>${esc(e.subject || "(no subject)")}</h2>
    <div class="hdrs">${e.folder ? `${ic("folder")}${esc(e.folder)} · ` : ""}${e.direction === "out" ? "Sent" : "From"}: ${esc(e.from_name)} &lt;${esc(e.from_addr)}&gt; · To: ${esc(e.to_addrs)}${e.cc_addrs ? " · Cc: " + esc(e.cc_addrs) : ""} · ${new Date(e.sent_at).toLocaleString()}</div>
    <div class="assign">
      <select id="dClient" aria-label="Client">${clientOptions(e.client_id)}</select>
      <select id="dMatter" aria-label="Matter"></select>
      <select id="dRemember" aria-label="Remember this sender" class="${can("clients.manage") ? "" : "hidden"}"><option value="">Don't remember</option>${remember.map((r) => `<option value="${esc(r)}">Always: ${esc(r)}</option>`).join("")}</select>
      <button class="ghost" id="dAssign">Assign</button>
    </div>
    <div class="body">${esc(e.body_text || e.snippet)}</div>
    ${e.thread.length ? `<div class="prior muted">Thread: ${e.thread.length} other message(s) · ${e.thread.filter((t) => t.status === "logged").length} already logged</div>` : ""}
    <div class="card logbox">
      <div class="log-head"><h3>Log time</h3><span class="muted small">suggested ${hrs(e.suggested_tenths)} from length</span>
        ${AI.enabled ? `<button type="button" class="ghost ai-btn push" id="aiSuggest">${ic("sparkles")}Suggest</button>` : ""}</div>
      <div id="aiOut"></div>
      <div class="pick">
        <div class="dial" id="dial" aria-hidden="true"><svg viewBox="0 0 56 56"><circle class="face" cx="28" cy="28" r="26"/><g class="ticks">${Array.from({ length: 10 }, (_, i) => `<path d="M28 3.5v4" transform="rotate(${i * 36} 28 28)"/>`).join("")}</g><circle class="whole" cx="28" cy="28" r="9" pathLength="100"/><circle class="slice" cx="28" cy="28" r="9" pathLength="100"/></svg></div>
        <div class="picked" aria-live="polite"><b id="pickH"></b><span id="pickM"></span></div>
        <div class="chips" id="chips" role="group" aria-label="Hours">${chips}<input id="customH" type="number" step="0.1" min="0.1" placeholder="other" aria-label="Other hours"></div>
      </div>
      <textarea id="narr" rows="3" aria-label="Narrative" placeholder="Narrative, e.g. Review correspondence from opposing counsel re: discovery deadline."></textarea>
      <div class="raw" id="raw"></div>
      <div id="ruleOut"></div>
      <div class="row tools">
        <button type="button" class="mic" id="mic">${ic("mic")}Dictate</button>
        <button type="button" class="ghost" id="polish">${ic("pen-line")}Polish text</button>
        <input type="date" id="dDate" aria-label="Date of work" value="${localDate(e.sent_at)}">
      </div>
      <details class="small codes-box"><summary>UTBMS codes</summary>
        <div class="row"><input id="dTask" aria-label="Task code" placeholder="Task (L120)"><input id="dAct" aria-label="Activity code" placeholder="Activity (A106)"></div></details>
      <div class="actions">
        <button class="ghost" id="skip">${ic("ban")}Not billable</button>
        <button id="save" class="primary">Save entry <kbd>⌘↵</kbd></button>
      </div>
      ${e.entries.length ? `<div class="prior">Logged: ${e.entries.map((x) => `${hrs(x.tenths)}h — ${esc(x.narrative)}`).join("<br>")}</div>` : ""}
    </div>`;
  fillMatters($("#dMatter"), e.client_id, false, e.matter_id || ""); showTenths();
  $("#dClient").onchange = () => { fillMatters($("#dMatter"), $("#dClient").value); ruleCheck(); };
  for (const id of ["#narr", "#dTask", "#dAct", "#dDate", "#dMatter"]) $(id).addEventListener("input", ruleCheck);
  $("#back").onclick = () => $(".inbox").classList.remove("show-detail");
  $("#chips").onclick = (ev) => { const b = ev.target.closest(".chip"); if (!b) return; selTenths = +b.dataset.t; $("#customH").value = ""; $$(".chip").forEach((c) => c.classList.toggle("on", c === b)); showTenths(); ruleCheck(); };
  $("#customH").oninput = (ev) => { selTenths = Math.round(parseFloat(ev.target.value) * 10) || null; $$(".chip").forEach((c) => c.classList.remove("on")); showTenths(); ruleCheck(); };
  $("#dAssign").onclick = assignEmail;
  $("#skip").onclick = async () => { await api(`/api/emails/${e.id}`, { method: "PATCH", body: { status: "ignored" } }); advance(); };
  $("#save").onclick = saveEntry;
  $("#polish").onclick = async () => {
    const t = $("#narr").value.trim(); if (!t) return;
    $("#polish").disabled = true;
    try { $("#raw").textContent = "Original: " + t; const r = await api("/api/polish", { method: "POST", body: { text: t, email_id: e.id, client_id: +$("#dClient").value || null } }); $("#narr").value = r.narrative; if (r.tenths) setTenths(r.tenths); }
    finally { $("#polish").disabled = false; }
  };
  $("#mic").onclick = toggleRecording;
  if ($("#aiSuggest")) $("#aiSuggest").onclick = aiSuggest;
  $("#narr").onkeydown = (ev) => { if ((ev.metaKey || ev.ctrlKey) && ev.key === "Enter") saveEntry(); };
}

// show this client's billing-rule problems while the entry is being written
function ruleCheck() {
  clearTimeout(ruleCheck._t);
  ruleCheck._t = setTimeout(async () => {
    const cid = +$("#dClient")?.value, out = $("#ruleOut"); if (!out) return;
    if (!clientById(cid)?.billing_rules || !$("#narr").value.trim()) { out.innerHTML = ""; return; }
    const seq = ruleCheck._n = (ruleCheck._n || 0) + 1;
    try {
      const r = await api("/api/entries/check", { method: "POST", bg: true, body: { client_id: cid, matter_id: +$("#dMatter").value || null, tenths: selTenths || 0,
        narrative: $("#narr").value, task_code: $("#dTask").value.trim() || null, activity_code: $("#dAct").value.trim() || null, work_date: $("#dDate").value } });
      if (seq === ruleCheck._n) out.innerHTML = issueTags(r.issues);
    } catch {}
  }, 400);
}

function setTenths(t) {
  selTenths = t;
  const chip = $(`.chip[data-t="${t}"]`);
  $$(".chip").forEach((c) => c.classList.toggle("on", c === chip));
  $("#customH").value = chip ? "" : hrs(t);
  showTenths(); ruleCheck();
}
// the clock face: each tenth of an hour is a six-minute slice
function showTenths() {
  const t = selTenths || 0, m = t * 6, d = $("#dial"); if (!d) return;
  $(".whole", d).style.strokeDasharray = `${t > 10 ? 100 : 0} 100`;
  $(".slice", d).style.strokeDasharray = `${t ? (t % 10 || 10) * 10 : 0} 100`;
  $("#pickH").textContent = t ? hrs(t) : "–";
  $("#pickM").textContent = !t ? "pick a time" : m < 60 ? `${m} min` : `${Math.floor(m / 60)} hr${m % 60 ? ` ${m % 60} min` : ""}`;
}

async function aiSuggest() {
  const b = $("#aiSuggest"); b.disabled = true; b.innerHTML = ic("sparkles") + "Thinking…";
  try {
    const r = await api(`/api/ai/suggest/${current.id}`, { method: "POST" });
    if (r.client_id && !$("#dClient").value) { $("#dClient").value = r.client_id; fillMatters($("#dMatter"), r.client_id); }
    if (r.matter_id && $("#dClient").value == r.client_id) $("#dMatter").value = r.matter_id;
    setTenths(r.tenths);
    if (r.narrative) $("#narr").value = r.narrative;
    if (r.task_code) $("#dTask").value = r.task_code;
    if (r.activity_code) $("#dAct").value = r.activity_code;
    if (r.task_code || r.activity_code) $("details", $("#detail")).open = true;
    $("#aiOut").innerHTML = `<div class="ai-note">${r.billable ? "" : "<b>Looks non-billable.</b> "}${esc(r.summary)}${r.reason ? `<br><span class="small">${esc(r.reason)}</span>` : ""}<br><span class="small">AI draft — review before saving.</span></div>`;
  } catch (err) { toast(err.message, 5000); }
  finally { b.disabled = false; b.innerHTML = ic("sparkles") + "Suggest"; }
}

async function assignEmail() {
  const cid = +$("#dClient").value || null, mid = +$("#dMatter").value || null, rem = $("#dRemember").value || null;
  const r = await api(`/api/emails/${current.id}`, { method: "PATCH", body: { client_id: cid, matter_id: mid, remember: cid ? rem : null } });
  current.client_id = cid; current.matter_id = mid;
  toast(rem && cid ? `Saved rule${r.retagged ? ` · tagged ${r.retagged} more` : ""}` : "Assigned");
  if (rem) await loadClients();
  loadEmails();
}

async function saveEntry() {
  const cid = +$("#dClient").value;
  if (!cid) return toast("Pick a client first");
  if (!selTenths) return toast("Pick a time");
  const narrative = $("#narr").value.trim();
  if (!narrative) return toast("Add a narrative (type or dictate)");
  $("#save").disabled = true;
  try {
    const r = await api("/api/entries", { method: "POST", body: {
      client_id: cid, matter_id: +$("#dMatter").value || null, email_id: current.id, tenths: selTenths,
      work_date: $("#dDate").value, narrative, dictation_raw: $("#raw").dataset.text || null,
      task_code: $("#dTask").value.trim() || null, activity_code: $("#dAct").value.trim() || null } });
    savedMsg(`Logged ${hrs(selTenths)}h`, r); loadMissedCount();
    advance();
  } catch (err) { toast(err.message, 5000); } finally { const s = $("#save"); if (s) s.disabled = false; }
}

async function advance() {
  loadFolders();
  // the row folds away so it's clear which email is done and what comes next
  const li = $(`#emailList li[data-id="${current.id}"]`);
  if (li && $("#fStatus").value === "new" && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
    li.style.height = li.offsetHeight + "px"; void li.offsetHeight; li.classList.add("leaving"); await new Promise((ok) => setTimeout(ok, 220));
  }
  const idx = emails.findIndex((x) => x.id === current.id);
  await loadEmails();
  const next = emails[Math.min(idx, emails.length - 1)];
  if (next && $("#fStatus").value === "new") openEmail(next.id);
  else { current = null; $("#detail").innerHTML = `<div class="empty">${ic("circle-check")}<p>All caught up.</p></div>`; $(".inbox").classList.remove("show-detail"); }
}

// ---------- dictation ----------
let rec = null, chunks = [];
async function toggleRecording() {
  const btn = $("#mic");
  if (rec?.state === "recording") { rec.stop(); return; }
  if (!navigator.mediaDevices?.getUserMedia) return toast("Microphone needs HTTPS (or localhost)", 4000);
  let stream;
  try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); } catch { return toast("Microphone permission denied"); }
  const type = ["audio/webm;codecs=opus", "audio/mp4", "audio/ogg"].find((t) => MediaRecorder.isTypeSupported(t)) || "";
  rec = new MediaRecorder(stream, type ? { mimeType: type } : {});
  chunks = [];
  rec.ondataavailable = (ev) => ev.data.size && chunks.push(ev.data);
  rec.onstop = async () => {
    stream.getTracks().forEach((t) => t.stop());
    btn.classList.remove("rec"); btn.textContent = "Transcribing…"; btn.disabled = true;
    const blob = new Blob(chunks, { type: rec.mimeType });
    const fd = new FormData();
    fd.append("audio", blob, "note." + (rec.mimeType.includes("mp4") ? "m4a" : rec.mimeType.includes("ogg") ? "ogg" : "webm"));
    if (current) fd.append("email_id", current.id);
    try {
      const r = await api("/api/transcribe", { method: "POST", body: fd });
      $("#raw").textContent = "Heard: " + r.text; $("#raw").dataset.text = r.text;
      const n = $("#narr"); n.value = n.value.trim() ? n.value.trim() + " " + r.narrative : r.narrative; n.focus();
      if (r.tenths) setTenths(r.tenths);
    } catch (err) { toast(err.message, 4000); }
    finally { btn.disabled = false; btn.innerHTML = ic("mic") + "Dictate"; }
  };
  rec.start(); btn.classList.add("rec"); btn.innerHTML = ic("square") + "Stop";
}

// ---------- time tab ----------
["#tClient", "#tUser", "#tUnbilled", "#tStart", "#tEnd"].forEach((s) => $(s).addEventListener("change", loadEntries));
function entryParams() {
  const p = new URLSearchParams();
  if ($("#tUnbilled").checked) p.set("unbilled", "true");
  if ($("#tClient").value) p.set("client_id", $("#tClient").value);
  if ($("#tUser").value) p.set("user_id", $("#tUser").value);
  if ($("#tStart").value) p.set("start", $("#tStart").value);
  if ($("#tEnd").value) p.set("end", $("#tEnd").value);
  return p;
}
let entries = [];
async function loadEntries() {
  entries = await api("/api/entries?" + entryParams());
  $("#tCsv").href = "/api/entries.csv?" + entryParams();
  const tt = entries.reduce((a, e) => a + e.tenths, 0), tc = entries.reduce((a, e) => a + (e.flat_fee ? 0 : e.amount_cents), 0);
  $("#tSummary").innerHTML = figs([[entries.length, entries.length === 1 ? "entry" : "entries"], [hrs(tt), "hours"], [money(tc), ""]]);
  $("#tRows").innerHTML = entries.map((e) => `<tr>
    <td>${esc(e.work_date)}</td>
    <td>${esc(e.client_name)}${e.matter_name ? `<div class="muted small">${esc(e.matter_name)}</div>` : ""}${can("time.view_all") ? `<div class="muted small with-ic">${ic("user")}${esc(e.user_name || "—")}</div>` : ""}</td>
    <td>${esc(e.narrative)}${e.invoice_number ? ` <span class="tag ${e.invoice_status === "draft" ? "draft" : ""}">${e.invoice_status === "draft" ? "on a draft bill" : "#" + esc(e.invoice_number)}</span>` : ""}${issueTags(e.issues)}${e.email_subject ? `<div class="muted small with-ic">${ic("mail")}${esc(e.email_subject)}</div>` : ""}</td>
    <td class="num">${hrs(e.tenths)}</td><td class="num">${e.flat_fee ? `<span class="tag" title="Worth ${money(e.amount_cents)} at the hourly rate">flat fee</span>` : money(e.amount_cents)}</td>
    <td class="num acts">${e.invoice_id || !(e.user_id === ME.id || can("time.edit_all")) ? "" : `<button class="ghost" data-edit="${e.id}">Edit</button><button class="icon" data-del="${e.id}" aria-label="Delete entry" title="Delete">${ic("trash-2")}</button>`}</td></tr>`).join("") || `<tr class="none"><td colspan="6"><div class="empty">${ic("clock")}<p>No time entries here.</p></div></td></tr>`;
}
$("#tRows").addEventListener("click", async (ev) => {
  const ed = ev.target.dataset.edit, del = ev.target.dataset.del;
  if (ed) editEntry(entries.find((x) => x.id == ed));
  if (del && confirm("Delete this time entry?")) { try { await api("/api/entries/" + del, { method: "DELETE" }); } catch (err) { toast(err.message, 5000); } loadEntries(); loadMissedCount(); }
});
$("#tManual").onclick = () => editEntry(null);
let review = null;
$("#tReview").onclick = async () => {
  const b = $("#tReview"); b.disabled = true; b.innerHTML = ic("sparkles") + "Reviewing…";
  try {
    review = await api("/api/ai/review", { method: "POST", body: { client_id: +$("#tClient").value || null, start: $("#tStart").value || null, end: $("#tEnd").value || null } });
    renderReview();
  } catch (err) { toast(err.message, 5000); }
  finally { b.disabled = false; b.innerHTML = ic("sparkles") + "Pre-bill review"; }
};
function renderReview() {
  const out = $("#tReviewOut"); out.classList.remove("hidden");
  const byId = Object.fromEntries(entries.map((e) => [e.id, e]));
  out.innerHTML = `<div class="dlg-head"><h3>${ic("sparkles")}Pre-bill review</h3><button class="icon" data-hide-review aria-label="Close">${ic("x")}</button></div>
    <div class="small">${esc(review.summary)} <span class="muted">AI draft — you decide what changes.</span></div>
    ${review.items.length ? review.items.map((i) => { const e = byId[i.id]; return `<div class="ri">
      <span class="issue">${esc((i.issue || "").replace("_", " "))}</span>${e ? `${esc(e.work_date)} · ${hrs(e.tenths)}h · <i>${esc(e.narrative)}</i>` : "#" + i.id}
      <div>${esc(i.note)}</div>
      ${i.suggested_narrative && e && !e.invoice_id ? `<div class="row sug-line"><span class="small">→ ${esc(i.suggested_narrative)}</span> <button class="ghost" data-apply="${i.id}">Use this</button></div>` : ""}
    </div>`; }).join("") : `<div class="ri ok-text">No issues found.</div>`}`;
}
$("#tReviewOut").addEventListener("click", async (ev) => {
  const id = ev.target.dataset.apply; if (!id) return;
  const e = entries.find((x) => x.id == id), i = review.items.find((x) => x.id == id);
  await api("/api/entries/" + id, { method: "PUT", body: { client_id: e.client_id, matter_id: e.matter_id, work_date: e.work_date, tenths: e.tenths,
    narrative: i.suggested_narrative, task_code: e.task_code, activity_code: e.activity_code } });
  i.suggested_narrative = null; toast("Narrative updated"); await loadEntries(); renderReview();
});

function editEntry(e) {
  const dlg = $("#entryDlg"), f = $("#entryForm");
  $("#entryTitle").textContent = e ? "Edit time entry" : "Manual time entry (call, meeting, drafting)";
  $("#entryTkWrap").classList.toggle("hidden", !can("time.edit_all"));
  f.user_id.innerHTML = TKS.map((t) => `<option value="${t.id}">${esc(t.name)}</option>`).join("");
  f.user_id.value = e?.user_id || $("#tUser").value || ME.id;
  f.client_id.innerHTML = clientOptions(e?.client_id || $("#tClient").value);
  fillMatters(f.matter_id, f.client_id.value, false, e?.matter_id || "");
  f.client_id.onchange = () => fillMatters(f.matter_id, f.client_id.value);
  f.work_date.value = e?.work_date || today();
  f.hours.value = e ? hrs(e.tenths) : "";
  f.narrative.value = e?.narrative || "";
  f.task_code.value = e?.task_code || ""; f.activity_code.value = e?.activity_code || "";
  dlg.onclose = async () => {
    if (dlg.returnValue !== "ok") return;
    const body = { ...(can("time.edit_all") ? { user_id: +f.user_id.value } : {}), client_id: +f.client_id.value, matter_id: +f.matter_id.value || null, work_date: f.work_date.value,
      tenths: Math.round(parseFloat(f.hours.value) * 10), narrative: f.narrative.value, task_code: f.task_code.value || null,
      activity_code: f.activity_code.value || null, email_id: e?.email_id || null };
    try { savedMsg("Saved", await api(e ? "/api/entries/" + e.id : "/api/entries", { method: e ? "PUT" : "POST", body })); loadEntries(); }
    catch (err) { toast(err.message, 4000); }
  };
  dlg.returnValue = ""; dlg.showModal();
}

// ---------- clients tab ----------
$("#clientForm").onsubmit = async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  const { id } = await api("/api/clients", { method: "POST", body: { name: f.name.value, code: f.code.value || null, rate: f.rate.value ? +f.rate.value : null } });
  if (f.domain.value.trim()) await api("/api/rules", { method: "POST", body: { pattern: f.domain.value, client_id: id } });
  f.reset(); await loadClients(); renderClients(); toast("Client added");
};
function renderClients() {
  $("#clientCards").innerHTML = clients.map((c) => `
    <div class="card client-card" data-id="${c.id}">
      <div class="cl-head"><h3>${esc(c.name)}</h3>${c.code ? `<span class="muted small">${esc(c.code)}</span>` : ""}
        ${c.legal_hold ? `<span class="tag none" title="${esc(c.legal_hold_reason || "")}">${ic("scale")}Legal hold</span>` : ""}
        <span class="push">${menu(`More for ${c.name}`, `
          ${can("legal_hold") ? `<button data-hold="client" data-on="${c.legal_hold ? 0 : 1}" data-id="${c.id}">${ic("scale")}${c.legal_hold ? "Release hold" : "Legal hold"}</button>` : ""}
          ${can("export") ? `<a class="button" href="/api/export?format=zip&client_id=${c.id}">${ic("download")}Client data export</a>` : ""}
          ${can("admin") ? `<button class="danger" data-erase="${c.id}">${ic("trash-2")}Erase…</button>` : ""}`)}</span></div>
      <dl class="facts">
        <div><dt>Unbilled</dt><dd>${money(c.unbilled_cents)} <small>${hrs(c.unbilled_tenths)}h</small></dd></div>
        ${c.unbilled_fee_cents ? `<div><dt>Unbilled flat fees</dt><dd>${money(c.unbilled_fee_cents)}</dd></div>` : ""}
        ${c.unbilled_expense_cents ? `<div><dt>Unbilled expenses</dt><dd>${money(c.unbilled_expense_cents)}</dd></div>` : ""}
        ${c.owed_cents ? `<div><dt>Owes</dt><dd>${money(c.owed_cents)}${c.overdue_cents ? ` <small class="bad-text">${money(c.overdue_cents)} overdue</small>` : ""}</dd></div>` : ""}
        <div><dt>Rate</dt><dd>${c.rate_cents ? money(c.rate_cents) + "<small>/hr</small>" : "<small>default</small>"}</dd></div>
        <div><dt>Billing rules</dt><dd><small>${ruleSummary(c)}</small> ${can("clients.manage") ? `<button class="linkbtn plain" data-rules="${c.id}">${c.billing_rules ? "edit rules" : "set billing rules"}</button>` : ""}</dd></div>
      </dl>
      <div class="cols">
        <div><h4>Matters</h4>
          <ul class="lines">${c.matters.map((m) => `<li><span class="grow"><b>${esc(m.name)}</b>${m.number ? ` <span class="muted">(${esc(m.number)})</span>` : ""}${m.rate_cents ? ` · ${money(m.rate_cents)}/hr` : ""}
            ${m.flat_fee ? ' <span class="tag">flat fee</span>' : ""}${m.split.length ? ` <span class="tag">split ${m.split.length} ways</span>` : ""}
            ${m.legal_hold ? ` <span class="tag none" title="${esc(m.legal_hold_reason || "")}">${ic("scale")}hold</span>` : ""}</span>
            ${can("clients.manage") && can("invoices") ? `<button class="linkbtn plain" data-mbill="${m.id}">billing</button>` : ""}
            ${!can("legal_hold") ? "" : `<button class="linkbtn quiet" data-hold="matter" data-on="${m.legal_hold ? 0 : 1}" data-id="${m.id}">${m.legal_hold ? "release hold" : "hold"}</button>`}</li>`).join("") || '<li class="muted">none</li>'}</ul>
          <details class="adder ${can("clients.manage") ? "" : "hidden"}"><summary>${ic("plus")}Add a matter</summary><form class="inline-form addMatter"><input name="name" placeholder="Matter name" aria-label="Matter name" required><input name="number" class="w80" placeholder="No." aria-label="Matter number"><input name="rate" class="w80" type="number" step="0.01" placeholder="Rate" aria-label="Rate"><button>Add</button></form></details>
        </div>
        <div><h4>Email rules</h4>
          <ul class="lines">${c.rules.map((r) => `<li><span class="grow">${esc(r.pattern)}</span>${can("clients.manage") ? `<button class="icon" data-rule="${r.id}" aria-label="Remove rule ${esc(r.pattern)}" title="Remove">${ic("x")}</button>` : ""}</li>`).join("") || '<li class="muted">none</li>'}</ul>
          <details class="adder ${can("clients.manage") ? "" : "hidden"}"><summary>${ic("plus")}Add an email rule</summary><form class="inline-form addRule"><input name="pattern" placeholder="jane@acme.com or acme.com" aria-label="Email address or domain" required><button>Add</button></form></details>
        </div>
      </div>
    </div>`).join("") || `<div class="empty">${ic("users")}<p>Add your first client above.</p></div>`;
}
$("#clientCards").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = ev.target, cid = +f.closest(".client-card").dataset.id;
  if (f.classList.contains("addMatter")) await api("/api/matters", { method: "POST", body: { client_id: cid, name: f.name.value, number: f.number.value || null, rate: f.rate.value ? +f.rate.value : null } });
  if (f.classList.contains("addRule")) { const r = await api("/api/rules", { method: "POST", body: { pattern: f.pattern.value, client_id: cid } }); toast(`Rule saved · tagged ${r.retagged} emails`); }
  await loadClients(); renderClients();
});
$("#clientCards").addEventListener("click", async (ev) => {
  if (ev.target.dataset.rules) return openRules(+ev.target.dataset.rules);
  if (ev.target.dataset.mbill) return openMatterBilling(+ev.target.dataset.mbill);
  const h = ev.target.closest("[data-hold]");
  if (h) {
    const on = h.dataset.on === "1";
    const reason = on ? prompt("Reason for the legal hold (e.g. litigation anticipated, preservation letter dated …):") : null;
    if (on && !reason) return;
    if (!on && !confirm("Release the legal hold? Normal retention will apply again.")) return;
    try { await api("/api/legal-hold", { method: "POST", body: { entity: h.dataset.hold, id: +h.dataset.id, on, reason } }); toast(on ? "Legal hold placed" : "Hold released"); }
    catch (err) { toast(err.message, 5000); }
    await loadClients(); return renderClients();
  }
  const er = ev.target.closest("[data-erase]");
  if (er) {
    try {
      const plan = await api(`/api/privacy/erase-client/${er.dataset.erase}?dry_run=true`, { method: "POST" });
      const msg = `Privacy erasure for this client will:\n• purge ${plan.email_bodies_purged} email bodies\n• delete ${plan.emails_deleted} emails not tied to billing\n• clear ${plan.dictation_cleared} dictation transcripts\n• delete ${plan.email_rules_deleted} sender rules\n\nKept as required by law: ${plan.kept_billing_entries} time entries and ${plan.kept_invoices} invoices${plan.kept_until ? " until " + plan.kept_until : ""}.\n\nThis cannot be undone. Continue?`;
      if (!confirm(msg)) return;
      await api(`/api/privacy/erase-client/${er.dataset.erase}?dry_run=false`, { method: "POST" });
      toast("Client data erased (billing records retained)"); await loadClients(); renderClients();
    } catch (err) { toast(err.message, 6000); }
    return;
  }
  if (ev.target.dataset.rule) { await api("/api/rules/" + ev.target.dataset.rule, { method: "DELETE" }); await loadClients(); renderClients(); }
});

const RULE_FLAGS = ["no_block_billing", "no_vague", "require_task_code", "require_activity_code"];
function ruleSummary(c) {
  const r = c.billing_rules; if (!r) return "No billing rules";
  const n = ["max_tenths_entry", "max_tenths_day", "max_rate_cents", "min_words", "max_age_days", ...RULE_FLAGS].filter((k) => r[k]).length + (r.banned.length ? 1 : 0) + (r.excluded_expenses.length ? 1 : 0);
  return `${n} billing rule${n === 1 ? "" : "s"}${r.mode === "block" ? ", enforced" : ""}`;
}
function fillRules(f, r) {
  f.max_h_entry.value = r.max_tenths_entry ? hrs(r.max_tenths_entry) : ""; f.max_h_day.value = r.max_tenths_day ? hrs(r.max_tenths_day) : "";
  f.max_rate.value = r.max_rate_cents ? (r.max_rate_cents / 100).toFixed(2) : ""; f.max_age_days.value = r.max_age_days || ""; f.min_words.value = r.min_words || "";
  for (const k of RULE_FLAGS) f[k].checked = !!r[k];
  f.banned.value = (r.banned || []).join(", "); f.excluded_expenses.value = (r.excluded_expenses || []).join(", ");
  f.mode.value = r.mode || "warn"; f.notes.value = r.notes || "";
}
const RULE_NAMES = { max_tenths_entry: "Most hours in one entry", max_tenths_day: "Most hours a day", max_rate_cents: "Highest rate", max_age_days: "Oldest work (days)", min_words: "Fewest words",
  no_block_billing: "No block billing", no_vague: "No vague narratives", require_task_code: "Task code required", require_activity_code: "Activity code required", banned: "Not accepted", excluded_expenses: "Expense not paid", notes: "Other (kept as a note, not checked)" };
$("#glGo").onclick = async () => {
  const fd = new FormData(), file = $("#glFile").files[0], b = $("#glGo");
  if (file) fd.append("file", file); else if ($("#glText").value.trim()) fd.append("text", $("#glText").value); else return toast("Choose a file or paste the text");
  b.disabled = true; b.textContent = "Reading… this can take a minute"; $("#glOut").innerHTML = "";
  const forClient = $("#rulesForm").dataset.cid;
  try {
    const r = await api("/api/ai/guidelines", { method: "POST", body: fd });
    if ($("#rulesForm").dataset.cid !== forClient || !$("#rulesDlg").open) return;
    if (!r.found.length) { $("#glOut").innerHTML = `<p class="muted small">No billing rules were found.</p>`; return; }
    fillRules($("#rulesForm"), { ...r.rules, mode: $("#rulesForm").mode.value });
    $("#glOut").innerHTML = `<p class="small"><strong>Filled in below, not saved yet.</strong> Compare each with the guidelines:</p><ul class="gl">${r.found.map((x) => `<li><b>${esc(RULE_NAMES[x.rule] || x.rule)}</b>${x.value === true ? "" : ": " + esc(x.value)}
      <div class="muted small">“${esc(x.quote)}”</div>${x.found_in_text ? "" : '<div class="issue-line">' + ic("triangle-alert") + 'This wording wasn\'t found in the document. Check it carefully.</div>'}</li>`).join("")}</ul>`;
  } catch (err) { toast(err.message, 7000); } finally { b.disabled = false; b.textContent = "Read guidelines"; }
};
function openRules(cid) {
  const c = clientById(cid), dlg = $("#rulesDlg"), f = $("#rulesForm");
  $("#rulesTitle").textContent = `Billing rules: ${c.name}`; f.dataset.cid = cid;
  $("#glBox").classList.toggle("hidden", !AI.enabled); $("#glBox").open = false; $("#glOut").innerHTML = ""; $("#glFile").value = ""; $("#glText").value = "";
  fillRules(f, c.billing_rules || {});
  dlg.onclose = async () => {
    if (dlg.returnValue !== "ok") return;
    const n = (v, k = 1) => v ? Math.round(+v * k) : null, list = (v) => v.split(",").map((x) => x.trim()).filter(Boolean);
    try {
      await api(`/api/clients/${cid}/billing-rules`, { method: "PUT", body: { max_tenths_entry: n(f.max_h_entry.value, 10), max_tenths_day: n(f.max_h_day.value, 10),
        max_rate_cents: n(f.max_rate.value, 100), max_age_days: n(f.max_age_days.value), min_words: n(f.min_words.value), banned: list(f.banned.value),
        excluded_expenses: list(f.excluded_expenses.value.toUpperCase()), mode: f.mode.value, notes: f.notes.value, ...Object.fromEntries(RULE_FLAGS.map((k) => [k, f[k].checked])) } });
      toast("Billing rules saved");
    } catch (err) { toast(err.message, 5000); }
    await loadClients(); renderClients();
  };
  dlg.returnValue = ""; dlg.showModal();
}

// ---------- how a matter is billed: flat fees and shared payers ----------
let MB = null;
const matterById = (id) => clients.flatMap((c) => c.matters).find((m) => m.id == id);
async function openMatterBilling(mid) {
  const m = matterById(mid), c = clientById(m.client_id);
  MB = { mid, client: c, split: m.split.map((x) => ({ ...x })) };
  $("#mbillTitle").textContent = `${c.name}: ${m.name}`; $("#mbFlat").checked = !!m.flat_fee; $("#feeForm").reset(); $("#feeForm").fee_date.value = today();
  renderSplit(); await loadFees(); if (!$("#mbillDlg").open) $("#mbillDlg").showModal();
}
async function loadFees() {
  const fees = await api("/api/fees?matter_id=" + MB.mid);
  $("#mbFees").innerHTML = fees.length ? `<table class="grid">${fees.map((x) => `<tr><td>${esc(x.fee_date)}</td><td>${esc(x.description)}${x.invoice_number ? ` <span class="tag ${x.billed ? "" : "draft"}">${x.billed ? "#" + esc(x.invoice_number) : "on a draft bill"}</span>` : ""}</td>
    <td class="num">${money(x.amount_cents)}</td><td class="num">${x.invoice_id ? "" : `<button class="linkbtn" data-fdel="${x.id}" aria-label="Delete">${ic("x")}</button>`}</td></tr>`).join("")}</table>` : `<p class="muted small">None yet. For instalments, add one line for each with the date to bill it.</p>`;
}
$("#mbFees").onclick = async (ev) => {
  const id = ev.target.dataset.fdel; if (!id || !confirm("Delete this flat fee?")) return;
  try { await api("/api/fees/" + id, { method: "DELETE" }); } catch (err) { toast(err.message, 5000); }
  loadFees(); loadClients().then(renderClients);
};
$("#feeForm").onsubmit = async (ev) => {
  ev.preventDefault(); const f = ev.target;
  try { await api("/api/fees", { method: "POST", body: { matter_id: MB.mid, description: f.description.value, amount: +f.amount.value, fee_date: f.fee_date.value } }); f.reset(); f.fee_date.value = today(); toast("Flat fee added"); }
  catch (err) { return toast(err.message, 5000); }
  loadFees(); loadClients().then(renderClients);
};
function renderSplit() {
  const opts = (v) => clients.filter((c) => c.active || c.id === v).map((c) => `<option value="${c.id}" ${c.id === v ? "selected" : ""}>${esc(c.name)}</option>`).join("");
  $("#mbSplit").innerHTML = MB.split.map((p, i) => `<div class="row" data-i="${i}">${p.client_id === MB.client.id ? `<span class="payer">${esc(MB.client.name)}</span>` : `<select data-f="client" aria-label="Payer">${opts(p.client_id)}</select>`}
    <label class="small"><input type="number" data-f="pct" min="0.01" max="99.99" step="0.01" value="${p.percent}" aria-label="Percent"> %</label>${p.client_id === MB.client.id ? "" : `<button class="icon" data-rm aria-label="Remove payer">${ic("x")}</button>`}</div>`).join("") || `<p class="small">${esc(MB.client.name)} pays all of it.</p>`;
  const sum = MB.split.reduce((a, p) => a + Math.round((+p.percent || 0) * 100), 0) / 100;
  $("#mbSum").innerHTML = MB.split.length ? `Total <b class="${sum === 100 ? "" : "warn-text"}">${sum}%</b>` : "";
}
$("#mbAddPayer").onclick = () => {
  const used = new Set(MB.split.map((p) => p.client_id)); used.add(MB.client.id);
  const next = clients.find((c) => c.active && !used.has(c.id)); if (!next) return toast("Add the other payer as a client first");
  if (!MB.split.length) MB.split = [{ client_id: MB.client.id, percent: 50 }, { client_id: next.id, percent: 50 }]; else MB.split.push({ client_id: next.id, percent: 0 });
  renderSplit();
};
$("#mbSplit").addEventListener("change", (ev) => { const p = MB.split[ev.target.closest("[data-i]").dataset.i]; if (ev.target.dataset.f === "pct") p.percent = +ev.target.value; else p.client_id = +ev.target.value; renderSplit(); });
$("#mbSplit").addEventListener("click", (ev) => { if (ev.target.dataset.rm === undefined) return; MB.split.splice(+ev.target.closest("[data-i]").dataset.i, 1); if (MB.split.length === 1) MB.split = []; renderSplit(); });
$("#mbSave").onclick = async () => {
  try { await api(`/api/matters/${MB.mid}/billing`, { method: "PUT", body: { flat_fee: $("#mbFlat").checked, split: MB.split } }); $("#mbillDlg").close(); toast("Saved"); }
  catch (err) { return toast(err.message, 6000); }
  await loadClients(); renderClients();
};

// ---------- invoices tab ----------
$("#iClient").onchange = () => fillMatters($("#iMatter"), $("#iClient").value, true);
$("#invForm").start.value = firstOfMonth(); $("#invForm").end.value = today();
$("#invForm").onsubmit = async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  try {
    const { id, left_out } = await api("/api/invoices", { method: "POST", body: { client_id: +f.client_id.value, matter_id: +f.matter_id.value || null, start: f.start.value, end: f.end.value } });
    await loadInvoices(); loadClients(); openDraft(id); if (left_out.length) toast(`Left off: ${left_out.join(", ")}. Those matters have several payers, so choose the matter and bill it separately.`, 9000);
  } catch (err) { toast(err.message, 4000); }
};
let INVS = [], invView = "list";
const payTag = (i) => ({ paid: '<span class="tag paid">Paid</span>', overdue: `<span class="tag bad">${i.days_overdue} day${i.days_overdue === 1 ? "" : "s"} overdue</span>`, partial: '<span class="tag draft">Part paid</span>' })[i.payment_status] || "";
$("#invViews").onclick = (ev) => { const v = ev.target.dataset.view; if (v) { invView = v; loadInvoices().catch(() => {}); } };
$("#ivFilter").onchange = () => renderInvoices();
async function loadInvoices() {
  $$("#invViews button").forEach((b) => b.classList.toggle("on", b.dataset.view === invView));
  $("#iv-list").classList.toggle("hidden", invView !== "list"); $("#iv-owed").classList.toggle("hidden", invView !== "owed"); $("#iv-disputes").classList.toggle("hidden", invView !== "disputes");
  dispCount(); if (invView === "owed") return loadOwed(); if (invView === "disputes") return loadDisputes();
  INVS = await api("/api/invoices"); renderInvoices();
}
function renderInvoices() {
  const want = $("#ivFilter").value;
  const rows = INVS.filter((i) => !want || (want === "open" ? i.balance_cents > 0 : i.payment_status === want));
  $("#invRows").innerHTML = rows.map((i) => { const dr = i.status === "draft", open = i.balance_cents > 0; return `<tr class="${i.status === "void" ? "muted" : ""}">
    <td>${open && !i.disputed_cents ? `<input type="checkbox" data-pick="${i.id}" aria-label="Select invoice ${esc(i.number)}">` : ""}</td>
    <td>${dr ? '<span class="tag draft">Draft</span>' : esc(i.number)}${i.status === "void" ? ` <span class="tag bad" title="${esc(i.void_reason || "")}">VOID</span>` : ""}</td>
    <td>${esc(i.client_name)}${i.matter_name ? `<div class="muted small">${esc(i.matter_name)}${i.share_percent ? ` · ${i.share_percent}% share` : ""}</div>` : ""}</td>
    <td>${esc(i.period_start)} – ${esc(i.period_end)}</td><td class="num">${money(i.total_cents)}</td>
    <td class="num">${i.status !== "issued" ? "" : `${money(i.balance_cents)}<div>${payTag(i)}${i.disputed_cents ? ` <span class="tag draft">${i.disputed_cents >= i.balance_cents ? "In dispute" : money(i.disputed_cents) + " in dispute"}</span>` : ""}</div>`}</td>
    <td class="num acts">${dr ? `<button data-draft="${i.id}">Review</button>` : `${i.status === "issued" ? `<button class="${open ? "" : "ghost"}" data-pay="${i.id}">${open ? "Payment" : "Payments"}</button>` : ""}<a class="button ghost" target="_blank" href="/invoices/${i.id}.html">View / PDF</a>${menu(`More for invoice ${i.number}`, `
      <a class="button" href="/invoices/${i.id}.ledes">${ic("file-code")}LEDES</a>
      ${open ? `<button data-dispute="${i.id}">${ic("message-square-warning")}Dispute</button>` : ""}
      ${i.status === "void" ? "" : `<button class="danger" data-void="${i.id}">${ic("ban")}Void</button>`}`)}`}</td></tr>`; }).join("") || `<tr class="none"><td colspan="7"><div class="empty">${ic("receipt-text")}<p>${want ? "None." : "No invoices yet."}</p></div></td></tr>`;
  bulkBtn();
}
const picked = () => $$("[data-pick]:checked").map((x) => INVS.find((i) => i.id == x.dataset.pick));
function bulkBtn() { const p = picked(); $("#ivBulk").classList.toggle("hidden", !p.length); $("#ivBulk").textContent = `Mark ${p.length} paid in full (${money(p.reduce((a, i) => a + i.balance_cents, 0))})`; }
$("#invRows").addEventListener("change", bulkBtn);
$("#ivBulk").onclick = async () => {
  const p = picked(), day = prompt(`Record full payment of ${p.length} invoice(s), ${money(p.reduce((a, i) => a + i.balance_cents, 0))} in total.\n\nDate paid (YYYY-MM-DD):`, today());
  if (!day) return;
  try { await api("/api/payments", { method: "POST", body: { invoice_ids: p.map((i) => i.id), paid_date: day } }); toast("Payments recorded"); } catch (err) { toast(err.message, 6000); }
  loadInvoices(); loadClients();
};

// ---------- payments ----------
let PAY = null;
async function openPay(id) {
  PAY = INVS.find((i) => i.id == id); const list = await api("/api/payments?invoice_id=" + id), f = $("#payForm");
  $("#payTitle").textContent = `Invoice ${PAY.number} · ${PAY.client_name}`;
  $("#payList").innerHTML = `<p>Billed ${money(PAY.total_cents)} · <b>${money(PAY.balance_cents)} owed</b> · due ${esc(PAY.due_date)}</p>${PAY.disputed_cents ? `<div class="issue-box">${money(PAY.disputed_cents)} is in dispute. Settle that under Disputes before recording it here.</div>` : ""}` + (list.length ? `<table class="grid">${list.map((p) => `<tr class="${p.reversed ? "muted struck" : ""}"><td>${esc(p.paid_date)}</td>
    <td>${p.kind === "writeoff" ? "Write-off" : "Payment"}${p.method ? `, ${esc(p.method)}` : ""}${p.reference ? ` ${esc(p.reference)}` : ""}<div class="small muted">${esc([p.note, p.recorded_by && "by " + p.recorded_by, p.reversed && "Reversed: " + p.reverse_reason].filter(Boolean).join(" · "))}</div></td>
    <td class="num amt">${money(p.amount_cents)}</td><td class="num">${p.reversed ? "" : `<button class="linkbtn" data-rev="${p.id}">Reverse</button>`}</td></tr>`).join("")}</table>` : "");
  f.classList.toggle("hidden", PAY.balance_cents - PAY.disputed_cents <= 0); f.reset(); f.amount.value = ((PAY.balance_cents - PAY.disputed_cents) / 100).toFixed(2); f.amount.max = f.amount.value; f.paid_date.value = today(); payKind();
  if (!$("#payDlg").open) $("#payDlg").showModal();
}
const payKind = () => { const w = $("#payForm").kind.value === "writeoff"; $$(".payOnly").forEach((x) => x.classList.toggle("hidden", w)); $("#payForm").note.required = w; };
$("#payForm").kind.onchange = payKind;
async function payDone(id) { await loadInvoices(); loadClients(); if ($("#payDlg").open) await openPay(id); }
$("#payForm").onsubmit = async (ev) => {
  ev.preventDefault(); const f = ev.target, w = f.kind.value === "writeoff", b = f.querySelector("button"); b.disabled = true;
  try {
    await api("/api/payments", { method: "POST", body: { invoice_ids: [PAY.id], amount: +f.amount.value, kind: f.kind.value, paid_date: f.paid_date.value, method: w ? null : f.method.value, reference: w ? null : f.reference.value, note: f.note.value || null } });
    toast(w ? "Write-off recorded" : "Payment recorded"); await payDone(PAY.id);
  } catch (err) { toast(err.message, 7000); } finally { b.disabled = false; }
};
$("#payList").onclick = async (ev) => {
  const id = ev.target.dataset.rev; if (!id) return;
  const reason = prompt("Reverse this? It stays on record but no longer counts.\n\nReason (e.g. check returned):"); if (!reason?.trim()) return;
  try { await api(`/api/payments/${id}?reason=${encodeURIComponent(reason)}`, { method: "DELETE" }); await payDone(PAY.id); } catch (err) { toast(err.message, 5000); }
};

// ---------- owed ----------
const stat = (icon, label, value, sub = "", chart = "") => `<div class="tile"><div class="tile-top">${ic(icon)}${label}</div><b>${value}</b><div class="tile-sub">${sub}</div>${chart}</div>`;
async function loadOwed() {
  const a = await api("/api/receivables");
  $("#owedSummary").innerHTML = a.clients.length ? stat("wallet", "Owed", money(a.balance_cents), `${a.clients.length} client${a.clients.length === 1 ? "" : "s"}`) + stat("clock", "Overdue", money(a.overdue_cents), a.balance_cents ? `${Math.round(100 * a.overdue_cents / a.balance_cents)}% of what's owed` : "", a.balance_cents ? `<div class="bar" aria-hidden="true"><i style="width:${Math.min(100, 100 * a.overdue_cents / a.balance_cents)}%"></i></div>` : "") + (a.disputed_cents ? stat("message-square-warning", "In dispute", money(a.disputed_cents), "left out of reminders") : "") : "";
  $("#owedRows").innerHTML = a.clients.map((c) => `<tr><td>${esc(c.client_name)}<div class="muted small">${c.invoices} invoice${c.invoices === 1 ? "" : "s"}${c.disputed_cents ? ` · ${money(c.disputed_cents)} in dispute` : ""}${c.reminded_at ? ` · reminded ${new Date(c.reminded_at).toLocaleDateString()}` : ""}</div></td>
    ${a.buckets.map((b) => `<td class="num ${b !== "current" && c.buckets[b] ? "late" : ""}">${c.buckets[b] ? money(c.buckets[b]) : "–"}</td>`).join("")}<td class="num"><b>${money(c.balance_cents)}</b></td>
    <td class="num acts"><a class="button ghost" target="_blank" href="/invoices/statement/${c.client_id}">Statement</a> ${c.to_chase_cents ? `<button data-rem="${c.client_id}">Reminder</button>` : ""}</td></tr>`).join("")
    + (a.clients.length ? `<tr class="total"><td>All clients</td>${a.buckets.map((b) => `<td class="num">${a.totals[b] ? money(a.totals[b]) : "–"}</td>`).join("")}<td class="num">${money(a.balance_cents)}</td><td></td></tr>` : `<tr class="none"><td colspan="8"><div class="empty">${ic("circle-check")}<p>Nothing is owed.</p></div></td></tr>`);
}
let REM = null, REMDONE = null;
$("#owedRows").onclick = async (ev) => {
  const id = ev.target.dataset.rem; if (!id) return;
  try { const r = await api(`/api/receivables/${id}/reminder`); REM = id; REMDONE = reminded; $("#remTitle").textContent = "Reminder"; $("#remTo").value = r.to; $("#remSubj").value = r.subject; $("#remBody").value = r.body; $("#remDlg").showModal(); } catch (err) { toast(err.message, 5000); }
};
const reminded = async () => { try { await api(`/api/receivables/${REM}/reminded`, { method: "POST" }); } catch {} loadOwed().catch(() => {}); };
$("#remCopy").onclick = async () => { try { await navigator.clipboard.writeText($("#remBody").value); toast("Copied"); REMDONE(); } catch { $("#remBody").select(); toast("Press Ctrl/⌘+C to copy"); } };
$("#remOpen").onclick = () => { location.href = `mailto:${encodeURIComponent($("#remTo").value).replace(/%40/g, "@")}?subject=${encodeURIComponent($("#remSubj").value)}&body=${encodeURIComponent($("#remBody").value.replace(/\n/g, "\r\n"))}`; REMDONE(); };
$("#invRows").addEventListener("click", async (ev) => {
  if (ev.target.dataset.draft) return openDraft(+ev.target.dataset.draft);
  if (ev.target.dataset.pay) return openPay(+ev.target.dataset.pay).catch((err) => toast(err.message, 5000));
  if (ev.target.dataset.dispute) return openDispute(+ev.target.dataset.dispute).catch((err) => toast(err.message, 5000));
  const id = ev.target.dataset.void;
  if (!id) return;
  const shared = INVS.find((i) => i.id == id)?.share_percent;
  const reason = prompt((shared ? "Void this split bill? Every payer's invoice for it is voided together. They stay" : "Void this invoice? It stays") + " on record marked VOID, and its time and expenses go back to unbilled.\n\nReason:");
  if (reason === null) return;
  try { await api(`/api/invoices/${id}?reason=${encodeURIComponent(reason)}`, { method: "DELETE" }); } catch (err) { toast(err.message, 5000); }
  loadInvoices(); loadClients();
});

// ---------- rejected and reduced bills ----------
let DISP = null, DREASONS = {};
const OUTCOMES = { settled: "Settled", resubmitted: "Resubmitted", rebilled: "Rebilled", voided: "Bill voided" };
async function dispCount() { try { const r = await api("/api/disputes?status=open", { bg: true }); DREASONS = r.reasons; $("#dispTab").innerHTML = `Disputes${r.disputes.length ? ` <span class="badge">${r.disputes.length}</span>` : ""}`; } catch {} }
$("#dpFilter").onchange = () => loadDisputes().catch(() => {});
const dueNote = (d) => d.days_to_respond === null ? "" : `<div class="${d.days_to_respond <= 5 ? "issue-line" : "small muted"}">${d.days_to_respond < 0 ? `Reply was due ${esc(d.respond_by)}` : d.days_to_respond === 0 ? "Reply due today" : `${d.days_to_respond} day${d.days_to_respond === 1 ? "" : "s"} left to reply`}</div>`;
async function loadDisputes() {
  const v = $("#dpFilter").value, r = await api("/api/disputes" + (v ? "?status=" + v : "")); DREASONS = r.reasons;
  $("#dpRows").innerHTML = r.disputes.map((d) => `<tr><td>${esc(d.invoice_number)}<div class="muted small">${esc(d.client_name)}${d.matter_name ? " · " + esc(d.matter_name) : ""}</div></td>
    <td>${d.kind === "rejected" ? "Whole bill sent back" : `${d.items.length} line${d.items.length === 1 ? "" : "s"} reduced`}<div class="muted small">${esc(d.kind === "rejected" ? DREASONS[d.reason] : [...new Set(d.items.map((x) => x.reason_label))].join(", "))} · ${esc(d.notice_date)}</div></td>
    <td class="num">${money(d.cut_cents)}</td><td class="num">${d.recovered_cents === null ? "–" : money(d.recovered_cents)}</td>
    <td>${d.status === "closed" ? `<span class="tag">${OUTCOMES[d.outcome]}</span>` : d.status === "appealed" ? `<span class="tag draft">Appealed ${esc(d.appealed_date)}</span>` : `<span class="tag none">To answer</span>${dueNote(d)}`}</td>
    <td class="num"><button class="ghost" data-disp="${d.id}" data-inv="${d.invoice_id}">Open</button></td></tr>`).join("") || `<tr class="none"><td colspan="6"><div class="empty">${ic("circle-check")}<p>${v === "open" ? "No open disputes." : "None."}</p></div></td></tr>`;
}
$("#dpRows").onclick = (ev) => { const b = ev.target.dataset; if (b.disp) showDispute(+b.disp, +b.inv).catch((err) => toast(err.message, 5000)); };
async function showDispute(id, inv) { DISP = (await api("/api/disputes?invoice_id=" + inv)).disputes.find((d) => d.id === id); renderDispute(); if (!$("#dispDlg").open) $("#dispDlg").showModal(); }
async function openDispute(iid) {
  const i = INVS.find((x) => x.id === iid), r = await api("/api/disputes?invoice_id=" + iid); DREASONS = r.reasons;
  const cur = r.disputes.find((d) => d.status !== "closed"); if (cur) return showDispute(cur.id, iid);
  const lines = await api("/api/disputes/lines?invoice_id=" + iid);
  const opts = Object.entries(DREASONS).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("");
  $("#dispTitle").textContent = `Invoice ${i.number} · ${i.client_name}`;
  $("#dispBody").innerHTML = `<form id="dispNew">
    <label class="check"><input type="radio" name="kind" value="reduced" checked> The client won't pay part of it</label>
    <label class="check"><input type="radio" name="kind" value="rejected" ${i.settled_cents ? "disabled" : ""}> The whole bill was sent back${i.settled_cents ? " (not available: part is already paid)" : ""}</label>
    <div class="row"><label>Date of notice <input type="date" name="notice_date" value="${today()}" required></label><label>Reply by <input type="date" name="respond_by"></label><label>Their reference <input name="reference" maxlength="100"></label></div>
    <div id="dnLines"><p class="muted small">Tick each line they cut and enter how much came off.</p>
      <div class="scroll cutlist"><table class="grid">${[...lines.map((l) => ({ ...l, label: `${esc(l.work_date)}${l.who ? " · " + esc(l.who) : ""}${l.hours ? ` · ${esc(l.hours)}h` : ""}` })), { line_type: "invoice", line_id: "", description: "A cut to the whole bill, such as a percentage", max_cents: i.balance_cents, label: "Whole bill", blank: true }]
        .map((l) => `<tr data-type="${l.line_type}" data-id="${l.line_id}"><td><input type="checkbox" data-f="on" aria-label="Cut this line"></td><td><div class="muted small">${l.label}</div>${esc(l.description)}<div class="muted small">Billed ${money(l.max_cents)}</div></td>
          <td class="cutcell hidden"><input type="number" data-f="amt" min="0.01" step="0.01" max="${(l.max_cents / 100).toFixed(2)}" value="${l.blank ? "" : (l.max_cents / 100).toFixed(2)}" aria-label="Amount cut"><select data-f="reason" aria-label="Reason">${opts}</select></td></tr>`).join("")}</table></div>
      <p><b id="dnSum"></b></p></div>
    <div id="dnRej" class="hidden"><label>Why <select name="reason">${opts}</select></label></div>
    <label>Notes <textarea name="note" rows="2" maxlength="2000"></textarea></label>
    <div class="actions"><button class="primary">Save</button></div></form>`;
  const f = $("#dispNew"), rows = () => $$("#dnLines tr").filter((t) => $('[data-f="on"]', t).checked);
  const sync = () => {
    const rej = f.kind.value === "rejected"; $("#dnLines").classList.toggle("hidden", rej); $("#dnRej").classList.toggle("hidden", !rej);
    $$("#dnLines tr").forEach((t) => { const on = !rej && $('[data-f="on"]', t).checked; $(".cutcell", t).classList.toggle("hidden", !on); $('[data-f="amt"]', t).disabled = !on; $('[data-f="amt"]', t).required = on; });
    $("#dnSum").textContent = rows().length ? `Cut: ${money(rows().reduce((a, t) => a + Math.round((+$('[data-f="amt"]', t).value || 0) * 100), 0))} of ${money(i.balance_cents)} owed` : "";
  };
  f.addEventListener("input", sync); sync();
  f.onsubmit = async (ev) => {
    ev.preventDefault(); const b = f.querySelector(".actions button"); b.disabled = true;
    const items = rows().map((t) => ({ line_type: t.dataset.type, line_id: +t.dataset.id || null, amount: +$('[data-f="amt"]', t).value, reason: $('[data-f="reason"]', t).value }));
    try {
      const d = await api("/api/disputes", { method: "POST", body: { invoice_id: iid, kind: f.kind.value, notice_date: f.notice_date.value, respond_by: f.respond_by.value || null, reference: f.reference.value || null, reason: f.reason.value, note: f.note.value || null, items: f.kind.value === "rejected" ? [] : items } });
      toast("Dispute recorded"); DISP = d; renderDispute(); loadInvoices(); loadClients();
    } catch (err) { toast(err.message, 7000); b.disabled = false; }
  };
  $("#dispDlg").showModal();
}
function renderDispute() {
  const d = DISP, live = d.status !== "closed", red = d.kind === "reduced";
  $("#dispTitle").textContent = `Invoice ${d.invoice_number} · ${d.client_name}`;
  $("#dispBody").innerHTML = `<p>${red ? `Client cut <b>${money(d.cut_cents)}</b>` : `<b>Whole bill sent back</b> (${esc(DREASONS[d.reason])})`} · notice ${esc(d.notice_date)}${d.reference ? ` · ref. ${esc(d.reference)}` : ""}${d.appealed_date ? ` · appealed ${esc(d.appealed_date)}` : ""}</p>
    ${live && d.respond_by ? `<p class="small">Reply by ${esc(d.respond_by)} ${dueNote(d)}</p>` : ""}${d.note ? `<p class="muted small">${esc(d.note)}</p>` : ""}
    ${!live ? `<p><span class="tag">${OUTCOMES[d.outcome]}</span> ${esc(d.closed_date)}${d.outcome === "settled" ? ` · recovered ${money(d.recovered_cents)}, wrote off ${money(d.written_off_cents)}` : ""}</p>` : ""}
    ${red ? `${live ? '<p class="muted small">Write your answer to each cut for the appeal. Once the client decides, enter what they agreed to pay after all and settle.</p>' : ""}
    ${d.items.map((x) => `<div class="cut" data-item="${x.id}"><div class="mhead"><span>${esc(x.description)}</span><span class="muted small">${x.work_date ? esc(x.work_date) + " · " : ""}cut ${money(x.amount_cents)} · ${esc(x.reason_label)}</span></div>
      ${live ? `<textarea rows="2" data-f="resp" placeholder="Your answer (optional)" aria-label="Your answer">${esc(x.response || "")}</textarea>
        <label class="small">Client agreed to pay $ <input type="number" data-f="rec" min="0" step="0.01" max="${(x.amount_cents / 100).toFixed(2)}" value="0.00"></label>` : `${x.response ? `<div class="small">${esc(x.response)}</div>` : ""}<div class="small muted">Recovered ${money(x.recovered_cents || 0)}</div>`}</div>`).join("")}` : ""}
    ${live ? `<p id="dsSum" class="small"></p><div class="actions wrap"><button class="linkbtn plain" data-d="withdraw">Client withdrew it / recorded by mistake</button>
      ${red ? `<button class="ghost" data-d="letter">Prepare appeal</button><button class="primary" data-d="settle">Settle</button>` : `<button class="ghost" data-d="resubmitted">I sent it again as is</button><button class="primary" data-d="rebill">Fix and rebill</button>`}</div>
      ${red ? "" : '<p class="muted small">“Fix and rebill” voids this bill and puts the same work on a new draft, keeping your write-downs and wording, so you can correct it and issue it under a new number.</p>'}` : ""}`;
  dispSum();
}
const dispRec = () => $$("#dispBody .cut").map((el) => ({ id: +el.dataset.item, amount: +($('[data-f="rec"]', el)?.value || 0) }));
function dispSum() { const p = $("#dsSum"); if (!p || DISP.kind !== "reduced") return; const r = dispRec().reduce((a, x) => a + Math.round(x.amount * 100), 0); p.innerHTML = `Settling now keeps <b>${money(r)}</b> owed and writes off <b>${money(DISP.cut_cents - r)}</b>.`; }
$("#dispBody").addEventListener("input", (ev) => { if (ev.target.dataset.f === "rec") dispSum(); });
async function dispKeep() { const items = $$("#dispBody .cut").map((el) => ({ id: +el.dataset.item, response: $('[data-f="resp"]', el)?.value || null })); if (DISP.status !== "closed" && items.length) DISP = await api(`/api/disputes/${DISP.id}`, { method: "PATCH", body: { items } }); }
$("#dispDlg").addEventListener("close", () => { if ($("#dispBody .cut textarea")) dispKeep().catch(() => {}); });
$("#dispBody").addEventListener("click", async (ev) => {
  const a = ev.target.dataset.d; if (!a) return;
  const post = (what, body) => api(`/api/disputes/${DISP.id}/${what}`, { method: "POST", body: body || {} });
  try {
    if (a === "letter") {
      await dispKeep(); const r = await api(`/api/disputes/${DISP.id}/letter`), id = DISP.id;
      REMDONE = async () => { try { await api(`/api/disputes/${id}/appealed`, { method: "POST" }); } catch {} loadInvoices().catch(() => {}); };
      $("#dispDlg").close(); $("#remTitle").textContent = "Appeal"; $("#remTo").value = r.to; $("#remSubj").value = r.subject; $("#remBody").value = r.body; $("#remDlg").showModal();
      if (r.unanswered) toast(`${r.unanswered} cut${r.unanswered > 1 ? "s have" : " has"} no answer yet`, 5000);
      return;
    }
    if (a === "settle") {
      const rec = dispRec(), kept = rec.reduce((x, r) => x + Math.round(r.amount * 100), 0);
      if (!confirm(`Settle this dispute? ${money(kept)} stays owed and ${money(DISP.cut_cents - kept)} is written off.`)) return;
      await dispKeep(); await post("settle", { recovered: rec }); toast("Dispute settled");
    } else if (a === "resubmitted") {
      const due = prompt("Mark this bill as sent again, unchanged. It counts as owed again.\n\nNew due date (YYYY-MM-DD), or leave blank to keep the old one:", ""); if (due === null) return;
      await api(`/api/disputes/${DISP.id}/resubmitted${due.trim() ? "?due_date=" + encodeURIComponent(due.trim()) : ""}`, { method: "POST" }); toast("Marked as resubmitted");
    } else if (a === "rebill") {
      if (!confirm(`Void invoice ${DISP.invoice_number} and start a new draft with the same work?`)) return;
      const r = await post("rebill"); $("#dispDlg").close(); invView = "list"; await loadInvoices(); loadClients(); openDraft(r.draft_id); return toast(r.voided > 1 ? "All payers' invoices were voided. Correct this draft and issue it." : "Correct this draft and issue it", 5000);
    } else if (a === "withdraw") {
      if (!confirm("Remove this dispute? The full amount counts as owed again.")) return;
      await post("withdraw"); toast("Dispute removed");
    }
    DISP = { ...DISP, status: "closed" }; $("#dispDlg").close(); loadInvoices(); loadClients();
  } catch (err) { toast(err.message, 7000); }
});

// ---------- reports ----------
let rpBy = "person";
const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
function rpDates() {
  const n = new Date(), y = n.getFullYear(), m = n.getMonth(), r = $("#rpRange").value;
  const d = { month: [new Date(y, m, 1), n], last: [new Date(y, m - 1, 1), new Date(y, m, 0)], quarter: [new Date(y, m - m % 3, 1), n], year: [new Date(y, 0, 1), n], lastyear: [new Date(y - 1, 0, 1), new Date(y - 1, 11, 31)] }[r];
  if (d) { $("#rpStart").value = iso(d[0]); $("#rpEnd").value = iso(d[1]); }
  $("#rpStart").disabled = $("#rpEnd").disabled = !!d;
}
$("#rpRange").onchange = () => { rpDates(); loadReports().catch(() => {}); };
$("#rpStart").onchange = $("#rpEnd").onchange = () => loadReports().catch((err) => toast(err.message, 5000));
const pct = (v) => v === null ? "–" : v.toFixed(0) + "%", cash = (c) => c ? money(c) : "–";
async function loadReports() {
  if ($("#rpRange").value !== "custom") rpDates();
  const q = new URLSearchParams({ start: $("#rpStart").value, end: $("#rpEnd").value, by: rpBy }), r = await api("/api/reports?" + q), p = r.period.totals, w = r.work, c = r.cuts;
  const active = r.period.months.slice(Math.max(0, r.period.months.findIndex((m) => m.tenths || m.issued_cents || m.collected_cents || m.written_off_cents)));
  // one bar a month from the same figures as the table below; a single month needs no chart
  const bars = (key, show) => { const top = Math.max(...active.map((m) => m[key])); return active.length < 3 || !top ? "" : `<div class="bars-box"><div class="bars" aria-hidden="true">${active.map((m) => `<i class="${m[key] === top ? "top" : ""}" style="height:${m[key] ? Math.max(6, 100 * m[key] / top) : 0}%" title="${new Date(m.month + "-15T12:00").toLocaleDateString(undefined, { month: "long", year: "numeric" })}: ${show(m[key])}"></i>`).join("")}</div><small>${[active[0], active.at(-1)].map((m) => new Date(m.month + "-15T12:00").toLocaleDateString(undefined, { month: "short" })).join(" – ")}</small></div>`; };
  const line = (g, cls = "") => `<tr class="${cls}"><td>${esc(g.name)}${g.client_name ? `<div class="muted small">${esc(g.client_name)}</div>` : ""}</td><td class="num">${hrs(g.tenths)}${g.flat_tenths ? `<div class="muted small">${hrs(g.flat_tenths)} flat fee</div>` : ""}</td><td class="num">${cash(g.worked_cents)}</td><td class="num">${cash(g.unbilled_cents)}</td>
    <td class="num">${cash(g.written_down_cents)}</td><td class="num">${cash(g.billed_cents)}</td><td class="num">${pct(g.billed_percent)}</td><td class="num">${cash(g.client_cut_cents)}</td><td class="num">${cash(g.collected_cents)}</td><td class="num">${pct(g.collected_percent)}</td></tr>`;
  $("#rpBody").innerHTML = `<div class="tiles">${stat("clock", "Hours worked", hrs(p.tenths), "", bars("tenths", hrs))}${stat("receipt-text", "Bills issued", money(p.issued_cents), "", bars("issued_cents", money))}${stat("banknote", "Money received", money(p.collected_cents), "", bars("collected_cents", money))}${stat("ban", "Written off", money(p.written_off_cents), "after billing", bars("written_off_cents", money))}</div>
    <div class="card"><div class="rp-head"><h3>What became of the time</h3><div class="seg" id="rpBy">${[["person", "People"], ["client", "Clients"], ["matter", "Matters"]].map(([k, v]) => `<button data-by="${k}" class="${rpBy === k ? "on" : ""}">${v}</button>`).join("")}</div><a class="button ghost" href="/api/reports.csv?${q}">${ic("download")}Download CSV</a></div>
      <p class="muted small">For time worked in this period, wherever it stands today. Expenses and flat fees aren't included.</p>
      <div class="scroll"><table class="grid rp"><thead><tr><th></th><th class="num">Hours</th><th class="num" title="Hours at their recorded rate">Value</th><th class="num">Not yet billed</th><th class="num" title="Reductions, no-charge time and discounts you gave before issuing">Written down</th><th class="num">Billed</th><th class="num" title="Billed, as a share of what that time was worth">Kept</th><th class="num" title="Cut by the client and not recovered">Client cuts</th><th class="num">Collected</th><th class="num" title="Collected, as a share of what was billed">Paid</th></tr></thead>
      <tbody>${w.rows.length ? w.rows.map((g) => line(g)).join("") + line(w.total, "total") : '<tr><td colspan="10" class="muted">No time in this period.</td></tr>'}</tbody></table></div>
      <p class="muted small"><b>Kept</b> is billed time against its value. <b>Paid</b> is money received against what was billed. Part payments are shared across a bill's lines.</p></div>
    <div class="card"><h3>Month by month</h3><div class="scroll"><table class="grid"><thead><tr><th>Month</th><th class="num">Hours worked</th><th class="num">Bills issued</th><th class="num">Received</th><th class="num">Written off</th></tr></thead><tbody>${active.map((m) => `<tr><td>${new Date(m.month + "-15T12:00").toLocaleDateString(undefined, { month: "long", year: "numeric" })}</td><td class="num">${hrs(m.tenths)}</td><td class="num">${cash(m.issued_cents)}</td><td class="num">${cash(m.collected_cents)}</td><td class="num">${cash(m.written_off_cents)}</td></tr>`).join("")}</tbody></table></div>
      <p class="muted small">By the date each thing happened, so money received may be for earlier bills.</p></div>
    <div class="card"><h3>Why clients cut bills</h3>${c.reasons.length || c.rejected_count ? `${c.reasons.length ? `<div class="scroll"><table class="grid"><thead><tr><th>Reason</th><th class="num">Lines</th><th class="num">Cut</th><th class="num">Recovered</th><th class="num">Written off</th><th class="num">Still open</th></tr></thead><tbody>${c.reasons.map((x) => `<tr><td>${esc(x.label)}</td><td class="num">${x.lines}</td><td class="num">${money(x.cut_cents)}</td><td class="num">${cash(x.recovered_cents)}</td><td class="num">${cash(x.written_off_cents)}</td><td class="num">${cash(x.pending_cents)}</td></tr>`).join("")}</tbody></table></div>` : ""}
      ${c.rejected_count ? `<p class="small">${c.rejected_count} bill${c.rejected_count === 1 ? " was" : "s were"} sent back whole: ${c.rejected.map((x) => `${esc(x.label)} (${x.bills})`).join(", ")}.</p>` : ""}` : '<p class="muted">No cuts or rejections recorded in this period.</p>'}</div>
    ${r.flat_fees.length ? `<div class="card"><h3>Flat-fee matters to date</h3><div class="scroll"><table class="grid"><thead><tr><th>Matter</th><th class="num">Fee</th><th class="num">Billed so far</th><th class="num">Hours</th><th class="num">Works out to</th><th class="num">Hours at normal rates</th><th class="num">Difference</th></tr></thead><tbody>${r.flat_fees.map((m) => `<tr><td>${esc(m.name)}<div class="muted small">${esc(m.client_name)}</div></td><td class="num">${money(m.fee_cents)}</td><td class="num">${cash(m.billed_cents)}</td><td class="num">${hrs(m.tenths)}</td><td class="num">${m.effective_rate_cents === null ? "–" : money(m.effective_rate_cents) + "/hr"}</td><td class="num">${cash(m.hourly_value_cents)}</td><td class="num ${m.difference_cents < 0 ? "late" : ""}">${m.difference_cents < 0 ? "−" : "+"}${money(Math.abs(m.difference_cents))}</td></tr>`).join("")}</tbody></table></div><p class="muted small">All time, not just this period.</p></div>` : ""}`;
}
$("#rpBody").addEventListener("click", (ev) => { const b = ev.target.dataset.by; if (b) { rpBy = b; loadReports().catch((err) => toast(err.message, 5000)); } });

// ---------- draft bill ----------
let DRAFT = null;
async function openDraft(id) {
  try { DRAFT = await api(`/api/invoices/${id}`); } catch (err) { toast(err.message, 5000); return loadInvoices(); }
  renderDraft(); $("#draftBox").scrollIntoView({ block: "start", behavior: "smooth" });
}
function renderDraft() {
  const d = DRAFT, box = $("#draftBox"), iss = d.issues;
  box.classList.toggle("hidden", !d); if (!d) return;
  box.innerHTML = `<div class="dlg-head"><h3>Draft bill: ${esc(d.client_name)}${d.matter_name ? ` · ${esc(d.matter_name)}` : ""}</h3><button class="icon" id="dfClose" aria-label="Close">${ic("x")}</button></div>
    <p class="muted small">${esc(d.period_start)} – ${esc(d.period_end)}. Changes here affect only the bill; the time as recorded is kept. The client sees billed hours, not hours worked.</p>
    ${iss.count ? `<div class="issue-box">${ic("triangle-alert")}${iss.count} problem${iss.count > 1 ? "s" : ""} with this client's billing rules${iss.mode === "block" ? ". Fix them, or give a reason when you issue the bill." : "."}</div>` : ""}
    <div class="scroll"><table class="grid draft"><thead><tr><th>Date</th><th>By</th><th>Narrative on the bill</th><th class="num">Worked</th><th class="num">Bill</th><th>No charge</th><th class="num">Amount</th><th></th></tr></thead><tbody>
    ${d.lines.map((l) => `<tr data-line="${l.id}"><td>${esc(l.work_date)}${l.matter_name ? `<div class="muted small">${esc(l.matter_name)}</div>` : ""}</td><td>${esc(l.timekeeper.id || l.timekeeper.name)}</td>
      <td><textarea rows="2" data-f="narrative" aria-label="Narrative">${esc(l.narrative)}</textarea>${issueTags(iss.entries[l.id])}</td>
      <td class="num">${hrs(l.worked_tenths)}</td>
      <td class="num"><input type="number" data-f="billed_hours" aria-label="Hours to bill" step="0.1" min="0.1" max="${hrs(l.worked_tenths)}" value="${hrs(l.no_charge ? l.worked_tenths : l.tenths)}" ${l.no_charge ? "disabled" : ""}></td>
      <td><input type="checkbox" data-f="no_charge" aria-label="No charge" ${l.no_charge ? "checked" : ""}></td>
      <td class="num">${l.amount_cents < Math.round(+l.worked_amount * 100) ? `<s class="muted small">${money(Math.round(+l.worked_amount * 100))}</s><br>` : ""}${l.no_charge ? "No charge" : money(l.amount_cents)}</td>
      <td class="num"><button class="linkbtn plain" data-off="${l.id}" title="Leave unbilled for a later bill">Hold back</button></td></tr>`).join("")}
    ${d.flat_fees.map((x) => `<tr><td>${esc(x.fee_date)}${x.matter_name ? `<div class="muted small">${esc(x.matter_name)}</div>` : ""}</td><td></td><td>${esc(x.description)} <span class="muted small">Flat fee</span></td><td></td><td></td><td></td>
      <td class="num">${money(x.amount_cents)}</td><td class="num"><button class="linkbtn plain" data-offf="${x.id}" title="Leave unbilled for a later bill">Hold back</button></td></tr>`).join("")}
    ${d.expenses.map((x) => `<tr><td>${esc(x.expense_date)}</td><td></td><td>${esc(x.description)} <span class="muted small">${esc(x.category)}</span>${issueTags(iss.expenses[x.id])}</td><td></td><td></td><td></td>
      <td class="num">${money(x.amount_cents)}</td><td class="num"><button class="linkbtn plain" data-offx="${x.id}" title="Leave unbilled for a later bill">Hold back</button></td></tr>`).join("")}
    </tbody></table></div>
    <div class="draft-foot">
      <div class="row"><label>Discount ($) <input type="number" id="dfDisc" min="0" step="0.01" value="${d.discount_cents ? (d.discount_cents / 100).toFixed(2) : ""}"></label>
        <label>Shown as <input id="dfNote" maxlength="200" placeholder="Courtesy discount" value="${esc(d.discount_note || "")}"></label></div>
      <div class="draft-total">Fees ${money(d.fees_cents)}${d.expenses_cents ? ` + expenses ${money(d.expenses_cents)}` : ""}${d.discount_cents ? ` − discount ${money(d.discount_cents)}` : ""}<strong>${money(d.total_cents)}</strong></div>
    </div>
    ${d.split.length ? `<div class="split-box"><b>Split between ${d.split.length} payers.</b> Issuing creates one invoice for each: ${d.split.map((p) => `${esc(p.client_name)} ${p.percent}% (${money(p.amount_cents)})`).join(" · ")}</div>` : ""}
    <div class="actions"><button class="danger" id="dfDiscard">Discard draft</button><a class="button ghost" target="_blank" href="/invoices/${d.id}.html">Preview</a><button id="dfIssue" class="primary">Issue bill</button></div>`;
}
async function draftSave(body) {
  try { DRAFT = await api(`/api/invoices/${DRAFT.id}`, { method: "PATCH", body }); renderDraft(); loadInvoices(); return true; }
  catch (err) { toast(err.message, 6000); renderDraft(); return false; }
}
$("#draftBox").addEventListener("change", (ev) => {
  const t = ev.target, tr = t.closest("[data-line]");
  if (tr) {
    const v = t.dataset.f === "no_charge" ? t.checked : t.dataset.f === "billed_hours" ? +t.value : t.value;
    return (draftSave._p = draftSave({ lines: [{ id: +tr.dataset.line, [t.dataset.f]: v }] }));
  }
  if (t.id === "dfDisc" || t.id === "dfNote") draftSave._p = draftSave({ discount: +$("#dfDisc").value || 0, discount_note: $("#dfNote").value });
});
$("#draftBox").addEventListener("click", async (ev) => {
  const t = ev.target;
  if (t.id === "dfClose") { DRAFT = null; $("#draftBox").classList.add("hidden"); return; }
  if (t.dataset.off) return draftSave({ remove_entries: [+t.dataset.off] });
  if (t.dataset.offf) return draftSave({ remove_fees: [+t.dataset.offf] });
  if (t.dataset.offx) return draftSave({ remove_expenses: [+t.dataset.offx] });
  if (t.id === "dfDiscard") {
    if (!confirm("Discard this draft? Its time and expenses go back to unbilled, and any write-downs are lost.")) return;
    try { await api(`/api/invoices/${DRAFT.id}`, { method: "DELETE" }); toast("Draft discarded"); } catch (err) { toast(err.message, 5000); }
  } else if (t.id === "dfIssue") {
    if (await draftSave._p === false) return;   // an edit still being saved, or refused
    let override = null;
    if (DRAFT.issues.mode === "block" && DRAFT.issues.count) {
      override = prompt(`${DRAFT.issues.count} line problem(s) break this client's billing rules.\n\nTo issue the bill anyway, give a reason (kept in the audit trail):`);
      if (!override?.trim()) return;
    } else if (!confirm(DRAFT.split.length ? `Issue ${DRAFT.split.length} invoices totalling ${money(DRAFT.total_cents)}? They get their numbers and can't be edited after this.` : `Issue this bill for ${money(DRAFT.total_cents)}? It gets its number and can't be edited after this.`)) return;
    const id = DRAFT.id;
    try { const r = await api(`/api/invoices/${id}/issue`, { method: "POST", body: { override } }); toast(`Invoice${r.issued.length > 1 ? "s" : ""} ${r.issued.map((x) => x.number).join(", ")} issued`, 5000); }
    catch (err) { toast(err.message, 6000); return openDraft(id); }
  } else return;
  DRAFT = null; $("#draftBox").classList.add("hidden"); loadInvoices(); loadClients();
});

// ---------- expenses ----------
let expenses = [], EXP_CODES = {};
["#expClient", "#xUnbilled"].forEach((q) => $(q).addEventListener("change", loadExpenses));
async function loadExpenses() {
  const p = new URLSearchParams(); if ($("#xUnbilled").checked) p.set("unbilled", "true"); if ($("#expClient").value) p.set("client_id", $("#expClient").value);
  const r = await api("/api/expenses?" + p); expenses = r.expenses; EXP_CODES = r.codes;
  $("#xSummary").innerHTML = figs([[expenses.length, `expense${expenses.length === 1 ? "" : "s"}`], [money(expenses.reduce((a, x) => a + x.amount_cents, 0)), ""]]);
  $("#xRows").innerHTML = expenses.map((x) => `<tr><td>${esc(x.expense_date)}</td><td>${esc(x.client_name)}${x.matter_name ? `<div class="muted small">${esc(x.matter_name)}</div>` : ""}${can("time.view_all") ? `<div class="muted small with-ic">${ic("user")}${esc(x.user_name || "—")}</div>` : ""}</td>
    <td>${esc(x.description)} <span class="muted small">${esc(x.category)} (${esc(x.code)})</span>${x.invoice_number ? ` <span class="tag ${x.billed ? "" : "draft"}">${x.billed ? "#" + esc(x.invoice_number) : "on a draft bill"}</span>` : ""}${issueTags(x.issues)}</td>
    <td class="num">${x.quantity === 1 ? "" : `${esc(x.quantity)} × ${money(x.unit_cents)}`}</td><td class="num">${money(x.amount_cents)}</td>
    <td class="num acts">${x.invoice_id || !(x.user_id === ME.id || can("time.edit_all")) ? "" : `<button class="ghost" data-xedit="${x.id}">Edit</button><button class="icon" data-xdel="${x.id}" aria-label="Delete expense" title="Delete">${ic("trash-2")}</button>`}</td></tr>`).join("") || `<tr class="none"><td colspan="6"><div class="empty">${ic("wallet")}<p>No expenses here.</p></div></td></tr>`;
}
$("#xRows").addEventListener("click", async (ev) => {
  const { xedit, xdel } = ev.target.dataset;
  if (xedit) editExpense(expenses.find((x) => x.id == xedit));
  if (xdel && confirm("Delete this expense?")) { try { await api("/api/expenses/" + xdel, { method: "DELETE" }); } catch (err) { toast(err.message, 5000); } loadExpenses(); loadClients(); }
});
$("#xAdd").onclick = () => editExpense(null);
function editExpense(x) {
  const dlg = $("#expDlg"), f = $("#expForm");
  $("#expTitle").textContent = x ? "Edit expense" : "Add expense";
  f.client_id.innerHTML = clientOptions(x?.client_id || $("#expClient").value); fillMatters(f.matter_id, f.client_id.value, false, x?.matter_id || "");
  f.client_id.onchange = () => fillMatters(f.matter_id, f.client_id.value);
  f.code.innerHTML = Object.entries(EXP_CODES).map(([k, v]) => `<option value="${esc(k)}">${esc(v)} (${esc(k)})</option>`).join(""); f.code.value = x?.code || "E112";
  f.expense_date.value = x?.expense_date || today(); f.description.value = x?.description || ""; f.quantity.value = x?.quantity ?? 1; f.unit.value = x ? (x.unit_cents / 100).toFixed(2) : "";
  const total = () => { $("#expTotal").textContent = money(Math.round((+f.quantity.value || 0) * Math.round((+f.unit.value || 0) * 100))); };
  f.quantity.oninput = f.unit.oninput = total; total();
  dlg.onclose = async () => {
    if (dlg.returnValue !== "ok") return;
    const body = { client_id: +f.client_id.value, matter_id: +f.matter_id.value || null, expense_date: f.expense_date.value, code: f.code.value, description: f.description.value, quantity: +f.quantity.value, unit: +f.unit.value };
    try { savedMsg("Expense saved", await api(x ? "/api/expenses/" + x.id : "/api/expenses", { method: x ? "PUT" : "POST", body })); } catch (err) { toast(err.message, 5000); }
    loadExpenses(); loadClients();
  };
  dlg.returnValue = ""; dlg.showModal();
}

// ---------- missed time ----------
const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
let missed = [];
async function loadMissedCount() {
  if (!can("inbox")) return;
  try { const r = await api("/api/missed?" + new URLSearchParams({ days: 7, tz: TZ }), { bg: true }); $("#missedTab").innerHTML = `Missed time${r.items.length ? ` <span class="badge">${r.items.length}</span>` : ""}`; } catch {}
}
$("#mDays").onchange = loadMissed;
$("#calHint").onclick = async () => { showTab("settings"); setTimeout(() => $("#calCard")?.scrollIntoView({ behavior: "smooth" }), 600); };
async function loadMissed() {
  api("/api/calendar", { bg: true }).then((c) => { $("#calHint").classList.toggle("hidden", c.connected && !c.last_error); $("#calHint").textContent = c.last_error ? "Calendar needs attention" : "Connect your calendar"; }).catch(() => {});
  const r = await api("/api/missed?" + new URLSearchParams({ days: $("#mDays").value, tz: TZ })); missed = r.items;
  $("#mSummary").textContent = missed.length ? `${missed.length} to check · about ${hrs(r.tenths)} hours` : "";
  let day = "";
  $("#mList").innerHTML = missed.map((g, i) => `${g.date !== day ? `<h4 class="mday">${new Date((day = g.date) + "T12:00").toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" })}</h4>` : ""}
    <div class="card missed" data-i="${i}"><div class="mhead"><strong>${esc(g.subject)}</strong><span class="muted small with-ic">${g.kind === "meeting" ? `${ic("calendar")}${new Date(g.start).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}–${new Date(g.end).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}${g.to ? ` with ${esc(g.to)}` : ""}${g.already_tenths ? ` · ${hrs(g.already_tenths)}h already logged for this client that day` : ""}` : `${ic("mail")}to ${esc(g.to)}${g.count > 1 ? ` · ${g.count} emails` : ""}${g.already_tenths ? ` · ${hrs(g.already_tenths)}h already logged on this conversation` : ""}`}</span></div>
      <div class="row"><select data-f="client" aria-label="Client">${clientOptions(g.client_id)}</select><select data-f="matter" aria-label="Matter"></select>
        <label class="muted small">Hours <input data-f="hours" type="number" step="0.1" min="0.1" max="24" value="${hrs(g.tenths)}"></label></div>
      <textarea data-f="narr" rows="2" aria-label="Narrative">${esc(g.narrative)}</textarea>
      <div class="actions"><button class="ghost" data-a="skip">Not billable</button><button data-a="log">Log time</button></div></div>`).join("") || `<div class="empty">${ic("circle-check")}<p>Nothing missed. Everything found in this period is logged or marked not billable.</p></div>`;
  $$(".missed").forEach((el) => fillMatters($('[data-f="matter"]', el), missed[el.dataset.i].client_id, false, missed[el.dataset.i].matter_id || ""));
}
$("#mList").addEventListener("change", (ev) => { if (ev.target.dataset.f === "client") fillMatters($('[data-f="matter"]', ev.target.closest(".missed")), ev.target.value); });
$("#mList").addEventListener("click", async (ev) => {
  const a = ev.target.dataset.a; if (!a) return;
  const el = ev.target.closest(".missed"), g = missed[el.dataset.i], v = (k) => $(`[data-f="${k}"]`, el).value;
  if (a === "log" && !v("client")) return toast("Pick a client first");
  $$("button", el).forEach((b) => (b.disabled = true));
  try {
    if (a === "skip") await api("/api/missed/dismiss", { method: "POST", body: g.kind === "meeting" ? { event_id: g.event_id } : { email_ids: g.email_ids } });
    else savedMsg(`Logged ${v("hours")}h`, await api("/api/missed/log", { method: "POST", body: { email_ids: g.email_ids, event_id: g.event_id || null, client_id: +v("client"), matter_id: +v("matter") || null, work_date: g.date, tenths: Math.round(+v("hours") * 10), narrative: v("narr") } }));
    el.remove(); loadMissedCount(); loadClients(); if (!$(".missed")) loadMissed();
  } catch (err) { toast(err.message, 5000); $$("button", el).forEach((b) => (b.disabled = false)); }
});

// ---------- Time tab views ----------
let timeView = "time";
function loadTimeTab() {
  const allowed = { time: true, expenses: true, missed: can("inbox") };
  if (!allowed[timeView]) timeView = "time";
  $("#missedTab").classList.toggle("hidden", !can("inbox"));
  $$("#timeViews button").forEach((b) => b.classList.toggle("on", b.dataset.view === timeView));
  for (const v of Object.keys(allowed)) $("#view-" + v).classList.toggle("hidden", v !== timeView);
  loadMissedCount();
  return { time: loadEntries, expenses: loadExpenses, missed: loadMissed }[timeView]();
}
$("#timeViews").onclick = (ev) => { const v = ev.target.closest("button")?.dataset.view; if (v) { timeView = v; loadTimeTab().catch(() => {}); } };

// ---------- timers (kept on the server; this only displays them) ----------
let TIMERS = [], timersAt = 0;
const clock = (sec) => `${Math.floor(sec / 3600)}:${String(Math.floor(sec / 60) % 60).padStart(2, "0")}:${String(Math.floor(sec) % 60).padStart(2, "0")}`;
const elapsed = (t) => t.seconds + (t.running ? (Date.now() - timersAt) / 1000 : 0);
function tick() {
  const r = TIMERS.find((t) => t.running);
  $("#timerBtn").classList.toggle("running", !!r);
  $("#timerText").textContent = r ? clock(elapsed(r)) : TIMERS.length ? `Timer (${TIMERS.length})` : "Timer";
  $$("[data-clock]").forEach((el) => { const t = TIMERS.find((x) => x.id == el.dataset.clock); if (t) el.textContent = clock(elapsed(t)); });
}
setInterval(tick, 1000);
async function loadTimers(render = true) {
  if (!can("time.own")) return;
  TIMERS = await api("/api/timers", { bg: true }); timersAt = Date.now(); tick(); if (render) renderTimers();
}
function renderTimers() {
  $("#timerList").innerHTML = TIMERS.map((t) => `<div class="timer" data-id="${t.id}">
    <div class="row"><span class="tclock ${t.running ? "on" : ""}" data-clock="${t.id}">${clock(elapsed(t))}</span>
      <button class="ghost" data-t="${t.running ? "pause" : "start"}">${t.running ? ic("pause") + "Pause" : ic("play") + "Resume"}</button><button class="linkbtn" data-t="discard">Discard</button></div>
    ${t.running && elapsed(t) > 36000 ? '<div class="issue-line">' + ic("triangle-alert") + 'Running for over 10 hours. Left on by mistake?</div>' : ""}
    <div class="row"><select data-f="client" aria-label="Client">${clientOptions(t.client_id)}</select><select data-f="matter" aria-label="Matter"></select></div>
    <textarea data-f="note" rows="2" placeholder="What are you working on?" aria-label="Narrative">${esc(t.note)}</textarea>
    <div class="actions"><button data-t="save">Stop and log time</button></div></div>`).join("") || `<p class="muted">No timers. Start one now and choose the client when you're done; it keeps running if you close this window.</p>`;
  $$(".timer").forEach((el) => { const t = TIMERS.find((x) => x.id == el.dataset.id); fillMatters($('[data-f="matter"]', el), t.client_id, false, t.matter_id || ""); });
  tick();
}
$("#timerBtn").onclick = async () => { $("#timerDlg").showModal(); try { await loadTimers(); } catch (err) { toast(err.message, 5000); } };
$("#timerNew").onclick = async () => { try { await timerKeep(); await api("/api/timers", { method: "POST", body: { work_date: today() } }); await loadTimers(); } catch (err) { toast(err.message, 5000); } };
const timerVals = (el) => ({ client_id: +$('[data-f="client"]', el).value || null, matter_id: +$('[data-f="matter"]', el).value || null, note: $('[data-f="note"]', el).value });
// save what's typed in every card before the list is redrawn
async function timerKeep() {
  for (const el of $$(".timer")) {
    const t = TIMERS.find((x) => x.id == el.dataset.id), v = timerVals(el);
    if (t && (v.client_id !== t.client_id || v.matter_id !== t.matter_id || v.note !== t.note)) await api("/api/timers/" + t.id, { method: "PATCH", body: v });
  }
}
$("#timerDlg").addEventListener("close", async () => { try { await timerKeep(); await loadTimers(false); } catch {} });
$("#timerList").addEventListener("change", (ev) => { if (ev.target.dataset.f === "client") fillMatters($('[data-f="matter"]', ev.target.closest(".timer")), ev.target.value); });
$("#timerList").addEventListener("click", async (ev) => {
  const a = ev.target.dataset.t; if (!a) return;
  const el = ev.target.closest(".timer"), id = el.dataset.id, v = timerVals(el), t = TIMERS.find((x) => x.id == id);
  try {
    if (a === "discard") { if (!confirm("Discard this timer and its time?")) return; await api("/api/timers/" + id, { method: "DELETE" }); el.remove(); }
    else if (a === "save") {
      if (!v.client_id) return toast("Pick a client first");
      if (!v.note.trim()) return toast("Say what you worked on");
      const s = await api(`/api/timers/${id}/pause`, { method: "POST" });
      const h = prompt(`${clock(s.seconds)} on the clock. Hours to log:`, hrs(s.tenths));
      if (h === null) { await timerKeep(); return loadTimers(); }
      const tenths = Math.round(parseFloat(h) * 10); if (!(tenths >= 1 && tenths <= 240)) { await timerKeep(); await loadTimers(); return toast("Enter hours such as 0.4"); }
      savedMsg(`Logged ${hrs(tenths)}h`, await api(`/api/timers/${id}/save`, { method: "POST", body: { client_id: v.client_id, matter_id: v.matter_id, narrative: v.note, tenths } }));
      el.remove(); loadClients(); if ($("#tab-time").classList.contains("active")) loadTimeTab();
    } else await api(`/api/timers/${id}/${a}`, { method: "POST" });
    await timerKeep(); await loadTimers();
  } catch (err) { toast(err.message, 5000); }
});

// ---------- settings ----------
let msPoll = null;
async function loadSettings() {
  const s = await api("/api/settings");
  const m = s.mail, ms = s.microsoft, a = s.ai;
  const dl = (rows) => `<dl>${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>`;
  $("#settingsBody").innerHTML = `
    <div class="card" id="acctCard"><h2>My account</h2>
      ${dl([["Name", esc(ME.name)], ["Email", esc(ME.email)], ["Role", esc(ME.role_label)],
        ["Timekeeper", esc([ME.timekeeper_id, ME.timekeeper_class].filter(Boolean).join(" · ") || "—") + (ME.rate_cents ? ` · ${money(ME.rate_cents)}/hr` : "")],
        ["Two-factor", ME.mfa_enabled ? `<span class="ok-text">On</span> · ${ME.recovery_codes_left} recovery codes left` : `<span class="warn-text">Off</span>`]])}
      <div id="mfaArea"></div>
      <div class="row" style="margin-top:6px">
        ${ME.mfa_enabled ? `<button class="ghost" id="mfaCodes">New recovery codes</button>${ME.require_mfa ? "" : `<button class="ghost" id="mfaOff">Turn off two-factor</button>`}`
          : `<button id="mfaOn">Set up two-factor</button>`}
        <button class="ghost" id="pwChange">Change password</button>
        <button class="ghost" id="meOut">Sign out my other devices</button>
        <button class="ghost" id="signOutMe">Sign out</button>
      </div>
      <form id="pwInline" class="form-grid hidden" style="margin-top:10px">
        <label>Current password</label><input type="password" name="current" autocomplete="current-password" required>
        <label>New password</label><input type="password" name="new" autocomplete="new-password" minlength="12" required>
        <label>Repeat</label><input type="password" name="new2" autocomplete="new-password" minlength="12" required>
        <span></span><div><button>Save password</button></div>
      </form>
    </div>
    ${can("inbox") ? `<div class="card" id="mbCard"><h2>My mailbox</h2>
      <p class="small muted">Briefhour reads your mailbox read-only and only you see its contents — administrators included.</p>
      <form id="mbForm" class="form-grid">
        <label>Sign-in</label><select name="auth"><option value="password">IMAP password / app password</option><option value="xoauth2_ms">Microsoft 365 / Outlook.com</option><option value="xoauth2_google">Google / Gmail</option></select>
        <label>Server</label><input name="host" placeholder="imap.example.com">
        <label>Port</label><input name="port" type="number" min="1" max="65535">
        <label>Mailbox address</label><input name="username" autocomplete="off">
        <label class="pwrow">Password</label><input class="pwrow" name="password" type="password" autocomplete="new-password">
        <label>Folders</label><input name="folders_mode" placeholder="auto">
        <label>First sync (days)</label><input name="since_days" type="number" min="1" max="365">
        <label>Syncing</label><label class="check"><input type="checkbox" name="active"> On</label>
        <span></span><div class="row"><button>Save</button><button type="button" class="ghost" id="mbTest">Test connection</button></div>
      </form>
      <div id="mbStatus" class="small" style="margin-top:8px"></div>
      <div id="msBox" style="margin-top:8px"></div>
      <div id="gBox" style="margin-top:8px"></div>
    </div>` : ""}
    ${can("inbox") ? '<div class="card" id="calCard"></div>' : ""}
    ${can("inbox") ? `<div class="card"><h2>Folder → client mapping</h2>${dl([
      ["Pattern", `<code>${esc(s.folders.pattern)}</code>`],
      ["Unknown names", s.folders.auto_create ? "Create the client / matter automatically" : "Ignore (map manually)"]])}
      ${can("admin") ? `<div class="small muted" style="margin-bottom:6px">Change these under Mail setup → Firm mail rules.</div>` : ""}
      <div class="small muted">Example: a folder <code>Clients/Acme Logistics/Warehouse lease</code> tags its email to client “Acme Logistics”, matter “Warehouse lease”. Sub-folders inherit. Outlook folders nested under Inbox work too.</div>
    </div>` : ""}
    <div class="card"><h2>AI ${a.enabled ? '<span class="tag ok">on</span>' : '<span class="tag">off</span>'}</h2>${dl([
      ["Provider", esc(a.provider_label || a.provider || "none")], ["Model", esc(a.model || "—")],
      ["Redaction", a.redact ? "Email addresses, phone and account numbers masked before sending" : "Off"],
      ["Max text per call", esc(a.max_chars) + " characters"],
      ["Last 30 days", `${a.calls_30d} calls · ${(a.chars_30d || 0).toLocaleString()} characters sent`],
      ...(a.disabled_reason ? [["Status", `<span class="warn-text">${esc(a.disabled_reason)}</span>`]] : [])])}
      <button class="ghost" data-open-ai-policy>Read the AI data policy</button>
    </div>`;
  initAccount(ms); initCalendar().catch(() => {});
  if (!can("export") && !can("admin")) return;
  $("#settingsBody").insertAdjacentHTML("beforeend", `
    <div class="card" id="expCard"><h2>Export</h2>
      <div class="inline-form">
        <select id="xFormat">
          <option value="xlsx">Excel workbook (all data)</option><option value="zip">ZIP bundle (JSON + CSV + LEDES + invoices)</option>
          <option value="json">JSON (all data)</option><option value="csv">CSV (one table)</option>
          <option value="ledes">LEDES 1998B (all invoices)</option><option value="preset">Custom columns (preset)</option>
        </select>
        <select id="xEntity" class="hidden"></select><select id="xPreset" class="hidden"></select>
        <select id="xClient"></select>
        <select id="xBilled"><option value="">Billed + unbilled</option><option value="unbilled">Unbilled only</option><option value="billed">Billed only</option></select>
        <input type="date" id="xStart"> <span class="muted">to</span> <input type="date" id="xEnd">
        <button id="xGo">Download</button>
      </div>
      <details class="small" style="margin-top:10px"><summary class="muted">Custom column presets</summary>
        <p class="muted">Match the columns another system expects. Each preset: <code>entity</code> (${"time_entries, invoice_lines, invoices, clients, matters"}),
        <code>columns</code> as <code>[field, header]</code> pairs (nested fields use dots, e.g. <code>timekeeper.name</code>), optional
        <code>date_format</code> (strftime), <code>time</code> (hours, minutes or hh:mm) and <code>delimiter</code>.</p>
        <textarea id="xPresets" rows="9" spellcheck="false" style="font:12px ui-monospace,monospace"></textarea>
        <div class="actions"><button class="ghost" id="xPresetSave">Save presets</button></div>
      </details>
    </div>
    <div class="card" id="tokCard"><h2>API tokens</h2>
      <p class="small muted">For other systems (accounting, practice management, BI). REST API at <code>/api/v1</code> —
        <a href="/api/v1/docs" target="_blank" rel="noopener">interactive docs</a>. Tokens are shown once and stored hashed.</p>
      <div id="tokList"></div>
      <div class="inline-form" style="margin-top:8px">
        <input id="tokName" placeholder="Name (e.g. QuickBooks sync)">
        <label class="check"><input type="checkbox" value="read" checked> read</label>
        <label class="check"><input type="checkbox" value="write"> write</label>
        <label class="check"><input type="checkbox" value="emails"> emails</label>
        <select id="tokExp"><option value="90">Expires in 90 days</option><option value="365" selected>Expires in 1 year</option><option value="">Never expires</option></select>
        <button class="ghost" id="tokAdd">Create token</button>
      </div>
      <div id="tokNew"></div>
    </div>
    <div class="card" id="hookCard"><h2>Webhooks</h2>
      <p class="small muted">Briefhour POSTs signed JSON when time, invoices, clients or matters change, retrying for up to a day.
        Verify <code>X-Briefhour-Signature</code> (HMAC-SHA256 of <code>timestamp.body</code>).</p>
      <div id="hookList"></div>
      <div class="inline-form" style="margin-top:8px">
        <input id="hookUrl" placeholder="https://example.com/briefhour-hook" style="flex:1;min-width:240px">
        <select id="hookEvents"><option value="*">All events</option><option value="time_entry.created time_entry.updated time_entry.deleted">Time entries</option>
          <option value="invoice.created invoice.voided">Invoices</option><option value="client.created client.updated matter.created matter.updated">Clients &amp; matters</option></select>
        <button class="ghost" id="hookAdd">Add webhook</button>
      </div>
      <div id="hookNew"></div>
    </div>`);
  if (!can("export")) $("#expCard").remove();
  if (!can("admin")) { $("#tokCard").remove(); $("#hookCard").remove(); }
  initIntegrations();
  if (can("admin")) initCompliance().then(initUsers).then(initMailSetup).then(initBranding);
}
const LVL = { ok: [ic("check"), "ok-text"], warn: ["!", "warn-text"], critical: [ic("x"), "bad-text"], info: ["i", "muted"] };
async function initCompliance() {
  const c = await api("/api/compliance");
  const p = c.policy, pv = c.preview;
  const fmtDays = (d) => (d ? `${d} days` : "kept");
  $("#settingsBody").insertAdjacentHTML("afterbegin", `
    <div class="card" id="secCard"><h2>Security &amp; compliance</h2>
      <ul class="checklist">${c.checklist.map((i) => `<li class="lvl-${i.level}"><span class="ck ${LVL[i.level][1]}">${LVL[i.level][0]}</span>
        <div><b>${esc(i.title)}</b><div class="small muted">${esc(i.detail)}</div></div></li>`).join("")}</ul>
      <div class="row"><button class="ghost" id="signOutAll">Sign out all devices</button><button class="ghost" id="signOut">Sign out</button>
        <span class="small muted">Auto sign-out after ${c.session_idle_minutes} idle minutes.</span></div>
    </div>
    <div class="card"><h2>Records retention</h2>
      <p class="small muted">Defaults follow the strictest common rule for billing records (7 years) and keep everything else only as long as billing needs it.
        Check your jurisdiction's rule and adjust with the <code>RETAIN_*</code> settings. Nothing under legal hold is ever purged.</p>
      <table class="grid small"><tr><th>Record</th><th>Kept for</th><th class="num">Due for removal now</th></tr>
        <tr><td>Time entries &amp; invoices (bills are kept exactly as issued)</td><td>${p.billing_years} years</td><td class="num">${pv.billing_eligible.time_entries + pv.billing_eligible.invoices} <span class="muted">(manual)</span></td></tr>
        ${pv.actions.map((a) => `<tr><td>${esc(a.what)}</td><td>${esc({ "email bodies (logged / not billable)": fmtDays(p.email_body_days), "email bodies (never reviewed)": fmtDays(p.unreviewed_email_body_days), "not-billable emails (whole record)": fmtDays(p.ignored_email_days), "raw dictation transcripts": fmtDays(p.dictation_days), "webhook delivery log": fmtDays(p.operational_log_days), "API idempotency keys": fmtDays(p.operational_log_days), "AI usage log": fmtDays(p.ai_log_days), "API deletion tombstones": fmtDays(p.sync_tombstone_days) }[a.what] || "")}</td><td class="num">${a.count}</td></tr>`).join("")}
        <tr><td>Audit trail</td><td>kept</td><td class="num">—</td></tr></table>
      <div class="row" style="margin-top:8px"><button class="ghost" id="retRun">Apply retention now</button>
        <span class="small muted">Runs automatically every day · last run ${esc(c.retention_last_run || "never")}</span></div>
      ${pv.billing_eligible.time_entries + pv.billing_eligible.invoices ? `<div class="ai-note">Billing records dated before ${esc(pv.billing_eligible.cutoff)} are past retention.
        They are never destroyed automatically. <button class="danger" id="retDestroy">Destroy permanently…</button></div>` : ""}
      ${c.holds.length ? `<h3 class="small" style="margin:12px 0 4px">Legal holds</h3><ul class="small">${c.holds.map((h) => `<li class="with-ic">${ic("scale")}${esc(h.name)} <span class="muted">— ${esc(h.reason || "")} (since ${esc((h.at || "").slice(0, 10))})</span></li>`).join("")}</ul>` : `<div class="small muted" style="margin-top:8px">No legal holds. Place one from the Clients tab.</div>`}
    </div>
    <div class="card"><h2>Audit trail</h2>
      <div id="auditStatus" class="small"></div>
      <div id="auditRows" style="max-height:320px;overflow:auto;margin-top:6px"></div>
      <div class="row" style="margin-top:8px"><a class="button ghost" href="/api/audit.csv">Download audit log (CSV)</a></div>
    </div>
    <div class="card"><h2>Encrypted backup</h2>
      <p class="small muted">A consistent copy of the database and its encryption key, sealed with your passphrase (AES-256-GCM, scrypt).
        Store it off-site. Restore: <code>python -m app.security restore &lt;file&gt; &lt;dir&gt;</code>.</p>
      <div class="inline-form"><input type="password" id="bkPass" placeholder="Passphrase (12+ characters)" autocomplete="new-password" style="min-width:260px">
        <button class="ghost" id="bkGo">Download backup</button><span class="small muted">Last: ${esc(c.backup_last || "never")}</span></div>
    </div>`);
  const v = await api("/api/audit/verify");
  $("#auditStatus").innerHTML = v.ok ? `<span class="ok-text">✓ Chain verified</span> · ${v.checked} entries, append-only, tamper-evident (SHA-256 hash chain)`
    : `<span class="warn-text">✕ Tampering detected at entry ${v.broken_at}: ${esc(v.reason)}</span>`;
  const rows = await api("/api/audit?limit=60");
  $("#auditRows").innerHTML = `<table class="grid small"><tr><th>When (UTC)</th><th>Who</th><th>What</th><th>Record</th><th>IP</th></tr>${rows.map((r) => `<tr>
    <td>${esc(r.at.replace("T", " ").slice(0, 19))}</td><td>${esc(r.actor)}</td><td>${esc(r.action)}</td>
    <td>${esc(r.entity ? r.entity + " " + (r.entity_id || "") : "")}</td><td>${esc(r.ip || "")}</td></tr>`).join("")}</table>`;
  $("#signOutAll").onclick = async () => { if (confirm("Sign out every browser and device, including this one?")) { await api("/api/logout-everywhere", { method: "POST" }); location.reload(); } };
  $("#signOut").onclick = async () => { await api("/api/logout", { method: "POST" }); location.reload(); };
  $("#retRun").onclick = async () => { const r = await api("/api/retention/run", { method: "POST" }); toast(`Retention applied: ${r.actions.reduce((a, x) => a + x.count, 0)} items`); loadSettings(); };
  $("#retDestroy")?.addEventListener("click", async () => {
    const d = prompt(`Permanently destroy billing records dated before ${pv.billing_eligible.cutoff}?\nThis cannot be undone. Export them first if you may need them.\n\nType the date ${pv.billing_eligible.cutoff} to confirm:`);
    if (!d) return;
    try { await api("/api/retention/destroy-billing", { method: "POST", body: { confirm: d.trim() } }); toast("Expired billing records destroyed"); loadSettings(); } catch (err) { toast(err.message, 6000); }
  });
  $("#bkGo").onclick = async () => {
    const pass = $("#bkPass").value;
    try {
      const r = await fetch("/api/backup", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ passphrase: pass }) });
      if (!r.ok) throw new Error((await r.json()).detail || r.statusText);
      const blob = await r.blob(), a = document.createElement("a");
      a.href = URL.createObjectURL(blob); a.download = (r.headers.get("content-disposition") || "").match(/filename="(.+)"/)?.[1] || "briefhour-backup.p1bk";
      a.click(); URL.revokeObjectURL(a.href); $("#bkPass").value = ""; toast("Backup downloaded — keep the passphrase safe");
    } catch (err) { toast(err.message, 5000); }
  };
}

async function initIntegrations() {
  if (can("export")) await initExport();
  if (!can("admin")) return;
  initTokensAndHooks();
}
async function initExport() {
  const xc = $("#xClient"); xc.innerHTML = `<option value="">All clients</option>` + clients.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
  const pr = await api("/api/export/presets");
  $("#xEntity").innerHTML = pr.entities.map((e) => `<option>${e}</option>`).join("");
  $("#xPreset").innerHTML = pr.presets.map((p) => `<option value="${esc(p.key)}">${esc(p.name)}${p.builtin ? "" : " (custom)"}</option>`).join("");
  $("#xPresets").value = JSON.stringify(Object.keys(pr.custom).length ? pr.custom : { "my-preset": pr.example }, null, 2);
  const sync = () => { $("#xEntity").classList.toggle("hidden", $("#xFormat").value !== "csv"); $("#xPreset").classList.toggle("hidden", $("#xFormat").value !== "preset"); };
  $("#xFormat").onchange = sync; sync();
  $("#xGo").onclick = () => {
    const q = new URLSearchParams({ format: $("#xFormat").value, entity: $("#xEntity").value, preset: $("#xPreset").value });
    for (const [k, id] of [["client_id", "#xClient"], ["billed", "#xBilled"], ["start", "#xStart"], ["end", "#xEnd"]]) if ($(id).value) q.set(k, $(id).value);
    window.location = "/api/export?" + q;
  };
  $("#xPresetSave").onclick = async () => {
    let custom; try { custom = JSON.parse($("#xPresets").value || "{}"); } catch (e) { return toast("Not valid JSON: " + e.message, 5000); }
    try { await api("/api/export/presets", { method: "PUT", body: { custom } }); toast("Presets saved"); initIntegrations(); } catch (err) { toast(err.message, 6000); }
  };
}
async function initTokensAndHooks() {
  const toks = await api("/api/tokens");
  $("#tokList").innerHTML = toks.length ? `<table class="grid small"><tr><th>Name</th><th>Token</th><th>Scopes</th><th>Last used</th><th></th></tr>${toks.map((t) => `<tr class="${t.revoked_at ? "muted" : ""}">
    <td>${esc(t.name)}${t.owner ? `<div class="muted">by ${esc(t.owner)}</div>` : ""}</td><td><code>${esc(t.prefix)}…</code></td><td>${esc(t.scopes)}</td><td>${esc(t.revoked_at ? "revoked" : t.last_used_at || "never")}${!t.revoked_at && t.expires_at ? `<div class="muted">expires ${esc(t.expires_at.slice(0, 10))}</div>` : ""}</td>
    <td class="num">${t.revoked_at ? "" : `<button class="linkbtn" data-revoke="${t.id}">Revoke</button>`}</td></tr>`).join("")}</table>` : `<div class="small muted">No tokens yet.</div>`;
  $("#tokList").onclick = async (ev) => { const id = ev.target.dataset.revoke; if (id && confirm("Revoke this token? Systems using it will stop working.")) { await api("/api/tokens/" + id, { method: "DELETE" }); initIntegrations(); } };
  $("#tokAdd").onclick = async () => {
    const scopes = $$("#tokAdd").length && [...$("#tokAdd").parentElement.querySelectorAll("input[type=checkbox]:checked")].map((c) => c.value);
    try {
      const r = await api("/api/tokens", { method: "POST", body: { name: $("#tokName").value || "token", scopes, expires_days: $("#tokExp").value ? +$("#tokExp").value : null } });
      $("#tokNew").innerHTML = `<div class="ai-note">Copy this token now — it won't be shown again:<div class="row" style="margin-top:6px"><code id="tokVal" style="word-break:break-all">${esc(r.token)}</code><button class="ghost" id="tokCopy">Copy</button></div></div>`;
      $("#tokCopy").onclick = () => navigator.clipboard?.writeText(r.token).then(() => toast("Copied"));
      $("#tokName").value = ""; const keep = $("#tokNew").innerHTML; await initIntegrations(); $("#tokNew").innerHTML = keep;
      $("#tokCopy").onclick = () => navigator.clipboard?.writeText(r.token).then(() => toast("Copied"));
    } catch (err) { toast(err.message, 5000); }
  };
  // webhooks
  const wh = await api("/api/webhooks");
  $("#hookList").innerHTML = wh.webhooks.length ? wh.webhooks.map((h) => `<div class="ri hook" data-id="${h.id}">
      <div class="row"><b style="word-break:break-all">${esc(h.url)}</b> ${h.active ? "" : '<span class="muted small">(paused)</span>'}</div>
      <div class="small muted">${esc(h.events === "*" ? "all events" : h.events)} · ✓ ${h.ok} · pending ${h.pending} · failed ${h.failed}</div>
      <div class="row" style="margin-top:4px"><button class="ghost" data-act="test">Send test</button><button class="ghost" data-act="log">Deliveries</button>
        <button class="ghost" data-act="toggle">${h.active ? "Pause" : "Resume"}</button><button class="linkbtn" data-act="del">Delete</button></div>
      <div class="hooklog"></div></div>`).join("") : `<div class="small muted">No webhooks yet.</div>`;
  $("#hookList").onclick = async (ev) => {
    const act = ev.target.dataset.act, box = ev.target.closest(".hook"); if (!act || !box) return;
    const id = +box.dataset.id, h = wh.webhooks.find((x) => x.id === id);
    if (act === "test") { const r = await api(`/api/webhooks/${id}/test`, { method: "POST" }); toast(r.status === "delivered" ? `Delivered (${r.last_code})` : `Failed: ${r.last_error || r.last_code} — will retry`, 5000); initIntegrations(); }
    if (act === "toggle") { await api(`/api/webhooks/${id}`, { method: "PUT", body: { url: h.url, events: h.events.split(" "), active: !h.active } }); initIntegrations(); }
    if (act === "del" && confirm("Delete this webhook?")) { await api(`/api/webhooks/${id}`, { method: "DELETE" }); initIntegrations(); }
    if (act === "log") {
      const rows = await api(`/api/webhooks/${id}/deliveries`);
      $(".hooklog", box).innerHTML = rows.length ? `<table class="grid small" style="margin-top:6px">${rows.map((d) => `<tr><td>${esc(d.created_at)}</td><td>${esc(d.event)}</td>
        <td class="${d.status === "delivered" ? "ok-text" : d.status === "failed" ? "warn-text" : ""}">${esc(d.status)}${d.last_code ? " " + d.last_code : ""}${d.last_error && d.status !== "delivered" ? " · " + esc(d.last_error) : ""}</td>
        <td>${d.attempts}×</td><td class="num">${d.status !== "delivered" ? `<button class="ghost" data-retry="${d.id}">Retry</button>` : ""}</td></tr>`).join("")}</table>` : `<div class="small muted">No deliveries yet.</div>`;
    }
    if (ev.target.dataset.retry) { await api(`/api/webhooks/deliveries/${ev.target.dataset.retry}/retry`, { method: "POST" }); toast("Queued"); }
  };
  $("#hookList").addEventListener("click", async (ev) => { if (ev.target.dataset.retry) { await api(`/api/webhooks/deliveries/${ev.target.dataset.retry}/retry`, { method: "POST" }); toast("Queued for redelivery"); } });
  $("#hookAdd").onclick = async () => {
    try {
      const r = await api("/api/webhooks", { method: "POST", body: { url: $("#hookUrl").value.trim(), events: $("#hookEvents").value.split(" ") } });
      $("#hookUrl").value = ""; await initIntegrations();
      $("#hookNew").innerHTML = `<div class="ai-note">Signing secret (shown once): <code style="word-break:break-all">${esc(r.secret)}</code></div>`;
    } catch (err) { toast(err.message, 5000); }
  };
}

// ---------- my account ----------
function initAccount(ms) {
  $("#mfaOn")?.addEventListener("click", () => startEnroll($("#mfaArea"), async () => { ME = await api("/api/me"); loadSettings(); }));
  $("#mfaOff")?.addEventListener("click", async () => {
    const pw = prompt("Turning off two-factor makes your account easier to break into.\n\nYour password to confirm:"); if (!pw) return;
    try { await api("/api/me/mfa/disable", { method: "POST", body: { password: pw } }); ME = await api("/api/me"); loadSettings(); toast("Two-factor turned off"); } catch (err) { toast(err.message, 5000); }
  });
  $("#mfaCodes")?.addEventListener("click", async () => {
    const pw = prompt("Your password to create new recovery codes (old ones stop working):"); if (!pw) return;
    try {
      const r = await api("/api/me/recovery-codes", { method: "POST", body: { password: pw } });
      $("#mfaArea").innerHTML = `<p class="small">New recovery codes — save them now:</p><div class="codes">${r.recovery_codes.map((c) => `<div>${esc(c)}</div>`).join("")}</div>`;
    } catch (err) { toast(err.message, 5000); }
  });
  $("#pwChange").onclick = () => $("#pwInline").classList.toggle("hidden");
  $("#pwInline").onsubmit = async (ev) => {
    ev.preventDefault(); const f = ev.target;
    if (f.new.value !== f.new2.value) return toast("The new passwords don't match");
    try { await api("/api/me/password", { method: "POST", body: { current: f.current.value, new: f.new.value } }); f.reset(); f.classList.add("hidden"); toast("Password changed; other devices were signed out"); }
    catch (err) { toast(err.message, 5000); }
  };
  $("#meOut").onclick = async () => { if (confirm("Sign out of Briefhour on every device, including this one?")) { await api("/api/me/sign-out-everywhere", { method: "POST" }); location.reload(); } };
  $("#signOutMe").onclick = async () => { await api("/api/logout", { method: "POST" }); location.reload(); };
  if (can("inbox")) initMailbox();
}
async function initMailbox() {
  const m = await api("/api/me/mailbox"), f = $("#mbForm");
  // only the sign-in methods the administrator offers (a turned-off method stays visible only if it's still yours)
  const METHODS = [["password", "IMAP password / app password", true], ["xoauth2_ms", "Microsoft 365 / Outlook.com", m.microsoft.allowed],
    ["xoauth2_google", "Google / Gmail", m.google.allowed]];
  f.auth.innerHTML = METHODS.filter(([v, , ok]) => ok || m.auth === v)
    .map(([v, label, ok]) => `<option value="${v}" ${ok ? "" : "disabled"}>${label}${ok ? "" : " — turned off by your administrator"}</option>`).join("");
  for (const k of ["auth", "host", "port", "username", "folders_mode", "since_days"]) f[k].value = m[k] ?? "";
  f.active.checked = m.active;
  f.password.placeholder = m.password_set ? "•••••••• saved — leave blank to keep" : "app password";
  const HOSTS = { xoauth2_ms: "outlook.office365.com", xoauth2_google: "imap.gmail.com" };
  const toggle = () => {
    const oauth = f.auth.value !== "password";
    $$(".pwrow", f).forEach((x) => x.classList.toggle("hidden", oauth));
    if (oauth && (!f.host.value || Object.values(HOSTS).includes(f.host.value))) f.host.value = HOSTS[f.auth.value];
    renderOAuth(m, f);
  };
  f.auth.onchange = toggle; toggle();
  const st = m.status;
  $("#mbStatus").innerHTML = st.paused_reason ? `<span class="warn-text">Paused: ${esc(st.paused_reason)}</span>`
    : !st.configured ? `<span class="warn-text">Not set up yet.</span>` : st.last_error ? `<span class="warn-text">Last sync failed: ${esc(st.last_error)}</span>`
    : `<span class="ok-text">●</span> Last sync ${esc(st.last_run || "pending")} · ${st.imported} messages imported`;
  f.onsubmit = async (ev) => {
    ev.preventDefault();
    try { await saveMailbox(f); toast("Mailbox saved"); initMailbox(); } catch (err) { toast(err.message, 5000); }
  };
  $("#mbTest").onclick = async () => {
    $("#mbStatus").textContent = "Connecting…";
    try { const r = await api("/api/me/mailbox/test", { method: "POST" }); $("#mbStatus").innerHTML = `<span class="ok-text">✓ Connected — ${r.folders} folders found.</span> Use Sync to import.`; }
    catch (err) { $("#mbStatus").innerHTML = `<span class="warn-text">${esc(err.message)}</span>`; }
  };
}

let calPoll = null;
async function initCalendar() {
  clearTimeout(calPoll); const card = $("#calCard"); if (!card) return;
  const c = await api("/api/calendar"), ms = c.microsoft;
  card.innerHTML = `<h2>My calendar ${c.connected ? '<span class="tag ok">connected</span>' : ""}</h2>
    <p class="small muted">Read-only, used to find client meetings with no time logged. Only past meetings from the last 90 days with people outside the firm, or that name a client, are kept. Private, declined and all-day items are skipped. Only you see them.</p>
    ${c.connected ? `<div>${esc({ microsoft: "Microsoft 365 / Outlook.com", google: "Google Calendar", ics: "Calendar link" }[c.kind])}${c.label && c.kind !== "microsoft" ? ` · ${esc(c.label)}` : ""} <span class="muted small">${c.last_run ? "checked " + new Date(c.last_run).toLocaleString() : ""}</span></div>
      ${c.last_error ? `<div class="issue-line">${ic("triangle-alert")}${esc(c.last_error)}</div>` : ""}<div class="row" style="margin-top:8px"><button class="ghost" id="calSync">Check now</button><button class="ghost" id="calOff">Disconnect</button></div>`
    : ms.state === "pending" ? `<p>Open <a href="${esc(ms.verification_uri)}" target="_blank" rel="noopener">${esc(ms.verification_uri)}</a> and enter <code class="copyable">${esc(ms.user_code)}</code></p><p class="muted small">Waiting for you to finish signing in…</p>`
    : `${ms.state === "error" ? `<div class="issue-line">${ic("triangle-alert")}${esc(ms.error)}</div>` : ""}<div class="row">${ms.available ? '<button class="ghost" id="calMs">Connect Microsoft calendar</button>' : ""}${c.google.available ? '<button class="ghost" id="calG">Connect Google Calendar</button>' : ""}</div>
      <form id="calLink" class="row" style="margin-top:8px"><input name="url" type="text" placeholder="Or paste a private calendar link (https://….ics)" autocomplete="off" required style="flex:1;min-width:220px"><button class="ghost">Connect link</button></form>
      <div class="small muted">Outlook: Settings → Calendar → Shared calendars → Publish, “Can view all details”, copy the ICS link. Google: calendar settings → “Secret address in iCal format”. Anyone with that link can read the calendar, so keep it private; Briefhour stores it encrypted.</div>`}`;
  const run = async (fn, busy) => { if (busy) busy.disabled = true; try { await fn(); } catch (err) { toast(err.message, 7000); } initCalendar().catch(() => {}); };
  $("#calSync")?.addEventListener("click", (e) => run(() => api("/api/calendar/sync", { method: "POST" }), e.target));
  $("#calOff")?.addEventListener("click", () => { if (confirm("Disconnect your calendar? Meetings you haven't logged are removed from Missed time.")) run(() => api("/api/calendar", { method: "DELETE" })); });
  $("#calMs")?.addEventListener("click", (e) => run(() => api("/api/calendar/microsoft", { method: "POST" }), e.target));
  $("#calG")?.addEventListener("click", async () => { try { location.assign((await api("/api/calendar/google", { method: "POST" })).url); } catch (err) { toast(err.message, 7000); } });
  $("#calLink")?.addEventListener("submit", (e) => { e.preventDefault(); const b = e.target.querySelector("button"); b.textContent = "Checking…"; run(() => api("/api/calendar/link", { method: "POST", body: { url: e.target.url.value } }), b); });
  if (ms.state === "pending" && !c.connected) calPoll = setTimeout(() => initCalendar().catch(() => {}), 4000);
}
function saveMailbox(f) {
  const body = { auth: f.auth.value, host: f.host.value, port: +f.port.value || 993, username: f.username.value, folders_mode: f.folders_mode.value || "auto",
    since_days: +f.since_days.value || 14, active: f.active.checked, ...(f.password.value ? { password: f.password.value } : {}) };
  return api("/api/me/mailbox", { method: "PUT", body }).then((r) => { f.password.value = ""; return r; });
}
function renderOAuth(m, f) {
  const ms = m.microsoft, g = m.google;
  $("#msBox").innerHTML = f.auth.value !== "xoauth2_ms" || !ms.allowed ? "" : ms.connected && m.auth === "xoauth2_ms" ? `<span class="ok-text">● Microsoft account connected</span> <button class="ghost" id="msDisc">Disconnect</button>`
    : ms.client_id_set ? `<button id="msConn">Connect Microsoft account</button>` : `<span class="warn-text">An administrator needs to set up Microsoft sign-in first (Settings → Mail setup).</span>`;
  $("#msConn")?.addEventListener("click", async () => { try { await saveMailbox(f); msConnect(); } catch (err) { toast(err.message, 5000); } });
  $("#msDisc")?.addEventListener("click", async () => { if (confirm("Disconnect your Microsoft account?")) { await api("/api/oauth/ms/disconnect", { method: "POST" }); initMailbox(); } });
  const sameAddr = (f.username.value || "").trim().toLowerCase() === (m.username || "").trim().toLowerCase();
  $("#gBox").innerHTML = f.auth.value !== "xoauth2_google" || !g.allowed ? "" : g.connected && m.auth === "xoauth2_google" && sameAddr
    ? `<span class="ok-text">● Google account connected</span> <button class="ghost" id="gDisc">Disconnect</button>`
    : g.configured ? `<button id="gConn" class="google-btn">Sign in with Google</button>
        <div class="small muted" style="margin-top:6px">Google will ask to allow full Gmail access — that's the only permission that covers IMAP. Briefhour still opens folders read-only and never changes, sends or deletes mail.</div>`
    : `<span class="warn-text">An administrator needs to set up Google sign-in first (Settings → Mail setup).</span>`;
  $("#gConn")?.addEventListener("click", async () => {
    try { await saveMailbox(f); const r = await api("/api/oauth/google/start", { method: "POST" }); location.assign(r.url); }
    catch (err) { toast(err.message, 6000); }
  });
  $("#gDisc")?.addEventListener("click", async () => { if (confirm("Disconnect your Google account? Briefhour's access is also revoked at Google, unless your calendar still uses it.")) { await api("/api/oauth/google/disconnect", { method: "POST" }); initMailbox(); } });
}

// ---------- users (admin) ----------
// ---------- firm & branding (admin) ----------
async function initBranding() {
  const d = await api("/api/admin/branding");
  const card = $("#brandCard") || (() => { $("#mailSetupCard").insertAdjacentHTML("afterend", `<div class="card" id="brandCard"></div>`); return $("#brandCard"); })();
  const F = Object.fromEntries(d.fields.map((f) => [f.key, f]));
  const src = (f) => f.source === "environment" ? ` <span class="tag" title="Set in .env — saving here overrides it">from .env</span>` : "";
  const txt = (k, extra = "") => `<label>${esc(F[k].label)}${src(F[k])}</label><div>${F[k].kind === "textarea"
      ? `<textarea class="cfg" name="${k}" placeholder="${esc(F[k].default)}">${esc(F[k].value || "")}</textarea>`
      : `<input name="${k}" value="${esc(F[k].value || "")}" placeholder="${esc(F[k].default)}" autocomplete="off" ${extra}>`}<div class="small muted">${esc(F[k].help)}</div></div>`;
  const pv = brandMarkup({ ...d, name: F.FIRM_NAME.value }, "");
  card.innerHTML = `<h2>Firm &amp; branding</h2>
    <p class="small muted">Your firm's name, logo and color at the top left, on the sign-in page and in the browser tab; the name, logo and contact details also print on invoices. Already-issued invoices keep the branding they were issued with.</p>
    <div class="brand-preview" id="brandPreview">${pv.logo}<span>${esc(pv.name)}</span></div>
    <div class="form-grid">
      <label>Logo</label><div><div class="logo-row">${d.logo ? `<img src="${esc(d.logo)}" alt="Current logo">` : '<span class="muted small">No logo — your initials are shown instead.</span>'}
        <input type="file" id="logoFile" accept="image/png,image/jpeg,image/webp" hidden><button type="button" class="ghost" id="logoPick">${d.logo ? "Replace" : "Upload"} logo</button>
        ${d.logo ? '<button type="button" class="ghost" id="logoRemove">Remove</button>' : ""}</div>
        <div class="small muted">PNG, JPEG or WebP, under 512 KB. A wide logo on a transparent background works best (shown about 28 px tall). It's visible on the sign-in page, so it must not contain anything confidential.</div></div>
    </div>
    <form id="brandForm" class="form-grid" style="margin-top:10px">
      ${txt("FIRM_NAME", 'maxlength="80"')}
      <label>${esc(F.BRAND_COLOR.label)}${src(F.BRAND_COLOR)}</label><div><div class="color-row">
        <input type="color" id="brandSwatch" value="${esc(F.BRAND_COLOR.value || "#00463c")}" aria-label="Pick a color">
        <input name="BRAND_COLOR" value="${esc(F.BRAND_COLOR.value || "")}" placeholder="#00463c" maxlength="7" style="max-width:120px">
        <button type="button" class="ghost" id="brandColorReset">Default</button></div>
        <div class="small muted">${esc(F.BRAND_COLOR.help)} It must be dark enough for white text on buttons.</div></div>
      ${txt("FIRM_ADDRESS")}${txt("FIRM_PHONE")}${txt("FIRM_EMAIL")}${txt("PAYMENT_TERMS")}${txt("PAYMENT_DAYS", 'type="number" min="0" max="365"')}${txt("PAYMENT_URL")}${txt("LAW_FIRM_ID")}
      <span></span><div><button>Save</button></div>
    </form>`;
  const f = $("#brandForm");
  const preview = () => { const p = brandMarkup({ ...d, name: f.FIRM_NAME.value.trim() || null }, "");
    $("#brandPreview").innerHTML = `${p.logo}<span>${esc(p.name)}</span>`;
    const c = f.BRAND_COLOR.value.trim(); $("#brandPreview .mark")?.style.setProperty("background", /^#[0-9a-f]{6}$/i.test(c) ? c : ""); };
  f.FIRM_NAME.oninput = preview;
  $("#brandSwatch").oninput = (e) => { f.BRAND_COLOR.value = e.target.value; preview(); };
  f.BRAND_COLOR.oninput = () => { if (/^#[0-9a-f]{6}$/i.test(f.BRAND_COLOR.value)) $("#brandSwatch").value = f.BRAND_COLOR.value; preview(); };
  $("#brandColorReset").onclick = () => { f.BRAND_COLOR.value = ""; preview(); };
  preview();
  f.onsubmit = async (ev) => {
    ev.preventDefault();
    const values = {};
    for (const fl of d.fields) { const v = (f.elements[fl.key]?.value ?? "").trim(); if (v !== (fl.value || "").trim()) values[fl.key] = v; }
    if (!Object.keys(values).length) return toast("Nothing changed");
    try { await api("/api/admin/branding", { method: "PUT", body: { values } }); toast("Branding saved"); await refreshBranding(); initBranding(); }
    catch (err) { toast(err.message, 6000); }
  };
  $("#logoPick").onclick = () => $("#logoFile").click();
  $("#logoFile").onchange = async (ev) => {
    const file = ev.target.files[0]; if (!file) return;
    const fd = new FormData(); fd.append("logo", file);
    try { await api("/api/admin/branding/logo", { method: "POST", body: fd }); toast("Logo saved"); await refreshBranding(); initBranding(); }
    catch (err) { toast(err.message, 6000); }
  };
  $("#logoRemove")?.addEventListener("click", async () => {
    if (!confirm("Remove the logo?")) return;
    await api("/api/admin/branding/logo", { method: "DELETE" }); await refreshBranding(); initBranding();
  });
}
async function refreshBranding() { try { applyBranding(await (await fetch("/api/branding")).json()); } catch {} }

// ---------- mail setup (admin) ----------
const MAIL_SECTIONS = {
  microsoft: ["Microsoft 365 / Outlook.com", "Lets people choose “Microsoft 365 / Outlook.com” for their mailbox. Register an app in Microsoft Entra ID (see the README)."],
  google: ["Google / Gmail", "Lets people choose “Google / Gmail” and press “Sign in with Google”. Create a Web application client in Google Cloud (see the README)."],
  firm: ["Firm mail rules", "Apply to every mailbox."],
};
async function initMailSetup() {
  const d = await api("/api/admin/mail-setup");
  const card = $("#mailSetupCard") || (() => { $("#usersCard").insertAdjacentHTML("afterend", `<div class="card" id="mailSetupCard"></div>`); return $("#mailSetupCard"); })();
  const src = (f) => f.source === "app" ? "" : f.source === "environment" ? `<span class="tag" title="Set in .env — saving here overrides it">from .env</span>`
    : f.is_set ? `<span class="tag muted" title="Built-in default">default</span>` : "";
  const input = (f) => f.kind === "bool" ? `<label class="check"><input type="checkbox" name="${f.key}" ${f.value === "1" ? "checked" : ""}> On</label>`
    : f.kind === "secret" ? `<div><input type="password" name="${f.key}" autocomplete="new-password" placeholder="${f.is_set ? "•••••••• saved — type to replace" : "Paste the client secret"}">
        ${f.source === "app" ? `<label class="check small"><input type="checkbox" data-clear="${f.key}"> Remove saved secret</label>` : ""}</div>`
    : `<input name="${f.key}" ${f.kind === "int" ? 'type="number" min="30" max="86400"' : ""} value="${esc(f.value || "")}" placeholder="${esc(f.default || "")}" autocomplete="off">`;
  const sec = (key) => {
    const fs = d.fields.filter((f) => f.section === key);
    const ready = key === "microsoft" ? fs.find((f) => f.key === "MS_CLIENT_ID").is_set
      : key === "google" ? fs.find((f) => f.key === "GOOGLE_CLIENT_ID").is_set && fs.find((f) => f.key === "GOOGLE_CLIENT_SECRET").is_set : null;
    const sw = fs.find((f) => f.key.endsWith("_SIGNIN_ENABLED")), offered = sw ? sw.value === "1" : null;
    return `<form class="mail-sec" data-sec="${key}">
      <h3>${MAIL_SECTIONS[key][0]} ${ready === null ? "" : offered === false ? '<span class="tag">turned off</span>' : ready ? '<span class="tag ok">ready</span>' : '<span class="tag">not set up</span>'}</h3>
      <p class="small muted">${MAIL_SECTIONS[key][1]}</p>
      <div class="form-grid">${fs.map((f) => `<label>${esc(f.label)} ${src(f)}</label><div>${input(f)}<div class="small muted">${esc(f.help)}</div></div>`).join("")}
      ${key === "google" ? `<label>Redirect URI</label><div><code class="copyable">${esc(d.google_redirect_uri)}</code>
        <div class="small ${d.google_redirect_fixed ? "muted" : "warn-text"}">${d.google_redirect_fixed ? "Add this exact address to the Google client’s authorized redirect URIs."
          : "Set the public address above first; until then this is guessed from how you opened Briefhour."}</div></div>` : ""}
      <span></span><div><button>Save</button></div></div></form>`;
  };
  card.innerHTML = `<h2>Mail setup</h2>
    <p class="small muted">Firm-wide settings for connecting mailboxes. Each person still connects their own mailbox under My account. Values saved here take effect immediately and override <code>.env</code>; clear a field to fall back to <code>.env</code> or the default.</p>
    ${sec("microsoft")}${sec("google")}${sec("firm")}`;
  $$(".mail-sec", card).forEach((form) => form.onsubmit = async (ev) => {
    ev.preventDefault();
    const fs = d.fields.filter((f) => f.section === form.dataset.sec), values = {}, clear = [];
    for (const f of fs) {
      const el = form.elements[f.key];
      if (f.kind === "bool") { const v = el.checked ? "1" : "0"; if (v !== f.value) values[f.key] = v; }
      else if (f.kind === "secret") { if (el.value) values[f.key] = el.value; }
      else if ((el.value || "") !== (f.value || "")) values[f.key] = el.value;
    }
    $$("[data-clear]", form).forEach((c) => c.checked && clear.push(c.dataset.clear));
    if (!Object.keys(values).length && !clear.length) return toast("Nothing changed");
    const offKey = { microsoft: ["MS_SIGNIN_ENABLED", "xoauth2_ms", "Microsoft"], google: ["GOOGLE_SIGNIN_ENABLED", "xoauth2_google", "Google"] }[form.dataset.sec];
    if (offKey && values[offKey[0]] === "0" && d.using[offKey[1]]
        && !confirm(`${d.using[offKey[1]]} mailbox(es) use ${offKey[2]} sign-in. They'll stop syncing until you turn it back on or those people choose another sign-in. Their sign-in is kept. Continue?`)) return;
    const conn = form.dataset.sec === "google" ? d.mailboxes.google : form.dataset.sec === "microsoft" ? d.mailboxes.microsoft : 0;
    const idKey = form.dataset.sec === "google" ? ["GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"] : ["MS_CLIENT_ID", "MS_TENANT"];
    if (conn && (idKey.some((k) => k in values) || clear.some((k) => idKey.includes(k)))
        && !confirm(`${conn} mailbox(es) are signed in with the current app. After this change those people will need to sign in again. Continue?`)) return;
    try {
      const r = await api("/api/admin/mail-setup", { method: "PUT", body: { values, clear } });
      toast(r.changed.length ? "Mail setup saved" + (r.remapped ? ` — ${r.remapped.folders} folder(s) re-mapped, ${r.remapped.emails} email(s) re-tagged` : "") : "Nothing changed", 5000);
      initMailSetup(); if (form.dataset.sec !== "firm" && can("inbox")) initMailbox();
    } catch (err) { toast(err.message, 6000); }
  });
}

async function initUsers() {
  const d = await api("/api/users");
  const cls = Object.entries(d.classes).map(([k, v]) => `<option value="${k}">${k} · ${esc(v)}</option>`).join("");
  const clsShort = Object.entries(d.classes).map(([k, v]) => `<option value="${k}" title="${esc(v)}">${k}</option>`).join("");
  const roles = Object.entries(d.roles).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("");
  const card = $("#usersCard") || (() => { $("#secCard").insertAdjacentHTML("afterend", `<div class="card" id="usersCard"></div>`); return $("#usersCard"); })();
  card.innerHTML = `<h2>Users</h2>
    <p class="small muted">Everyone signs in with their own email and password. Roles limit what each person can see and do; nobody can read another person's mailbox.
      <b>Administrator</b>: everything. <b>Attorney</b>: own mailbox &amp; time, all time, clients, invoices, exports, legal holds. <b>Paralegal / staff</b>: own mailbox &amp; time.
      <b>Billing</b>: all time (view &amp; edit), clients, invoices, exports — no mailbox.</p>
    <label class="check" style="margin:6px 0 10px"><input type="checkbox" id="reqMfa" ${d.require_mfa ? "checked" : ""}> Require two-factor authentication for everyone</label>
    <div style="overflow:auto"><table class="grid small users-table"><tr><th>Person</th><th>Role</th><th>Timekeeper</th><th>Class</th><th>Rate</th><th>Security</th><th>Mailbox</th><th>Last sign-in</th><th></th></tr>
    ${d.users.map((u) => `<tr data-id="${u.id}" class="${u.active ? "" : "muted"}">
      <td><b>${esc(u.name)}</b><div class="muted">${esc(u.email)}</div></td>
      <td><select data-f="role">${roles}</select></td>
      <td><input data-f="timekeeper_id" value="${esc(u.timekeeper_id || "")}" size="5"></td>
      <td><select data-f="timekeeper_class"><option value="">—</option>${clsShort}</select></td>
      <td><input data-f="rate" type="number" step="0.01" value="${u.rate_cents ? (u.rate_cents / 100).toFixed(2) : ""}" class="w80"></td>
      <td>${u.mfa_enabled ? `<span class="pill ok">2FA</span>` : `<span class="pill warn">no 2FA</span>`}${u.must_change_password ? ` <span class="pill">temp pw</span>` : ""}${u.locked ? ` <span class="pill warn">locked</span>` : ""}${u.active ? "" : ` <span class="pill">inactive</span>`}</td>
      <td>${u.mailbox.configured ? esc(u.mailbox.user) + (u.mailbox.last_error ? ` <span class="warn-text" title="${esc(u.mailbox.last_error)}">!</span>` : "") : `<span class="muted">—</span>`}</td>
      <td>${esc((u.last_login_at || "never").replace("T", " ").slice(0, 16))}</td>
      <td class="num acts">
        ${u.locked ? `<button class="small" data-act="unlock">Unlock</button>` : ""}${menu(`More for ${u.name}`, `
        <button data-act="pw">${ic("key-round")}Reset password</button>
        ${u.mfa_enabled ? `<button data-act="mfa">${ic("shield-off")}Reset 2FA</button>` : ""}
        <button data-act="out">${ic("log-out")}Sign out</button>
        <button class="${u.active ? "danger" : ""}" data-act="active">${ic(u.active ? "user-x" : "user-check")}${u.active ? "Deactivate" : "Activate"}</button>`)}</td></tr>`).join("")}</table></div>
    <form id="userAdd" class="inline-form" style="margin-top:10px">
      <strong class="small">Add user</strong>
      <input name="name" placeholder="Full name" required><input name="email" type="email" placeholder="Email" required>
      <select name="role">${roles}</select><input name="timekeeper_id" placeholder="TK ID" size="5">
      <select name="timekeeper_class"><option value="">Class</option>${cls}</select>
      <input name="rate" type="number" step="0.01" placeholder="Rate $/hr" style="width:100px"><button>Add</button>
    </form><div id="userNew"></div>`;
  d.users.forEach((u) => { const tr = $(`tr[data-id="${u.id}"]`, card); $("[data-f=role]", tr).value = u.role; $("[data-f=timekeeper_class]", tr).value = u.timekeeper_class || ""; });
  $("#userAdd [name=role]").value = "attorney";
  card.onchange = async (ev) => {
    const el = ev.target, tr = el.closest("tr[data-id]");
    if (el.id === "reqMfa") {
      try { await api("/api/security/require-mfa", { method: "PUT", body: { on: el.checked } }); toast(el.checked ? "Two-factor now required for everyone" : "Two-factor optional"); }
      catch (err) { el.checked = !el.checked; toast(err.message, 5000); }
      return;
    }
    if (!tr || !el.dataset.f) return;
    const v = el.dataset.f === "rate" ? (el.value === "" ? null : +el.value) : el.value || null;
    try { await api(`/api/users/${tr.dataset.id}`, { method: "PATCH", body: { [el.dataset.f]: v } }); toast("Saved"); }
    catch (err) { toast(err.message, 5000); initUsers(); }
  };
  card.onclick = async (ev) => {
    const b = ev.target.closest("[data-act]"); if (!b) return;
    const tr = b.closest("tr[data-id]"), id = tr.dataset.id, u = d.users.find((x) => x.id == id);
    try {
      if (b.dataset.act === "pw" && confirm(`Reset ${u.name}'s password? They'll be signed out and must choose a new one.`)) {
        const r = await api(`/api/users/${id}/reset-password`, { method: "POST" });
        $("#userNew").innerHTML = `<div class="ai-note">Temporary password for ${esc(u.email)} (give it to them securely; shown once): <code>${esc(r.temporary_password)}</code></div>`;
      }
      if (b.dataset.act === "mfa" && confirm(`Reset two-factor for ${u.name}? Use this if they lost their phone and recovery codes.`)) await api(`/api/users/${id}/reset-mfa`, { method: "POST" });
      if (b.dataset.act === "unlock") await api(`/api/users/${id}/unlock`, { method: "POST" });
      if (b.dataset.act === "out") { await api(`/api/users/${id}/sign-out`, { method: "POST" }); toast(`${u.name} signed out everywhere`); }
      if (b.dataset.act === "active" && confirm(u.active ? `Deactivate ${u.name}? They can't sign in; their time and invoices are kept.` : `Re-activate ${u.name}?`))
        await api(`/api/users/${id}`, { method: "PATCH", body: { active: !u.active } });
      if (b.dataset.act !== "pw") initUsers();
    } catch (err) { toast(err.message, 5000); }
  };
  $("#userAdd").onsubmit = async (ev) => {
    ev.preventDefault(); const f = ev.target;
    try {
      const r = await api("/api/users", { method: "POST", body: { name: f.name.value, email: f.email.value, role: f.role.value,
        timekeeper_id: f.timekeeper_id.value || null, timekeeper_class: f.timekeeper_class.value || null, rate: f.rate.value ? +f.rate.value : null } });
      await initUsers();
      $("#userNew").innerHTML = `<div class="ai-note">${esc(r.user.name)} added. Temporary password (give it to them securely; shown once — they must change it at first sign-in): <code>${esc(r.temporary_password)}</code></div>`;
      loadTimekeepers();
    } catch (err) { toast(err.message, 5000); }
  };
}

async function msConnect() {
  try {
    const r = await api("/api/oauth/ms/start", { method: "POST" });
    $("#msBox").innerHTML = `<div>Open <a href="${esc(r.verification_uri)}" target="_blank" rel="noopener">${esc(r.verification_uri)}</a> and enter:</div><div class="devcode">${esc(r.user_code)}</div><div class="small muted">Waiting for sign-in…</div>`;
    clearInterval(msPoll);
    msPoll = setInterval(async () => {
      const st = await api("/api/oauth/ms/status");
      if (st.state === "connected" || st.state === "error") { clearInterval(msPoll); if (st.state === "error") toast(st.error, 6000); else toast("Microsoft account connected"); loadSettings(); }
    }, 3000);
  } catch (err) { toast(err.message, 6000); }
}
$("#aiBadge").onclick = () => $("#aiDlg").showModal();
function applyAI(a) {
  AI = a || { enabled: false };
  const b = $("#aiBadge");
  b.textContent = AI.enabled ? "AI: " + (AI.local ? "internal" : (AI.provider_label || AI.provider)) : "AI off";
  b.classList.toggle("off", !AI.enabled);
  $("#tReview").classList.toggle("hidden", !AI.enabled);
  $("#aiDlgStatus").innerHTML = AI.enabled
    ? `<div class="ai-note">Connected: <b>${esc(AI.provider_label)}</b> · model <code>${esc(AI.model)}</code>${AI.redact ? " · redaction on" : ""}</div>`
    : `<div class="ai-note">AI is off. ${esc(AI.disabled_reason || "")}</div>`;
}

// ---------- sync / login / boot ----------
$("#syncBtn").onclick = async () => {
  $("#syncBtn").disabled = true;
  try { const r = await api("/api/sync", { method: "POST" }); toast(`Imported ${r.imported} new`); loadFolders(); loadEmails(); }
  catch (err) { toast(err.message, 5000); } finally { $("#syncBtn").disabled = false; refreshStatus(); }
};
async function refreshStatus(bg = false) {
  try {
    const s = await api("/api/status", { bg });
    applyAI(s.ai);
    if (!s.imap.configured) { $("#syncStatus").textContent = can("inbox") ? "No mailbox set up" : ""; return; }
    $("#syncStatus").textContent = s.imap.last_error ? "IMAP error" : s.imap.last_run ? "Synced " + new Date(s.imap.last_run).toLocaleTimeString() : "";
    $("#syncStatus").title = s.imap.last_error || "";
  } catch {}
}
// ---------- sign-in, two-factor, forced password change / enrollment ----------
function showAuth(step) {
  const ov = $("#login");
  ov.classList.remove("hidden");
  const forms = { login: "#loginForm", mfa: "#mfaForm", password_change: "#pwForm", mfa_enroll: "#enrollBox" };
  Object.entries(forms).forEach(([k, sel]) => $(sel).classList.toggle("hidden", k !== step));
  $$("[data-err]", ov).forEach((e) => (e.textContent = ""));
  if (step === "mfa_enroll") startEnroll($("#enrollBox .mfa-setup"), () => { ov.classList.add("hidden"); boot().catch(() => {}); });
  setTimeout(() => $(`${forms[step]} input`)?.focus(), 50);
}
const errOf = (form) => $("[data-err]", form);
$("#loginForm").onsubmit = async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  try {
    const r = await api("/api/login", { method: "POST", body: { email: f.email.value, password: f.password.value } });
    f.password.value = "";
    if (r.mfa_required) return showAuth("mfa");
    $("#login").classList.add("hidden"); boot().catch(() => {});
  } catch (err) { if (!$("#loginForm").classList.contains("hidden")) errOf(f).textContent = err.message; }
};
$("#mfaForm").onsubmit = async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  try { await api("/api/login/mfa", { method: "POST", body: { code: f.code.value } }); f.code.value = ""; $("#login").classList.add("hidden"); boot().catch(() => {}); }
  catch (err) { errOf(f).textContent = err.message; if (/expired/i.test(err.message)) setTimeout(() => showAuth("login"), 1200); }
};
$("#pwForm").onsubmit = async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  if (f.new.value !== f.new2.value) return (errOf(f).textContent = "The new passwords don't match.");
  try { await api("/api/me/password", { method: "POST", body: { current: f.current.value, new: f.new.value } }); f.reset(); $("#login").classList.add("hidden"); boot().catch(() => {}); }
  catch (err) { errOf(f).textContent = err.message; }
};
async function startEnroll(box, done) {
  box.innerHTML = `<div class="muted small">Preparing…</div>`;
  try {
    const s = await api("/api/me/mfa/start", { method: "POST" });
    box.innerHTML = `${s.qr ? `<img src="${s.qr}" alt="QR code for your authenticator app">` : ""}
      <div class="small muted">Can't scan? Enter this key: <code style="word-break:break-all">${esc(s.secret)}</code></div>
      <form class="row" style="margin-top:8px"><input name="code" inputmode="numeric" placeholder="6-digit code" required style="flex:1"><button>Turn on</button></form>`;
    $("form", box).onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        const r = await api("/api/me/mfa/confirm", { method: "POST", body: { code: ev.target.code.value } });
        box.innerHTML = `<div class="ok-text">✓ Two-factor is on.</div><p class="small">Save these one-time recovery codes somewhere safe (your password manager). Each works once if you lose your phone.</p>
          <div class="codes">${r.recovery_codes.map((c) => `<div>${esc(c)}</div>`).join("")}</div><button>I've saved them</button>`;
        $("button", box).onclick = done;
      } catch (err) { toast(err.message, 5000); }
    };
  } catch (err) { box.innerHTML = `<div class="err">${esc(err.message)}</div>`; }
}

function applyRole() {
  const vis = { inbox: can("inbox"), time: can("time.own") || can("time.view_all"), clients: can("clients.view"), invoices: can("invoices"), reports: can("reports"), settings: true };
  $$("nav button").forEach((b) => b.classList.toggle("hidden", !vis[b.dataset.tab]));
  $("#syncBtn").classList.toggle("hidden", !can("inbox"));
  const chip = $("#userChip"), full = document.createElement("span"), short = document.createElement("span");
  full.className = "uc-full"; full.innerHTML = `<b>${esc(ME.name)}</b><span>${esc(ME.role_label)}</span>`;
  short.className = "uc-short"; short.textContent = (ME.timekeeper_id || ME.name.split(/\s+/).map((w) => w[0]).join("")).slice(0, 3).toUpperCase();
  chip.replaceChildren(short, full); chip.setAttribute("aria-label", `My account: ${ME.name}, ${ME.role_label}`); chip.classList.remove("hidden");
  $("#timerBtn").classList.toggle("hidden", !can("time.own"));
  $("#tUser").classList.toggle("hidden", !can("time.view_all"));
  $("#clientForm").classList.toggle("hidden", !can("clients.manage"));
  $("#tCsv").classList.toggle("hidden", !can("export"));
  $("#tMoreExports").classList.toggle("hidden", !can("export"));
  const active = $("nav button.active");
  if (!active || active.classList.contains("hidden")) showTab(Object.keys(vis).find((k) => vis[k]));
}
$("#userChip").onclick = () => { showTab("settings"); };
let TKS = [];
async function loadTimekeepers() {
  TKS = await api("/api/timekeepers");
  const opts = TKS.map((t) => `<option value="${t.id}">${esc(t.name)}${t.timekeeper_id ? " (" + esc(t.timekeeper_id) + ")" : ""}</option>`).join("");
  const v = $("#tUser").value; $("#tUser").innerHTML = `<option value="">Everyone</option>` + opts; $("#tUser").value = v;
}

async function boot() {
  ME = await api("/api/me");
  applyRole();
  await loadClients();
  await refreshStatus();
  if (can("time.view_all") || can("time.edit_all")) await loadTimekeepers();
  loadTimers(false).catch(() => {});
  if (can("inbox")) { loadFolders(); await loadEmails(); }
  else if ($("#tab-time").classList.contains("active")) loadTimeTab();
}
setInterval(() => { if (ME && can("inbox") && $("#tab-inbox").classList.contains("active") && !document.hidden) { loadFolders(true); loadEmails(true); refreshStatus(true); } }, 60000);
// CSP forbids inline handlers; delegate the few generic ones
document.addEventListener("click", (ev) => {
  const t = ev.target;
  if (t.closest("[data-close-dialog]")) t.closest("dialog").close();
  if (t.closest("[data-hide-review]")) t.closest(".review").classList.add("hidden");
  if (t.closest("[data-open-ai-policy]")) $("#aiDlg").showModal();
});
$("#tMoreExports").onclick = () => { showTab("settings"); setTimeout(() => $("#expCard")?.scrollIntoView({ behavior: "smooth" }), 400); };
// ---------- firm branding (public: also on the sign-in page) ----------
const BH_MARK = `<svg class="bh-mark" viewBox="14 2 74 96" aria-hidden="true"><path fill="currentColor" d="M20 6h13v88H20z"/><circle cx="56" cy="62" r="25.5" fill="none" stroke="currentColor" stroke-width="13"/><path fill="#ff6f59" d="M56 62V43A19 19 0 0 1 67.17 46.63Z"/></svg>`;
function lum(h) { const f = (v) => ((v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4); return 0.2126 * f(parseInt(h.slice(1, 3), 16)) + 0.7152 * f(parseInt(h.slice(3, 5), 16)) + 0.0722 * f(parseInt(h.slice(5, 7), 16)); }
function mixHex(a, b, t) {   // a→b by t
  const p = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
  const [x, y] = [p(a), p(b)];
  return "#" + x.map((v, i) => Math.round(v + (y[i] - v) * t).toString(16).padStart(2, "0")).join("");
}
function initials(name) { return (name || "").split(/\s+/).filter((w) => /[A-Za-z0-9]/.test(w[0] || "")).slice(0, 2).map((w) => w[0].toUpperCase()).join(""); }
function brandMarkup(b, cls) {
  const name = b.name || "Briefhour";
  const logo = b.logo ? `<img class="${cls}" src="${esc(b.logo)}" alt="">` : b.name && initials(b.name) ? `<span class="mark">${esc(initials(b.name))}</span>` : BH_MARK;
  return { logo, name };
}
let BRAND = { name: null, color: null, logo: null };
function applyBranding(b) {
  BRAND = b;
  const root = document.documentElement.style;
  if (b.color) {
    const dark = matchMedia("(prefers-color-scheme: dark)").matches;
    root.setProperty("--accent", dark ? mixHex(b.color, "#ffffff", 0.35) : b.color);
    root.setProperty("--on-accent", lum(dark ? mixHex(b.color, "#ffffff", 0.35) : b.color) > 0.18 ? "#0c1a16" : "#ffffff");
    root.setProperty("--accent-soft", dark ? mixHex(b.color, "#1c2026", 0.78) : mixHex(b.color, "#ffffff", 0.88));
  } else { root.removeProperty("--accent"); root.removeProperty("--on-accent"); root.removeProperty("--accent-soft"); }
  const h = brandMarkup(b, "brand-logo");
  $("#brand").innerHTML = `${h.logo}<span class="brand-name">${esc(h.name)}</span>`;
  $("#brand").title = b.name ? `${b.name} · Briefhour` : "Briefhour";
  const l = brandMarkup(b, "");
  $("#loginBrand").innerHTML = b.logo ? `${l.logo}<h3>${esc(l.name)}</h3>${b.name ? '<div class="powered">Time &amp; billing by Briefhour</div>' : ""}`
    : `<h3>${l.logo}${esc(l.name)}</h3>${b.name ? '<div class="powered">Time &amp; billing by Briefhour</div>' : ""}`;
  document.title = b.name ? `${b.name} · Briefhour` : "Briefhour";
}
fetch("/api/branding").then((r) => r.ok ? r.json() : null).then((b) => b && applyBranding(b)).catch(() => {});

// back from Google sign-in: show the outcome once, then tidy the address bar
const OAUTH_BACK = (() => {
  const q = new URLSearchParams(location.search), cal = q.get("google") === "calendar", ok = cal || q.get("google") === "connected", err = q.get("google_error");
  if (!ok && !err) return null;
  history.replaceState(null, "", location.pathname + location.hash);
  return { ok, err, cal };
})();
boot().then(() => {
  if (!OAUTH_BACK) return;
  if (OAUTH_BACK.ok) toast(OAUTH_BACK.cal ? "Google Calendar connected" : "Google account connected — use Sync to import mail", 5000); else toast(OAUTH_BACK.err, 8000);
  if (can("inbox")) showTab("settings");
}).catch(() => { if (OAUTH_BACK?.err) toast(OAUTH_BACK.err, 8000); });
