"""Skill manager: manifest validation, static checks, isolated-process validation and execution, quarantine -> installed flow.
A skill becomes a registered tool ONLY after it passes every stage. Isolation is a separate process with a scrubbed environment and
static checks - it is NOT an OS sandbox/AppContainer."""
import ast
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .db import DB, uid
from .tools.registry import Tool

FORBIDDEN_IMPORTS = {"stonic_agent", "keyring", "winreg", "win32cred", "win32crypt", "cryptography", "ctypes"}
FORBIDDEN_STRINGS = ("StonicAI", "stonic.db", "Credential Manager", ".stonic")
STDLIB = set(getattr(sys, "stdlib_module_names", set())) | {"__future__"}
ID_RE = re.compile(r"^[a-z][a-z0-9_.]{2,63}$")
TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}

def skill_python() -> str:
    return os.environ.get("STONIC_SKILL_PYTHON") or sys.executable

def validate_manifest(m: dict) -> list[str]:
    if not isinstance(m, dict): return ["manifest must be an object"]
    errs = []
    for k in ("id", "name", "version", "description", "entrypoint", "runtime", "inputSchema", "outputSchema"):
        if k not in m: errs.append(f"missing field: {k}")
    if errs: return errs
    if not ID_RE.match(str(m["id"])): errs.append("id must match ^[a-z][a-z0-9_.]{2,63}$")
    if m["runtime"] != "python": errs.append("only the 'python' runtime is supported")
    ep = str(m["entrypoint"])
    if not re.match(r"^[A-Za-z0-9_\-]+\.py$", ep): errs.append("entrypoint must be a plain .py file name")
    for k in ("inputSchema", "outputSchema"):
        if not isinstance(m[k], dict) or m[k].get("type") != "object": errs.append(f"{k} must be a JSON-schema object with type 'object'")
    if not isinstance(m.get("capabilities", []), list): errs.append("capabilities must be a list")
    t = m.get("timeoutSeconds", 30)
    if not isinstance(t, (int, float)) or isinstance(t, bool) or not 1 <= t <= 300: errs.append("timeoutSeconds must be 1-300")
    return errs

def validate_value(schema: dict, value, path: str = "$") -> list[str]:
    errs = []
    want = schema.get("type")
    if want:
        py = TYPES.get(want)
        if py is None or not isinstance(value, py) or (want in ("integer", "number") and isinstance(value, bool)): return [f"{path}: expected {want}"]
    if want == "object":
        props = schema.get("properties", {})
        for r in schema.get("required", []):
            if r not in value: errs.append(f"{path}: missing required '{r}'")
        for k, v in value.items():
            if k in props: errs += validate_value(props[k], v, f"{path}.{k}")
            elif schema.get("additionalProperties") is False: errs.append(f"{path}: unexpected property '{k}'")
    if want == "array" and isinstance(schema.get("items"), dict):
        for i, v in enumerate(value): errs += validate_value(schema["items"], v, f"{path}[{i}]")
    return errs

def static_check(code: str, dependencies: list[str]) -> list[str]:
    try: tree = ast.parse(code)
    except SyntaxError as e: return [f"syntax error: {e}"]
    declared = {re.split(r"[=<>\[ ]", d)[0].strip().lower().replace("-", "_") for d in dependencies}
    out = []
    for n in ast.walk(tree):
        mods = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module] if isinstance(n, ast.ImportFrom) and n.module and n.level == 0 else []
        for m in mods:
            top = m.split(".")[0]
            if top in FORBIDDEN_IMPORTS: out.append(f"forbidden import: {top}")
            elif top not in STDLIB and top.lower() not in declared: out.append(f"undeclared dependency: {top}")
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("eval", "exec", "compile", "__import__"): out.append(f"dynamic code execution: {n.func.id}()")
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and any(s in n.value for s in FORBIDDEN_STRINGS): out.append("references the application's credential store / data")
    return out

def scrubbed_env(skill_dir: Path) -> dict:
    keep = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "COMSPEC", "PATHEXT", "LANG")}
    keep.update({"STONIC_SKILL_DIR": str(skill_dir), "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"})
    return keep

async def run_worker(skill_dir: Path, manifest: dict, payload: dict, timeout: float) -> dict:
    proc = await asyncio.create_subprocess_exec(skill_python(), "-I", str(skill_dir / manifest["entrypoint"]), stdin=asyncio.subprocess.PIPE,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, cwd=str(skill_dir), env=scrubbed_env(skill_dir))
    try:
        out, err = await asyncio.wait_for(proc.communicate(json.dumps({"input": payload}).encode()), timeout)
    except asyncio.TimeoutError:
        proc.kill(); await proc.wait(); raise RuntimeError(f"skill worker timed out after {timeout}s")
    except asyncio.CancelledError:
        proc.kill(); await proc.wait(); raise
    if proc.returncode != 0: raise RuntimeError(f"skill worker failed (exit {proc.returncode}): {err.decode('utf-8', 'replace')[-400:]}")
    try: return json.loads(out.decode("utf-8"))
    except ValueError: raise RuntimeError("skill worker returned non-JSON output")

class SkillManager:
    def __init__(self, db: DB, root: Path, registry, emit):
        self.db, self.registry, self.emit = db, registry, emit
        self.dirs = {k: root / "skills" / k for k in ("installed", "generated", "quarantine")}
        for d in self.dirs.values(): d.mkdir(parents=True, exist_ok=True)
        self.enabled: set[str] = set()
        self.load_all()

    tool_id = staticmethod(lambda sid: f"skill.{sid}")

    def list(self) -> list[dict]:
        runs = {r["skill_id"]: r["n"] for r in self.db.q("SELECT skill_id, COUNT(*) n FROM skill_runs GROUP BY skill_id")}
        out = []
        for r in self.db.q("SELECT * FROM skills ORDER BY name"):
            m = json.loads(r["manifest"])
            out.append({"id": r["id"], "name": r["name"], "version": r["version"], "description": m.get("description"), "source_type": r["source_type"],
                        "validation_state": r["validation_state"], "enabled": bool(r["enabled"]), "runs": runs.get(r["id"], 0),
                        "last_test_result": json.loads(r["last_test_result"] or "null")})
        return out

    async def submit(self, manifest: dict, files: dict, source_type: str = "installed") -> dict:
        errs = validate_manifest(manifest)
        if errs: return self._record(manifest, source_type, "failed", {"stage": "manifest", "errors": errs}, None)
        if not isinstance(files, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in files.items()):
            return self._record(manifest, source_type, "failed", {"stage": "manifest", "errors": ["files must map file name -> text"]}, None)
        sid = manifest["id"]; q = self.dirs["quarantine"] / sid
        if q.exists(): shutil.rmtree(q)
        q.mkdir(parents=True)
        for name, content in files.items():
            p = (q / name).resolve()
            if q.resolve() not in p.parents: shutil.rmtree(q, ignore_errors=True); return self._record(manifest, source_type, "failed", {"stage": "manifest", "errors": [f"file path escapes the skill folder: {name}"]}, None)
            p.parent.mkdir(parents=True, exist_ok=True); p.write_text(content, "utf-8")
        (q / "manifest.json").write_text(json.dumps(manifest, indent=2), "utf-8")
        res: dict = {"stage": "static", "checked_at": time.time()}
        if manifest["entrypoint"] not in files: return self._record(manifest, source_type, "failed", {**res, "errors": ["entrypoint file missing"]}, q)
        probs = [f"{n}: {p}" for n, c in files.items() if n.endswith(".py") for p in static_check(c, manifest.get("dependencies", []))]
        if probs: return self._record(manifest, source_type, "failed", {**res, "errors": probs}, q)
        tests = []
        for cmd in manifest.get("tests", []):
            argv = str(cmd).split()
            if not argv or argv[0] != "python": return self._record(manifest, source_type, "failed", {**res, "errors": [f"test command not allowed: {cmd}"]}, q)
            argv[0] = skill_python()
            try: cp = await asyncio.to_thread(subprocess.run, argv, cwd=str(q), env=scrubbed_env(q), capture_output=True, text=True, timeout=120)
            except subprocess.TimeoutExpired: return self._record(manifest, source_type, "failed", {**res, "errors": [f"test timed out: {cmd}"]}, q)
            tests.append({"cmd": cmd, "exit": cp.returncode, "tail": (cp.stdout + cp.stderr)[-500:]})
            if cp.returncode != 0: return self._record(manifest, source_type, "failed", {**res, "stage": "tests", "tests": tests, "errors": ["tests failed"]}, q)
        ex = manifest.get("exampleInput")
        if ex is None: return self._record(manifest, source_type, "failed", {**res, "stage": "interface", "errors": ["manifest needs exampleInput so the interface can be validated"]}, q)
        e1 = validate_value(manifest["inputSchema"], ex)
        try:
            out = await run_worker(q, manifest, ex, float(manifest.get("timeoutSeconds", 30))); e2 = validate_value(manifest["outputSchema"], out)
        except Exception as e: return self._record(manifest, source_type, "failed", {**res, "stage": "interface", "tests": tests, "errors": [str(e)[:400]]}, q)
        if e1 or e2: return self._record(manifest, source_type, "failed", {**res, "stage": "interface", "tests": tests, "errors": e1 + e2}, q)
        dest = self.dirs["generated" if source_type == "generated" else "installed"] / sid
        if dest.exists(): shutil.rmtree(dest)
        shutil.move(str(q), str(dest))
        return self._record(manifest, source_type, "passed", {**res, "stage": "complete", "tests": tests}, dest, enable=True)

    def _record(self, manifest: dict, source_type: str, state: str, result: dict, skill_dir: Path | None, enable: bool = False) -> dict:
        sid = str(manifest.get("id", "invalid")) if isinstance(manifest, dict) else "invalid"; ok = state == "passed"; now = time.time()
        if sid != "invalid" and ID_RE.match(sid):
            self.db.x("""INSERT INTO skills(id,name,version,manifest,source_type,validation_state,enabled,created,updated,last_test_result) VALUES(?,?,?,?,?,?,?,?,?,?)
                         ON CONFLICT(id) DO UPDATE SET name=excluded.name, version=excluded.version, manifest=excluded.manifest, source_type=excluded.source_type,
                         validation_state=excluded.validation_state, enabled=excluded.enabled, updated=excluded.updated, last_test_result=excluded.last_test_result""",
                      (sid, str(manifest.get("name", sid)), str(manifest.get("version", "0.0.0")), json.dumps(manifest), source_type, state, int(ok and enable), now, now, json.dumps(result)))
        if ok: self._register(sid, manifest, skill_dir, enable)
        else:
            self.registry.tools.pop(self.tool_id(sid), None); self.enabled.discard(sid)   # a failed validation never leaves a usable tool behind
        self.emit("skill.validated" if ok else "skill.validation_failed", {"id": sid, "errors": result.get("errors")})
        return {"id": sid, "validation_state": state, "enabled": ok and enable, "result": result}

    def _register(self, sid: str, manifest: dict, skill_dir: Path, enabled: bool) -> None:
        timeout = float(manifest.get("timeoutSeconds", 30))
        async def handler(args: dict, ctx: dict) -> dict:
            rid = uid(); self.db.x("INSERT INTO skill_runs(id,skill_id,started) VALUES(?,?,?)", (rid, sid, time.time()))
            try:
                out = await run_worker(skill_dir, manifest, args, timeout)
                bad = validate_value(manifest["outputSchema"], out)
                if bad: raise RuntimeError("output does not match outputSchema: " + "; ".join(bad)[:300])
            except asyncio.CancelledError: raise
            except Exception as e:
                self.db.x("UPDATE skill_runs SET finished=?, ok=0, summary=? WHERE id=?", (time.time(), str(e)[:200], rid))
                return {"ok": False, "error": str(e)[:400], "evidence": {"skill": sid}}
            self.db.x("UPDATE skill_runs SET finished=?, ok=1, summary=? WHERE id=?", (time.time(), json.dumps(out)[:200], rid))
            return {"ok": True, "summary": f"skill {sid} ran", "evidence": {"skill": sid, "output_keys": sorted(out)}, "data": out}
        props = manifest["inputSchema"].get("properties", {})
        schema = {"type": "object", "properties": {k: {"type": v.get("type")} if v.get("type") in TYPES else {} for k, v in props.items()}, "required": manifest["inputSchema"].get("required", [])}
        self.registry.register(Tool(self.tool_id(sid), manifest["description"], schema, handler, version=str(manifest["version"]), side_effects="runs an isolated skill process",
                                    risk="medium", timeout_s=timeout + 5, check=lambda s=sid: (s in self.enabled, "this skill is disabled (Skills page)")))
        (self.enabled.add if enabled else self.enabled.discard)(sid)

    def set_enabled(self, sid: str, on: bool) -> None:
        r = self.db.one("SELECT validation_state FROM skills WHERE id=?", (sid,))
        if not r: raise KeyError("unknown skill")
        if on and r["validation_state"] != "passed": raise PermissionError("This skill has not passed validation and cannot be enabled.")
        self.db.x("UPDATE skills SET enabled=?, updated=? WHERE id=?", (int(on), time.time(), sid))
        (self.enabled.add if on else self.enabled.discard)(sid)

    def remove(self, sid: str) -> None:
        self.registry.tools.pop(self.tool_id(sid), None); self.enabled.discard(sid)
        self.db.x("DELETE FROM skills WHERE id=?", (sid,))
        for d in self.dirs.values(): shutil.rmtree(d / sid, ignore_errors=True)

    def load_all(self) -> None:
        """Runtime discovery: re-register validated skills from disk at startup."""
        for kind in ("installed", "generated"):
            for d in self.dirs[kind].iterdir():
                mf = d / "manifest.json"
                if not mf.exists(): continue
                try: m = json.loads(mf.read_text("utf-8"))
                except ValueError: continue
                r = self.db.one("SELECT * FROM skills WHERE id=?", (m.get("id"),))
                if r and r["validation_state"] == "passed" and not validate_manifest(m): self._register(m["id"], m, d, bool(r["enabled"]))
