"use strict";
// DroneDirector: cutting moderation page.
const $ = (s, el = document) => el.querySelector(s);
const video = $("#player");
const S = { plan: null, meta: null, job: null, sel: null, stem: null, range: null, busy: false };

function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
    else if (k === "class") el.className = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat()) if (c !== null && c !== undefined && c !== false)
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return el;
}
const clone = (x) => JSON.parse(JSON.stringify(x));
const fmtT = (t) => t < 60 ? t.toFixed(1) : `${Math.floor(t / 60)}:${(t % 60).toFixed(1).padStart(4, "0")}`;
const fmtDur = (t) => `${Math.floor(t / 60)}:${String(Math.round(t % 60)).padStart(2, "0")}`;
const pc = (t, clip) => `${(100 * t / clip.duration).toFixed(3)}%`;
const byStem = (stem) => S.plan.clips.find((c) => c.stem === stem);
const ov = (a0, a1, b0, b1) => Math.max(0, Math.min(a1, b1) - Math.max(a0, b0));
const typeName = (t) => (S.meta.types[t] || {}).name || t;
function short(stem) {
  const m = stem.match(/_(\d{8})(\d{6})_(\d{4})/);
  return m ? { num: m[3], time: `${m[2].slice(0, 2)}:${m[2].slice(2, 4)}:${m[2].slice(4)}` } : { num: stem, time: "" };
}
function toast(msg) {
  const t = $("#toast"); t.textContent = msg; t.hidden = false;
  clearTimeout(toast.tm); toast.tm = setTimeout(() => (t.hidden = true), 5000);
}

// --- server ----------------------------------------------------------------
async function api(path, body) {
  const opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const r = await fetch(path, opt);
  const j = await r.json();
  if (!r.ok) {
    if (j && j.disk) setDisk({ message: `T${j.error.slice(1)}. Reconnect it and press Retry.` });
    throw new Error(j && j.error || `HTTP ${r.status}`);
  }
  return j;
}
// the footage disk is away (a network share dropped out), or the plan could not be saved
let diskTm = null;
function setDisk(d) {
  S.disk = d || null;
  $("#diskline").hidden = !d;
  if (d) $("#disktext").textContent = tilde(d.message);
  clearTimeout(diskTm);
  if (d) diskTm = setTimeout(() => refresh(true), 10000);
}
async function refresh(quiet) {
  try { setPayload(await api("/api/plan")); } catch (e) {
    if (!quiet) toast(e.message);
    if (S.disk) setDisk(S.disk);
  }
}
function setPayload(p) {
  S.plan = p.plan; S.meta = p.meta; S.proxyErrors = p.proxy_errors || {};
  setDisk(p.disk);
  if (p.resolve) S.resolve = p.resolve;
  if (p.history) S.hist = p.history;
  if (p.telemetry) S.tele = p.telemetry;
  if (p.update) { S.update = p.update; renderUpdate(); }
  if ("job" in p) setJob(p.job);
  render();
}
async function save(update) {
  try { setPayload(await api("/api/plan", update)); } catch (e) { toast(e.message); if (S.plan) render(); }
}
const saveEdits = (clip, edits) => save({ edits: { [clip.stem]: edits } });

// --- change log: undo / redo -------------------------------------------------
async function histGo(path, body) {
  const before = S.hist;
  try {
    const r = await api(path, body);
    setPayload(r);
    if (!r.did) return toast(path === "/api/redo" ? "Nothing to redo" : "Nothing to undo");
    const label = r.did.action === "goto" ? before.items[body.pos].label : r.did.label;
    toast(`${{ undo: "Undone", redo: "Redone", goto: "Back to" }[r.did.action]}: ${label}`);
    revealClip(r.did.action === "goto" ? before.items[body.pos].stem : r.did.stem);
  } catch (e) { toast(e.message); }
}
const undo = () => histGo("/api/undo", {}), redo = () => histGo("/api/redo", {});
function revealClip(stem) {
  const row = stem && document.querySelector(`.row[data-stem="${CSS.escape(stem)}"]`);
  if (!row) return;
  row.scrollIntoView({ block: "nearest" });
  row.classList.add("flash"); setTimeout(() => row.classList.remove("flash"), 1200);
}
function renderHistory() {
  const H = S.hist; if (!H) return;
  const cur = H.items[H.pos], next = H.items[H.pos + 1];
  $("#btnUndo").disabled = H.pos <= 0;
  $("#btnUndo").title = H.pos > 0 ? `Undo: ${cur.label} (⌘Z)` : "Nothing to undo";
  $("#btnRedo").disabled = !next;
  $("#btnRedo").title = next ? `Redo: ${next.label} (⇧⌘Z)` : "Nothing to redo";
  $("#btnHistory").textContent = H.pos > 0 ? `History (${H.pos})` : "History";
  if (!$("#history").open) return;
  const fmtTime = (t) => new Date(t * 1000).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  $("#historyList").replaceChildren(...H.items.map((x, i) => h("div", {
    class: `hi ${i === H.pos ? "cur" : ""} ${i > H.pos ? "undone" : ""}`,
    title: i === H.pos ? "The cuts are here now" : i > H.pos ? "Undone: click to redo up to here" : "Click to go back to right after this change",
    onclick: () => i !== H.pos && histGo("/api/history", { pos: i }) }, h("time", {}, fmtTime(x.t)), h("span", {}, x.label))).reverse());
}
// --- Prepare for DaVinci ----------------------------------------------------------
function dvForm() {
  return { template: S.dvTemplate || "", preset: $("#dvPreset").value,
    bitrate: $("#dvBitrate").value.trim() || "source", color_tag: $("#dvColor").value, out: $("#dvOut").value.trim() || "graded" };
}
function dvRender() {
  const t = S.dvTemplate;
  $("#dvTemplate").textContent = t ? tilde(t) : "none";
  $("#dvTemplate").classList.toggle("muted", !t);
  $("#dvClear").hidden = !t;
  $("#dvBitrateRow").hidden = $("#dvPreset").value === "prores";
}
function openDavinci() {
  const st = S.resolve.settings;
  $("#dvPreset").replaceChildren(...Object.entries(S.resolve.presets).map(([k, label]) => h("option", { value: k }, label)));
  S.dvTemplate = st.template;
  $("#dvPreset").value = st.preset;
  $("#dvBitrate").value = st.bitrate; $("#dvColor").value = st.color_tag; $("#dvOut").value = st.out;
  dvRender();
  $("#davinci").showModal();
}
async function dvPick() {
  try {
    const r = await api("/api/resolve/pick", {});
    if (r.file) { S.dvTemplate = r.file; dvRender(); }
  } catch (e) { toast(e.message); }
}
async function dvGo() {
  try {
    S.resolve = { ...S.resolve, settings: (await api("/api/resolve/settings", dvForm())).settings };
    $("#davinci").close();
    startJob("/api/resolve", dvForm());
  } catch (e) { toast(e.message); }
}
function bindDavinci() {
  $("#btnDavinci").onclick = openDavinci;
  $("#dvPick").onclick = dvPick;
  $("#dvClear").onclick = () => { S.dvTemplate = ""; dvRender(); };
  $("#dvGo").onclick = dvGo;
  $("#dvCancel").onclick = $("#dvClose").onclick = () => $("#davinci").close();
  $("#dvPreset").onchange = dvRender;
}
function openHistory() { $("#history").showModal(); renderHistory(); }

// --- params ----------------------------------------------------------------
function buildParams() {
  const box = $("#params"); box.innerHTML = "";
  // strictness presets: set detector thresholds, keep length params
  const pf = h("fieldset", { class: "presets" }, h("legend", {}, "Preset"));
  for (const [name, [label, about]] of Object.entries(S.meta.preset_info)) {
    pf.append(h("button", { id: `preset_${name}`, title: about,
      onclick: () => save({ params: { ...S.plan.params, ...S.meta.presets[name] } }) }, label));
  }
  box.append(pf);
  const groups = {};
  const switchOf = Object.fromEntries(Object.entries(S.meta.switches).map(([k, g]) => [g, k]));
  for (const [k, [grp, label, about]] of Object.entries(S.meta.params)) {
    if (S.meta.switches[k]) continue;
    if (!groups[grp]) {
      const sw = switchOf[grp];
      const legend = h("legend", {}, grp);
      if (sw) {
        const cb = h("input", { type: "checkbox", id: `p_${sw}`, onchange: () => {
          const params = { ...S.plan.params, [sw]: cb.checked ? 1 : 0 };
          if (sw === "drift_on" && cb.checked && !params.drift && !params.speed_drift) {
            params.drift = S.meta.defaults.drift; params.speed_drift = S.meta.defaults.speed_drift;
          }
          save({ params });
        } });
        legend.replaceChildren(h("label", { class: "sw", title: `${grp}: ${cb.checked ? "on" : "off"}. Off: its markers are shown faded and do not cut.` }, cb, grp));
      }
      groups[grp] = h("fieldset", { id: `grp_${sw || grp}` }, legend); box.append(groups[grp]);
    }
    const inp = h("input", { type: "number", step: "any", id: `p_${k}`, title: `${k}: ${about}\ndefault ${S.meta.defaults[k]}`,
      onchange: () => { const v = parseFloat(inp.value); if (!isNaN(v)) save({ params: { ...S.plan.params, [k]: v } }); } });
    groups[grp].append(h("label", { title: inp.title }, label, inp));
  }
  // Enter applies (a number field applies when it loses focus)
  box.addEventListener("keydown", (ev) => { if (ev.key === "Enter") ev.target.blur(); });
  for (const id of ["bitrate", "jobs"]) $(`#${id}`).addEventListener("keydown", (ev) => { if (ev.key === "Enter") ev.target.blur(); });
  for (const id of ["codec", "bitrate", "encoder", "jobs"])
    $(`#${id}`).onchange = () => save({ export: { ...S.plan.export, [id]: id === "jobs" ? parseInt($("#jobs").value) : $(`#${id}`).value } });
}
function renderHeader() {
  const p = S.plan, s = p.summary;
  $("#folder").textContent = tilde(p.folder);
  $("#summary").innerHTML = `<b>${s.clips}</b> clips · <b>${s.pieces}</b> pieces · <b>${fmtDur(s.seconds)}</b> of video · ${s.exported} exported · ${s.markers} markers`;
  let changed = 0;
  for (const k of Object.keys(S.meta.params)) {
    const inp = $(`#p_${k}`);
    const isCh = Math.abs(p.params[k] - S.meta.defaults[k]) > 1e-9;
    changed += isCh;
    if (S.meta.switches[k]) {
      inp.checked = !!p.params[k];
      const fs = $(`#grp_${k}`);
      fs.classList.toggle("off", !p.params[k]);
      fs.disabled = !p.params[k];
      continue;
    }
    inp.classList.toggle("changed", isCh);
    if (document.activeElement !== inp) inp.value = p.params[k];
  }
  for (const name of Object.keys(S.meta.presets)) $(`#preset_${name}`).classList.toggle("active", activePreset() === name);
  const ec = editCounts(), edits = ec.allow + ec.pinned + ec.excluded + ec.preset;
  $("#btnResetEdits").disabled = !edits;
  $("#btnResetEdits").textContent = edits ? `Reset edits (${edits})` : "Reset edits";
  $("#changed").textContent = tilde(changed ? `params changed: ${changed} · plan: ${S.meta.plan_path}` : `plan: ${S.meta.plan_path}`);
  for (const id of ["codec", "bitrate", "encoder", "jobs"]) if (document.activeElement !== $(`#${id}`)) $(`#${id}`).value = p.export[id];
  $("#optSub").checked = !!p.subfolders;
  const todo = p.clips.flatMap((c) => c.segments).filter((x) => x.enabled && !x.exported);
  const todoSec = todo.reduce((a, x) => a + x.dur, 0);
  $("#btnExport").textContent = todo.length ? `Export ${todo.length} piece${todo.length === 1 ? "" : "s"} (${fmtDur(todoSec)})` : "All exported";
  $("#btnExport").title = `To ${tilde(S.meta.out)}. Pieces already exported with the same bounds are skipped, stale ones are deleted.`;
  $("#btnDavinci").hidden = !(!todo.length && s.pieces > 0 && S.resolve && S.resolve.installed);
}

function renderLegend() {
  const L = $("#legend"); L.innerHTML = "";
  for (const t of ["jerk", "change", "speed", "lost", "split"])
    L.append(h("span", {}, h("i", { class: `t-${t}` }), typeName(t)));
  L.append(h("span", {}, h("i", { style: { border: "1.5px dashed #aaa" } }), "allowed"));
  L.append(h("span", {}, "|"));
  L.append(h("span", {}, h("i", { style: { background: "var(--ok)" } }), "piece"));
  L.append(h("span", {}, h("i", { style: { background: "var(--pin)" } }), "manual"));
  L.append(h("span", {}, h("i", { class: "seg short", style: { position: "static" } }), "short"));
  L.append(h("span", {}, h("i", { style: { border: "1.5px dashed var(--ok)" } }), "do not export"));
  L.append(h("span", {}, "✓ exported"));
}

// --- timelines -------------------------------------------------------------
function curvePath(clip) {
  const c = clip.curve || []; if (c.length < 2) return "";
  const mx = Math.max(0.02, ...c);
  return c.map((v, i) => `${i ? "L" : "M"}${(1000 * i / (c.length - 1)).toFixed(1)},${(30 - 28 * v / mx).toFixed(1)}`).join("");
}
// tick step so that labels stay at least ~34 px apart on a track px wide
function tickStep(d, px) {
  for (const st of [1, 2, 5, 10, 15, 30, 60, 120, 300]) if (st / d * px >= 34) return st;
  return 600;
}
const trackWidth = () => Math.max(160, $("#rows").clientWidth - 162);   // minus play button and name

// overlapping markers are stacked: each goes to the first lane where it fits
const LANE = 10;
function markerLanes(clip) {
  const pad = clip.duration * 0.006;           // markers have a min visual width
  const ends = [], lane = {};
  for (const m of [...clip.markers].sort((a, b) => a.start - b.start || a.end - b.end)) {
    const end = Math.max(m.end, m.start + pad);
    let i = ends.findIndex((e) => e + pad <= m.start);
    if (i < 0) { i = ends.length; ends.push(end); } else ends[i] = end;
    lane[m.id] = i;
  }
  return { lane, n: Math.max(1, ends.length) };
}

// all markers in timeline order (clip order, then time): for the ‹ › arrows
function allMarkers() {
  return S.plan.clips.flatMap((c) => [...c.markers].sort((a, b) => a.start - b.start).map((m) => ({ clip: c, m })));
}
function stepMarker(dir) {
  if (!S.sel || S.sel.kind !== "mk") return;
  const list = allMarkers();
  const i = list.findIndex((x) => x.clip.stem === S.sel.stem && x.m.id === S.sel.id);
  const next = list[i + dir];
  if (!next) return;
  selectMarker(next.clip, next.m, true);
  const row = document.querySelector(`.row[data-stem="${next.clip.stem}"]`);
  if (row) row.scrollIntoView({ block: "nearest" });
}

function renderRows() {
  const box = $("#rows"), side = $("#side");
  const old = S.stem && document.querySelector(`.row[data-stem="${S.stem}"]`);
  const anchor = old ? old.getBoundingClientRect().top : null;
  const left = $("#left"), scroll = left.scrollTop;
  S.trackW = trackWidth();                       // measure before the rows are replaced
  if (side.parentElement === box) moveEl($("main"), side, null);   // keep the player alive
  // build off-document and swap in one go: no layout with an empty list, so no scroll reset
  box.replaceChildren(...S.plan.clips.map(renderRow));
  if (left.scrollTop !== scroll) left.scrollTop = scroll;
  placeSide(anchor);
  updatePlayhead();
}

// --- narrow screens: the player panel goes right under the active row ---------
const NARROW = matchMedia("(max-width: 1100px)");
function moveEl(parent, el, ref) {
  if (parent.moveBefore) { try { parent.moveBefore(el, ref); return; } catch (e) { /* fall back */ } }
  parent.insertBefore(el, ref);
}
function placeSide(anchor, reveal) {
  const side = $("#side");
  if (!NARROW.matches) {
    side.classList.remove("inline"); side.hidden = false;
    if (side.parentElement !== $("main")) moveEl($("main"), side, null);
    return;
  }
  side.classList.add("inline");
  const row = S.stem && document.querySelector(`.row[data-stem="${S.stem}"]`);
  side.hidden = !row;
  if (!row) return;
  const before = anchor ?? row.getBoundingClientRect().top;
  if (row.nextElementSibling !== side) moveEl(row.parentElement, side, row.nextElementSibling);
  const shift = row.getBoundingClientRect().top - before;          // keep the row where it was
  if (shift) window.scrollBy(0, shift);
  if (reveal) {                                                     // show the panel, but keep the row on screen
    const r = row.getBoundingClientRect(), b = side.getBoundingClientRect().bottom;
    const need = Math.min(b - innerHeight + 8, r.top - 8);
    if (need > 0) window.scrollBy(0, need);
  }
}
function renderRow(clip) {
  const nm = short(clip.stem);
  const on = clip.segments.filter((s) => s.enabled);
  const row = h("div", { class: `row ${on.length ? "" : "empty"} ${S.stem === clip.stem ? "active" : ""}`, "data-stem": clip.stem });
  const sub = clip.stem.includes("/") ? clip.stem.slice(0, clip.stem.lastIndexOf("/")) : "";
  row.append(h("button", { class: "play", title: "Play the clip from the start", onclick: () => { select({ kind: "clip", stem: clip.stem }); loadClip(clip.stem, 0, true); } }, "▶"));
  row.append(h("div", { class: "name", onclick: () => { select({ kind: "clip", stem: clip.stem }); loadClip(clip.stem, 0, false); } },
    h("b", {}, nm.num), sub ? h("small", { class: "sub", title: sub }, `${sub}/`) : "", h("small", {}, `${nm.time} · ${clip.analyzed ? fmtT(clip.duration) + " s" : "not analyzed"}`),
    h("small", {}, `${on.length} pc · ${on.reduce((a, s) => a + s.dur, 0).toFixed(0)} s`),
    clip.edits.preset ? h("span", { class: `cpreset p-${clip.edits.preset}`, title: "This clip has its own preset (click the name to change)" },
      S.meta.preset_info[clip.edits.preset][0]) : ""));
  const track = h("div", { class: "track" });
  row.append(track);
  if (!clip.analyzed) { track.append(h("div", { class: "muted", style: { padding: "18px 10px" } }, "clip is not analyzed yet: use Rescan folder")); return row; }
  track.addEventListener("click", (ev) => {
    if (ev.target !== track && !ev.target.classList.contains("band")) return;
    const r = track.getBoundingClientRect();
    const t = Math.max(0, Math.min(clip.duration, (ev.clientX - r.left) / r.width * clip.duration));
    select({ kind: "clip", stem: clip.stem });
    loadClip(clip.stem, t, true);
  });
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "curve"); svg.setAttribute("viewBox", "0 0 1000 30"); svg.setAttribute("preserveAspectRatio", "none");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path"); path.setAttribute("d", curvePath(clip));
  svg.append(path); track.append(svg);
  const { lane, n } = markerLanes(clip);
  track.style.setProperty("--top", `${n * LANE + 4}px`);
  for (const m of clip.markers) {
    const w = Math.max(m.end - m.start, 0.05);
    if (!m.allowed && !m.off) track.append(h("div", { class: `band t-${m.type}`, style: { left: pc(m.start, clip), width: pc(w, clip) } }));
    const sel = S.sel && S.sel.kind === "mk" && S.sel.stem === clip.stem && S.sel.id === m.id;
    track.append(h("div", { class: `mk t-${m.type} ${m.allowed ? "allowed" : ""} ${m.off ? "off" : ""} ${sel ? "sel" : ""}`,
      style: { left: pc(m.start, clip), width: pc(w, clip), top: `${1 + lane[m.id] * LANE}px` },
      title: `${typeName(m.type)} ${fmtT(m.start)}–${fmtT(m.end)} s${m.off ? " (detector off)" : m.allowed ? " (allowed)" : ""}`,
      onclick: (ev) => { ev.stopPropagation(); selectMarker(clip, m, true); } }));
  }
  for (const s of clip.segments) track.append(renderSeg(clip, s, track));
  const ticks = h("div", { class: "ticks" });
  const st = tickStep(clip.duration, S.trackW || trackWidth());
  for (let t = st; t < clip.duration - st * 0.4; t += st) ticks.append(h("span", { style: { left: pc(t, clip) } }, t));
  track.append(ticks);
  track.append(h("div", { class: "playhead", hidden: S.stem !== clip.stem }));
  return row;
}
function segClass(s) {
  return ["seg", s.status === "short" && s.kind === "auto" ? "short" : "ok", s.kind === "pinned" ? "pinned" : "",
    !s.enabled && !(s.status === "short" && s.kind === "auto") ? "off" : ""].join(" ");
}
function segLabel(s) { return `${s.exported ? "✓ " : ""}${s.kind === "pinned" ? "✎ " : ""}${fmtT(s.start)}–${fmtT(s.end)}`; }
function renderSeg(clip, s, track) {
  const sel = S.sel && S.sel.kind === "seg" && S.sel.stem === clip.stem && S.sel.id === s.id;
  const el = h("div", { class: `${segClass(s)} ${sel ? "sel" : ""}`, style: { left: pc(s.start, clip), width: pc(s.end - s.start, clip) },
    title: `${segLabel(s)} (${s.dur.toFixed(1)} s) ${s.motion}`,
    onclick: (ev) => { ev.stopPropagation(); selectSeg(clip, s, true); } });
  const lab = h("span", {}, segLabel(s));
  el.append(lab);
  for (const side of ["l", "r"]) {
    el.append(h("div", { class: `h ${side}`, title: side === "l" ? "drag the start" : "drag the end",
      onclick: (ev) => ev.stopPropagation(),
      onpointerdown: (ev) => startDrag(ev, clip, s, side, el, lab, track) }));
  }
  return el;
}

// --- dragging bounds -------------------------------------------------------
function startDrag(ev, clip, seg, side, el, lab, track) {
  ev.stopPropagation(); ev.preventDefault();
  const r = track.getBoundingClientRect();
  let s = seg.start, e = seg.end, moved = false;
  if (S.stem !== clip.stem) loadClip(clip.stem, side === "l" ? s : e, false);
  video.pause(); S.range = null;
  const move = (m) => {
    let t = (m.clientX - r.left) / r.width * clip.duration;
    t = Math.round(Math.max(0, Math.min(clip.duration, t)) * 10) / 10;
    if (side === "l") s = Math.min(t, e - 1); else e = Math.max(t, s + 1);
    moved = true;
    el.style.left = pc(s, clip); el.style.width = pc(e - s, clip);
    lab.textContent = `${fmtT(s)}–${fmtT(e)} (${(e - s).toFixed(1)} s)`;
    seekPreview(side === "l" ? s : e);
  };
  const up = () => {
    window.removeEventListener("pointermove", move);
    if (moved && (s !== seg.start || e !== seg.end)) pinSegment(clip, seg, s, e);
    else selectSeg(clip, seg, false);
  };
  window.addEventListener("pointermove", move);
  window.addEventListener("pointerup", up, { once: true });
}
let seekPending = null;
function seekPreview(t) {
  if (seekPending === null) requestAnimationFrame(() => { if (video.src) video.currentTime = seekPending; seekPending = null; });
  seekPending = t;
}

// --- edits -----------------------------------------------------------------
function pinSegment(clip, seg, start, end) {
  start = Math.round(Math.max(0, start) * 100) / 100;
  end = Math.round(Math.min(clip.duration, end) * 100) / 100;
  if (end - start < 0.5) return toast("piece is too short");
  const e = clone(clip.edits);
  // remember the time of the piece it is made from: a trimmed-off part must not come back
  let from = null;
  if (seg) {
    const old = seg.kind === "pinned" ? (seg.origin || e.pinned[seg.pin].from || [seg.start, seg.end]) : [seg.start, seg.end];
    from = [Math.min(old[0], seg.start), Math.max(old[1], seg.end)];
  }
  const pin = from ? { start, end, from } : { start, end };
  if (seg && seg.kind === "pinned") e.pinned[seg.pin] = pin;
  else e.pinned.push(pin);
  e.excluded = e.excluded.filter((x) => ov(x.start, x.end, start, end) < 0.3);
  S.sel = { kind: "seg", stem: clip.stem, start, end };
  saveEdits(clip, e);
}
function toggleEnabled(clip, seg) {
  const e = clone(clip.edits);
  if (seg.kind === "pinned") {
    if (seg.enabled) e.pinned.splice(seg.pin, 1);      // manual: "do not export" means remove it
  } else if (seg.enabled) {
    e.excluded.push({ start: seg.start, end: seg.end });
  } else {
    e.excluded = e.excluded.filter((x) => ov(x.start, x.end, seg.start, seg.end) < 0.5 * seg.dur);
  }
  S.sel = { kind: "seg", stem: clip.stem, start: seg.start, end: seg.end };
  saveEdits(clip, e);
}
function unpin(clip, seg) {
  const e = clone(clip.edits); e.pinned.splice(seg.pin, 1);
  S.sel = { kind: "seg", stem: clip.stem, start: seg.start, end: seg.end };
  saveEdits(clip, e);
}
function toggleAllow(clip, m) {
  const e = clone(clip.edits);
  if (m.allowed) e.allow = e.allow.filter((x) => !(x.type === m.type && x.start < m.end + 0.05 && x.end > m.start - 0.05));
  else e.allow.push({ type: m.type, start: m.start, end: m.end });
  S.sel = { kind: "mk", stem: clip.stem, type: m.type, start: m.start, end: m.end };
  saveEdits(clip, e);
}
function resetClip(clip) {
  S.sel = { kind: "clip", stem: clip.stem };
  saveEdits(clip, { allow: [], pinned: [], excluded: [], preset: clip.edits.preset || null });
}

// --- selection -------------------------------------------------------------
function select(sel) { S.sel = sel; resolveSel(); renderRows(); renderInfo(); }
function selectSeg(clip, s, play) {
  select({ kind: "seg", stem: clip.stem, id: s.id, start: s.start, end: s.end });
  loadClip(clip.stem, s.start, play, play ? { start: s.start, end: s.end } : null);
}
function selectMarker(clip, m, play) {
  select({ kind: "mk", stem: clip.stem, id: m.id, type: m.type, start: m.start, end: m.end });
  const a = Math.max(0, m.start - 2), b = Math.min(clip.duration, m.end + 2);
  loadClip(clip.stem, a, play, { start: a, end: b });
}
// ids may change after a recompute: find the "same" object by time
function resolveSel() {
  const sel = S.sel; if (!sel || !S.plan) return;
  const clip = byStem(sel.stem); if (!clip) { S.sel = null; return; }
  if (sel.kind === "seg") {
    let best = null, bo = 0;
    for (const s of clip.segments) { const o = ov(s.start, s.end, sel.start, sel.end); if (o > bo) { bo = o; best = s; } }
    if (best) Object.assign(sel, { id: best.id, start: best.start, end: best.end }); else S.sel = { kind: "clip", stem: sel.stem };
  } else if (sel.kind === "mk") {
    const m = clip.markers.find((x) => x.id === sel.id) ||
      clip.markers.find((x) => x.type === sel.type && x.start < sel.end + 0.3 && x.end > sel.start - 0.3);
    if (m) Object.assign(sel, { id: m.id, start: m.start, end: m.end }); else S.sel = { kind: "clip", stem: sel.stem };
  }
}

// --- info panel ------------------------------------------------------------
const pctv = (v) => `${(100 * v).toFixed(2)} % frame/s`;
function paramLinks(keys) {
  return keys.map((k) => h("span", { class: "plink", title: S.meta.params[k][2], onclick: () => { const i = $(`#p_${k}`); i.focus(); i.select(); } },
    `${k} = ${S.plan.params[k]}`)).reduce((acc, x, i) => (i ? acc.concat([", ", x]) : [x]), []);
}
function renderInfo() {
  const box = $("#info");
  const sel = S.sel;
  if (!sel) return;
  const clip = byStem(sel.stem);
  if (!clip) return;
  box.innerHTML = "";
  if (sel.kind === "seg") {
    const s = clip.segments.find((x) => x.id === sel.id);
    if (s) return infoSeg(box, clip, s);
  }
  if (sel.kind === "mk") {
    const m = clip.markers.find((x) => x.id === sel.id);
    if (m) return infoMarker(box, clip, m);
  }
  infoClip(box, clip);
}
function infoSeg(box, clip, s) {
  const nm = short(clip.stem);
  const isShort = s.status === "short" && s.kind === "auto";
  const badge = isShort ? h("span", { class: "badge short" }, `short: < ${S.plan.params.min_len} s, not exported`)
    : !s.enabled ? h("span", { class: "badge off" }, "do not export")
    : h("span", { class: `badge ${s.kind === "pinned" ? "pin" : "ok"}` },
        `${s.kind === "pinned" ? "manual, " : ""}${s.exported ? "exported" : "to export"}`);
  box.append(h("h3", {}, `${nm.num} · piece ${fmtT(s.start)}–${fmtT(s.end)}`, badge));
  const enter = (ev) => { if (ev.key === "Enter") ev.target.blur(); };
  const fs = h("input", { type: "number", step: "0.1", value: s.start, onkeydown: enter, onchange: () => pinSegment(clip, s, parseFloat(fs.value), s.end) });
  const fe = h("input", { type: "number", step: "0.1", value: s.end, onkeydown: enter, onchange: () => pinSegment(clip, s, s.start, parseFloat(fe.value)) });
  const here = () => S.stem === clip.stem ? Math.round(video.currentTime * 100) / 100 : null;
  box.append(h("table", {},
    h("tr", {}, h("td", {}, "Start, s"), h("td", {}, fs, " ", h("button", { class: "small", title: "I", onclick: () => here() !== null && pinSegment(clip, s, here(), s.end) }, "← from player"))),
    h("tr", {}, h("td", {}, "End, s"), h("td", {}, fe, " ", h("button", { class: "small", title: "O", onclick: () => here() !== null && pinSegment(clip, s, s.start, here()) }, "← from player"))),
    h("tr", {}, h("td", {}, "Length"), h("td", {}, `${s.dur.toFixed(2)} s`, s.dur < S.plan.params.min_len && !isShort ? h("span", { class: "muted" }, ` (below min_len ${S.plan.params.min_len} s)`) : "")),
    h("tr", {}, h("td", {}, "Motion"), h("td", {}, s.motion)),
    h("tr", {}, h("td", {}, "Speed"), h("td", {}, pctv(s.speed))),
    h("tr", {}, h("td", {}, "Jerk (p95)"), h("td", {}, pctv(s.jerk))),
    h("tr", {}, h("td", {}, "File"), h("td", {}, s.enabled ? `${s.name}.mp4 ${s.exported ? "✓ exported" : "(not exported yet)"}` : "—")),
    h("tr", {}, h("td", {}, "Source"), h("td", {}, s.kind === "pinned" ? (s.joined ? "manual bounds + the auto piece next to them (one file)" : "manual bounds (kept on recompute)") : "auto"))));
  if (s.exported) box.append(h("img", { class: "preview", src: `/preview/${s.name}.jpg?${Date.now()}`, onerror: (ev) => ev.target.remove() }));
  const loop = h("input", { type: "checkbox", id: "loop" });
  const act = h("div", { class: "actions" },
    h("button", { class: "primary", onclick: () => loadClip(clip.stem, s.start, true, { start: s.start, end: s.end, loop: loop.checked }) }, "▶ Play piece"),
    h("label", {}, loop, " loop"));
  if (isShort) act.append(h("button", { onclick: () => pinSegment(clip, null, s.start, s.end) }, "Take it anyway"));
  else if (s.kind === "pinned") {
    act.append(h("button", { onclick: () => unpin(clip, s) }, "Back to auto bounds"));
  } else act.append(h("button", { onclick: () => toggleEnabled(clip, s) }, s.enabled ? "Do not export" : "Export"));
  box.append(act);
  box.append(h("p", { class: "muted keys" }, "Drag the piece edges on the timeline (the video shows the frame at the edge). I / O set start / end to the current player frame. Manual bounds do not change on recompute."));
}
function fmtMarkerValue(m) {
  if (m.type === "speed") return [`×${m.value.toFixed(2)} in 2 s`, `×${m.threshold}`];
  if (m.type === "lost") return [`${m.value.toFixed(1)} s`, `${m.threshold} s`];
  if (m.type === "split") return [`piece ${m.value} s`, `max_len ${m.threshold} s`];
  if (m.value === undefined) return null;
  return [pctv(m.value), pctv(m.threshold)];
}
function infoMarker(box, clip, m) {
  const T = S.meta.types[m.type] || {};
  const list = allMarkers();
  const gi = list.findIndex((x) => x.clip.stem === clip.stem && x.m.id === m.id);
  const inClip = [...clip.markers].sort((a, b) => a.start - b.start);
  const ci = inClip.findIndex((x) => x.id === m.id);
  box.append(h("div", { class: "nav" },
    h("button", { title: "Previous marker ([)", disabled: gi <= 0, onclick: () => stepMarker(-1) }, "‹"),
    h("button", { title: "Next marker (])", disabled: gi < 0 || gi >= list.length - 1, onclick: () => stepMarker(1) }, "›"),
    h("span", {}, `marker ${ci + 1} of ${inClip.length} in this clip · ${gi + 1} of ${list.length} overall`)));
  box.append(h("h3", {}, h("span", { class: `dot t-${m.type}` }), `${T.name} · ${fmtT(m.start)}–${fmtT(m.end)} s`,
    m.off ? h("span", { class: "badge off" }, "detector off: does not cut")
      : m.allowed ? h("span", { class: "badge allowed" }, "allowed: does not cut") : ""));
  box.append(h("p", {}, T.about || ""));
  const vals = fmtMarkerValue(m);
  const rows = [h("tr", {}, h("td", {}, "Clip"), h("td", {}, `${short(clip.stem).num} (${clip.file})`)),
    h("tr", {}, h("td", {}, "Time"), h("td", {}, `${fmtT(m.start)} – ${fmtT(m.end)} s (${(m.end - m.start).toFixed(2)} s), peak ${fmtT(m.peak)} s`))];
  if (vals) rows.push(h("tr", {}, h("td", {}, "Value / threshold"), h("td", {}, `${vals[0]} / ${vals[1]}`, m.ratio ? ` (×${m.ratio})` : "")));
  if (m.speed_before !== undefined) rows.push(h("tr", {}, h("td", {}, "Speed before / after"), h("td", {}, `${pctv(m.speed_before)} → ${pctv(m.speed_after)}`)));
  if ((T.params || []).length) rows.push(h("tr", {}, h("td", {}, "Params"), h("td", {}, paramLinks(T.params))));
  box.append(h("table", {}, rows));
  const wi = h("div", { class: "whatif muted" }, "working out what would change…");
  box.append(wi);
  const act = h("div", { class: "actions" },
    h("button", { onclick: () => { const a = Math.max(0, m.start - 2), b = Math.min(clip.duration, m.end + 2); loadClip(clip.stem, a, true, { start: a, end: b }); } }, "▶ Show (±2 s)"));
  if (m.type !== "drift") act.append(h("button", { class: m.allowed ? "" : "primary", onclick: () => toggleAllow(clip, m) },
    m.allowed ? "Cut here again" : (m.type === "split" ? "Allow: do not split the piece" : "Allow marker")));
  box.append(act);
  box.append(h("p", { class: "muted keys" }, "Allowing affects this marker only: this detector does not cut here, all other thresholds stay the same. It is saved in the plan and survives recomputing with other params."));
  if (m.type === "drift") { wi.textContent = "Gradual drift is turned off with drift / speed_drift = 0."; return; }
  api("/api/whatif", { stem: clip.stem, marker: m.id }).then((r) => {
    wi.innerHTML = ""; wi.classList.remove("muted");
    const verb = m.allowed ? "If cut here again" : "If allowed";
    const segtxt = (s) => `${fmtT(s.start)}–${fmtT(s.end)} (${s.dur.toFixed(1)} s, ${s.motion})`;
    if (r.added.length || r.removed.length) {
      wi.append(h("b", {}, verb + ":"));
      for (const s of r.added) wi.append(h("div", {}, "+ piece ", segtxt(s)));
      for (const s of r.removed) wi.append(h("div", { class: "muted" }, "− gone: ", segtxt(s)));
    } else {
      wi.append(h("b", {}, `${verb}: nothing changes.`));
      if (r.blocking.length) {
        wi.append(h("div", {}, "Still cut here by:"));
        for (const b of r.blocking) wi.append(h("div", {}, "• ", h("span", { class: "plink", onclick: () => selectMarker(clip, b, true) },
          `${typeName(b.type)} ${fmtT(b.start)}–${fmtT(b.end)}`), b.ratio ? ` (×${b.ratio})` : ""));
      } else if (!m.allowed) wi.append(h("div", { class: "muted" }, `The piece between neighbouring markers is still shorter than ${S.plan.params.min_len} s.`));
    }
  }).catch((e) => (wi.textContent = e.message));
}
function infoClip(box, clip) {
  const nm = short(clip.stem);
  box.append(h("h3", {}, `${nm.num} · ${nm.time}`));
  if (!clip.analyzed) { box.append(h("p", { class: "muted" }, "Clip is not analyzed yet.")); return; }
  const cnt = {};
  for (const m of clip.markers) cnt[m.type] = (cnt[m.type] || 0) + 1;
  const e = clip.edits;
  box.append(h("table", {},
    h("tr", {}, h("td", {}, "File"), h("td", {}, clip.file)),
    h("tr", {}, h("td", {}, "Duration"), h("td", {}, `${clip.duration.toFixed(1)} s, ${clip.fps} fps`)),
    h("tr", {}, h("td", {}, "Markers"), h("td", {}, Object.entries(cnt).map(([t, n]) => `${typeName(t)}: ${n}`).join(", ") || "none")),
    h("tr", {}, h("td", {}, "Edits"), h("td", {}, `${e.allow.length} markers allowed, ${e.pinned.length} manual pieces, ${e.excluded.length} excluded`))));
  const folderPreset = activePreset();
  const pr = h("div", { class: "clip-preset" }, h("b", {}, "Preset for this clip"));
  const opts = [[null, `Folder (${folderPreset ? S.meta.preset_info[folderPreset][0] : "custom"})`],
    ...Object.entries(S.meta.preset_info).map(([k, [label]]) => [k, label])];
  for (const [k, label] of opts) {
    pr.append(h("button", { class: (e.preset || null) === k ? "active" : "",
      title: k ? `${S.meta.preset_info[k][1]} Only this clip; length params and detector switches stay the folder's.`
        : "Use the folder's params (the bar at the top)",
      onclick: () => { S.sel = { kind: "clip", stem: clip.stem }; saveEdits(clip, { ...e, preset: k }); } }, label));
  }
  box.append(pr);
  const list = h("div", {});
  for (const s of clip.segments) list.append(h("div", {}, h("span", { class: "plink", onclick: () => selectSeg(clip, s, true) }, segLabel(s)),
    ` ${s.dur.toFixed(1)} s · ${s.motion} · ${s.enabled ? (s.exported ? "exported" : "to export") : s.status === "short" ? "short" : "do not export"}`));
  box.append(h("div", { style: { margin: "8px 0" } }, h("b", {}, "Pieces"), list));
  const act = h("div", { class: "actions" },
    h("button", { onclick: () => { const t = S.stem === clip.stem ? video.currentTime : 0; pinSegment(clip, null, t, Math.min(clip.duration, t + 10)); } }, "+ 10 s piece from current frame"));
  if (e.allow.length || e.pinned.length || e.excluded.length) act.append(h("button", { title: "Allowed markers, manual and excluded pieces of this clip (its preset stays)", onclick: () => resetClip(clip) }, "Reset clip edits"));
  box.append(act);
}

// --- player ----------------------------------------------------------------
function noProxy(clip, broken) {
  const why = (S.proxyErrors || {})[clip.stem];
  $("#noproxy").hidden = !!clip.proxy && !broken;
  $("#noproxy").textContent = S.disk && (broken || !clip.proxy) ? "The disk is not reachable: the player has nothing to show"
    : broken ? "The player could not open this clip's proxy. Click the clip to try again."
    : why ? tilde(`The player proxy could not be made: ${why}. Rescan folder tries again.`)
    : "Player proxy is still being made…";
}
async function loadClip(stem, t, play, range) {
  const clip = byStem(stem);
  if (!clip) return;
  noProxy(clip);
  if (S.stem !== stem) {
    S.stem = stem;
    document.querySelectorAll(".row").forEach((r) => r.classList.toggle("active", r.dataset.stem === stem));
    document.querySelectorAll(".playhead").forEach((p) => (p.hidden = p.closest(".row").dataset.stem !== stem));
    placeSide(undefined, true);
    $("#nowclip").textContent = `${short(stem).num} · ${clip.file}`;
    if (!clip.proxy) { video.removeAttribute("src"); video.load(); return; }
    video.src = `/video/${stem.split("/").map(encodeURIComponent).join("/")}.mp4`;
    const ok = await new Promise((res) => {
      video.addEventListener("loadedmetadata", () => res(true), { once: true });
      video.addEventListener("error", () => res(false), { once: true });
    });
    if (S.stem !== stem) return;                      // another clip was picked meanwhile
    if (!ok) { S.stem = null; noProxy(clip, true); return; }
  }
  if (!clip.proxy) return;
  video.currentTime = t;
  S.range = range || null;
  if (play) video.play().catch(() => {}); else video.pause();
}
function updatePlayhead() {
  if (!S.stem || !S.plan) return;
  const clip = byStem(S.stem); if (!clip) return;
  const row = document.querySelector(`.row[data-stem="${S.stem}"] .playhead`);
  if (row) { row.hidden = false; row.style.left = clip.duration ? pc(Math.min(video.currentTime || 0, clip.duration), clip) : 0; }
  $("#nowtime").textContent = `${fmtT(video.currentTime || 0)} / ${fmtT(clip.duration || 0)} s`;
}
function tick() {
  if (S.range && !video.paused && video.currentTime >= S.range.end) {
    if (S.range.loop) video.currentTime = S.range.start; else { video.pause(); S.range = null; }
  }
  updatePlayhead();
  requestAnimationFrame(tick);
}

// --- jobs (export / rescan) ------------------------------------------------
let pollTm = null;
function setJob(job) {
  const wasRunning = S.job && S.job.running;
  S.job = job;
  const line = $("#jobline");
  const running = !!(job && job.running);
  $("#btnExport").disabled = $("#btnScan").disabled = $("#btnDavinci").disabled = running;
  if (!job) { line.hidden = true; return; }
  line.hidden = false;
  const bar = $("#jobbar");
  if (job.total > 0) { bar.max = job.total; bar.value = job.done; } else bar.removeAttribute("value");
  const partly = job.error && job.kind !== "resolve" && job.done > 0;
  const what = { export: "Export", scan: "Analysis", resolve: "DaVinci" }[job.kind] || job.kind;
  $("#jobtext").textContent = tilde(running ? `${what}: ${job.status}` : job.error ? `${what} ${partly ? "not complete" : "failed"} (${fmtDur(job.elapsed)}): ${job.error}`
    : `${what} finished in ${fmtDur(job.elapsed)}. ${job.status}`);
  $("#jobtext").title = tilde((job.log || []).join("\n"));
  bar.hidden = !running;
  clearTimeout(pollTm);
  if (running) pollTm = setTimeout(async () => { try { setJob(await api("/api/job")); } catch (e) { setJob(S.job); } }, 1000);   // one lost answer does not end the watching
  else if (wasRunning) refresh();
}
// paths are shown with the home folder as ~ (no user name on screen or in screenshots)
function tilde(text) {
  const hm = S.meta && S.meta.home;
  return hm && text ? String(text).split(hm + "/").join("~/").split(hm).join("~") : text;
}
function activePreset() {     // the folder's preset, or null for custom thresholds
  return Object.keys(S.meta.presets).find((name) =>
    Object.entries(S.meta.presets[name]).every(([k, v]) => Math.abs(S.plan.params[k] - v) < 1e-9)) || null;
}
function confirmDlg(title, text, ok) {
  return new Promise((resolve) => {
    const d = $("#confirm");
    $("#cfTitle").textContent = title; $("#cfText").textContent = text; $("#cfOk").textContent = ok;
    const done = (v) => { d.close(); resolve(v); };
    $("#cfOk").onclick = () => done(true);
    $("#cfCancel").onclick = () => done(false);
    d.oncancel = () => resolve(false);
    d.showModal(); $("#cfOk").focus();
  });
}
function editCounts() {
  const n = { allow: 0, pinned: 0, excluded: 0, preset: 0 };
  for (const c of S.plan.clips) {
    for (const k of ["allow", "pinned", "excluded"]) n[k] += ((c.edits || {})[k] || []).length;
    n.preset += !!(c.edits || {}).preset;
  }
  return n;
}
async function reanalyzeAll() {
  const clips = S.plan.clips, dur = clips.reduce((a, c) => a + (c.duration || 0), 0);
  const est = Math.max(1, Math.round(dur * 0.11 / 60));
  if (await confirmDlg("Re-analyze all clips?",
    `Camera motion of all ${clips.length} clips (${fmtDur(dur)} of video) is measured again from scratch: about ${est} min. `
    + "Use it after an update that changes the analysis, or if markers look wrong. Params, edits and player proxies stay.",
    "Re-analyze all")) startJob("/api/scan", { force: true });
}
async function resetEdits() {
  const n = editCounts();
  if (!(n.allow + n.pinned + n.excluded + n.preset)) return;
  if (await confirmDlg("Reset all edits?",
    `Removes ${n.allow} allowed marker${n.allow === 1 ? "" : "s"}, ${n.pinned} manual piece${n.pinned === 1 ? "" : "s"} and `
    + `${n.excluded} excluded piece${n.excluded === 1 ? "" : "s"} and ${n.preset} clip preset${n.preset === 1 ? "" : "s"} in all clips: `
    + "the cuts go back to what the detectors decide with the folder's params. Params stay. ⌘Z brings them back.", "Reset edits"))
    save({ edits: Object.fromEntries(S.plan.clips.map((c) => [c.stem, { allow: [], pinned: [], excluded: [], preset: null }])) });
}
async function startJob(path, body) {
  try { setJob(await api(path, body)); } catch (e) { toast(e.message); }
}

// --- keys ------------------------------------------------------------------
document.addEventListener("keydown", (ev) => {
  if (document.querySelector("dialog[open]")) return;
  if (ev.key === "Escape" && helpOpen()) { closeHelp(); return; }
  if (["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName)) return;
  if (!S.plan || !$("#start").hidden) return;
  if ((ev.metaKey || ev.ctrlKey) && !ev.altKey && (ev.code === "KeyZ" || ev.code === "KeyY")) {
    ev.preventDefault();
    if (!ev.repeat) (ev.shiftKey || ev.code === "KeyY" ? redo : undo)();
    return;
  }
  if (ev.key === "?") { ev.preventDefault(); helpOpen() ? closeHelp() : openHelp(); return; }
  if (helpOpen()) return;
  if (ev.code === "Space") { ev.preventDefault(); if (video.paused) video.play().catch(() => {}); else video.pause(); }
  else if (ev.code === "ArrowLeft" || ev.code === "ArrowRight") {
    ev.preventDefault();
    video.currentTime = Math.max(0, video.currentTime + (ev.code === "ArrowLeft" ? -1 : 1) * (ev.shiftKey ? 5 : 1));
  } else if (ev.code === "BracketLeft" || ev.code === "BracketRight") {
    stepMarker(ev.code === "BracketLeft" ? -1 : 1);
  } else if ((ev.code === "KeyI" || ev.code === "KeyO") && S.sel && S.sel.kind === "seg" && S.sel.stem === S.stem) {
    const clip = byStem(S.stem), s = clip.segments.find((x) => x.id === S.sel.id); if (!s) return;
    const t = Math.round(video.currentTime * 100) / 100;
    if (ev.code === "KeyI") pinSegment(clip, s, t, s.end); else pinSegment(clip, s, s.start, t);
  }
});

// --- help panel --------------------------------------------------------------
let helpLoaded = false;
function fillHelpParams() {
  if (!S.plan) return;
  document.querySelectorAll("#help [data-p]").forEach((el) => { el.textContent = S.plan.params[el.dataset.p]; });
}
async function openHelp() {
  const box = $("#help");
  if (!helpLoaded) {
    box.innerHTML = await (await fetch("/help.html?v=17")).text();
    $("#helpClose").onclick = closeHelp;
    const fb = $("#btnFeedback");
    if (fb) { fb.hidden = !(S.tele && S.tele.available.feedback); fb.onclick = openFeedback; }
    box.addEventListener("click", (ev) => {        // in-panel links scroll the panel only
      const a = ev.target.closest("a[href^='#']");
      if (!a) return;
      ev.preventDefault();
      const t = box.querySelector(a.getAttribute("href"));
      if (t) t.scrollIntoView({ behavior: "smooth", block: "start" });
    });
    helpLoaded = true;
  }
  fillHelpParams();
  box.hidden = false; $("#helpShade").hidden = false;
}
function closeHelp() { $("#help").hidden = true; $("#helpShade").hidden = true; }
const helpOpen = () => !$("#help").hidden;

function render() { resolveSel(); renderHeader(); renderHistory(); renderRows(); renderInfo(); if (helpLoaded) fillHelpParams(); }

// --- start screen: pick a footage folder -------------------------------------
function showStart(on) {
  $("#start").hidden = !on; $("#top").hidden = on; $("main").hidden = on;
  if (on) { closeHelp(); video.pause(); renderStart(); }
}
const fmtDate = (t) => new Date(t * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
function renderStart() {
  const box = $("#recent"); box.innerHTML = "";
  const list = S.recent || [];
  $("#recentTitle").hidden = !list.length;
  for (const r of list) {
    const info = !r.exists ? "folder not found, or its disk is not reachable" : `${r.clips} clip${r.clips === 1 ? "" : "s"}${r.plan ? " · has a plan" : ""} · opened ${fmtDate(r.opened)}`;
    box.append(h("div", { class: `recent ${r.exists ? "" : "gone"}`, title: r.folder, onclick: () => r.exists && openFolder(r.folder) },
      h("div", { class: "rname" }, h("b", {}, r.name), h("small", {}, tilde(r.folder)), h("small", {}, info)),
      h("button", { class: "small", title: "Remove from the list", onclick: async (ev) => {
        ev.stopPropagation();
        S.recent = (await api("/api/recent/remove", { folder: r.folder })).recent; renderStart();
      } }, "×")));
  }
  renderShare();
  const back = $("#btnBack");
  back.hidden = !S.plan;
  if (S.plan) back.textContent = `← Back to ${S.plan.folder.split("/").pop()}`;
}
async function openFolder(folder) {
  $("#startMsg").textContent = `Opening ${folder}…`;
  try { await api("/api/open", { folder }); location.reload(); }
  catch (e) { $("#startMsg").textContent = ""; toast(e.message); }
}
async function pickFolder() {
  try { const r = await api("/api/pick", {}); if (r.folder) openFolder(r.folder); } catch (e) { toast(e.message); }
}
function bindStart() {
  $("#btnPick").onclick = pickFolder;
  $("#btnBack").onclick = () => showStart(false);
  $("#pathForm").onsubmit = (ev) => { ev.preventDefault(); const v = $("#pathInput").value.trim(); if (v) openFolder(v); };
  $("#btnOpen").onclick = () => showStart(true);
  $("#folder").onclick = () => showStart(true);
}

// --- data sharing (opt-in), feedback, error reports ----------------------------
function renderShare() {
  const t = S.tele; if (!t) return;
  const a = t.available;
  $("#share").hidden = !(a.usage || a.data);
  $("#optUsageRow").hidden = !a.usage; $("#optDataRow").hidden = !a.data;
  $("#optUsage").checked = t.usage; $("#optData").checked = t.data;
  $("#installId").textContent = t.install_id;
  $("#privacyLink").href = t.privacy;
  $("#btnFeedback2").hidden = !a.feedback;
  $("#btnFeedback3").hidden = !a.feedback;
  $("#optUpdates").checked = t.updates;
}
function renderUpdate() {
  const u = S.update;
  for (const id of ["#updateLink", "#updateLink2"]) {
    const a = $(id);
    a.hidden = !(u && u.newer);
    if (u && u.newer) { a.href = u.url; a.textContent = `New version ${u.latest} ↗`; a.title = `You have ${u.current}. Download ${u.latest}`; }
  }
}
async function pollUpdate() {        // the check runs in the background when the app starts
  for (const wait of [3000, 15000]) {
    await new Promise((r) => setTimeout(r, wait));
    try { S.update = await api("/api/update"); renderUpdate(); if (S.update.latest) return; } catch (e) { return; }
  }
}
function openSettings() {                 // the same options as on the start screen, in a dialog
  $("#settingsBody").append($("#share"));
  renderShare();
  $("#settings").showModal();
}
async function setConsent(update) {
  try { S.tele = await api("/api/telemetry", update); } catch (e) { toast(e.message); }
  renderShare();
}
async function showSample() {
  const box = $("#sampleBody"); box.innerHTML = "";
  try {
    const r = await api("/api/telemetry/sample"), a = S.tele.available;
    const pre = (o) => h("pre", {}, JSON.stringify(o, null, 1));
    if (a.usage) box.append(h("h4", {}, "Usage statistics: one event, for example"), pre(r.usage),
      h("p", { class: "muted" }, "Plus crash reports with the error and the stack trace (your home folder is replaced by ~)."));
    if (a.data) box.append(h("h4", {}, "Cutting data for the open folder (motion curves shortened here)"),
      r.data ? pre(r.data) : h("p", { class: "muted" }, "Open a folder to see its data."));
  } catch (e) { box.append(h("p", {}, e.message)); }
  $("#sample").showModal();
}
function openFeedback() {
  $("#fbText").value = ""; $("#fbSend").disabled = false;
  $("#feedback").showModal(); $("#fbText").focus();
}
async function sendFeedback() {
  const text = $("#fbText").value.trim();
  if (!text) { $("#fbText").focus(); return; }
  $("#fbSend").disabled = true;
  try {
    await api("/api/feedback", { text, email: $("#fbEmail").value.trim(), log: $("#fbLog").checked });
    $("#feedback").close(); toast("Thanks! Your feedback was sent.");
  } catch (e) { toast(e.message); $("#fbSend").disabled = false; }
}
function bindShare() {
  $("#optUsage").onchange = (ev) => setConsent({ usage: ev.target.checked });
  $("#optData").onchange = (ev) => setConsent({ data: ev.target.checked });
  $("#optUpdates").onchange = async (ev) => {
    await setConsent({ updates: ev.target.checked });
    if (ev.target.checked) pollUpdate(); else { S.update = null; renderUpdate(); }
  };
  $("#showSample").onclick = (ev) => { ev.preventDefault(); showSample(); };
  $("#sampleClose").onclick = () => $("#sample").close();
  $("#btnFeedback2").onclick = openFeedback;
  $("#btnFeedback3").onclick = openFeedback;
  $("#btnSettings").onclick = openSettings;
  $("#settingsClose").onclick = () => $("#settings").close();
  $("#settings").addEventListener("close", () => $(".start-foot").before($("#share")));
  $("#fbCancel").onclick = () => $("#feedback").close();
  $("#fbSend").onclick = sendFeedback;
}
let errCount = 0;
function reportError(message, stack) {
  if (++errCount > 10) return;
  fetch("/api/error", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message: String(message || ""), stack: String(stack || ""), url: location.pathname }) }).catch(() => {});
}
addEventListener("error", (ev) => reportError(ev.message, ev.error && ev.error.stack));
addEventListener("unhandledrejection", (ev) => reportError(ev.reason && ev.reason.message || ev.reason, ev.reason && ev.reason.stack));

async function init() {
  const p = await api("/api/plan");
  S.plan = p.plan; S.meta = p.meta; S.recent = p.recent; S.tele = p.telemetry; S.update = p.update; S.hist = p.history; S.resolve = p.resolve;
  bindStart(); bindShare(); renderShare(); renderUpdate(); pollUpdate();
  if (!S.plan) { showStart(true); return; }
  S.proxyErrors = p.proxy_errors || {}; setDisk(p.disk);
  buildParams(); renderLegend(); render(); setJob(p.job);
  $("#btnRetry").onclick = () => refresh();
  $("#btnDefaults").onclick = () => save({ params: { ...S.meta.defaults } });
  $("#btnExport").onclick = () => startJob("/api/export", {});
  $("#btnScan").onclick = () => startJob("/api/scan", {});
  $("#btnReanalyze").onclick = reanalyzeAll;
  $("#btnResetEdits").onclick = resetEdits;
  $("#btnUndo").onclick = undo; $("#btnRedo").onclick = redo;
  bindDavinci();
  $("#btnHistory").onclick = openHistory; $("#historyClose").onclick = () => $("#history").close();
  $("#optSub").onchange = (ev) => save({ subfolders: ev.target.checked });
  NARROW.addEventListener("change", () => S.plan && renderRows());
  let rsTm = null, rsW = innerWidth;
  addEventListener("resize", () => {                 // tick density follows the width
    clearTimeout(rsTm);
    rsTm = setTimeout(() => { if (S.plan && innerWidth !== rsW) { rsW = innerWidth; renderRows(); } }, 200);
  });
  $("#btnHelp").onclick = () => (helpOpen() ? closeHelp() : openHelp());
  $("#helpShade").onclick = closeHelp;
  video.addEventListener("timeupdate", updatePlayhead);
  requestAnimationFrame(tick);
}
init().catch((e) => { toast(e.message); reportError(e.message, e.stack); });
