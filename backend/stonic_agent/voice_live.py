"""Voice: microphone capture, Gemini Live session (google-genai SDK), playback, verified-listening, barge-in, reconnect, cleanup.
Nothing here ever reports 'listening' unless real audio frames are arriving."""
from __future__ import annotations
import asyncio, logging, time
import numpy as np
from typing import AsyncIterator, Protocol
from .redact import redact as redact_text

log = logging.getLogger("stonic.voice")

class VoiceError(Exception):
    def __init__(self, message: str, code: str = "VOICE_ERROR", hint: str | None = None):
        super().__init__(message); self.code, self.hint = code, hint
NotAvailable = ProviderError = StonicError = VoiceError
IN_RATE, OUT_RATE, FRAME_MS = 16000, 24000, 100

def rms16(b: bytes) -> float:
    a = np.frombuffer(b[: len(b) // 2 * 2], dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(a * a))) if a.size else 0.0

class MicLike(Protocol):
    def start(self, loop: asyncio.AbstractEventLoop, queue: "asyncio.Queue[bytes]", device: str | None) -> None: ...
    def stop(self) -> None: ...
class SpeakerLike(Protocol):
    def start(self, device: str | None) -> None: ...
    def play(self, pcm24k: bytes) -> None: ...
    def flush(self) -> None: ...
    def stop(self) -> None: ...

def list_audio_devices() -> dict:
    try:
        import sounddevice as sd
        devs = sd.query_devices(); default_in, default_out = sd.default.device
        return {"available": True, "inputs": [{"id": str(i), "name": d["name"], "default": i == default_in} for i, d in enumerate(devs) if d["max_input_channels"] > 0],
                "outputs": [{"id": str(i), "name": d["name"], "default": i == default_out} for i, d in enumerate(devs) if d["max_output_channels"] > 0]}
    except Exception as e: return {"available": False, "reason": f"Audio backend unavailable ({type(e).__name__}). Install: pip install sounddevice", "inputs": [], "outputs": []}

class SoundDeviceMic:
    def __init__(self): self.stream = None
    def start(self, loop, queue, device):
        import sounddevice as sd
        blocksize = IN_RATE * FRAME_MS // 1000
        def cb(indata, frames, t, status): 
            try: loop.call_soon_threadsafe(_put_drop, queue, bytes(indata))
            except RuntimeError: pass
        self.stream = sd.RawInputStream(samplerate=IN_RATE, channels=1, dtype="int16", blocksize=blocksize, device=int(device) if device not in (None, "") else None, callback=cb); self.stream.start()
    def stop(self):
        if self.stream:
            try: self.stream.stop(); self.stream.close()
            finally: self.stream = None
def _put_drop(q: asyncio.Queue, b: bytes):
    if q.full():
        try: q.get_nowait()
        except Exception: pass
    q.put_nowait(b)

class SoundDeviceSpeaker:
    def __init__(self): self.stream = None
    def start(self, device):
        import sounddevice as sd
        self.stream = sd.RawOutputStream(samplerate=OUT_RATE, channels=1, dtype="int16", device=int(device) if device not in (None, "") else None); self.stream.start()
    def play(self, pcm):
        if self.stream: 
            try: self.stream.write(pcm)
            except Exception: log.exception("playback write failed")
    def flush(self):
        if self.stream:
            try: self.stream.abort(); self.stream.start()
            except Exception: log.exception("playback flush failed")
    def stop(self):
        if self.stream:
            try: self.stream.abort(); self.stream.close()
            finally: self.stream = None

class LiveSession(Protocol):
    async def connect(self) -> None: ...
    async def send_audio(self, pcm16k: bytes) -> None: ...
    def receive(self) -> AsyncIterator[tuple]: ...   # yields ("audio",bytes)|("user_text",s)|("model_text",s)|("turn_complete",)|("interrupted",)|("tool_call",id,name,args)|("closed",reason)
    async def send_tool_response(self, call_id: str, name: str, result: dict) -> None: ...
    async def close(self) -> None: ...

HANDSHAKE_TIMEOUT = 30.0
def _patch_sdk_handshake_timeout() -> bool:
    """google-genai opens its WebSocket with websockets' default 10 s open_timeout, which is too tight on some Windows/network setups.
    Wrap the SDK's connect so the handshake gets HANDSHAKE_TIMEOUT unless the caller set one. Idempotent."""
    try: import google.genai.live as live
    except Exception: return False
    orig = getattr(live, "ws_connect", None)
    if orig is None: return False
    if getattr(orig, "_stonic_patched", False): return True
    def wrapped(*a, **kw):
        kw.setdefault("open_timeout", HANDSHAKE_TIMEOUT); return orig(*a, **kw)
    wrapped._stonic_patched = True  # type: ignore[attr-defined]
    live.ws_connect = wrapped; return True

class GeminiLiveSession:
    """google-genai Live API session. NOT live-verified in the build sandbox (no network/credentials) — see docs/TEST_REPORT.md."""
    TOOL = {"name": "ask_stonic", "description": "Delegate ANY request that needs knowledge, reasoning, memory, web research, files or PC actions to the STONIC agent. Returns the text you must speak to the user.", "parameters": {"type": "OBJECT", "properties": {"request": {"type": "STRING", "description": "The user's request in their own words"}}, "required": ["request"]}}
    def __init__(self, api_key: str, model: str, voice: str, vad: str, soul_prompt: str):
        self.api_key, self.model, self.voice, self.vad, self.soul = api_key, model, voice, vad, soul_prompt; self._cm = None; self.session = None
    async def connect(self):
        try: from google import genai; from google.genai import types
        except ImportError as e: raise VoiceError("The Gemini Live SDK is not installed (pip install google-genai).", code="SDK_MISSING") from e
        sens = {"low": "START_SENSITIVITY_LOW", "medium": None, "high": "START_SENSITIVITY_HIGH"}[self.vad]
        aad = types.AutomaticActivityDetection(**({"start_of_speech_sensitivity": sens} if sens else {}))
        cfg = types.LiveConnectConfig(response_modalities=["AUDIO"], system_instruction=self.soul + "\nYou are only the voice. For every request call the ask_stonic tool and speak its result faithfully; never invent results.",
            speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self.voice))),
            input_audio_transcription=types.AudioTranscriptionConfig(), output_audio_transcription=types.AudioTranscriptionConfig(),
            tools=[types.Tool(function_declarations=[types.FunctionDeclaration(**{**self.TOOL, "parameters": types.Schema(type="OBJECT", properties={"request": types.Schema(type="STRING")}, required=["request"])})])],
            realtime_input_config=types.RealtimeInputConfig(automatic_activity_detection=aad))
        client = genai.Client(api_key=self.api_key, http_options=types.HttpOptions(api_version="v1beta")); _patch_sdk_handshake_timeout(); last: Exception | None = None
        for attempt in range(3):  # transient handshake timeouts are retried; auth/model errors are not
            try:
                self._cm = client.aio.live.connect(model=self.model, config=cfg); self.session = await self._cm.__aenter__(); last = None; break
            except Exception as e:
                last = e; self._cm = None; self.session = None
                if "timed out" not in str(e).lower() and not isinstance(e, (TimeoutError, asyncio.TimeoutError)): break
                await asyncio.sleep(1.0 + attempt)
        if last is not None:
            ls = str(last).lower(); hint = (" The network handshake with Google timed out 3 times — check VPN/proxy/antivirus web shield or try another network." if "timed out" in ls else " Google does not offer this model for Live to this key — use Test connection in Settings to see the Live models your key can use." if "404" in ls else " The key was rejected — check the key and that the Gemini API is enabled for its project." if any(c in ls for c in ("401", "403", "invalid")) else "")
            raise ProviderError(f"Gemini Live connection failed: {redact_text(str(last))[:300]}.{hint}", code="PROVIDER_ERROR") from last
        self._types = types
    async def send_audio(self, pcm):
        await self.session.send_realtime_input(audio=self._types.Blob(data=pcm, mime_type=f"audio/pcm;rate={IN_RATE}"))
    async def receive(self):
        try:
            while True:
                async for m in self.session.receive():
                    sc = getattr(m, "server_content", None)
                    if sc:
                        if getattr(sc, "interrupted", False): yield ("interrupted",)
                        mt = getattr(sc, "model_turn", None)
                        if mt:
                            for p in mt.parts or []:
                                if getattr(p, "inline_data", None) and p.inline_data.data: yield ("audio", p.inline_data.data)
                        it = getattr(sc, "input_transcription", None)
                        if it and it.text: yield ("user_text", it.text)
                        ot = getattr(sc, "output_transcription", None)
                        if ot and ot.text: yield ("model_text", ot.text)
                        if getattr(sc, "turn_complete", False): yield ("turn_complete",)
                    tc = getattr(m, "tool_call", None)
                    if tc:
                        for fc in tc.function_calls or []: yield ("tool_call", fc.id, fc.name, dict(fc.args or {}))
        except Exception as e:
            yield ("closed", redact_text(f"{type(e).__name__}: {e}")[:200])
    async def send_tool_response(self, call_id, name, result):
        await self.session.send_tool_response(function_responses=[self._types.FunctionResponse(id=call_id, name=name, response=result)])
    async def close(self):
        if self._cm:
            try: await self._cm.__aexit__(None, None, None)
            except Exception: pass
            self._cm = None; self.session = None

class VoiceService:
    def __init__(self, bus, settings_fn, secrets, on_user_request, soul_fn, mic: MicLike | None = None, speaker: SpeakerLike | None = None, session_factory=None):
        self.bus, self.settings_fn, self.secrets, self.on_user_request, self.soul_fn = bus, settings_fn, secrets, on_user_request, soul_fn
        self.mic, self.speaker = mic or SoundDeviceMic(), speaker or SoundDeviceSpeaker(); self.session_factory = session_factory or self._default_factory
        self.session: LiveSession | None = None; self.queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=50); self.tasks: list[asyncio.Task] = []
        self.frames = 0; self.last_frame = 0.0; self.running = False; self.level = 0.0; self.on_hint = lambda hint: None; self.speaking = False; self._reconnecting = False
        self.mic_device: str | None = None

    def config_problem(self) -> tuple[str, str] | None:
        g = self.settings_fn()["providers"]["geminiLive"]
        if not self.secrets.has("geminiLive", "api_key"): return ("Gemini Live API key is not set.", "settings/providers")
        if not g["modelId"]: return ("Gemini Live model ID is not set.", "settings/providers")
        return None

    async def _default_factory(self) -> LiveSession:
        g = self.settings_fn()["providers"]["geminiLive"]; s = self.soul_fn()
        return GeminiLiveSession(self.secrets.get("geminiLive", "api_key") or "", g["modelId"], g["voice"], g["vadSensitivity"], f"{s['identity']}\n{s['style']}")

    async def start(self, verify_timeout: float = 5.0) -> None:
        """Opens session + mic, then waits for REAL audio frames. Raises (and cleans up) on failure."""
        g = self.settings_fn()["providers"]["geminiLive"]
        try:
            self.session = await self.session_factory(); await self.session.connect(); self.bus.emit("voice.session_opened", {})
            self.speaker.start(g["outputDeviceId"]); self.mic_device = g["inputDeviceId"]; self.frames = 0; self.last_frame = 0.0; self.queue = asyncio.Queue(maxsize=50)
            try: self.mic.start(asyncio.get_running_loop(), self.queue, self.mic_device)
            except Exception as e: raise StonicError(f"Microphone could not be opened: {type(e).__name__}: {e}", code="MIC_UNAVAILABLE", hint="Check Windows Settings → Privacy → Microphone and the input device in Settings → Voice.") from e
            self.running = True; self.tasks = [asyncio.create_task(self._pump_mic()), asyncio.create_task(self._pump_session()), asyncio.create_task(self._watchdog())]
            t0 = time.monotonic()
            while self.frames < 3:
                if time.monotonic() - t0 > verify_timeout: raise StonicError("No audio frames arrived from the microphone within 5 seconds.", code="MIC_NO_AUDIO", hint="Check the selected input device and that the microphone is not muted or in use.")
                await asyncio.sleep(0.05)
            self.bus.emit("voice.audio_started", {"device": self.mic_device})
        except BaseException:
            await self.stop(); raise

    async def stop(self) -> None:
        self.running = False
        for t in self.tasks: t.cancel()
        for t in self.tasks:
            try: await t
            except BaseException: pass
        self.tasks = []
        for fn in (self.mic.stop, self.speaker.flush, self.speaker.stop):
            try: fn()
            except Exception: log.exception("voice cleanup step failed")
        if self.session:
            try: await asyncio.wait_for(self.session.close(), 3)
            except Exception: pass
            self.session = None
        self.speaking = False; self.level = 0.0; self.bus.emit("voice.stopped", {})

    async def _pump_mic(self):
        last_emit = 0.0
        while self.running:
            data = await self.queue.get(); self.frames += 1; self.last_frame = time.monotonic()
            rms = rms16(data) / 32768.0; self.level = min(1.0, rms * 6)
            if self.frames == 1: self.bus.emit("voice.audio_frame_received", {"first": True})
            now_ = time.monotonic()
            if now_ - last_emit > 0.06: last_emit = now_; self.bus.emit("voice.level", {"level": round(self.level, 3), "direction": "in"})
            if self.session and not self._reconnecting:
                try: await self.session.send_audio(data)
                except Exception as e: self.bus.emit("voice.send_failed", {"error": str(e)[:150]})

    async def _pump_session(self):
        while self.running:
            if not self.session: await asyncio.sleep(0.1); continue
            try:
                async for ev in self.session.receive():
                    if not self.running: return
                    k = ev[0]
                    if k == "audio":
                        if not self.speaking: self.speaking = True; self.on_hint("speaking")
                        self.speaker.play(self._resample_if_needed(ev[1])); self.bus.emit("voice.level", {"level": round(min(1.0, rms16(ev[1]) / 32768.0 * 5), 3), "direction": "out"})
                    elif k == "interrupted":
                        if self.settings_fn()["providers"]["geminiLive"]["allowInterruption"]: self.speaker.flush()
                        self.speaking = False; self.on_hint("listening"); self.bus.emit("voice.turn_ended", {"interrupted": True})
                    elif k == "user_text": self.bus.emit("voice.transcript", {"role": "user", "text": ev[1]}); self.on_hint("thinking")
                    elif k == "model_text": self.bus.emit("voice.transcript", {"role": "assistant", "text": ev[1]})
                    elif k == "turn_complete": self.speaking = False; self.on_hint("listening"); self.bus.emit("voice.turn_ended", {})
                    elif k == "tool_call": asyncio.create_task(self._handle_tool(ev[1], ev[2], ev[3]))
                    elif k == "closed": 
                        if self.running: await self._reconnect(ev[1])
                        break
            except asyncio.CancelledError: raise
            except Exception as e:
                if self.running: await self._reconnect(str(e)[:150])
    @staticmethod
    def _resample_if_needed(b: bytes) -> bytes: return b

    async def _handle_tool(self, call_id: str, name: str, args: dict):
        self.bus.emit("voice.turn_started", {"request": str(args.get("request", ""))[:200]}); self.on_hint("thinking")
        try: text = await self.on_user_request(str(args.get("request", "")))
        except asyncio.CancelledError: text = "Stopped."
        except Exception as e: text = f"I could not complete that: {getattr(e, 'message', str(e))[:200]}"
        if self.session and self.running:
            try: await self.session.send_tool_response(call_id, name, {"result": text})
            except Exception as e: self.bus.emit("voice.send_failed", {"error": str(e)[:150]})

    async def _reconnect(self, reason: str):
        if self._reconnecting or not self.running: return
        self._reconnecting = True; self.on_hint("reconnecting"); self.bus.emit("voice.reconnecting", {"reason": reason})
        try:
            if self.session:
                try: await asyncio.wait_for(self.session.close(), 2)
                except Exception: pass
            for attempt in range(6):
                if not self.running: return
                await asyncio.sleep(min(10, 1.5 * (2 ** attempt)))
                try: self.session = await self.session_factory(); await self.session.connect(); self.bus.emit("voice.reconnected", {}); self.on_hint("listening"); return
                except Exception as e: self.bus.emit("voice.reconnect_failed", {"attempt": attempt + 1, "error": str(e)[:150]})
            self.bus.emit("voice.session_lost", {}); self.on_hint("error_voice")
        finally: self._reconnecting = False

    async def _watchdog(self):
        """Never claim to be listening if audio frames stop arriving (mic unplugged/revoked)."""
        lost = False
        while self.running:
            await asyncio.sleep(0.5)
            stale = self.frames > 0 and time.monotonic() - self.last_frame > 2.0
            if stale and not lost: lost = True; self.bus.emit("voice.mic_lost", {}); self.on_hint("mic_lost")
            elif not stale and lost:
                lost = False; self.bus.emit("voice.mic_recovered", {}); self.on_hint("mic_recovered")
            elif stale:  # try to reopen the device periodically
                try: self.mic.stop(); self.mic.start(asyncio.get_running_loop(), self.queue, self.mic_device)
                except Exception: pass
                await asyncio.sleep(2.0)
