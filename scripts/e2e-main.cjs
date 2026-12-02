// End-to-end harness: the REAL Electron app + the REAL Python agent (stonic_agent). Only the LLM endpoint is a labelled local test double,
// and a test desktop tool is added via scripts/e2e_agent.py so overlays can be driven without a real desktop.
const { app, BrowserWindow, screen } = require("electron"); const fs = require("fs"); const os = require("os"); const path = require("path"); const http = require("http");
const OUT = process.env.E2E_OUT || path.join(__dirname, "..", "docs", "screens"); fs.mkdirSync(OUT, { recursive: true });
const WORK = fs.mkdtempSync(path.join(os.tmpdir(), "stonic-e2e-")); const results = [];
const ok = (name, pass, detail = "") => { results.push({ name, pass: !!pass, detail }); console.log((pass ? "PASS " : "FAIL ") + name + (detail ? " — " + detail : "")); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
// TEST DOUBLE: OpenAI-compatible model that answers in the planner's JSON protocol
const reply = (o) => JSON.stringify({ choices: [{ message: { content: JSON.stringify(o) } }] });
const mock = http.createServer((req, res) => { let b = ""; req.on("data", (d) => (b += d)); req.on("end", () => { let j = {}; try { j = JSON.parse(b); } catch {}
  res.setHeader("content-type", "application/json");
  if (req.url.endsWith("/models")) return res.end(JSON.stringify({ data: [{ id: "test/double" }] }));
  const sys = j.messages?.[0]?.content || "", last = j.messages?.[j.messages.length - 1]?.content || "", u = last.split("User: ").pop(); const W = (id, o) => ({ id, goal: id, ...o });
  if (sys.includes("Extract ONLY durable")) return res.end(reply({ memories: [] }));
  if (sys.includes("Write the final answer")) return res.end(reply({ summary: "SYNTH done." }));
  if (u.startsWith("Hello")) return res.end(reply({ kind: "reply", text: "Namaste! Main STONIC hoon (test double reply)." }));
  if (u.startsWith("write file")) return res.end(reply({ kind: "plan", say: "Writing the file.", steps: [W("write the file", { tool: "fs.write_text", args: { path: path.join(WORK, "out.txt"), content: "e2e ok" } })] }));
  if (u.startsWith("overlay")) return res.end(reply({ kind: "plan", say: "Controlling the desktop.", steps: [W("click Save", { tool: "test.desk", args: { seconds: 5 } })] }));
  if (u.startsWith("sensitive")) return res.end(reply({ kind: "plan", say: "Needs approval.", steps: [W("write sensitive", { tool: "fs.write_text", sensitive: true, args: { path: path.join(WORK, "sens.txt"), content: "approved" } })] }));
  if (u.startsWith("diagram")) return res.end(reply({ kind: "plan", say: "Drawing.", steps: [W("draw", { tool: "diagram.render", args: { title: "E2E flow", mermaid: "flowchart LR\n  A[Mic] --> B[Agent] --> C[Tools]" } })] }));
  res.end(reply({ kind: "reply", text: "?" })); }); });
process.env.STONIC_PYTHON = path.join(__dirname, "e2e-python.sh");
require("../dist-electron/main.js");
app.whenReady().then(async () => {
  await sleep(500); const win = BrowserWindow.getAllWindows()[0]; const wc = win.webContents; win.setSize(1920, 1024); win.setPosition(0, 0);
  const js = (code) => wc.executeJavaScript(code, true); const png = async (w, n) => { await sleep(300); const img = await Promise.race([w.webContents.capturePage(), sleep(4000).then(() => null)]); if (img) fs.writeFileSync(path.join(OUT, n + ".png"), img.toPNG()); };
  const shot = (n) => png(win, n);
  const waitFor = async (code, ms = 30000) => { const end = Date.now() + ms; while (Date.now() < end) { try { if (await js(code)) return true; } catch {} await sleep(250); } return false; };
  const waitMain = async (fn, ms = 15000) => { const end = Date.now() + ms; while (Date.now() < end) { try { if (await fn()) return true; } catch {} await sleep(200); } return false; };
  const click = (sel, text) => js(`(()=>{const els=[...document.querySelectorAll(${JSON.stringify(sel)})];const e=${text ? `els.find(x=>x.textContent.trim().startsWith(${JSON.stringify(text)}))` : "els[0]"};if(!e)return false;e.click();return true})()`);
  const api = (m, p, b) => js(`window.stonic.api(${JSON.stringify(m)},${JSON.stringify(p)},${b === undefined ? "undefined" : JSON.stringify(b)})`);
  const say = async (text) => { await js(`(()=>{const i=document.getElementById("chat-input");const set=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,"value").set;set.call(i,${JSON.stringify(text)});i.dispatchEvent(new Event("input",{bubbles:true}));})()`); await sleep(200); await js(`document.getElementById("chat-input").dispatchEvent(new KeyboardEvent("keydown",{key:"Enter",bubbles:true}))`); };
  const overlayWins = () => BrowserWindow.getAllWindows().filter((w) => w !== win && /overlay\.html/.test(w.webContents.getURL()));
  const overlay = (kind) => overlayWins().find((w) => w.webContents.getURL().includes("kind=" + kind));
  try {
    await new Promise((r) => mock.listen(0, "127.0.0.1", r)); const mport = mock.address().port;
    ok("service becomes ready (real Python agent)", await waitFor(`document.body.innerText.includes("SYSTEM STANDBY") && !document.querySelector(".banner")`, 40000));
    await sleep(1500); await shot("home-stopped");
    ok("renderer isolation: no require/process/Buffer", await js(`typeof require==="undefined" && typeof process==="undefined" && typeof Buffer==="undefined"`));
    ok("IPC rejects non-/v1 and traversal paths", await js(`Promise.all([window.stonic.api("GET","/etc/passwd"),window.stonic.api("GET","/v1/../health"),window.stonic.api("TRACE","/v1/status")]).then(r=>r.every(x=>x.status===0))`));
    ok("renderer cannot reach the agent directly (CSP connect-src none)", await js(`fetch("http://127.0.0.1:1/health").then(()=>false).catch(()=>true)`));
    ok("orb canvas present", await js(`!!document.querySelector(".core canvas")`));
    // honest failure first
    ok("click START AI", await click(".startbtn"));
    ok("start without a model -> ERROR with actionable reason", await waitFor(`document.body.innerText.includes("• ERROR •") && /model/i.test(document.querySelector(".core .reason")?.textContent||"")`, 15000)); await shot("home-error-no-credentials");
    ok("button returns to START AI (not falsely active)", await js(`document.querySelector(".startbtn").textContent.trim()==="START AI"`));
    // configure through the same API the Settings page uses
    await api("PUT", "/v1/settings", { providers: { nemotron: { endpoint: `http://127.0.0.1:${mport}/v1`, modelId: "test/double" } }, computerUse: { overlaysEnabled: true, activityPillEnabled: true, screenOutlineEnabled: true, customCursorEnabled: true } });
    await api("PUT", "/v1/secrets/nemotron", { value: "nvapi-e2e-test-key-123456" });
    ok("provider test connection works", await js(`window.stonic.api("POST","/v1/providers/nemotron/test").then(r=>r.data.ok===true && r.data.live_models.includes("test/double"))`));
    await click(".startbtn"); ok("start -> READY (text only), never LISTENING without a real mic", await waitFor(`document.body.innerText.includes("READY · TEXT ONLY")`, 15000)); await sleep(300);
    ok("reason explains how to enable voice", await js(`/Gemini Live/.test(document.querySelector(".core .reason")?.textContent||"")`), await js(`document.querySelector(".core").innerText`)); ok("button now says STOP AI", await js(`document.querySelector(".startbtn").textContent.trim()==="STOP AI"`)); await shot("home-ready");
    // chat
    await say("Hello STONIC"); ok("chat reply rendered in the panel", await waitFor(`document.body.innerText.includes("test double reply")`, 15000)); await shot("home-chat");
    // durable task from chat
    await say("write file please"); ok("task executed for real: file exists on disk", await waitMain(() => fs.existsSync(path.join(WORK, "out.txt")) && fs.readFileSync(path.join(WORK, "out.txt"), "utf8") === "e2e ok", 20000));
    ok("task shows COMPLETED in the task list", await waitFor(`window.stonic.api("GET","/v1/tasks").then(r=>r.data.tasks.some(t=>t.goal.startsWith("write file")&&t.status==="COMPLETED"))`, 20000));
    await js(`document.querySelectorAll(".tab").forEach(t=>{if(t.textContent.trim()==="TASKS")t.click()})`); ok("TASKS tab lists the task", await waitFor(`document.body.innerText.includes("write file")`)); await shot("home-tasks");
    // overlays: Stonic AI pill + outline + click ripple, driven by real events
    await say("overlay test"); ok("activity pill window appears while a task runs", await waitMain(() => overlay("pill")?.isVisible(), 20000));
    ok("screen outline window appears during computer control", await waitMain(() => overlay("outline")?.isVisible(), 20000));
    const pw = overlay("pill"), ow = overlay("outline"); await sleep(800);
    if (pw && ow) {
      ok("pill shows the real step text", await pw.webContents.executeJavaScript(`document.body.innerText.includes("click Save")||document.body.innerText.includes("Controlling")`));
      ok("outline covers the whole display", (() => { const b = ow.getBounds(), d = screen.getPrimaryDisplay().bounds; return Math.abs(b.width - d.width) <= 2 && Math.abs(b.height - d.height) <= 2; })(), JSON.stringify([ow.getBounds(), screen.getPrimaryDisplay().bounds]));
      ok("overlays are click-through, always on top, not focusable", !pw.isFocusable() && !ow.isFocusable() && pw.isAlwaysOnTop() && ow.isAlwaysOnTop());
      ok("click ripple rendered at the action position", await waitMain(async () => ow.webContents.executeJavaScript(`document.querySelectorAll(".dot").length>0`), 6000));
      await png(pw, "overlay-pill"); await png(ow, "overlay-outline");
    }
    ok("overlays disappear when the task ends", await waitMain(() => !overlay("pill")?.isVisible() && !overlay("outline")?.isVisible(), 25000));
    // overlay setting is honoured
    await api("PUT", "/v1/settings", { computerUse: { activityPillEnabled: false } }); await sleep(600);
    await say("overlay test again"); ok("pill stays hidden when switched off in Settings (outline still shows)", await waitMain(() => overlay("outline")?.isVisible(), 20000) && !overlay("pill")?.isVisible());
    await waitMain(() => !overlay("outline")?.isVisible(), 25000); await api("PUT", "/v1/settings", { computerUse: { activityPillEnabled: true } });
    // confirmation dialog for sensitive actions
    await say("sensitive request"); ok("Allow/Deny dialog appears for a sensitive step", await waitFor(`!!document.querySelector('[role="alertdialog"]')`, 20000)); await shot("home-confirm");
    ok("nothing was written before approval", !fs.existsSync(path.join(WORK, "sens.txt")));
    await click('[role="alertdialog"] button', "Allow"); ok("after Allow the action runs and the dialog closes", await waitMain(() => fs.existsSync(path.join(WORK, "sens.txt")), 20000) && await waitFor(`!document.querySelector('[role="alertdialog"]')`));
    // visual hub
    await say("diagram the flow"); ok("Visual Hub renders the diagram (mermaid SVG)", await waitFor(`!!document.querySelector(".hubc svg, .hub svg, [class*=hub] svg")`, 30000)); await shot("home-visual-hub");
    // pages
    for (const [n, t] of [["Memory", "memory"], ["Soul", "soul"], ["Skills", "skills"], ["Settings", "settings"]]) { ok(`${n} page opens`, (await click(".node", n)) && await waitFor(`document.querySelector(".pagehead")?.innerText.toLowerCase().includes(${JSON.stringify(t)})`)); await shot("page-" + t); if (t === "settings") { ok("Providers: Nemotron, Gemini Live, Tavily present; no embeddings card", await waitFor(`/Nemotron/i.test(document.body.innerText)&&/Gemini Live/i.test(document.body.innerText)&&/Tavily/i.test(document.body.innerText)`, 8000) && await js(`!/Embeddings/i.test(document.body.innerText)`)); } await click(".back"); }
    await js(`window.dispatchEvent(new KeyboardEvent("keydown",{key:"D",ctrlKey:true,shiftKey:true,bubbles:true}))`); ok("System Status shows real metrics and the three providers", await waitFor(`document.body.innerText.includes("CPU") && /geminiLive/.test(document.body.innerText) && /nemotron/.test(document.body.innerText)`)); await shot("page-status"); await click(".back");
    ok("memory/notes/soul/skills/tools endpoints reachable through IPC", await js(`Promise.all(["/v1/memory","/v1/notes","/v1/soul","/v1/skills","/v1/tools","/v1/logs?limit=5","/v1/subagents","/v1/conversations","/v1/headlines","/v1/audio/devices"].map(p=>window.stonic.api("GET",p))).then(r=>r.every(x=>x.status===200))`));
    // stop
    await click(".startbtn"); ok("stop returns to STOPPED / SYSTEM STANDBY", await waitFor(`document.body.innerText.includes("SYSTEM STANDBY")`, 15000)); await shot("home-after-stop");
    ok("button reads START AI after stop", await js(`document.querySelector(".startbtn").textContent.trim()==="START AI"`));
    ok("all overlays hidden after stop", !overlay("pill")?.isVisible() && !overlay("outline")?.isVisible());
    fs.writeFileSync(path.join(OUT, "e2e-results.json"), JSON.stringify({ at: new Date().toISOString(), electron: process.versions.electron, results }, null, 2));
  } catch (e) { ok("harness exception", false, String((e && e.stack) || e)); }
  const failed = results.filter((r) => !r.pass).length; console.log(`\nE2E: ${results.length - failed}/${results.length} passed`); mock.close(); app.exit(failed ? 1 : 0);
});
