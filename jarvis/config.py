"""Settings from the environment, with `.env` at the repository root as a fallback."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_dotenv() -> None:
    path = ROOT / ".env"
    if path.exists():
        from dotenv import load_dotenv

        load_dotenv(path, override=False)  # real environment wins


def _get(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class Settings:
    llm_provider: str = "groq"
    llm_model: str = ""
    llm_fallback_provider: str = ""
    llm_fallback_model: str = ""
    ollama_base_url: str = ""
    llm_temperature: float = 0.0
    llm_max_tokens: int = 1024
    llm_timeout_s: float = 60.0
    agent_max_steps: int = 8
    agent_max_input_tokens: int = 32000
    data_dir: Path = ROOT / ".jarvis"
    stt_engine: str = "local"  # local (faster-whisper on CPU) | groq
    stt_model: str = "base"  # tiny | base | small (already cached locally)
    wake_threshold: float = 0.5
    tts_voice: str = "zira"  # part of a Windows voice name: zira, hazel, david
    tts_rate: int = 1  # -10..10
    follow_up_s: float = 0.0  # >0: listen this long after a reply without the wake word
    hotkey: str = "ctrl+alt+j"  # push-to-talk; empty disables
    notices: str = ""  # opt-in proactive notices, comma-separated: battery
    battery_warn: int = 20
    local_only: bool = False  # privacy: no cloud LLM or speech-to-text; nothing you say or see leaves the laptop
    confirm_from: str = "destructive"  # destructive (default) | reversible: also confirm every change
    calendar_url: str = ""  # private iCal link of a published calendar (a secret)
    meeting_warn: int = 5  # minutes before a meeting, for NOTICES=meetings
    vision_model: str = "gemma4:e2b"  # local Ollama model that looks at screenshots; "off" disables

    @classmethod
    def from_env(cls) -> Settings:
        _load_dotenv()
        data_dir = Path(_get("JARVIS_DATA_DIR", ".jarvis"))
        if not data_dir.is_absolute():
            data_dir = ROOT / data_dir
        return cls(
            llm_provider=_get("LLM_PROVIDER", "groq"),
            llm_model=_get("LLM_MODEL"),
            llm_fallback_provider=_get("LLM_FALLBACK_PROVIDER"),
            llm_fallback_model=_get("LLM_FALLBACK_MODEL"),
            ollama_base_url=_get("OLLAMA_BASE_URL"),
            llm_temperature=float(_get("LLM_TEMPERATURE", "0")),
            llm_max_tokens=int(_get("LLM_MAX_TOKENS", "1024")),
            llm_timeout_s=float(_get("LLM_TIMEOUT_S", "60")),
            agent_max_steps=int(_get("AGENT_MAX_STEPS", "8")),
            agent_max_input_tokens=int(_get("AGENT_MAX_INPUT_TOKENS", "32000")),
            data_dir=data_dir,
            stt_engine=_get("STT_ENGINE", "local"),
            stt_model=_get("STT_MODEL", "base"),
            wake_threshold=float(_get("WAKE_THRESHOLD", "0.5")),
            tts_voice=_get("TTS_VOICE", "zira"),
            tts_rate=int(_get("TTS_RATE", "1")),
            follow_up_s=float(_get("FOLLOW_UP_S", "0")),
            hotkey=_get("HOTKEY", "ctrl+alt+j"),
            notices=_get("NOTICES", ""),
            battery_warn=int(_get("BATTERY_WARN", "20")),
            local_only=_get("LOCAL_ONLY", "0").lower() in ("1", "true", "yes", "on"),
            confirm_from=_get("CONFIRM_FROM", "destructive").lower(),
            vision_model=_get("VISION_MODEL", "gemma4:e2b"),
            calendar_url=_get("CALENDAR_URL"),
            meeting_warn=int(_get("MEETING_WARN", "5")),
        )
