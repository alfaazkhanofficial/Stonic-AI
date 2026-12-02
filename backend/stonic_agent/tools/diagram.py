"""Visual Hub tool: the model composes a Mermaid diagram, the backend checks its shape and publishes it to the UI.
The UI renders it (securityLevel=strict). If Mermaid cannot parse it, the UI shows the parse error instead of a blank panel."""
import re
from .registry import Tool

KINDS = {"flowchart", "graph", "sequencediagram", "classdiagram", "statediagram", "statediagram-v2", "erdiagram", "gantt", "pie",
         "mindmap", "timeline", "journey", "gitgraph", "quadrantchart", "requirementdiagram", "xychart-beta", "sankey-beta", "block-beta"}

def _first_keyword(src: str) -> str:
    lines = src.splitlines(); i = 0
    if lines and lines[0].strip() == "---":                       # YAML front matter
        i = next((n for n in range(1, len(lines)) if lines[n].strip() == "---"), 0) + 1
    for ln in lines[i:]:
        t = ln.strip()
        if t and not t.startswith("%%"):
            return re.split(r"[\s{;]", t.lower())[0]
    return ""

def _clean_mermaid(src: str) -> str:
    """Normalize common LLM Mermaid formatting before sending it to the renderer."""
    s = re.sub(r"```(?:mermaid)?", "", src, flags=re.I).replace("```", "").replace("\r", "").strip()
    lines = [x.rstrip() for x in s.splitlines() if x.strip()]
    for i, ln in enumerate(lines):
        if ln.strip().startswith("%%"): continue
        if re.match(r"^(graph|flowchart)\b", ln.strip(), re.I): lines[i] = "flowchart TD"
        break
    s = "\n".join(lines)
    s = re.sub(r"\[([^\]\n]+)\]", lambda m: '["' + m.group(1).replace('"', "'").strip() + '"]', s)
    s = re.sub(r"[→➜⇒]", "-->", s)
    s = re.sub(r"\s+--+>\s+", " --> ", s)
    return s.strip()

def register(reg, core) -> None:
    def fn(args: dict, ctx: dict) -> dict:
        src = _clean_mermaid(str(args["mermaid"]))
        if not src: return {"ok": False, "error": "mermaid source is empty", "evidence": {}}
        if len(src) > 20000: return {"ok": False, "error": "diagram source is longer than 20000 characters; simplify it", "evidence": {}}
        kw = _first_keyword(src)
        if kw not in KINDS: return {"ok": False, "error": f"unsupported or missing Mermaid diagram type '{kw}'. Start with one of: flowchart, sequenceDiagram, classDiagram, stateDiagram-v2, erDiagram, gantt, pie, mindmap, timeline, journey", "evidence": {}}
        v = {"title": str(args.get("title") or "")[:120], "kind": kw, "mermaid": src}
        core.visual = v
        ctx["emit"]("visual.render", v)
        return {"ok": True, "summary": f"Published a {kw} diagram to the Visual Hub", "evidence": {"kind": kw, "chars": len(src), "published": True}, "data": {"kind": kw}}
    reg.register(Tool("diagram.render", "Show a Mermaid diagram (flowchart, sequence, class, state, ER, gantt, pie, mindmap, timeline) in the Visual Hub panel. Provide valid Mermaid source only.",
                      {"type": "object", "properties": {"mermaid": {"type": "string"}, "title": {"type": "string"}}, "required": ["mermaid"]}, fn,
                      side_effects="updates the Visual Hub panel", timeout_s=10, idempotent=True))
