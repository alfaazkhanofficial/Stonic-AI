import { useEffect, useRef, useState } from "react";
import { ArrowUp, BookOpen, Bot, Brain, Camera, Cog, Ghost, History, Layers, Maximize2, Monitor, Plus, Radio, RefreshCw, VideoOff, Newspaper, Settings2, Link2, Trash2 } from "lucide-react";
import { bridge, del, get, post, put, ApiError } from "../lib/api"; import { startOrb } from "../lib/orb";
import { AgentState, errText, go, loadVisual, newChat, openConversation, openSettingsLink, refreshTasks, saveSettings, sendChat, startAgent, stopAgent, store, toast, useStore } from "../lib/store";

const SW = 1.5;
/* ---------------- LEFT PANEL ---------------- */
function MediaLink() {
  const agent = useStore((s) => s.agent.state); const [img, setImg] = useState<string | null>(null); const [msg, setMsg] = useState<string | null>(null); const [menu, setMenu] = useState(false);
  const say = (t: string) => { setMsg(t); setTimeout(() => setMsg(null), 3500); };
  const shot = async () => { try { const r = await post("/v1/computer/screenshot"); setImg("data:image/png;base64," + r.image_b64); } catch (e) { say(e instanceof ApiError ? (e.code === "NOT_AVAILABLE" ? "SCREEN OBSERVATION OFF" : "CAPTURE FAILED") : "CAPTURE FAILED"); toast(errText(e), true); if (e instanceof ApiError && e.settingsLink) openSettingsLink("pc-control"); } };
  const label = msg || (img ? "SCREEN CAPTURE" : agent === "STOPPED" ? "SYSTEM OFFLINE" : "NO MEDIA FEED");
  return <>
    <div className="ml-head"><span style={{ display: "flex", alignItems: "center", gap: 8 }}><Radio size={11} strokeWidth={2} />MEDIA LINK</span><button className="iconbtn" style={{ width: 22, height: 22 }} aria-label="Media link menu" onClick={() => setMenu((m) => !m)}>···</button></div>
    {menu && <div className="popup" style={{ left: 200, top: 46 }}><button onClick={() => { setMenu(false); shot(); }}>Capture screen now</button><button onClick={() => { setMenu(false); setImg(null); }}>Clear preview</button></div>}
    <div className="ml-card">{img ? <img src={img} alt="Screen capture" /> : <VideoOff size={40} strokeWidth={1.2} style={{ position: "absolute", top: 20, color: "#17262c" }} />}<span className="pill" style={{ position: img ? "absolute" : "relative", top: img ? 10 : 24, left: img ? 10 : undefined, background: img ? "rgba(13,33,37,.9)" : undefined }}>{label}</span>
      <div className="ml-ico"><button aria-label="Camera" title="Camera" onClick={() => say("CAMERA NOT IN GEN 1")}><Camera size={14} strokeWidth={SW} /></button><button aria-label="Capture screen" title="Capture screen" onClick={shot}><Monitor size={14} strokeWidth={SW} /></button></div></div></>;
}
function SatFeed() {
  const feed = useStore((s) => s.feed); const ref = useRef<HTMLDivElement>(null); useEffect(() => { ref.current?.scrollTo(0, 99999); }, [feed]);
  return <><div className="sec-label" style={{ top: 222 }}>SAT-LINK FEED</div>
    <div className="feed"><div className="fh"><span className="dotc" />GLOBAL DATA STREAM<span style={{ flex: 1 }} /><span style={{ color: "#3b6f4e" }}>{feed.length ? "LIVE" : "IDLE"}</span></div>
      <div className="fb" ref={ref}>{feed.length === 0 ? <div style={{ opacity: .5 }}>awaiting events…</div> : feed.slice(-14).map((f, i) => <div key={i}><b>{f.t}</b> {f.text}</div>)}</div></div></>;
}
function Headlines() {
  const settings = useStore((s) => s.settings); const [d, setD] = useState<any>(null); const [busy, setBusy] = useState(false); const [err, setErr] = useState<string | null>(null);
  const load = async (refresh = false) => { setBusy(true); setErr(null); try { setD(await get(`/v1/headlines${refresh ? "?refresh=true" : ""}`)); } catch (e) { setErr(errText(e)); } finally { setBusy(false); } };
  useEffect(() => { if (settings) load(); }, [!!settings]);
  return <><div className="hl-head">TODAY HEADLINES<span className="sp" /><button className="iconbtn" style={{ width: 22, height: 22 }} aria-label="Refresh headlines" onClick={() => load(true)}><RefreshCw size={11} strokeWidth={SW} className={busy ? "spin" : ""} /></button><button className="iconbtn" style={{ width: 22, height: 22 }} aria-label="Open Tavily settings" onClick={() => openSettingsLink("providers")}><Newspaper size={11} strokeWidth={SW} /></button><button className="iconbtn" style={{ width: 22, height: 22 }} aria-label="Search settings" onClick={() => openSettingsLink("providers")}><Settings2 size={11} strokeWidth={SW} /></button></div>
    <div className="hl-list">{d?.configured === false ? <div className="hl-note">Headlines need a Tavily API key. <button onClick={() => openSettingsLink("providers")}>Open Settings → Providers</button></div> : err ? <div className="hl-note" style={{ color: "#d9808a" }}>{err}</div> : d?.items?.length ? d.items.map((h: any, i: number) => <button key={i} className="hl-item" onClick={() => bridge()?.openExternal(h.url)}>{h.title}</button>) : [0, 1, 2, 3].map((i) => <div className="skel" key={i}><i /><i /><i /></div>)}</div></>;
}
export function LeftPanel() { return <div className="panel left"><MediaLink /><SatFeed /><Headlines /></div>; }

/* ---------------- NODES + WIRES ---------------- */
const NODES = [{ id: "memory", label: "Memory", icon: Brain, color: "#75b87d", tile: "#0c1f16", wire: "#63ab6c", y: 128 }, { id: "soul", label: "Soul", icon: Ghost, color: "#9398a1", tile: "#13181f", wire: "#b9bcc2", y: 208 }, { id: "skills", label: "Skills", icon: BookOpen, color: "#5e76b0", tile: "#0d1528", wire: "#6176c8", y: 288 }, { id: "settings", label: "Settings", icon: Cog, color: "#b04458", tile: "#1c0e15", wire: "#95444d", y: 368 }];
export function NodeGraph() {
  const active = useStore((s) => s.agent.state) !== "STOPPED";
  return <>
    <svg className="wires" viewBox="0 0 1920 1024" aria-hidden>
      <defs><filter id="gl"><feGaussianBlur stdDeviation="1.2" /></filter></defs>
      {NODES.map((n) => <path key={n.id} d={`M614 ${n.y} C 700 ${n.y}, 690 248, 762 248`} stroke={n.wire} strokeWidth="1.7" fill="none" opacity=".95" />)}
      <line x1="762" y1="248" x2="975" y2="248" stroke="#6176c8" strokeWidth="1.7" /><circle cx="762" cy="248" r="4.5" fill="#7d9ad8" filter="url(#gl)" /><circle cx="762" cy="248" r="2.6" fill="#a9c1f0" />
      {[0, 1, 2].map((i) => <circle key={i} r="2" fill="#c9d6f4" cx={830 + i * 95} cy="248">{active && <animate attributeName="cx" values={`${790 + i * 60};${975}`} dur="2.4s" begin={`${i * 0.8}s`} repeatCount="indefinite" />}</circle>)}
      <circle cx="996" cy="248" r="2.6" fill="#7d9ad8" />
    </svg>
    {NODES.map((n) => { const I = n.icon; return <button key={n.id} className="node" style={{ top: n.y - 30 }} onClick={() => go(n.id)} aria-label={`Open ${n.label}`}><span className="tile" style={{ background: n.tile, color: n.color }}><I size={17} strokeWidth={SW} /></span><span className="lbl">{n.label}</span><span className="cv" /></button>; })}</>;
}

/* ---------------- CORE ---------------- */
const LABEL: Record<AgentState, string> = { STOPPED: "SYSTEM STANDBY", STARTING: "STARTING", LISTENING: "LISTENING", READY: "READY · TEXT ONLY", THINKING: "THINKING", SPEAKING: "SPEAKING", EXECUTING: "EXECUTING", RECONNECTING: "RECONNECTING", DEGRADED: "DEGRADED", STOPPING: "STOPPING", ERROR: "ERROR" };
export function CoreCard() {
  const agent = useStore((s) => s.agent), svc = useStore((s) => s.service.state), reduced = useStore((s) => !!s.settings?.ui?.reducedMotion); const cv = useRef<HTMLCanvasElement>(null); const stRef = useRef<AgentState>(agent.state); stRef.current = agent.state; const redRef = useRef(reduced); redRef.current = reduced;
  useEffect(() => cv.current ? startOrb(cv.current, () => stRef.current, () => redRef.current) : undefined, []);
  const st = agent.state; const busy = st === "STARTING" || st === "STOPPING"; const running = !["STOPPED", "ERROR", "STOPPING", "STARTING"].includes(st); const down = svc !== "ready";
  const click = () => { if (busy || down) return; running ? stopAgent() : startAgent(); };
  const reason = st === "ERROR" ? agent.reason : st === "READY" || st === "DEGRADED" || st === "RECONNECTING" || st === "STARTING" ? agent.reason : null;
  return <div className="panel core">
    <canvas ref={cv} aria-label={`Orb, ${LABEL[st]}`} />
    <button className="state" onClick={() => go("status")} title="Open System Status (Ctrl+Shift+D)">• {LABEL[st]} •</button>
    {reason && <div className={"reason" + (st === "ERROR" ? " err" : "")} title={reason}>{reason}{st === "ERROR" && agent.error?.settings_link && <> · <button style={{ color: "var(--accent-mid)", textDecoration: "underline" }} onClick={() => openSettingsLink(agent.error.settings_link)}>Open settings</button></>}</div>}
    <button className={"startbtn" + (running ? " stop" : "")} disabled={busy || down} onClick={click} aria-label={running ? "Stop AI" : "Start AI"}>{st === "STARTING" ? "STARTING…" : st === "STOPPING" ? "STOPPING…" : running ? "STOP AI" : "START AI"}</button></div>;
}

/* ---------------- DOCK: Visual hub + sub agents ---------------- */
const KINDS = ["FLOWCHART", "MINDMAP", "SEQUENCE", "ER", "CLASS", "GANTT", "TIMELINE", "PIE"];
let mermaidP: Promise<any> | null = null; const mermaid = () => (mermaidP ??= import("mermaid").then((m) => { m.default.initialize({ startOnLoad: false, theme: "dark", securityLevel: "strict", themeVariables: { background: "#0a1117", primaryColor: "#13252a", primaryTextColor: "#cfe9eb", lineColor: "#84dddf", primaryBorderColor: "#31999d" } }); return m.default; }));
function cleanMermaidSource(raw: string): string {
  let s = String(raw || "").replace(/```(?:mermaid)?/gi, "").replace(/```/g, "").trim();
  s = s.replace(/\r/g, "");
  const lines = s.split("\n").map(x => x.trimEnd()).filter(x => x.trim());
  const first = lines.findIndex(x => !x.trim().startsWith("%%"));
  if (first >= 0) {
    const head = lines[first].trim().toLowerCase();
    if (/^(graph|flowchart)\b/.test(head)) lines[first] = "flowchart TD";
  }
  s = lines.join("\n");
  // Mermaid is particularly strict about punctuation inside unquoted node labels.
  // Quote square-bracket labels so text such as "Larva (Maggot)" cannot terminate a node early.
  s = s.replace(/\[([^\]\n]+)\]/g, (_m, label) => `["${String(label).replace(/"/g, "'").trim()}"]`);
  s = s.replace(/\s+--+>\s+/g, " --> ");
  s = s.replace(/[→➜⇒]/g, "-->");
  return s.trim();
}

function fallbackFlowchart(raw: string): string {
  const source = String(raw || "");
  const labels: string[] = [];
  const add = (x: string) => { const t = x.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim(); if (t && !labels.includes(t)) labels.push(t); };
  for (const m of source.matchAll(/\[([^\]\n]+)\]/g)) add(m[1]);
  if (!labels.length) for (const m of source.matchAll(/\(([^()\n]+)\)/g)) add(m[1]);
  if (!labels.length) {
    for (const line of source.split("\n").slice(1)) {
      const t = line.replace(/^[A-Za-z0-9_]+\s*/, "").replace(/[-=]+>/g, "").trim();
      if (t) add(t);
    }
  }
  const names = (labels.length ? labels : ["Start", "Process", "End"]).slice(0, 20);
  return "flowchart TD\n" + names.map((x, i) => `N${i}["${x.replace(/"/g, "'")}"]`).join("\n") + "\n" + names.slice(1).map((_x, i) => `N${i} --> N${i + 1}`).join("\n");
}

function Diagram({ v }: { v: any }) {
  const ref = useRef<HTMLDivElement>(null); const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    let dead = false;
    setErr(null);
    mermaid().then(async (m) => {
      const candidates = [cleanMermaidSource(v.mermaid), fallbackFlowchart(v.mermaid)];
      let last: any = null;
      for (const source of candidates) {
        try {
          const { svg } = await m.render("m" + Date.now(), source);
          if (!dead && ref.current) ref.current.innerHTML = svg;
          return;
        } catch (e: any) { last = e; }
      }
      if (!dead) setErr("The diagram could not be rendered after automatic repair: " + String(last?.message || last).split("\n")[0]);
    });
    return () => { dead = true; };
  }, [v.mermaid]);
  return err ? <div style={{ color: "#d9808a", padding: 20, font: "500 12px var(--sans)" }}>{err}</div> : <div ref={ref} style={{ width: "100%", display: "flex", justifyContent: "center" }} />;
}
function VisualHub() {
  const v = useStore((s) => s.visual); const [kind, setKind] = useState<string | null>(null); const [full, setFull] = useState(false);
  const pick = (k: string) => { setKind(k); store.set({ chatDraft: `Create a ${k.toLowerCase()} diagram of ` }); document.getElementById("chat-input")?.focus(); };
  return <div className="panel vhub">
    <div className="tag"><span className="chip"><span className="dot" />VISUAL HUB<span style={{ opacity: .5, fontWeight: 500, marginLeft: 4 }}>READY</span></span></div>
    <button className="iconbtn tr" style={{ border: "1px solid var(--line)" }} aria-label="Expand" onClick={() => v && setFull(true)} disabled={!v}><Maximize2 size={14} strokeWidth={SW} /></button>
    {v ? <div className="diagram">{v.title && <div className="chip dim" style={{ position: "absolute", left: 14, top: 10 }}>{v.title}</div>}<Diagram v={v} /></div> :
      <div className="hubc"><div className="hub-ico"><Layers size={22} strokeWidth={1.4} /></div><div className="hub-title">Visual Intelligence Hub</div><div className="hub-hint">Ask the AI to generate a diagram or image – it appears here instantly.</div>
        <div className="hub-chips">{KINDS.map((k) => <button key={k} className={kind === k ? "on" : ""} onClick={() => pick(k)}>{k}</button>)}</div><div className="hub-foot">SYSTEM READY — AWAITING DATA INPUT</div></div>}
    {v && <div style={{ position: "absolute", left: 18, bottom: 22 }} />}
    {full && v && <div className="modal" style={{ position: "fixed" }} onClick={() => setFull(false)}><div className="box" onClick={(e) => e.stopPropagation()}><Diagram v={v} /></div></div>}</div>;
}
function SubAgents() {
  const subs = useStore((s) => s.subagents); const [sel, setSel] = useState<string | null>(null);
  return <div className="panel subs"><div className="tag"><span className="chip"><span className="dot" />SUB AGENTS</span></div><span className="tr" style={{ width: 18, height: 18, border: "1px solid #232c33", borderRadius: 5, color: "#3b454b", display: "flex", alignItems: "center", justifyContent: "center", font: "500 9px var(--mono)" }}>{subs.length}</span>
    {subs.length === 0 ? <div className="hubc"><div className="hub-ico" style={{ opacity: .6 }}><Bot size={22} strokeWidth={1.4} /></div><div className="hub-title" style={{ fontSize: 12, color: "#4b5459" }}>STANDBY</div><div className="hub-hint" style={{ fontSize: 8.5, marginTop: 6 }}>No agents deployed</div></div> :
      <div className="subs-list">{subs.map((a) => <button key={a.id} className="sa" onClick={() => { setSel(a.id); store.set({ tab: "TASKS" }); }} style={{ borderColor: sel === a.id ? "var(--line-chip)" : undefined }}><b>{a.status}{a.progress ? ` · ${a.progress.completed}/${a.progress.total}` : ""}</b>{a.goal}</button>)}</div>}</div>;
}
export function Dock() { return <><div className="panel dock" /><VisualHub /><SubAgents /><div className="handle" /></>; }

/* ---------------- RIGHT PANEL ---------------- */
function Chats() {
  const { messages, sending, conv } = { messages: useStore((s) => s.messages), sending: useStore((s) => s.sending), conv: useStore((s) => s.conversationId) }; const ref = useRef<HTMLDivElement>(null); void conv;
  useEffect(() => { ref.current?.scrollTo(0, 999999); }, [messages, sending]);
  if (!messages.length) return <div className="empty"><div className="eic"><Bot size={22} strokeWidth={1.5} /></div><h3>System Ready</h3><p>Aapka personal AI assistant. Bataye main kaise madad kar sakta hoon?</p></div>;
  return <div ref={ref} style={{ height: "100%", overflow: "auto" }}>{messages.map((m) => <div key={m.id} className={"msg " + m.role}>{m.content || (m.streaming ? "…" : "")}{m.link && <small><button style={{ color: "var(--accent-mid)", textDecoration: "underline" }} onClick={() => openSettingsLink(m.link)}>Open Settings</button></small>}{m.tools?.length ? <small>tools: {m.tools.map((t) => t.tool).join(", ")}</small> : null}</div>)}{sending && <div className="msg assistant" style={{ color: "#5a6a70" }}>thinking…</div>}</div>;
}
function LogsTab() {
  const [q, setQ] = useState(""); const [rows, setRows] = useState<any[]>([]); const [err, setErr] = useState<string | null>(null);
  useEffect(() => { let on = true; const f = async () => { try { const r = await get(`/v1/logs?limit=200&q=${encodeURIComponent(q)}`); if (on) { setRows(r.logs); setErr(null); } } catch (e) { if (on) setErr(errText(e)); } }; f(); const t = setInterval(f, 3000); return () => { on = false; clearInterval(t); }; }, [q]);
  return <div><input className="smallin" placeholder="Filter logs (redacted)…" value={q} onChange={(e) => setQ(e.target.value.replace(/[^\w .:\-]/g, ""))} style={{ marginBottom: 10 }} />{err && <div className="hl-note">{err}</div>}{rows.map((r, i) => <div key={i} className="logline"><span className="lv">{(r.ts || "").slice(11, 19)}</span> <span className={"lv " + r.level}>{r.level}</span> {r.component} · {r.msg}</div>)}{!rows.length && !err && <div className="hl-note">No log entries yet.</div>}</div>;
}
function NotesTab() {
  const [notes, setNotes] = useState<any[]>([]); const [body, setBody] = useState(""); const load = async () => { try { setNotes((await get("/v1/notes")).notes); } catch (e) { toast(errText(e), true); } }; useEffect(() => { load(); }, []);
  const add = async () => { if (!body.trim()) return; try { await post("/v1/notes", { body }); setBody(""); load(); } catch (e) { toast(errText(e), true); } };
  return <div><textarea className="smallin" rows={3} placeholder="Write a note…" value={body} onChange={(e) => setBody(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && e.ctrlKey) add(); }} /><div style={{ margin: "8px 0 14px" }}><button className="mini" onClick={add}>Save note</button></div>
    {notes.map((n) => <div key={n.id} className="row-item"><div style={{ whiteSpace: "pre-wrap" }}>{n.body}</div><div className="meta">{String(n.updated_at).slice(0, 16).replace("T", " ")}<span style={{ flex: 1 }} /><button className="mini danger" onClick={async () => { await del(`/v1/notes/${n.id}`); load(); }}>Delete</button></div></div>)}{!notes.length && <div className="hl-note">No notes yet.</div>}</div>;
}
export function TasksView({ big = false }: { big?: boolean }) {
  const tasks = useStore((s) => s.tasks); const [open, setOpen] = useState<string | null>(null); const [det, setDet] = useState<any>(null); const [goal, setGoal] = useState("");
  const load = async (id: string) => { try { setDet(await get(`/v1/tasks/${id}`)); } catch {} }; useEffect(() => { if (open) { load(open); const t = setInterval(() => load(open), 1500); return () => clearInterval(t); } }, [open]);
  const act = async (id: string, a: string, q = "") => { try { await post(`/v1/tasks/${id}/${a}${q}`); refreshTasks(); if (open === id) load(id); } catch (e) { toast(errText(e), true); } };
  const submit = async () => { if (!goal.trim()) return; try { await post("/v1/tasks", { goal }); setGoal(""); refreshTasks(); } catch (e) { toast(errText(e), true); } };
  return <div><div style={{ display: "flex", gap: 8, marginBottom: 12 }}><input className="smallin" placeholder="New task goal…" value={goal} onChange={(e) => setGoal(e.target.value)} onKeyDown={(e) => e.key === "Enter" && submit()} /><button className="mini" style={{ height: 34 }} onClick={submit}>Add</button></div>
    {tasks.map((t) => <div key={t.id} className="row-item"><button style={{ textAlign: "left", width: "100%", color: "inherit" }} onClick={() => setOpen(open === t.id ? null : t.id)}>{t.goal}</button><div className="meta"><span className={"st " + t.status}>{t.status}</span>{t.progress && <span>{t.progress.completed}/{t.progress.total} steps · {t.progress.verified} verified</span>}{t.parent_task_id && <span>sub-agent</span>}</div>
      {t.error_summary && t.status !== "COMPLETED" && <div style={{ color: "#c9858d", marginTop: 6, fontSize: 11.5 }}>{t.error_summary}</div>}
      <div className="meta" style={{ gap: 6 }}>{["RUNNING", "QUEUED"].includes(t.status) && <button className="mini" onClick={() => act(t.id, "pause")}>Pause</button>}{["PAUSED", "INTERRUPTED"].includes(t.status) && <><button className="mini" onClick={() => act(t.id, "resume")}>Resume</button><button className="mini" onClick={() => act(t.id, "resume", "?redo_uncertain=true")}>Redo uncertain</button></>}{!["COMPLETED", "FAILED", "PARTIAL", "CANCELLED"].includes(t.status) && <button className="mini danger" onClick={() => act(t.id, "cancel")}>Cancel</button>}</div>
      {open === t.id && det && <div style={{ marginTop: 10 }}>{det.steps.map((s: any) => <div key={s.id} style={{ padding: "6px 0", borderTop: "1px solid #131d24" }}><span className={"st " + s.status}>{s.status}</span> <span style={{ fontSize: 12 }}>{s.title}</span> <span style={{ color: "#4d5a61", fontFamily: "var(--mono)", fontSize: 10 }}>{s.tool_id}</span>{s.verification?.detail && <div style={{ color: "#566067", fontSize: 11 }}>verify: {s.verification.detail}</div>}{s.output_summary && <div style={{ color: "#4a565c", fontSize: 10.5, fontFamily: "var(--mono)", maxHeight: big ? 120 : 54, overflow: "hidden" }}>{s.output_summary}</div>}</div>)}{(det.events || []).slice(0, big ? 30 : 8).map((e: any) => <div key={e.id} className="logline"><span className="lv">{e.created_at.slice(11, 19)}</span> {e.event_type}</div>)}</div>}</div>)}{!tasks.length && <div className="hl-note">No tasks yet. Ask STONIC to do something multi-step, or add one above.</div>}</div>;
}
function ConversationPopup({ onClose }: { onClose: () => void }) {
  const [rows, setRows] = useState<any[]>([]); useEffect(() => { get("/v1/conversations").then((r) => setRows(r.conversations)).catch(() => {}); }, []);
  return <div className="popup" style={{ right: 20, top: 52 }}><div className="ph">CONVERSATIONS</div>{rows.length ? rows.map((c) => <div key={c.id} style={{ display: "flex" }}><button onClick={() => { openConversation(c.id); onClose(); }}>{c.title || "Untitled"}</button><button style={{ width: 30 }} aria-label="Delete conversation" onClick={async () => { await del(`/v1/conversations/${c.id}`); setRows(rows.filter((x) => x.id !== c.id)); if (store.get().conversationId === c.id) newChat(); }}><Trash2 size={12} /></button></div>) : <div className="hl-note" style={{ padding: "6px 10px" }}>No saved conversations.</div>}</div>;
}
export function RightPanel() {
  const tab = useStore((s) => s.tab), draft = useStore((s) => s.chatDraft), sending = useStore((s) => s.sending), settings = useStore((s) => s.settings), subs = useStore((s) => s.subagents); const [hist, setHist] = useState(false); const [childOpen, setChildOpen] = useState(false);
  const auto = settings?.ui?.autoConnectOnSend ?? true; const TABS = ["CHATS", "LOGS", "NOTES", "TASKS"] as const;
  return <div className="panel right">
    <div className="tabs">{TABS.map((t) => <button key={t} className={"tab" + (tab === t ? " on" : "")} onClick={() => store.set({ tab: t })} onDoubleClick={() => t === "TASKS" ? go("tasks") : t === "LOGS" ? go("logs") : undefined} title={t === "TASKS" || t === "LOGS" ? "Double-click for full page" : undefined}>{t}</button>)}<span className="sp" /><button className="iconbtn" aria-label="New chat" onClick={() => { newChat(); store.set({ tab: "CHATS" }); }}><Plus size={15} strokeWidth={SW} /></button><button className="iconbtn" aria-label="Conversation history" onClick={() => setHist((h) => !h)}><History size={15} strokeWidth={SW} /></button></div>
    {hist && <ConversationPopup onClose={() => setHist(false)} />}
    <div className="body">{tab === "CHATS" ? <Chats /> : tab === "LOGS" ? <LogsTab /> : tab === "NOTES" ? <NotesTab /> : <TasksView />}</div>
    <div className="inputwrap"><input id="chat-input" placeholder="Type instruction..." value={draft} disabled={sending} onChange={(e) => store.set({ chatDraft: e.target.value })} onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); store.set({ tab: "CHATS" }); sendChat(draft); } }} /><button className="send" aria-label="Send" onClick={() => { store.set({ tab: "CHATS" }); sendChat(draft); }}><ArrowUp size={16} strokeWidth={2} /></button></div>
    <div className="foot"><div className="row"><div className="agentsel"><span className="av">Q</span><span>Main Assistant</span></div><button className={"autoc" + (auto ? "" : " off")} aria-pressed={auto} onClick={() => saveSettings({ ui: { autoConnectOnSend: !auto } })} title="When on, sending a message starts the AI if it is stopped"><Link2 size={10} strokeWidth={2} />Auto-connect on send</button></div>
      <div style={{ position: "relative" }}><button className="childchip" onClick={() => setChildOpen((o) => !o)}>CHILD AGENT: {subs.length ? subs.length : ""}</button>{childOpen && <div className="popup" style={{ left: 0, bottom: 34 }}><div className="ph">ACTIVE CHILD AGENTS</div>{subs.length ? subs.map((a) => <button key={a.id} onClick={() => { store.set({ tab: "TASKS" }); setChildOpen(false); }}>{a.status} · {a.goal.slice(0, 40)}</button>) : <div className="hl-note" style={{ padding: "6px 10px" }}>No child agents deployed.</div>}</div>}</div></div></div>;
}
void loadVisual; void put;
