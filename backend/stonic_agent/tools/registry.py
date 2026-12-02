"""Dynamic tool registry. Every tool exposes id/version/purpose/schema/resources/side-effects/risk/timeout/verification
and an availability check. Tools are general building blocks, never per-request intents."""
import asyncio
import inspect
import re
from dataclasses import dataclass, field
from typing import Any, Callable

@dataclass
class Tool:
    id: str
    purpose: str
    input_schema: dict
    fn: Callable[..., Any]
    version: str = "1.0"
    resources: list[str] = field(default_factory=list)      # e.g. ["desktop"], ["file:{path}"], ["camera"]
    side_effects: str = "none"
    risk: str = "low"                                       # low | medium | high
    timeout_s: float = 60
    verification: str = "result.ok and evidence present"
    check: Callable[[], tuple[bool, str]] = lambda: (True, "")
    idempotent: bool = False
    reconcile: Callable[[dict], dict | None] | None = None  # after a crash: return evidence if the effect already happened

    def spec(self) -> dict:
        ok, why = self.check()
        return {"id": self.id, "version": self.version, "purpose": self.purpose, "input_schema": self.input_schema,
                "resources": self.resources, "side_effects": self.side_effects, "risk": self.risk, "timeout_s": self.timeout_s,
                "verification": self.verification, "available": ok, "unavailable_reason": why}

    def resource_keys(self, args: dict) -> list[str]:
        keys = []
        for r in self.resources:
            keys.append(re.sub(r"\{(\w+)\}", lambda m: str(args.get(m.group(1), "")).lower(), r))
        return sorted(set(keys))

class Registry:
    def __init__(self):
        self.tools: dict[str, Tool] = {}

    def register(self, t: Tool) -> None:
        self.tools[t.id] = t

    def get(self, tool_id: str) -> Tool | None:
        return self.tools.get(tool_id)

    def specs(self) -> list[dict]:
        return [t.spec() for t in self.tools.values()]

    def discover(self, goal: str, k: int = 22) -> list[Tool]:
        """Rank tools by lexical overlap with the goal; always keep available general building blocks."""
        words = set(re.findall(r"[a-z0-9]{3,}", goal.lower()))
        scored = []
        for t in self.tools.values():
            ok, _ = t.check()
            if not ok: continue
            text = set(re.findall(r"[a-z0-9]{3,}", (t.id + " " + t.purpose).lower()))
            scored.append((len(words & text), t))
        scored.sort(key=lambda x: -x[0])
        return [t for _, t in scored[:k]]

    @staticmethod
    def validate_args(tool: Tool, args: dict) -> str | None:
        sch = tool.input_schema
        if not isinstance(args, dict): return "args must be an object"
        for req in sch.get("required", []):
            if req not in args: return f"missing required argument '{req}'"
        props = sch.get("properties", {})
        types = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}
        for k, v in args.items():
            if k not in props: return f"unknown argument '{k}'"
            want = props[k].get("type")
            if want and not isinstance(v, types.get(want, object)): return f"argument '{k}' must be {want}"
            if want == "integer" and isinstance(v, bool): return f"argument '{k}' must be integer"
        return None

    async def run(self, tool: Tool, args: dict, ctx: dict) -> dict:
        err = self.validate_args(tool, args)
        if err: return {"ok": False, "error": f"invalid arguments: {err}", "evidence": {}}
        try:
            res = tool.fn(args, ctx)
            if inspect.isawaitable(res): res = await asyncio.wait_for(res, timeout=tool.timeout_s)
            return res
        except asyncio.TimeoutError:
            return {"ok": False, "error": f"timed out after {tool.timeout_s}s", "evidence": {}}
        except asyncio.CancelledError:
            raise
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}", "evidence": {}}
