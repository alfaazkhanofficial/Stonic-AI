# Build report — Stonic AI (combined)

Backend = `stonic-ai.zip` (agent core). Frontend = `stonic-gen1.zip` (Electron shell + React UI). Overlays = stonic-ai pill/outline. Voice = Gemini Live.

## What I changed to make the halves fit
* **`backend/stonic_agent/gen1_api.py`** (new): serves the ~50 `/v1/*` endpoints and the `/v1/events` WebSocket the Gen 1 UI speaks, as a pure translation layer over the stonic-ai core (settings mapping with validation, task/step/memory/notes/soul shapes, event envelope, heartbeats, status, logs, diagnostics, provider tests).
* **Core**: shared `chat_turn`, a STOPPING state, user-pause that survives queued->running, PC-control/screen-observation switches enforced as tool availability, automatic-memory + category switches enforced, soul identity/principles reach the prompt, DB migration 2 (skills).
* **New in the backend**: Gemini Live voice (`voice_live.py`, ported from Gen 1), skill manager (`skills.py`), Visual Hub `diagram.render` tool.
* **Electron**: spawns `python -m stonic_agent`, authenticates health, Gen 1 overlays replaced by stonic-ai pill + outline + click ripple driven by real events.
* **UI**: READY (text only) state, Allow/Deny bar for sensitive steps (stonic-ai gates them, Gen 1 had no dialog), sub-agent model field, Embeddings card and unsupported Nemotron toggles removed, limits trimmed to what the backend enforces.

## Verified (all run in this sandbox)
| Check | Result |
|---|---|
| TypeScript (renderer + Electron) | clean |
| UI unit tests (vitest) | 3/3 |
| Original stonic-ai backend suite (`legacy_backend_suite.py`) | 27/27 |
| Merged-contract suite `test_gen1_api.py` (real HTTP + WebSocket, fake model, fake Gemini session/mic/speaker) | 17/17 |
| Real Electron + real Python agent under Xvfb (`scripts/e2e-main.cjs`) | 38/38 |

The e2e covers: service boot, renderer isolation, honest start failure, provider test, READY text-only, chat, real file written by a task, task list, pill + outline + click ripple windows (visible, click-through, on top, hidden after task and after Stop, pill honours its setting), Allow/Deny flow, Visual Hub rendering a Mermaid diagram, all pages, status, Stop. Screenshots are in `docs/screens/`.
The backend suite covers auth, settings validation + write-through, secrets not leaking (settings, logs, diagnostics, every file in the data dir), tasks pause/resume/cancel/failure, confirmation, memory, notes, soul, skills (reject/accept/run/disable/delete), gating, Gemini voice flow (LISTENING only after frames, tool call -> agent -> spoken result, barge-in, mic loss -> DEGRADED -> recovery, start failure reported, mic released on stop), heartbeat.

## NOT verified — be aware
* **Live Gemini Live**: needs your key and network; only the fake session was exercised. The session code is Gen 1's, unchanged in behaviour.
* **Real microphone / speakers** (no audio hardware here), **real Nemotron endpoint**, **real Tavily**.
* **Real Windows desktop control** (clicks, typing, UI automation, real screenshots): the tools are stonic-ai's, untouched, and were not run on Windows. Overlays were exercised with a test desktop tool.
* **Windows packaging** (`npm run dist`, PyInstaller): not run. The freeze entry is `backend/run_agent.py`.
* Overlays on multi-monitor / mixed-DPI setups; the click ripple converts physical to DIP coordinates on Windows but only the Linux path ran.

## Known limits
* No vector memory (keyword search only). Voice spoken results of long tasks wait up to 2 minutes, then Gemini says it is still running and the result appears in chat.
* Settings changes to concurrency/voice apply on the next START AI.
* Skills are process-isolated with static checks, not an OS sandbox.
