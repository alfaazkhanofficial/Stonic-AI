import type { AgentState } from "./store";
import { signal } from "./store";
const N = 720;
interface Look { rgb: [number, number, number]; speed: number; react: number; pulse: number; alpha: number; colour: boolean }
export const LOOKS: Record<AgentState, Look> = {
  STOPPED: { rgb: [110, 118, 125], speed: 0, react: 0, pulse: 0, alpha: .4, colour: false },
  STARTING: { rgb: [116, 215, 221], speed: .25, react: 0, pulse: .5, alpha: .75, colour: true },
  READY: { rgb: [132, 221, 223], speed: .1, react: 0, pulse: .15, alpha: .7, colour: true },
  LISTENING: { rgb: [132, 221, 223], speed: .18, react: 1, pulse: 0, alpha: .9, colour: true },
  THINKING: { rgb: [132, 221, 223], speed: .9, react: 0, pulse: .25, alpha: .95, colour: true },
  SPEAKING: { rgb: [246, 252, 255], speed: .3, react: 1, pulse: 0, alpha: .95, colour: true },
  EXECUTING: { rgb: [97, 118, 200], speed: .55, react: 0, pulse: .3, alpha: .95, colour: true },
  RECONNECTING: { rgb: [116, 215, 221], speed: .12, react: 0, pulse: .8, alpha: .6, colour: true },
  DEGRADED: { rgb: [49, 153, 157], speed: .1, react: .6, pulse: 0, alpha: .7, colour: true },
  STOPPING: { rgb: [110, 118, 125], speed: 0, react: 0, pulse: 0, alpha: .55, colour: false },
  ERROR: { rgb: [149, 68, 77], speed: 0, react: 0, pulse: 0, alpha: .75, colour: true },
};
const pts: { x: number; y: number; z: number; s: number }[] = []; const g = Math.PI * (3 - Math.sqrt(5));
for (let i = 0; i < N; i++) { const y = 1 - (i / (N - 1)) * 2, r = Math.sqrt(1 - y * y), t = g * i; pts.push({ x: Math.cos(t) * r, y, z: Math.sin(t) * r, s: 0.5 + ((i * 9301 + 49297) % 233280) / 233280 }); }

/** Draws the particle sphere. STOPPED/STOPPING draw one static frame and never schedule another (no animation, no audio response). */
export function startOrb(canvas: HTMLCanvasElement, getState: () => AgentState, reduced: () => boolean) {
  const ctx = canvas.getContext("2d")!; const dpr = Math.min(2, window.devicePixelRatio || 1); const W = 200;
  canvas.width = W * dpr; canvas.height = W * dpr; let angle = 0.6, last = performance.now(), raf = 0, lastKey = "", disposed = false;
  const draw = (t: number, look: Look, level: number) => {
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, W, W);
    const R = 93 * (1 + 0.04 * level + (look.pulse ? Math.sin(t / 420) * 0.012 * look.pulse * 4 : 0)); const ca = Math.cos(angle), sa = Math.sin(angle); const [r, g2, b] = look.rgb;
    for (const p of pts) {
      const x = p.x * ca + p.z * sa, z = -p.x * sa + p.z * ca, d = (z + 1) / 2; const jit = 1 + level * 0.06 * Math.sin(t / 90 + p.s * 20);
      const a = look.alpha * (0.08 + 0.92 * d) * (look.colour ? 1 : 0.85); const sz = (0.45 + d * 0.9) * p.s * 1.15;
      ctx.fillStyle = `rgba(${r},${g2},${b},${Math.min(1, a).toFixed(3)})`; ctx.beginPath(); ctx.arc(100 + x * R * jit, 100 + p.y * R * jit, sz, 0, 6.2832); ctx.fill();
    }
  };
  const frame = (t: number) => {
    if (disposed) return; const st = getState(), look = LOOKS[st]; const animated = !reduced() && (look.speed > 0 || look.react > 0 || look.pulse > 0);
    const lvl = look.react ? (performance.now() - signal.at < 400 ? signal.level : 0) * look.react : 0; const dt = (t - last) / 1000; last = t;
    if (animated) angle += dt * look.speed * (1 + lvl * 2);
    const key = st + "|" + reduced(); if (animated || key !== lastKey) { draw(t, look, lvl); lastKey = key; }
    raf = requestAnimationFrame(frame);  // light polling loop; paints only when something changes (stopped = a single static paint)
  };
  raf = requestAnimationFrame(frame); return () => { disposed = true; cancelAnimationFrame(raf); };
}
