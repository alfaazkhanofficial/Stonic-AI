"""E2E-only agent entry: the REAL Stonic agent plus one test desktop tool, so the pill/outline/ripple overlays can be exercised on a headless Linux box."""
import asyncio, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
import uvicorn
from stonic_agent.app import create_app
from stonic_agent.tools.registry import Tool

api = create_app(); core = api.state.core
async def desk(args, ctx):
    ctx["emit"]("computer.action", {"kind": "click", "target": "Save", "x": 400, "y": 300})
    await asyncio.sleep(float(args.get("seconds", 4)))
    ctx["emit"]("computer.action", {"kind": "click", "target": "OK", "x": 800, "y": 500})
    return {"ok": True, "summary": "test desktop op done", "evidence": {"clicked": True}}
core.registry.register(Tool("test.desk", "E2E desktop op", {"type": "object", "properties": {"seconds": {"type": "number"}}}, desk, resources=["desktop"]))
uvicorn.run(api, host="127.0.0.1", port=int(os.environ["STONIC_PORT"]), log_level="warning")
