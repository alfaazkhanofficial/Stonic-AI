// Stonic AI overlay windows: activity pill + screen outline + click ripple. Click-through is enforced by the Electron main process.
const kind = new URLSearchParams(location.search).get("kind");
const root = document.getElementById("root")!;
const css = document.createElement("style");
css.textContent = `
:root{color-scheme:dark;font-family:'Segoe UI',system-ui,sans-serif}
.pill{margin:6px;padding:10px 14px;border-radius:16px;background:rgba(10,18,24,.72);backdrop-filter:blur(14px);border:1px solid rgba(56,214,224,.28);box-shadow:0 0 18px rgba(56,214,224,.18),inset 0 0 0 1px rgba(255,255,255,.04);color:#cfeff2}
.pill .t{font:600 12px 'Cascadia Mono',Consolas,monospace;letter-spacing:.08em;color:#38d6e0;text-transform:uppercase;display:flex;justify-content:space-between}
.pill .s{font-size:12px;margin-top:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.bar{height:4px;border-radius:2px;background:rgba(255,255,255,.08);margin-top:8px;overflow:hidden}
.bar i{display:block;height:100%;background:#38d6e0;border-radius:2px;transition:width .3s}
.bar.ind i{width:35%;animation:ind 1.4s infinite ease-in-out}
@keyframes ind{0%{margin-left:-35%}100%{margin-left:100%}}
.outline{position:fixed;inset:0;border:2px solid rgba(56,214,224,.75);box-shadow:inset 0 0 28px rgba(56,214,224,.35),0 0 18px rgba(56,214,224,.5);border-radius:6px;pointer-events:none}
.outline.off{border-color:transparent;box-shadow:none}
.dot{position:fixed;width:26px;height:26px;margin:-13px 0 0 -13px;border-radius:50%;border:2px solid #38d6e0;box-shadow:0 0 14px #38d6e0;pointer-events:none;animation:rip .7s ease-out forwards}
@keyframes rip{from{transform:scale(.4);opacity:1}to{transform:scale(1.8);opacity:0}}
@media (prefers-reduced-motion:reduce){.bar.ind i,.dot{animation:none}}
`;
document.head.appendChild(css);
const bridge = (window as any).overlay;
if (kind === "pill") root.innerHTML = `<div class="pill"><div class="t"><span>STONIC</span><span id="pc"></span></div><div class="s" id="ps">Idle</div><div class="bar ind" id="pb"><i></i></div></div>`;
else root.innerHTML = `<div class="outline" id="ol"></div>`;
bridge.onUpdate((u: any) => {
  if (kind === "pill") {
    (document.getElementById("ps") as HTMLElement).textContent = u.summary || "Working…";
    const pb = document.getElementById("pb") as HTMLElement, pc = document.getElementById("pc") as HTMLElement;
    if (typeof u.progress === "number") { pb.className = "bar"; pb.innerHTML = `<i style="width:${Math.round(u.progress * 100)}%"></i>`; pc.textContent = Math.round(u.progress * 100) + "%"; }
    else { pb.className = "bar ind"; pb.innerHTML = "<i></i>"; pc.textContent = ""; }
  } else {
    if (typeof u.border === "boolean") (document.getElementById("ol") as HTMLElement).classList.toggle("off", !u.border);
    if (u.cursor) { const d = document.createElement("div"); d.className = "dot"; d.style.left = u.cursor.x + "px"; d.style.top = u.cursor.y + "px"; document.body.appendChild(d); setTimeout(() => d.remove(), 800); }
  }
});
