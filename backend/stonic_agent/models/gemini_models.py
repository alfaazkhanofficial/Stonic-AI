"""Ask Google which models THIS key may use for Live (bidiGenerateContent). Works with both AIza… and AQ.… keys (x-goog-api-key header)."""
from __future__ import annotations
import httpx

URL = "https://generativelanguage.googleapis.com/v1beta/models"

async def list_live_models(api_key: str, transport: httpx.AsyncBaseTransport | None = None) -> dict:
    out: dict = {"ok": False, "models": [], "error": None, "status": None}
    names: list[dict] = []; token = None
    try:
        async with httpx.AsyncClient(timeout=20, transport=transport) as cl:
            for _ in range(10):  # paginate
                r = await cl.get(URL, params={"pageSize": 200, **({"pageToken": token} if token else {})}, headers={"x-goog-api-key": api_key})
                out["status"] = r.status_code
                if r.status_code != 200:
                    out["error"] = {400: "Google rejected the key as invalid (HTTP 400).", 401: "Google says the key is not authenticated (HTTP 401).", 403: "The key is not allowed to use the Gemini API (HTTP 403) — enable the Generative Language API for its project."}.get(r.status_code, f"Google returned HTTP {r.status_code}.")
                    return out
                d = r.json(); names += d.get("models", []); token = d.get("nextPageToken")
                if not token: break
    except httpx.TimeoutException: out["error"] = "Timed out reaching generativelanguage.googleapis.com."; return out
    except httpx.HTTPError as e: out["error"] = f"Network error reaching Google ({type(e).__name__})."; return out
    live = sorted({m["name"].split("/", 1)[-1] for m in names if "bidiGenerateContent" in (m.get("supportedGenerationMethods") or [])})
    out.update(ok=True, models=live); return out
