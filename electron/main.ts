import { app, BrowserWindow, ipcMain, shell, session, screen, globalShortcut, Menu, dialog } from "electron";
import { ChildProcess, spawn } from "node:child_process";
import * as crypto from "node:crypto";
import * as fs from "node:fs";
import * as net from "node:net";
import * as path from "node:path";
import WebSocket from "ws";

// ---- data root: %LOCALAPPDATA%\Stonic AI (never a hardcoded user name) ----
function dataRoot(): string {
  if (process.env.STONIC_DATA_ROOT) return process.env.STONIC_DATA_ROOT;
  if (process.platform === "win32") return path.join(process.env.LOCALAPPDATA || path.join(app.getPath("home"), "AppData", "Local"), "Stonic AI");
  return path.join(process.env.XDG_DATA_HOME || path.join(app.getPath("home"), ".local", "share"), "Stonic AI");
}
const ROOT = dataRoot();
fs.mkdirSync(ROOT, { recursive: true });
app.setPath("userData", path.join(ROOT, "electron"));
app.setPath("sessionData", path.join(ROOT, "electron", "session"));

if (!app.requestSingleInstanceLock()) { app.quit(); process.exit(0); }

const TOKEN = crypto.randomBytes(32).toString("hex"); // per-launch secret; only this process knows it (never sent to the renderer)
let PORT = 0, child: ChildProcess | null = null, win: BrowserWindow | null = null, ws: WebSocket | null = null;
let serviceState: "starting" | "ready" | "crashed" | "stopped" = "starting"; let shuttingDown = false, restarts = 0, lastSettings: any = null;
let shortcut = "";

const freePort = () => new Promise<number>((res, rej) => { const s = net.createServer(); s.listen(0, "127.0.0.1", () => { const p = (s.address() as net.AddressInfo).port; s.close(() => res(p)); }); s.on("error", rej); });
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const send = (ch: string, payload: unknown) => { if (win && !win.isDestroyed()) win.webContents.send(ch, payload); };
const setService = (s: typeof serviceState, detail?: string) => { serviceState = s; send("service", { state: s, detail: detail || null, port: PORT ? undefined : null }); };

async function api(method: string, p: string, body?: unknown, timeoutMs = 120000): Promise<{ status: number; data: any }> {
  const ctl = new AbortController(); const t = setTimeout(() => ctl.abort(), timeoutMs);
  try {
    const r = await fetch(`http://127.0.0.1:${PORT}${p}`, { method, headers: { "X-Stonic-Token": TOKEN, "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body), signal: ctl.signal });
    const text = await r.text(); let data: any = null; try { data = text ? JSON.parse(text) : null; } catch { data = { raw: text.slice(0, 500) }; }
    return { status: r.status, data };
  } catch (e: any) { return { status: 0, data: { error: { code: "SERVICE_UNREACHABLE", message: e?.name === "AbortError" ? "The local agent service timed out." : "The local agent service is not reachable." } } }; }
  finally { clearTimeout(t); }
}

// ---- Python agent service (managed child process, loopback only) ----
function agentCommand(): { cmd: string; args: string[]; cwd?: string } {
  if (app.isPackaged) { const exe = path.join(process.resourcesPath, "agent", process.platform === "win32" ? "stonic-agent.exe" : "stonic-agent"); return { cmd: exe, args: [] }; }
  const py = process.env.STONIC_PYTHON || (process.platform === "win32" ? "python" : "python3");
  return { cmd: py, args: ["-m", "stonic_agent"], cwd: path.join(__dirname, "..", "backend") };
}
async function startService(): Promise<void> {
  setService("starting"); PORT = await freePort(); const { cmd, args, cwd } = agentCommand();
  child = spawn(cmd, args, { cwd, env: { ...process.env, STONIC_TOKEN: TOKEN, STONIC_PORT: String(PORT), STONIC_DATA_ROOT: ROOT, PYTHONUNBUFFERED: "1", PYTHONIOENCODING: "utf-8" }, stdio: ["ignore", "pipe", "pipe"], windowsHide: true });
  const log = (d: Buffer) => { try { fs.appendFileSync(path.join(ROOT, "logs", "agent-stdio.log"), d); } catch {} };
  fs.mkdirSync(path.join(ROOT, "logs"), { recursive: true }); child.stdout?.on("data", log); child.stderr?.on("data", log);
  child.on("exit", (code) => { child = null; closeWs(); if (shuttingDown) return; hideOverlays(); setService("crashed", `Agent service exited (code ${code}).`); if (restarts < 3) { restarts++; setTimeout(() => startService().catch(() => {}), 1500 * restarts); } });
  for (let i = 0; i < 120; i++) { // wait for /health
    if (!child) return; try { const r = await fetch(`http://127.0.0.1:${PORT}/health`, { headers: { "X-Stonic-Token": TOKEN } }); if (r.ok) { restarts = 0; setService("ready"); connectWs(); refreshSettings(); return; } } catch {} await sleep(250);
  }
  setService("crashed", "The agent service did not become healthy in 30 s. See logs/agent-stdio.log.");
}
function closeWs() { try { ws?.removeAllListeners(); ws?.close(); } catch {} ws = null; }
function connectWs() {
  closeWs(); const sock = new WebSocket(`ws://127.0.0.1:${PORT}/v1/events`, { headers: { "x-stonic-token": TOKEN } }); ws = sock; let alive = Date.now();
  sock.on("message", (d) => { alive = Date.now(); let ev: any; try { ev = JSON.parse(d.toString()); } catch { return; } send("event", ev); handleEvent(ev); });
  sock.on("close", () => { if (shuttingDown || ws !== sock) return; setTimeout(() => { if (serviceState === "ready" && child) connectWs(); }, 1000); });
  sock.on("error", () => {});
  const hb = setInterval(() => { if (ws !== sock) return clearInterval(hb); if (Date.now() - alive > 35000) { try { sock.terminate(); } catch {} } }, 5000); // heartbeat watchdog
}

// ---- reacting to authoritative events: overlays, shortcut, login item ----
function handleEvent(ev: any) {
  if (ev.type === "hello") { handleState(ev.state?.state); return; }
  const p = ev.payload || {}, tid = ev.task_id || "";
  switch (ev.type) {
    case "agent.state_changed": handleState(p.to); break;
    case "settings.changed": refreshSettings(); break;
    case "task.created": case "task.queued": case "task.started": ov.tasks.add(tid); if (p.goal) ov.summary = String(p.goal); applyOverlays(); break;
    case "task.step_started": ov.tasks.add(tid); if (p.title) ov.summary = String(p.title); applyOverlays(); break;
    case "task.progress": if (p.current_op) ov.summary = String(p.current_op); if (typeof p.total === "number" && p.total > 0) ov.progress = (p.done || 0) / p.total; applyOverlays(); break;
    case "task.completed": case "task.failed": case "task.cancelled": ov.tasks.delete(tid); ov.control.delete(tid); if (!ov.tasks.size) ov.progress = null; applyOverlays(); break;
    case "computer.control": if (p.active) ov.control.add(tid || "_"); else { ov.control.delete(tid); ov.control.delete("_"); } applyOverlays(); break;
    case "computer.action_started": if (p.x != null && p.y != null) cursorRipple(p.x, p.y); break;
  }
}
function handleState(s?: string) { if (s === "STOPPED" || s === "STOPPING" || s === "ERROR") { ov.tasks.clear(); ov.control.clear(); ov.progress = null; hideOverlays(); } }
async function refreshSettings() {
  const r = await api("GET", "/v1/settings", undefined, 8000); if (r.status !== 200) return; lastSettings = r.data.settings;
  const sc = lastSettings.computerUse.emergencyStopShortcut; if (sc !== shortcut) { if (shortcut) globalShortcut.unregister(shortcut); shortcut = ""; try { if (sc && globalShortcut.register(sc, emergencyStop)) shortcut = sc; } catch {} send("shortcut", { accelerator: shortcut || null, requested: sc }); }
  if (app.isPackaged) app.setLoginItemSettings({ openAtLogin: !!lastSettings.startup.launchAtLogin });
}
function emergencyStop() { hideOverlays(); api("POST", "/v1/agent/stop", undefined, 5000); send("emergency-stop", {}); }

// ---- overlays: Stonic AI activity pill + screen outline + click ripple. Driven only by real task / computer-control events. ----
const ov = { tasks: new Set<string>(), control: new Set<string>(), summary: "", progress: null as number | null };
let pill: BrowserWindow | null = null, outline: BrowserWindow | null = null;
const targetDisplay = () => screen.getAllDisplays()[lastSettings?.computerUse?.monitorIndex ?? 0] ?? screen.getPrimaryDisplay();
function makeOverlay(kind: "pill" | "outline"): BrowserWindow {
  const d = targetDisplay(), wa = d.workArea;
  const base = { frame: false, transparent: true, resizable: false, movable: false, skipTaskbar: true, focusable: false, show: false, hasShadow: false, alwaysOnTop: true,
    webPreferences: { preload: path.join(__dirname, "overlay-preload.js"), contextIsolation: true, nodeIntegration: false, sandbox: true } };
  const w = new BrowserWindow(kind === "pill" ? { ...base, width: 360, height: 96, x: wa.x + Math.round(wa.width / 2) - 180, y: wa.y + 10 } : { ...base, ...d.bounds });
  w.setAlwaysOnTop(true, "screen-saver"); w.setVisibleOnAllWorkspaces(true); w.setIgnoreMouseEvents(true, { forward: false });
  w.loadFile(path.join(__dirname, "overlay.html"), { query: { kind } }); w.on("closed", () => { if (kind === "pill") pill = null; else outline = null; });
  return w;
}
function applyOverlays() {
  const c = lastSettings?.computerUse; const on = !!c?.overlaysEnabled;
  const showPill = on && !!c.activityPillEnabled && ov.tasks.size > 0;
  const showOutline = on && ov.control.size > 0 && (!!c.screenOutlineEnabled || !!c.customCursorEnabled);
  if (showPill) { if (!pill || pill.isDestroyed()) pill = makeOverlay("pill"); pill.showInactive(); pill.webContents.send("overlay", { summary: ov.summary || "Working…", progress: ov.progress }); } else pill?.hide();
  if (showOutline) { if (!outline || outline.isDestroyed()) outline = makeOverlay("outline"); outline.setBounds(targetDisplay().bounds); outline.showInactive(); outline.webContents.send("overlay", { border: !!c.screenOutlineEnabled }); } else outline?.hide();
}
function cursorRipple(x: number, y: number) {
  const c = lastSettings?.computerUse; if (!c?.overlaysEnabled || !c.customCursorEnabled || !outline || outline.isDestroyed() || !outline.isVisible()) return;
  let pt = { x, y }; if (process.platform === "win32") pt = screen.screenToDipPoint(pt); // the agent reports physical pixels
  const b = outline.getBounds(); outline.webContents.send("overlay", { cursor: { x: pt.x - b.x, y: pt.y - b.y } });
}
function hideOverlays() { try { pill?.hide(); outline?.hide(); } catch {} }

// ---- window ----
function createWindow() {
  const wa = screen.getPrimaryDisplay().workAreaSize; const ratio = 1920 / 1024; let w = Math.min(wa.width, 1600); let h = Math.round(w / ratio); if (h > wa.height) { h = wa.height; w = Math.round(h * ratio); }
  win = new BrowserWindow({ width: w, height: h, minWidth: 1280, minHeight: 720, frame: false, backgroundColor: "#08090d", title: "Stonic AI", show: false, autoHideMenuBar: true,
    webPreferences: { preload: path.join(__dirname, "preload.js"), contextIsolation: true, nodeIntegration: false, sandbox: true, webSecurity: true, spellcheck: false, devTools: !app.isPackaged } });
  win.once("ready-to-show", () => win?.show()); Menu.setApplicationMenu(null);
  win.webContents.setWindowOpenHandler(() => ({ action: "deny" })); win.webContents.on("will-navigate", (e) => e.preventDefault());
  win.on("maximize", () => send("win-state", { maximized: true })); win.on("unmaximize", () => send("win-state", { maximized: false }));
  win.loadFile(path.join(__dirname, "..", "dist", "index.html")); win.webContents.on("did-finish-load", () => send("service", { state: serviceState, detail: null }));
}

// ---- IPC: narrow, validated ----
const PATH_RE = /^\/v1\/[A-Za-z0-9_\-\/\.]*(\?[A-Za-z0-9_\-=&.%+]*)?$/; const METHODS = new Set(["GET", "POST", "PUT", "PATCH", "DELETE"]);
ipcMain.handle("api", async (e, req: any) => {
  if (e.sender !== win?.webContents) return { status: 0, data: { error: { code: "DENIED", message: "bad sender" } } };
  if (!req || typeof req.path !== "string" || !PATH_RE.test(req.path) || req.path.includes("..") || !METHODS.has(req.method)) return { status: 0, data: { error: { code: "VALIDATION_FAILED", message: "Rejected IPC request" } } };
  if (req.body !== undefined && JSON.stringify(req.body).length > 2_000_000) return { status: 0, data: { error: { code: "VALIDATION_FAILED", message: "Payload too large" } } };
  return api(req.method, req.path, req.body, req.path === "/v1/chat" ? 600000 : 120000);
});
ipcMain.handle("win", (e, action: string) => { if (e.sender !== win?.webContents || !win) return null; if (action === "minimize") win.minimize(); else if (action === "maximize") win.isMaximized() ? win.unmaximize() : win.maximize(); else if (action === "close") win.close(); return win.isMaximized(); });
ipcMain.handle("open-data-folder", async (e) => { if (e.sender !== win?.webContents) return ""; return shell.openPath(ROOT); });
ipcMain.handle("open-external", async (e, url: string) => { if (e.sender !== win?.webContents || typeof url !== "string" || !/^https?:\/\//i.test(url) || url.length > 2000) return false; await shell.openExternal(url); return true; });
ipcMain.handle("save-json", async (e, name: string, data: unknown) => { if (e.sender !== win?.webContents || !win) return null; const r = await dialog.showSaveDialog(win, { defaultPath: String(name).replace(/[^\w.\-]/g, "_"), filters: [{ name: "JSON", extensions: ["json"] }] }); if (r.canceled || !r.filePath) return null; fs.writeFileSync(r.filePath, JSON.stringify(data, null, 2)); return r.filePath; });
ipcMain.handle("info", (e) => e.sender === win?.webContents ? { version: app.getVersion(), electron: process.versions.electron, node: process.versions.node, chrome: process.versions.chrome, dataRoot: ROOT, packaged: app.isPackaged, service: serviceState, platform: process.platform } : null);
ipcMain.handle("service-restart", async (e) => { if (e.sender !== win?.webContents) return; restarts = 0; try { child?.kill(); } catch {} await sleep(300); if (!child) startService(); });

app.on("second-instance", () => { if (win) { if (win.isMinimized()) win.restore(); win.focus(); } });
app.whenReady().then(async () => {
  session.defaultSession.setPermissionRequestHandler((_w, _p, cb) => cb(false)); // the renderer never needs mic/camera/etc.; audio is captured by the agent service
  session.defaultSession.webRequest.onHeadersReceived((d, cb) => cb({ responseHeaders: { ...d.responseHeaders, "Content-Security-Policy": ["default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'none'; object-src 'none'"] } }));
  createWindow(); startService().catch((e) => setService("crashed", String(e?.message || e)));
});
let quitting = false;
app.on("before-quit", async (e) => {
  if (quitting) return; e.preventDefault(); quitting = true; shuttingDown = true; globalShortcut.unregisterAll(); hideOverlays();
  try { if (serviceState === "ready") await api("POST", "/v1/agent/stop", undefined, 4000); } catch {}
  await sleep(600); closeWs(); try { child?.kill(); } catch {} setTimeout(() => { try { child?.kill("SIGKILL"); } catch {} app.exit(0); }, 1500);
});
app.on("window-all-closed", () => app.quit());
