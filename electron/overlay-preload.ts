import { contextBridge, ipcRenderer } from "electron";
contextBridge.exposeInMainWorld("overlay", { onUpdate: (cb: (i: any) => void) => ipcRenderer.on("overlay", (_e, i) => cb(i)) });
