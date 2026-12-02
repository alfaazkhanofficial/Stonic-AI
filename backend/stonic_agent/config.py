"""Paths, default settings, and OS-backed secret storage (Windows Credential Manager via keyring)."""
import os
from pathlib import Path

SERVICE = "StonicAI"

DEFAULT_SETTINGS = {
    # Provider-neutral model config. Model IDs are intentionally EMPTY: they must be verified against the
    # user's NVIDIA account (Settings -> List models) and entered exactly. We never invent or substitute IDs.
    "provider_base_url": "https://integrate.api.nvidia.com/v1",
    "primary_model": "",
    "sub_model": "",
    "request_timeout_s": 90,
    "stt_base_url": "",
    "stt_model": "",
    "voice_enabled": True,
    "tts_enabled": True,
    "tts_voice": "",
    "max_concurrent_tasks": 3,
    "max_subagents": 4,
    "max_replans": 3,
    "retention_days": 0,
    "overlay_pill": True,
    "overlay_outline": True,
    "overlay_cursor": True,
    "reduced_motion": False,
    "confirm_high_risk": True,
    "headlines_feed_url": "",
    "search_provider": "duckduckgo",
    # --- settings surfaced by the Gen 1 UI (all enforced by the backend, none cosmetic) ---
    "gemini_model": "",                   # Gemini Live model (voice). Picked from the models the user's key can actually use.
    "gemini_voice": "Puck",
    "gemini_vad": "medium",
    "gemini_barge_in": True,
    "audio_input_device": "",
    "audio_output_device": "",
    "tavily_search_depth": "basic",
    "tavily_max_results": 5,
    "tavily_include_domains": [],
    "tavily_exclude_domains": [],
    "memory_automatic": True,
    "memory_categories": ["semantic", "episodic", "preference", "task_outcome"],
    "computer_enabled": False,            # PC control is OFF until the user turns it on (Settings -> PC control)
    "screen_observation": False,          # screenshots / OCR are OFF until the user turns them on
    "overlays_enabled": True,
    "monitor_index": 0,                   # 0 = primary monitor
    "emergency_stop_shortcut": "CommandOrControl+Alt+Shift+S",
    "launch_at_login": False,
    "start_agent_on_launch": False,
    "auto_connect_on_send": True,
    "soul": {
        "name": "Stonic",
        "identity": "A voice-first personal AI assistant that plans, acts on the user's PC and reports honestly.",
        "language": "Match the user's language (Hinglish is fine)",
        "style": "Concise, direct, honest about blockers and uncertainty.",
        "principles": "Never claim something is done without evidence.\nAsk before irreversible or sensitive actions.\nSay plainly when something is blocked or unknown.",
        "extra": "",
    },
}

SECRET_NAMES = ("provider_api_key", "stt_api_key", "search_api_key", "gemini_api_key")

def data_dir() -> Path:
    d = Path(os.environ.get("STONIC_DATA_DIR") or os.environ.get("STONIC_DATA_ROOT") or (Path.home() / ".stonic"))
    d.mkdir(parents=True, exist_ok=True)
    return d

_mem_secrets: dict[str, str] = {}   # fallback only when no OS keyring backend exists (never written to disk)

def _kr():
    try:
        import keyring
        from keyring.backends.fail import Keyring as FailKeyring
        if isinstance(keyring.get_keyring(), FailKeyring):
            return None
        return keyring
    except Exception:
        return None

def get_secret(name: str) -> str:
    env = os.environ.get("STONIC_" + name.upper())
    if env:
        return env
    kr = _kr()
    if kr:
        try:
            return kr.get_password(SERVICE, name) or ""
        except Exception:
            return ""
    return _mem_secrets.get(name, "")

def set_secret(name: str, value: str) -> str:
    if name not in SECRET_NAMES:
        raise ValueError("unknown secret")
    kr = _kr()
    if kr:
        if value:
            kr.set_password(SERVICE, name, value)
        else:
            try: kr.delete_password(SERVICE, name)
            except Exception: pass
        return "os_keyring"
    if value: _mem_secrets[name] = value
    else: _mem_secrets.pop(name, None)
    return "memory_only"

def secret_status() -> dict:
    kr = _kr()
    return {n: bool(get_secret(n)) for n in SECRET_NAMES} | {"backend": "os_keyring" if kr else "memory_only"}
