const $ = (q, root = document) => root.querySelector(q);
const $$ = (q, root = document) => [...root.querySelectorAll(q)];

const groupsEl = $("#groups");
const statsEl = $("#stats");
const minScoreEl = $("#min-score");
const daysEl = $("#days");
const projectEl = $("#project");
const kindEl = $("#kind");
const groupByEl = $("#group-by");
const qEl = $("#q");
const autoReadEl = $("#auto-read");
const breakoutsOnlyEl = $("#breakouts-only");
const showScamsEl = $("#show-scams");
const statusChecks = $$(".status-filter input[type=checkbox]");

// ---- persistence of the control state -------------------------------------
const PREF_KEY = "news-scan.prefs";
function savePrefs() {
  try {
    localStorage.setItem(PREF_KEY, JSON.stringify({
      minScore: minScoreEl.value, days: daysEl.value, kind: kindEl.value,
      groupBy: groupByEl.value, autoRead: autoReadEl.checked, breakoutsOnly: breakoutsOnlyEl.checked,
      showScams: showScamsEl.checked,
      statuses: statusChecks.filter(c => c.checked).map(c => c.value),
    }));
  } catch {}
}
function loadPrefs() {
  try {
    const p = JSON.parse(localStorage.getItem(PREF_KEY) || "null");
    if (!p) return;
    if (p.minScore) minScoreEl.value = p.minScore;
    if (p.days !== undefined) daysEl.value = p.days;
    if (p.kind !== undefined) kindEl.value = p.kind;
    if (p.groupBy) groupByEl.value = p.groupBy;
    if (p.autoRead !== undefined) autoReadEl.checked = p.autoRead;
    if (p.breakoutsOnly !== undefined) breakoutsOnlyEl.checked = p.breakoutsOnly;
    if (p.showScams !== undefined) showScamsEl.checked = p.showScams;
    if (Array.isArray(p.statuses)) statusChecks.forEach(c => { c.checked = p.statuses.includes(c.value); });
  } catch {}
}

// ---- helpers ------------------------------------------------------------------
function scoreClass(s) {
  if (s === null || s === undefined) return "none";
  if (s >= 90) return "s90";
  if (s >= 80) return "s80";
  if (s >= 70) return "s70";
  if (s >= 60) return "s60";
  return "slo";
}
function escape(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function inline(s) {
  return escape(s)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
}
function renderMarkdown(md) {
  const out = [];
  let para = [], list = null;
  const flushPara = () => { if (para.length) { out.push(`<p>${para.map(inline).join("<br>")}</p>`); para = []; } };
  const flushList = () => { if (list) { out.push(`<ul>${list.map(x => `<li>${inline(x)}</li>`).join("")}</ul>`); list = null; } };
  for (const raw of String(md || "").split("\n")) {
    const line = raw.trim();
    const b = line.match(/^[-*]\s+(.*)$/);
    if (b) { flushPara(); (list = list || []).push(b[1]); }
    else if (!line) { flushPara(); }
    else { flushList(); para.push(line); }
  }
  flushPara(); flushList();
  return out.join("");
}
function badge(it) {
  // A repo linked to HN posts (or an HN post about a repo) shows both sets.
  const m = it.meta || {};
  const gh = [], hn = [];
  if (m.stars_today) gh.push(`+${m.stars_today} today`);
  if (m.stars) gh.push(`${m.stars} ★`);
  if (m.language) gh.push(m.language);
  if (m.points !== undefined && m.points !== null) hn.push(`${m.points} pts`);
  if (m.comments !== undefined && m.comments !== null) hn.push(`${m.comments} cmt`);
  return (it.kind === "github" ? gh.concat(hn) : hn.concat(gh)).join(" · ");
}
function linkedTag(it) {
  if (!it.linked || !it.linked.length) return "";
  const hn = it.linked.filter(l => l.kind === "hn").length;
  const gh = it.linked.length - hn;
  const bits = [];
  if (gh) bits.push("GitHub");
  if (hn) bits.push(hn > 1 ? `HN ×${hn}` : "HN");
  const titles = it.linked.map(l => `${l.kind === "hn" ? "HN" : "GitHub"}: ${l.title}`).join("\n");
  return `<span class="tag linked" title="${escape(titles)}">+ ${bits.join(", ")}</span>`;
}
// dedup.py: other rows reporting the same event fold under this entry.
function sameStoryTag(it) {
  if (!it.same_story || !it.same_story.length) return "";
  const titles = it.same_story.map(l => `${sourceTag(l.source)}: ${l.title}`).join("\n");
  const n = it.same_story.length;
  return `<span class="tag same" title="${escape(titles)}">= same story${n > 1 ? ` ×${n}` : ""}</span>`;
}
function sourceTag(src) {
  if (src && src.startsWith("reddit-")) return "r/" + src.slice(7);
  return { "github-trending": "trending", "github-search": "new repo", "hn-front": "HN front", "hn-search": "HN search",
           "hn-top24": "HN top 24h", "hn-rising": "HN rising", "dive": "dive" }[src] || src;
}
// first_seen is stored in local time, so "today" has to be the local date
// too: toISOString() is UTC and rolls over in the early evening here.
function localDay(d) {
  const pad = n => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}
function dayLabel(iso) {
  const d = (iso || "").slice(0, 10);
  const now = new Date();
  const today = localDay(now);
  const y = localDay(new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1));
  if (d === today) return `Today · ${d}`;
  if (d === y) return `Yesterday · ${d}`;
  return d;
}

// ---- rendering ------------------------------------------------------------------
function renderRundown(r) {
  const sec = (title, body, cls = "") => body ? `<div class="${cls}"><h3>${title}</h3>${body}</div>` : "";
  const list = (arr, tag) => arr && arr.length ? `<${tag}>${arr.map(x => `<li>${inline(x)}</li>`).join("")}</${tag}>` : "";
  return [
    sec("What", r.what ? `<p>${inline(r.what)}</p>` : ""),
    sec("Maturity", r.maturity ? `<p>${inline(r.maturity)}</p>` : ""),
    sec("Fit", r.fit ? `<p>${inline(r.fit)}</p>` : ""),
    sec("How to use", list(r.how_to_use, "ol")),
    sec("Caveats", list(r.caveats, "ul"), "caveats"),
    sec("Verdict", r.verdict ? `<p class="verdict">${inline(r.verdict)}</p>` : ""),
  ].join("");
}

function renderItem(it) {
  const node = $("#item-template").content.firstElementChild.cloneNode(true);
  node.dataset.fp = it.fingerprint;
  node.classList.toggle("expanded", openFps.has(it.fingerprint));
  node.classList.toggle("dismissed", it.status === "dismissed");
  node.classList.toggle("breakout", !!it.breakout);
  node.classList.toggle("scam", !!it.scam);

  const score = $(".score", node);
  score.textContent = it.score ?? "–";
  score.classList.add(scoreClass(it.score));

  const title = $(".item-title", node);
  title.innerHTML =
    (it.scam ? `<span class="scam-badge" title="${escape(it.scam_reason || "")}">⚠ scam alert</span>` : "") +
    (it.breakout ? '<span class="breakout-glyph" title="breakout">▲</span>' : "") +
    (it.status === "starred" ? '<span class="star-glyph">★</span>' : "") +
    escape(it.title) +
    (it.rundown ? '<span class="dive-glyph" title="has a rundown">●</span>' : "");

  const meta = $(".item-meta", node);
  const proj = it.project && it.project !== "general" ? `<span class="tag project">${escape(it.project)}</span>` : "";
  meta.innerHTML = `${escape(badge(it))}<span class="tag ${it.kind}">${escape(sourceTag(it.source))}</span>${linkedTag(it)}${sameStoryTag(it)}${proj}`;

  const st = $(".status-tag", node);
  st.textContent = it.status;
  st.classList.add(it.status);

  const detail = $(".detail", node);
  detail.hidden = !openFps.has(it.fingerprint);
  $(".item-head", node).setAttribute("aria-expanded", openFps.has(it.fingerprint));
  const bl = $(".breakout-line", node);
  if (it.breakout && it.breakout_reason) { bl.textContent = `▲ Breakout: ${it.breakout_reason}`; bl.hidden = false; }
  const sl = $(".scam-line", node);
  if (it.scam) {
    sl.textContent = `⚠ Scam alert: ${it.scam_reason || "matches the scam-repo pattern"}. Do not run what it ships.`;
    sl.hidden = false;
  }
  $(".rationale", node).textContent = it.rationale || "";
  $(".why", node).innerHTML = (it.why || []).map(w => `<li>${inline(w)}</li>`).join("");
  $(".subscores", node).textContent = it.score === null || it.score === undefined
    ? "not scored yet"
    : `relevance ${it.relevance} · novelty ${it.novelty} · actionability ${it.actionability}`;
  $(".summary", node).innerHTML = it.summary ? renderMarkdown(it.summary) : "";

  const rd = $(".rundown", node);
  if (it.rundown) { rd.innerHTML = renderRundown(it.rundown); rd.hidden = false; }

  $(".open", node).href = it.url;
  const disc = $(".discussion", node);
  if (it.hn_url) { disc.href = it.hn_url; disc.hidden = false; }
  $(".star", node).classList.toggle("on", it.status === "starred");
  $(".star", node).textContent = it.status === "starred" ? "★ Starred" : "☆ Star";
  $(".dive", node).textContent = it.rundown ? "Re-dive" : "Dive: write a rundown";

  $(".item-head", node).addEventListener("click", () => toggle(it.fingerprint));
  $(".star", node).addEventListener("click", () => setStatus(it.fingerprint, it.status === "starred" ? "read" : "starred"));
  $(".read", node).addEventListener("click", () => setStatus(it.fingerprint, "read"));
  $(".dismiss", node).addEventListener("click", () => setStatus(it.fingerprint, "dismissed"));
  $(".reset", node).addEventListener("click", () => setStatus(it.fingerprint, "new"));
  $(".dive", node).addEventListener("click", () => dive(it.fingerprint));
  $(".discuss-claude", node).addEventListener("click", () => discuss(it.fingerprint, "claude"));
  $(".discuss-local", node).addEventListener("click", () => discuss(it.fingerprint, "local"));
  return node;
}

function renderGroup(name, its, metaText) {
  const node = $("#group-template").content.firstElementChild.cloneNode(true);
  $(".group-name", node).textContent = name;
  $(".group-meta", node).textContent = metaText;
  const rows = $(".group-rows", node);
  its.forEach(it => rows.appendChild(renderItem(it)));
  return node;
}

function groupItems(its) {
  const mode = groupByEl.value;
  if (mode === "none") return [["All", its]];
  const key = mode === "project"
    ? it => (it.project && it.project !== "general" ? it.project : "general")
    : it => (it.first_seen || "").slice(0, 10);
  const groups = new Map();
  for (const it of its) {
    const k = key(it);
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(it);
  }
  let entries = [...groups.entries()];
  if (mode === "day") entries.sort((a, b) => b[0].localeCompare(a[0]));
  else entries.sort((a, b) => b[1].length - a[1].length);
  return entries.map(([k, v]) => [mode === "day" ? dayLabel(k) : k, v]);
}

// Every render rebuilds the list, which would drop keyboard focus onto <body>.
// Note which control of which item had it, and hand it back afterwards.
const FOCUSABLE = [".item-head", ".open", ".discussion", ".star", ".read", ".dismiss", ".reset", ".dive", ".discuss-claude", ".discuss-local"];
function focusedControl() {
  const el = document.activeElement;
  const item = groupsEl.contains(el) ? el.closest(".item") : null;
  const sel = item && FOCUSABLE.find(s => el.matches(s));
  return sel ? { fp: item.dataset.fp, sel } : null;
}
function restoreFocus(f) {
  if (f) $(`.item[data-fp="${CSS.escape(f.fp)}"] ${f.sel}`, groupsEl)?.focus({ preventScroll: true });
}

function render() {
  const focused = focusedControl();
  groupsEl.innerHTML = "";
  if (!items.length) {
    groupsEl.innerHTML = '<p class="empty">Nothing matches. Loosen the filters, or wait for the next scan.</p>';
    return;
  }
  for (const [name, its] of groupItems(items)) {
    const top = its[0]?.score ?? "–";
    const starred = its.filter(i => i.status === "starred").length;
    const bo = its.filter(i => i.breakout).length;
    const sc = its.filter(i => i.scam).length;
    const meta = `${its.length} item${its.length === 1 ? "" : "s"} · top ${top}` + (bo ? ` · ${bo} ▲` : "") + (starred ? ` · ${starred} ★` : "") + (sc ? ` · ${sc} ⚠` : "");
    groupsEl.appendChild(renderGroup(name, its, meta));
  }
  applySelection();
  restoreFocus(focused);
}

// ---- state + actions ---------------------------------------------------------
let items = [];
let openFps = new Set();
let selected = 0;   // index into `visibleOrder`
let visibleOrder = [];

function applySelection() {
  visibleOrder = $$(".item", groupsEl).map(n => n.dataset.fp);
  if (selected >= visibleOrder.length) selected = Math.max(0, visibleOrder.length - 1);
  $$(".item", groupsEl).forEach((n, i) => n.classList.toggle("selected", i === selected));
}
function selectedFp() { return visibleOrder[selected]; }
function itemByFp(fp) { return items.find(i => i.fingerprint === fp); }

function toggle(fp) {
  const it = itemByFp(fp);
  if (openFps.has(fp)) openFps.delete(fp);
  else {
    openFps.add(fp);
    if (autoReadEl.checked && it && it.status === "new") { setStatus(fp, "read"); return; }
  }
  const idx = visibleOrder.indexOf(fp);
  if (idx >= 0) selected = idx;
  render();
}

async function setStatus(fp, status) {
  const r = await fetch(`/api/items/${encodeURIComponent(fp).replace(/%2F/g, "/")}/status`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ status }),
  });
  if (!r.ok) { alert(`status change failed: ${r.status}`); return; }
  const it = itemByFp(fp);
  if (it) it.status = status;
  const shown = new Set(statusChecks.filter(c => c.checked).map(c => c.value));
  if (!shown.has(status)) {
    // The item just left the current view: drop it but keep the cursor where it was.
    items = items.filter(i => i.fingerprint !== fp);
    openFps.delete(fp);
  }
  render();
  loadStats();
}

async function dive(fp) {
  const btn = $(`.item[data-fp="${CSS.escape(fp)}"] .dive`, groupsEl);
  if (btn) { btn.disabled = true; btn.textContent = "Diving… (reads the README / article, ~10-30 s)"; }
  const r = await fetch(`/api/items/${encodeURIComponent(fp).replace(/%2F/g, "/")}/dive`, { method: "POST" });
  if (!r.ok) {
    const msg = await r.text();
    if (btn) { btn.disabled = false; btn.textContent = "Dive failed, retry"; }
    alert(`dive failed: ${r.status}\n${msg.slice(0, 300)}`);
    return;
  }
  const data = await r.json();
  const it = itemByFp(fp);
  if (it) { it.rundown = data.rundown; it.meta = data.meta || it.meta; it.summary = data.summary ?? it.summary; }
  openFps.add(fp);
  render();
}

async function discuss(fp, with_) {
  const btn = $(`.item[data-fp="${CSS.escape(fp)}"] .discuss-${with_}`, groupsEl);
  const label = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "Opening window…"; }
  const r = await fetch(`/api/items/${encodeURIComponent(fp).replace(/%2F/g, "/")}/discuss`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ with: with_ }),
  });
  if (!r.ok) {
    const msg = await r.text();
    if (btn) { btn.disabled = false; btn.textContent = label; }
    alert(`discuss failed: ${r.status}\n${msg.slice(0, 300)}`);
    return;
  }
  const data = await r.json();
  if (btn) {
    btn.disabled = false; btn.classList.add("launched");
    btn.textContent = `Opened (${data.how}) ✓`;
    setTimeout(() => { btn.classList.remove("launched"); btn.textContent = label; }, 4000);
  }
}

// ---- loading -------------------------------------------------------------------
function query() {
  const p = new URLSearchParams();
  p.set("min_score", minScoreEl.value || "0");
  p.set("days", daysEl.value);
  if (projectEl.value) p.set("project", projectEl.value);
  if (kindEl.value) p.set("kind", kindEl.value);
  statusChecks.filter(c => c.checked).forEach(c => p.append("status", c.value));
  if (qEl.value.trim()) p.set("q", qEl.value.trim());
  if (breakoutsOnlyEl.checked) p.set("breakouts_only", "1");
  if (showScamsEl.checked) p.set("show_scams", "1");
  return p.toString();
}

async function load() {
  savePrefs();
  const r = await fetch(`/api/items?${query()}`);
  items = await r.json();
  render();
}

function renderStats(s) {
  const bs = s.by_status || {};
  const pills = [
    `<span class="pill">${s.total} seen</span>`,
    `<span class="pill">${s.today} today</span>`,
    `<span class="pill">${bs.new || 0} new</span>`,
    `<span class="pill star">${bs.starred || 0} starred</span>`,
  ];
  if (s.breakouts_7d) pills.push(`<span class="pill breakout" id="breakout-pill" title="show only breakouts">▲ ${s.breakouts_7d} breakouts (7d)</span>`);
  if (s.scams_7d) pills.push(`<span class="pill scam" id="scam-pill" title="show or hide scam alerts">⚠ ${s.scams_7d} scam alert${s.scams_7d === 1 ? "" : "s"} (7d)</span>`);
  if (s.unscored) pills.push(`<span class="pill warn">⏳ ${s.unscored} unscored</span>`);
  statsEl.innerHTML = pills.join("");
  $("#scam-pill")?.addEventListener("click", () => { showScamsEl.checked = !showScamsEl.checked; load(); });
  $("#breakout-pill")?.addEventListener("click", () => { breakoutsOnlyEl.checked = !breakoutsOnlyEl.checked; load(); });
  const cur = projectEl.value;
  projectEl.innerHTML = '<option value="">all</option>' +
    (s.projects || []).map(p => `<option value="${escape(p)}">${escape(p)}</option>`).join("");
  projectEl.value = [...projectEl.options].some(o => o.value === cur) ? cur : "";
}

async function loadStats() {
  const r = await fetch("/api/stats");
  renderStats(await r.json());
}

function debounce(fn, ms) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

// ---- keyboard -------------------------------------------------------------------
function inInput() {
  const a = document.activeElement;
  return a && (a.tagName === "INPUT" || a.tagName === "SELECT" || a.tagName === "TEXTAREA");
}
document.addEventListener("keydown", e => {
  if (e.key === "Escape") { if (inInput()) document.activeElement.blur(); return; }
  if (inInput()) return;
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  // Enter on a focused button or link activates that one, not the j/k selection.
  if (e.key === "Enter" && document.activeElement?.closest("button, a")) return;
  const fp = selectedFp();
  const it = fp && itemByFp(fp);
  const move = d => {
    if (!visibleOrder.length) return;
    selected = Math.min(visibleOrder.length - 1, Math.max(0, selected + d));
    applySelection();
    const n = $$(".item", groupsEl)[selected];
    if (n) n.scrollIntoView({ block: "nearest" });
  };
  switch (e.key) {
    case "j": case "ArrowDown": move(1); e.preventDefault(); break;
    case "k": case "ArrowUp": move(-1); e.preventDefault(); break;
    case "Enter": case "l": if (fp) toggle(fp); e.preventDefault(); break;
    case "o": if (it) window.open(it.url, "_blank", "noopener"); break;
    case "h": if (it && it.hn_url) window.open(it.hn_url, "_blank", "noopener"); break;
    case "s": if (it) setStatus(fp, it.status === "starred" ? "read" : "starred"); break;
    case "r": if (it) setStatus(fp, "read"); break;
    case "d": if (it) setStatus(fp, "dismissed"); break;
    case "u": if (it) setStatus(fp, "new"); break;
    case "v": if (it) dive(fp); break;
    case "c": if (it) discuss(fp, "claude"); break;
    case "m": if (it) discuss(fp, "local"); break;
    case "/": qEl.focus(); e.preventDefault(); break;
  }
});

// ---- wiring ----------------------------------------------------------------------
loadPrefs();
[minScoreEl, daysEl, projectEl, kindEl, groupByEl, breakoutsOnlyEl, showScamsEl, ...statusChecks].forEach(el => el.addEventListener("change", load));
autoReadEl.addEventListener("change", savePrefs);
qEl.addEventListener("input", debounce(load, 200));

// First paint from the server-embedded default view, then re-query with the
// saved preferences (which may differ from the defaults).
// Deep link: /#<fingerprint> (e.g. #gh:owner/repo) pre-expands and selects that item.
function applyHash() {
  const fp = decodeURIComponent((location.hash || "").slice(1));
  if (!fp) return;
  const idx = items.findIndex(i => i.fingerprint === fp);
  if (idx < 0) return;
  openFps.add(fp);
  render();
  selected = visibleOrder.indexOf(fp);
  applySelection();
  $$(".item", groupsEl)[selected]?.scrollIntoView({ block: "start" });
}

try {
  const init = JSON.parse($("#initial-data")?.textContent || "null");
  if (init && init.stats) renderStats(init.stats);
  if (init && Array.isArray(init.items)) { items = init.items; render(); applyHash(); }
} catch {}
loadStats().then(load).then(applyHash);
window.addEventListener("hashchange", applyHash);
