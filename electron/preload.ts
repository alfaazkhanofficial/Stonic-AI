import { contextBridge, ipcRenderer } from "electron";
type Unsub = () => void;
const on = (ch: string, cb: (p: any) => void): Unsub => { const h = (_: unknown, p: any) => cb(p); ipcRenderer.on(ch, h); return () => ipcRenderer.removeListener(ch, h); };
contextBridge.exposeInMainWorld("stonic", {
  api: (method: string, path: string, body?: unknown) => ipcRenderer.invoke("api", { method, path, body }),
  onEvent: (cb: (e: any) => void) => on("event", cb), onService: (cb: (s: any) => void) => on("service", cb), onWinState: (cb: (s: any) => void) => on("win-state", cb),
  onEmergencyStop: (cb: () => void) => on("emergency-stop", cb), onShortcut: (cb: (s: any) => void) => on("shortcut", cb),
  win: (action: "minimize" | "maximize" | "close") => ipcRenderer.invoke("win", action), openDataFolder: () => ipcRenderer.invoke("open-data-folder"),
  openExternal: (url: string) => ipcRenderer.invoke("open-external", url), saveJson: (name: string, data: unknown) => ipcRenderer.invoke("save-json", name, data),
  info: () => ipcRenderer.invoke("info"), restartService: () => ipcRenderer.invoke("service-restart"),
});
