export interface StonicBridge {
  api(method: string, path: string, body?: unknown): Promise<{ status: number; data: any }>;
  onEvent(cb: (e: any) => void): () => void; onService(cb: (s: any) => void): () => void; onWinState(cb: (s: any) => void): () => void;
  onEmergencyStop(cb: () => void): () => void; onShortcut(cb: (s: any) => void): () => void;
  win(a: "minimize" | "maximize" | "close"): Promise<boolean | null>; openDataFolder(): Promise<string>; openExternal(u: string): Promise<boolean>; saveJson(n: string, d: unknown): Promise<string | null>;
  info(): Promise<any>; restartService(): Promise<void>;
}
declare global { interface Window { stonic?: StonicBridge } }
export class ApiError extends Error { code: string; hint?: string; settingsLink?: string; status: number;
  constructor(status: number, e: any) { super(e?.message || `Request failed (${status})`); this.code = e?.code || "ERROR"; this.hint = e?.hint || undefined; this.settingsLink = e?.settings_link || undefined; this.status = status; } }
export const bridge = (): StonicBridge | undefined => window.stonic;
export async function call<T = any>(method: string, path: string, body?: unknown): Promise<T> {
  const b = bridge(); if (!b) throw new ApiError(0, { code: "NO_BRIDGE", message: "Not running inside the Stonic desktop shell, so the local agent service is unreachable." });
  const r = await b.api(method, path, body);
  if (r.status >= 200 && r.status < 300) return r.data as T;
  const d = r.data; const err = d?.error || (typeof d?.detail === "string" ? { message: d.detail } : Array.isArray(d?.detail) ? { message: d.detail.map((x: any) => x.msg).join("; ") } : null);
  throw new ApiError(r.status, err);
}
export const get = <T = any>(p: string) => call<T>("GET", p); export const post = <T = any>(p: string, b?: unknown) => call<T>("POST", p, b ?? {});
export const put = <T = any>(p: string, b?: unknown) => call<T>("PUT", p, b ?? {}); export const del = <T = any>(p: string) => call<T>("DELETE", p);

export const patch = <T = any>(p: string, b?: unknown) => call<T>("PATCH", p, b ?? {});
