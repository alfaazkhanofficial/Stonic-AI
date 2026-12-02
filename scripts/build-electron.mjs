import { build } from "esbuild"; import { copyFileSync, mkdirSync } from "node:fs";
mkdirSync("dist-electron", { recursive: true });
const common = { bundle: true, platform: "node", target: "node20", sourcemap: false, logLevel: "info", external: ["electron", "bufferutil", "utf-8-validate"] };
await build({ ...common, entryPoints: ["electron/main.ts"], outfile: "dist-electron/main.js", format: "cjs" });
await build({ ...common, entryPoints: ["electron/preload.ts"], outfile: "dist-electron/preload.js", format: "cjs" });
await build({ ...common, entryPoints: ["electron/overlay-preload.ts"], outfile: "dist-electron/overlay-preload.js", format: "cjs" });
await build({ ...common, platform: "browser", target: "chrome130", entryPoints: ["electron/overlay.ts"], outfile: "dist-electron/overlay.js", format: "iife" });
copyFileSync("electron/overlay.html", "dist-electron/overlay.html");
