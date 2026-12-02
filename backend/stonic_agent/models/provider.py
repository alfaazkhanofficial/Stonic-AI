"""Provider-neutral OpenAI-compatible chat client (works with NVIDIA's hosted endpoint or any compatible base URL).
Exact model IDs come from Settings; nothing is guessed or substituted."""
import asyncio
import json
import re
from typing import Awaitable, Callable

import httpx

from ..config import get_secret

class ProviderError(Exception):
    def __init__(self, kind: str, message: str, status: int | None = None):
        super().__init__(message)
        self.kind, self.status = kind, status

def _classify(status: int) -> str:
    if status in (401, 403): return "auth"
    if status == 404: return "not_found"
    if status == 429: return "rate_limit"
    if 500 <= status < 600: return "server"
    return "bad_request"

class ModelClient:
    def __init__(self, get_settings: Callable[[], dict], role: str):
        self.get_settings, self.role = get_settings, role  # role: "primary" | "sub"
        self.last_health: dict = {"ok": False, "error": "not checked"}

    def _cfg(self):
        s = self.get_settings()
        model = s["primary_model"] if self.role == "primary" else (s["sub_model"] or "")
        return s["provider_base_url"].rstrip("/"), model.strip(), float(s["request_timeout_s"])

    def configured(self) -> tuple[bool, str]:
        base, model, _ = self._cfg()
        if not base: return False, "Provider base URL is not set (Settings)."
        if not model: return False, f"{'Primary' if self.role == 'primary' else 'Sub-agent'} model ID is not set (Settings)."
        if not get_secret("provider_api_key"): return False, "Provider API key is not stored (Settings)."
        return True, ""

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {get_secret('provider_api_key')}", "Content-Type": "application/json"}

    async def chat(self, messages: list[dict], *, json_mode: bool = False, temperature: float = 0.2, max_tokens: int = 2048,
                   on_delta: Callable[[str], Awaitable[None]] | None = None, retries: int = 3) -> str:
        ok, why = self.configured()
        if not ok: raise ProviderError("not_configured", why)
        base, model, timeout = self._cfg()
        body: dict = {"model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
        if json_mode: body["response_format"] = {"type": "json_object"}
        if on_delta: body["stream"] = True
        last: Exception | None = None
        for attempt in range(retries + 1):
            try:
                async with httpx.AsyncClient(timeout=timeout) as c:
                    if on_delta:
                        out = []
                        async with c.stream("POST", base + "/chat/completions", headers=self._headers(), json=body) as r:
                            if r.status_code >= 400:
                                raise ProviderError(_classify(r.status_code), (await r.aread()).decode()[:300], r.status_code)
                            async for line in r.aiter_lines():
                                if not line.startswith("data:"): continue
                                payload = line[5:].strip()
                                if payload == "[DONE]": break
                                try: d = json.loads(payload)["choices"][0]["delta"].get("content") or ""
                                except Exception: continue
                                if d: out.append(d); await on_delta(d)
                        return "".join(out)
                    r = await c.post(base + "/chat/completions", headers=self._headers(), json=body)
                    if r.status_code >= 400:
                        if json_mode and r.status_code == 400 and "response_format" in body:
                            body.pop("response_format")  # provider lacks JSON mode: fall back to prompt-only JSON
                            continue
                        raise ProviderError(_classify(r.status_code), r.text[:300], r.status_code)
                    return r.json()["choices"][0]["message"].get("content") or ""
            except ProviderError as e:
                last = e
                if e.kind not in ("rate_limit", "server") or attempt == retries: raise
                await asyncio.sleep(min(2 ** attempt, 8))
            except httpx.TimeoutException as e:
                last = ProviderError("timeout", f"Request timed out after {timeout:.0f}s")
                if attempt == retries: raise last from e
            except httpx.HTTPError as e:
                last = ProviderError("network", f"Network error: {type(e).__name__}")
                if attempt == retries: raise last from e
                await asyncio.sleep(min(2 ** attempt, 8))
        raise last or ProviderError("unknown", "unknown error")

    async def chat_json(self, messages: list[dict], **kw) -> dict:
        text = await self.chat(messages, json_mode=True, **kw)
        return parse_json(text)

    async def list_models(self) -> list[str]:
        base, _, timeout = self._cfg()
        async with httpx.AsyncClient(timeout=timeout) as c:
            r = await c.get(base + "/models", headers=self._headers())
        if r.status_code >= 400: raise ProviderError(_classify(r.status_code), r.text[:200], r.status_code)
        return [m.get("id", "") for m in r.json().get("data", [])]

    async def health(self) -> dict:
        ok, why = self.configured()
        if not ok:
            self.last_health = {"ok": False, "role": self.role, "error": why, "kind": "not_configured"}
            return self.last_health
        try:
            ids = await self.list_models()
            _, model, _ = self._cfg()
            if ids and model not in ids:
                self.last_health = {"ok": False, "role": self.role, "kind": "unknown_model",
                                    "error": f"Model ID '{model}' is not listed by the provider. Use Settings → List models."}
            else:
                self.last_health = {"ok": True, "role": self.role, "model": model}
        except ProviderError as e:
            if e.kind == "not_found":  # some gateways don't expose /models; try a 1-token chat instead
                try:
                    await self.chat([{"role": "user", "content": "ping"}], max_tokens=1, retries=0)
                    self.last_health = {"ok": True, "role": self.role, "model": self._cfg()[1]}
                    return self.last_health
                except ProviderError as e2:
                    e = e2
            self.last_health = {"ok": False, "role": self.role, "kind": e.kind, "error": str(e)}
        except httpx.HTTPError as e:
            self.last_health = {"ok": False, "role": self.role, "kind": "network", "error": f"Network error: {type(e).__name__}"}
        return self.last_health

def parse_json(text: str) -> dict:
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.S)
    try: return json.loads(t)
    except Exception: pass
    m = re.search(r"\{.*\}", t, flags=re.S)
    if m:
        try: return json.loads(m.group(0))
        except Exception: pass
    raise ProviderError("bad_output", "Model did not return valid JSON")
