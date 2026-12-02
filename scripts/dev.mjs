// Dev: rebuild renderer on change + run Electron against the same secure CSP as production.
import { spawn } from "node:child_process";
const run = (cmd, args, opts = {}) => spawn(cmd, args, { stdio: "inherit", shell: process.platform === "win32", ...opts });
await new Promise((r) => run("npm", ["run", "build:electron"]).on("exit", r));
const watch = run("npx", ["vite", "build", "--watch"]);
setTimeout(() => { const e = run("npx", ["electron", "."]); e.on("exit", () => { watch.kill(); process.exit(0); }); }, 6000);
