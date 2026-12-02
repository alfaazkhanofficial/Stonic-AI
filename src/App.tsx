import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Minus, Square, X, Copy as Restore, Bot } from "lucide-react";
import { bridge } from "./lib/api"; import { answerConfirm, go, initBridge, store, toast, useStore } from "./lib/store";
import { LeftPanel, NodeGraph, CoreCard, Dock, RightPanel } from "./components/dashboard";
import { MemoryPage, SkillsPage, SoulPage, StatusPage, TasksPage, LogsPage } from "./pages/pages"; import { SettingsPage } from "./pages/settings";

const W = 1920, H = 1024;
function TitleBar() {
  const [max, setMax] = useState(false); useEffect(() => bridge()?.onWinState((s) => setMax(s.maximized)), []);
  return <div className="titlebar" onDoubleClick={() => bridge()?.win("maximize")}>
    <div className="ttl"><Bot size={15} strokeWidth={1.75} /><span>Stonic AI</span></div>
    <div className="wbtns"><button aria-label="Minimize" onClick={() => bridge()?.win("minimize")}><Minus size={15} /></button><button aria-label="Maximize" onClick={() => bridge()?.win("maximize")}>{max ? <Restore size={12} /> : <Square size={12} />}</button><button className="x" aria-label="Close" onClick={() => bridge()?.win("close")}><X size={16} /></button></div></div>;
}
function Banner() {
  const svc = useStore((s) => s.service);
  if (svc.state === "ready" || svc.state === "starting") return null;
  return <div className="banner" role="alert"><span>{svc.state === "crashed" ? `Local agent service is down: ${svc.detail || "unknown error"}` : svc.detail || "Local agent service unavailable."}</span>{svc.state === "crashed" && <button className="mini" onClick={() => bridge()?.restartService()}>Restart service</button>}</div>;
}
export function App() {
  const route = useStore((s) => s.route), toastS = useStore((s) => s.toast); const vp = useRef<HTMLDivElement>(null); const [scale, setScale] = useState(1); const [off, setOff] = useState({ x: 0, y: 0 });
  useEffect(() => { initBridge(); }, []);
  useLayoutEffect(() => { const fit = () => { const w = window.innerWidth, h = window.innerHeight, s = Math.min(w / W, h / H); setScale(s); setOff({ x: (w - W * s) / 2, y: (h - H * s) / 2 }); }; fit(); window.addEventListener("resize", fit); return () => window.removeEventListener("resize", fit); }, []);
  useEffect(() => { const k = (e: KeyboardEvent) => { if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === "d") { e.preventDefault(); go("status"); } else if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === "t") { e.preventDefault(); go("tasks"); } else if (e.ctrlKey && e.key === ",") { e.preventDefault(); go("settings"); } else if (e.key === "Escape" && store.get().route !== "home") go("home"); }; window.addEventListener("keydown", k); return () => window.removeEventListener("keydown", k); }, []);
  const page = route === "memory" ? <MemoryPage /> : route === "skills" ? <SkillsPage /> : route === "soul" ? <SoulPage /> : route === "settings" ? <SettingsPage /> : route === "status" ? <StatusPage /> : route === "tasks" ? <TasksPage /> : route === "logs" ? <LogsPage /> : null;
  return <div className="viewport" ref={vp}><div className="stage" style={{ transform: `translate(${off.x}px,${off.y}px) scale(${scale})` }}>
    <TitleBar />
    {page ?? <><LeftPanel /><NodeGraph /><CoreCard /><Dock /><RightPanel /></>}
    {page}
    <Banner />{useStore((s) => s.confirm) && <div className="banner" role="alertdialog" aria-label="Confirm action" style={{ top: 70, zIndex: 50, display: "flex", gap: 14, alignItems: "center" }}><span>{store.get().confirm?.question}</span><button className="mini" onClick={() => answerConfirm(true)}>Allow</button><button className="mini danger" onClick={() => answerConfirm(false)}>Deny</button></div>}{toastS && <div className={"toast" + (toastS.err ? " err" : "")} role="status">{toastS.text}</div>}
  </div></div>;
}
void toast;
