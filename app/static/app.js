// PointOne UI — vanilla JS. All email content is untrusted: always go through esc().
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (c) => "$" + ((c || 0) / 100).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const hrs = (t) => ((t || 0) / 10).toFixed(1);
const today = () => new Date().toLocaleDateString("en-CA");
const localDate = (iso) => (iso ? new Date(iso).toLocaleDateString("en-CA") : today());
const firstOfMonth = () => { const d = new Date(); return new Date(d.getFullYear(), d.getMonth(), 1).toLocaleDateString("en-CA"); };

let clients = [];
let emails = [];
let current = null; // email detail
let selTenths = null;

function toast(msg, ms = 2200) {
  const t = $("#toast"); t.textContent = msg; t.classList.remove("hidden");
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.add("hidden"), ms);
}

async function api(path, opts = {}) {
  const o = { ...opts, headers: { ...(opts.headers || {}) } };
  if (o.body && !(o.body instanceof FormData)) { o.headers["Content-Type"] = "application/json"; o.body = JSON.stringify(o.body); }
  const r = await fetch(path, o);
  if (r.status === 401 && path !== "/api/login") { $("#login").classList.remove("hidden"); throw new Error("login required"); }
  if (!r.ok) { let m = r.statusText; try { m = (await r.json()).detail || m; } catch {} throw new Error(m); }
  return r.headers.get("content-type")?.includes("json") ? r.json() : r.text();
}

// ---------- tabs ----------
$$("nav button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
function showTab(name) {
  $$("nav button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".tab").forEach((t) => t.classList.toggle("active", t.id === "tab-" + name));
  ({ inbox: loadEmails, time: loadEntries, clients: renderClients, invoices: loadInvoices })[name]?.();
}

// ---------- clients cache / selects ----------
async function loadClients() {
  clients = await api("/api/clients");
  const opts = clients.filter((c) => c.active).map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
  for (const id of ["#fClient", "#tClient"]) { const s = $(id), v = s.value; s.innerHTML = `<option value="">All clients</option>` + opts; s.value = v; }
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

// ---------- inbox ----------
["#fStatus", "#fClient"].forEach((s) => $(s).addEventListener("change", loadEmails));
$("#fQ").addEventListener("input", () => { clearTimeout(loadEmails._t); loadEmails._t = setTimeout(loadEmails, 250); });

async function loadEmails() {
  const p = new URLSearchParams({ status: $("#fStatus").value, q: $("#fQ").value });
  if ($("#fClient").value) p.set("client_id", $("#fClient").value);
  emails = await api("/api/emails?" + p);
  $("#emailList").innerHTML = emails.length ? emails.map((e) => `
    <li data-id="${e.id}" class="${current?.id === e.id ? "sel" : ""}">
      <div class="l1"><span class="who">${e.direction === "out" ? "To: " + esc((e.to_addrs || "").split(",")[0]) : esc(e.from_name || e.from_addr)}</span>
        <span class="muted small">${new Date(e.sent_at).toLocaleDateString()}</span></div>
      <div class="subj">${esc(e.subject || "(no subject)")}</div>
      <div class="snip">${e.direction === "out" ? '<span class="tag out">sent</span> ' : ""}${e.client_name ? `<span class="tag">${esc(e.client_name)}</span>` : '<span class="tag none">unassigned</span>'} ${esc(e.snippet)}</div>
    </li>`).join("") : `<li class="muted">Nothing here.</li>`;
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
    <button class="ghost back" id="back">← Inbox</button>
    <h2>${esc(e.subject || "(no subject)")}</h2>
    <div class="hdrs">${e.direction === "out" ? "Sent" : "From"}: ${esc(e.from_name)} &lt;${esc(e.from_addr)}&gt; · To: ${esc(e.to_addrs)}${e.cc_addrs ? " · Cc: " + esc(e.cc_addrs) : ""} · ${new Date(e.sent_at).toLocaleString()}</div>
    <div class="assign">
      <select id="dClient">${clientOptions(e.client_id)}</select>
      <select id="dMatter"></select>
      <select id="dRemember"><option value="">Don't remember</option>${remember.map((r) => `<option value="${esc(r)}">Always: ${esc(r)}</option>`).join("")}</select>
      <button class="ghost" id="dAssign">Assign</button>
    </div>
    <div class="body">${esc(e.body_text || e.snippet)}</div>
    ${e.thread.length ? `<div class="prior muted">Thread: ${e.thread.length} other message(s) · ${e.thread.filter((t) => t.status === "logged").length} already logged</div>` : ""}
    <div class="card logbox" style="margin-top:12px">
      <h3>Log time <span class="muted small">(suggested ${hrs(e.suggested_tenths)} from length)</span></h3>
      <div class="chips" id="chips">${chips}<input id="customH" type="number" step="0.1" min="0.1" placeholder="other" style="width:80px"></div>
      <div class="row" style="margin-bottom:8px">
        <button type="button" class="mic" id="mic">● Dictate</button>
        <button type="button" class="ghost" id="polish">Polish text</button>
        <input type="date" id="dDate" value="${localDate(e.sent_at)}">
      </div>
      <div class="raw" id="raw"></div>
      <textarea id="narr" rows="3" placeholder="Narrative, e.g. Review correspondence from opposing counsel re: discovery deadline."></textarea>
      <details class="small" style="margin-top:6px"><summary class="muted">UTBMS codes</summary>
        <div class="row" style="margin-top:6px"><input id="dTask" placeholder="Task (L120)"><input id="dAct" placeholder="Activity (A106)"></div></details>
      <div class="actions">
        <button class="ghost" id="skip">Not billable</button>
        <button id="save">Save entry  <span class="small">⌘↵</span></button>
      </div>
      ${e.entries.length ? `<div class="prior">Logged: ${e.entries.map((x) => `${hrs(x.tenths)}h — ${esc(x.narrative)}`).join("<br>")}</div>` : ""}
    </div>`;
  fillMatters($("#dMatter"), e.client_id, false, e.matter_id || "");
  $("#dClient").onchange = () => fillMatters($("#dMatter"), $("#dClient").value);
  $("#back").onclick = () => $(".inbox").classList.remove("show-detail");
  $("#chips").onclick = (ev) => { const b = ev.target.closest(".chip"); if (!b) return; selTenths = +b.dataset.t; $("#customH").value = ""; $$(".chip").forEach((c) => c.classList.toggle("on", c === b)); };
  $("#customH").oninput = (ev) => { selTenths = Math.round(parseFloat(ev.target.value) * 10) || null; $$(".chip").forEach((c) => c.classList.remove("on")); };
  $("#dAssign").onclick = assignEmail;
  $("#skip").onclick = async () => { await api(`/api/emails/${e.id}`, { method: "PATCH", body: { status: "ignored" } }); advance(); };
  $("#save").onclick = saveEntry;
  $("#polish").onclick = async () => {
    const t = $("#narr").value.trim(); if (!t) return;
    $("#polish").disabled = true;
    try { $("#raw").textContent = "Original: " + t; $("#narr").value = (await api("/api/polish", { method: "POST", body: { text: t, email_id: e.id, client_id: +$("#dClient").value || null } })).narrative; }
    finally { $("#polish").disabled = false; }
  };
  $("#mic").onclick = toggleRecording;
  $("#narr").onkeydown = (ev) => { if ((ev.metaKey || ev.ctrlKey) && ev.key === "Enter") saveEntry(); };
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
    await api("/api/entries", { method: "POST", body: {
      client_id: cid, matter_id: +$("#dMatter").value || null, email_id: current.id, tenths: selTenths,
      work_date: $("#dDate").value, narrative, dictation_raw: $("#raw").dataset.text || null,
      task_code: $("#dTask").value.trim() || null, activity_code: $("#dAct").value.trim() || null } });
    toast(`Logged ${hrs(selTenths)}h`);
    advance();
  } finally { const s = $("#save"); if (s) s.disabled = false; }
}

async function advance() {
  const idx = emails.findIndex((x) => x.id === current.id);
  await loadEmails();
  const next = emails[Math.min(idx, emails.length - 1)];
  if (next && $("#fStatus").value === "new") openEmail(next.id);
  else { current = null; $("#detail").innerHTML = `<div class="empty">All caught up.</div>`; $(".inbox").classList.remove("show-detail"); }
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
    } catch (err) { toast(err.message, 4000); }
    finally { btn.disabled = false; btn.textContent = "● Dictate"; }
  };
  rec.start(); btn.classList.add("rec"); btn.textContent = "■ Stop";
}

// ---------- time tab ----------
["#tClient", "#tUnbilled", "#tStart", "#tEnd"].forEach((s) => $(s).addEventListener("change", loadEntries));
function entryParams() {
  const p = new URLSearchParams();
  if ($("#tUnbilled").checked) p.set("unbilled", "true");
  if ($("#tClient").value) p.set("client_id", $("#tClient").value);
  if ($("#tStart").value) p.set("start", $("#tStart").value);
  if ($("#tEnd").value) p.set("end", $("#tEnd").value);
  return p;
}
let entries = [];
async function loadEntries() {
  entries = await api("/api/entries?" + entryParams());
  $("#tCsv").href = "/api/entries.csv?" + entryParams();
  const tt = entries.reduce((a, e) => a + e.tenths, 0), tc = entries.reduce((a, e) => a + e.amount_cents, 0);
  $("#tSummary").textContent = `${entries.length} entries · ${hrs(tt)} hours · ${money(tc)}`;
  $("#tRows").innerHTML = entries.map((e) => `<tr>
    <td>${esc(e.work_date)}</td>
    <td>${esc(e.client_name)}${e.matter_name ? `<div class="muted small">${esc(e.matter_name)}</div>` : ""}</td>
    <td>${esc(e.narrative)}${e.invoice_number ? ` <span class="tag">#${esc(e.invoice_number)}</span>` : ""}${e.email_subject ? `<div class="muted small">✉ ${esc(e.email_subject)}</div>` : ""}</td>
    <td class="num">${hrs(e.tenths)}</td><td class="num">${money(e.amount_cents)}</td>
    <td class="num">${e.invoice_id ? "" : `<button class="ghost" data-edit="${e.id}">Edit</button> <button class="linkbtn" data-del="${e.id}">✕</button>`}</td></tr>`).join("");
}
$("#tRows").addEventListener("click", async (ev) => {
  const ed = ev.target.dataset.edit, del = ev.target.dataset.del;
  if (ed) editEntry(entries.find((x) => x.id == ed));
  if (del && confirm("Delete this time entry?")) { await api("/api/entries/" + del, { method: "DELETE" }); loadEntries(); }
});
$("#tManual").onclick = () => editEntry(null);

function editEntry(e) {
  const dlg = $("#entryDlg"), f = $("#entryForm");
  $("#entryTitle").textContent = e ? "Edit time entry" : "Manual time entry (call, meeting, drafting)";
  f.client_id.innerHTML = clientOptions(e?.client_id || $("#tClient").value);
  fillMatters(f.matter_id, f.client_id.value, false, e?.matter_id || "");
  f.client_id.onchange = () => fillMatters(f.matter_id, f.client_id.value);
  f.work_date.value = e?.work_date || today();
  f.hours.value = e ? hrs(e.tenths) : "";
  f.narrative.value = e?.narrative || "";
  f.task_code.value = e?.task_code || ""; f.activity_code.value = e?.activity_code || "";
  dlg.onclose = async () => {
    if (dlg.returnValue !== "ok") return;
    const body = { client_id: +f.client_id.value, matter_id: +f.matter_id.value || null, work_date: f.work_date.value,
      tenths: Math.round(parseFloat(f.hours.value) * 10), narrative: f.narrative.value, task_code: f.task_code.value || null,
      activity_code: f.activity_code.value || null, email_id: e?.email_id || null };
    try { await api(e ? "/api/entries/" + e.id : "/api/entries", { method: e ? "PUT" : "POST", body }); toast("Saved"); loadEntries(); }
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
      <h3>${esc(c.name)} ${c.code ? `<span class="muted small">${esc(c.code)}</span>` : ""}</h3>
      <div class="muted small">Rate ${c.rate_cents ? money(c.rate_cents) + "/hr" : "default"} · Unbilled ${hrs(c.unbilled_tenths)}h / ${money(c.unbilled_cents)}</div>
      <div class="cols">
        <div><strong class="small">Matters</strong>
          <ul>${c.matters.map((m) => `<li>${esc(m.name)}${m.number ? ` <span class="muted">(${esc(m.number)})</span>` : ""}${m.rate_cents ? ` · ${money(m.rate_cents)}/hr` : ""}</li>`).join("") || '<li class="muted">none</li>'}</ul>
          <form class="inline-form addMatter"><input name="name" placeholder="Matter name" required><input name="number" placeholder="No." style="width:80px"><input name="rate" type="number" step="0.01" placeholder="Rate" style="width:80px"><button class="ghost">Add</button></form>
        </div>
        <div><strong class="small">Email rules</strong>
          <ul>${c.rules.map((r) => `<li>${esc(r.pattern)} <button class="linkbtn" data-rule="${r.id}">✕</button></li>`).join("") || '<li class="muted">none</li>'}</ul>
          <form class="inline-form addRule"><input name="pattern" placeholder="jane@acme.com or acme.com" required><button class="ghost">Add</button></form>
        </div>
      </div>
    </div>`).join("") || `<div class="muted">Add your first client above.</div>`;
}
$("#clientCards").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = ev.target, cid = +f.closest(".client-card").dataset.id;
  if (f.classList.contains("addMatter")) await api("/api/matters", { method: "POST", body: { client_id: cid, name: f.name.value, number: f.number.value || null, rate: f.rate.value ? +f.rate.value : null } });
  if (f.classList.contains("addRule")) { const r = await api("/api/rules", { method: "POST", body: { pattern: f.pattern.value, client_id: cid } }); toast(`Rule saved · tagged ${r.retagged} emails`); }
  await loadClients(); renderClients();
});
$("#clientCards").addEventListener("click", async (ev) => {
  if (ev.target.dataset.rule) { await api("/api/rules/" + ev.target.dataset.rule, { method: "DELETE" }); await loadClients(); renderClients(); }
});

// ---------- invoices tab ----------
$("#iClient").onchange = () => fillMatters($("#iMatter"), $("#iClient").value, true);
$("#invForm").start.value = firstOfMonth(); $("#invForm").end.value = today();
$("#invForm").onsubmit = async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  try {
    const { id } = await api("/api/invoices", { method: "POST", body: { client_id: +f.client_id.value, matter_id: +f.matter_id.value || null, start: f.start.value, end: f.end.value } });
    toast("Invoice created"); loadInvoices(); loadClients(); window.open(`/invoices/${id}.html`, "_blank");
  } catch (err) { toast(err.message, 4000); }
};
async function loadInvoices() {
  const rows = await api("/api/invoices");
  $("#invRows").innerHTML = rows.map((i) => `<tr>
    <td>${esc(i.number)}</td><td>${esc(i.client_name)}${i.matter_name ? `<div class="muted small">${esc(i.matter_name)}</div>` : ""}</td>
    <td>${esc(i.period_start)} – ${esc(i.period_end)}</td><td class="num">${money(i.total_cents)}</td>
    <td class="num"><a class="button ghost" target="_blank" href="/invoices/${i.id}.html">View / PDF</a>
      <a class="button ghost" href="/invoices/${i.id}.ledes">LEDES</a>
      <button class="danger" data-void="${i.id}">Void</button></td></tr>`).join("") || `<tr><td colspan="5" class="muted">No invoices yet.</td></tr>`;
}
$("#invRows").addEventListener("click", async (ev) => {
  const id = ev.target.dataset.void;
  if (id && confirm("Void this invoice? Its time entries go back to unbilled.")) { await api("/api/invoices/" + id, { method: "DELETE" }); loadInvoices(); loadClients(); }
});

// ---------- sync / login / boot ----------
$("#syncBtn").onclick = async () => {
  $("#syncBtn").disabled = true;
  try { const r = await api("/api/sync", { method: "POST" }); toast(`Imported ${r.imported} new`); loadEmails(); }
  catch (err) { toast(err.message, 5000); } finally { $("#syncBtn").disabled = false; refreshStatus(); }
};
async function refreshStatus() {
  try {
    const s = await api("/api/status");
    $("#syncStatus").textContent = s.imap.last_error ? "IMAP error" : s.imap.last_run ? "Synced " + new Date(s.imap.last_run).toLocaleTimeString() : "";
    $("#syncStatus").title = s.imap.last_error || "";
  } catch {}
}
$("#loginForm").onsubmit = async (ev) => {
  ev.preventDefault();
  try { await api("/api/login", { method: "POST", body: { password: ev.target.password.value } }); $("#login").classList.add("hidden"); boot(); }
  catch (err) { $("#loginErr").textContent = err.message; }
};

async function boot() {
  await loadClients();
  await loadEmails();
  refreshStatus();
}
setInterval(() => { if ($("#tab-inbox").classList.contains("active") && !document.hidden) { loadEmails(); refreshStatus(); } }, 60000);
boot().catch(() => {});
