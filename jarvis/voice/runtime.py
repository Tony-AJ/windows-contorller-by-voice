"""Build and run the voice assistant from settings (`jarvis --voice`)."""

from __future__ import annotations

import os
import threading
import time

from jarvis.config import Settings


def chime() -> None:
    import winsound

    threading.Thread(target=winsound.Beep, args=(988, 90), daemon=True).start()


def run_voice(settings: Settings, build_session, tray: bool = True, speak: bool = True) -> int:
    """`build_session(confirmer)` returns a Session whose agent uses that confirmer."""
    from jarvis.voice import stt as stt_mod
    from jarvis.voice.assistant import VoiceAssistant
    from jarvis.voice.audio import MicStream
    from jarvis.voice.confirm import VoiceConfirmer
    from jarvis.voice.endpoint import Endpointer, silero_vad
    from jarvis.voice.tts import NullTTS, SapiTTS
    from jarvis.voice.wake import WakeWord

    t0 = time.perf_counter()
    print("Loading voice models...")
    engine = "local" if settings.local_only else settings.stt_engine  # privacy mode: audio never leaves the laptop
    transcriber = stt_mod.build(engine, settings.stt_model, os.environ.get("GROQ_API_KEY", ""))
    tts = SapiTTS(settings.tts_voice, settings.tts_rate) if speak else NullTTS()
    wake = WakeWord(threshold=settings.wake_threshold)
    endpointer = Endpointer(silero_vad())
    mic = MicStream()

    holder: dict = {}
    confirmer = VoiceConfirmer(
        speak=lambda text: tts.say(text, block=True),
        listen=lambda: holder["assistant"].listen_once(),
    )
    from jarvis.security.admin_gate import voice_approver

    def admin_audio():
        return holder["assistant"].listen_audio_once(no_speech_s=10.0)  # time to answer after the beep

    def admin_text() -> str:
        audio = admin_audio()
        return holder["assistant"].stt.transcribe(audio) if audio is not None else ""

    def admin_cue() -> None:
        time.sleep(0.15)  # let Jarvis's own voice die away first
        chime()

    admin = voice_approver(
        settings.data_dir,
        speak=lambda text: tts.say(text, block=True),
        listen_text=admin_text,
        listen_audio=admin_audio,
        cue=admin_cue,
    )
    session = build_session(confirmer, admin)
    assistant = VoiceAssistant(
        mic, wake, endpointer, transcriber, tts, session.handle, chime=chime, follow_up_s=settings.follow_up_s
    )
    holder["assistant"] = assistant

    icon = None
    if tray:
        from jarvis.voice.tray import Tray

        def pause(paused: bool) -> None:
            assistant.paused = paused
            if paused:
                tts.stop()

        icon = Tray(on_pause=pause, on_quit=assistant.shutdown).start()
        assistant.on_state = icon.show

    hotkey = None
    if settings.hotkey:
        from jarvis.voice.hotkey import Hotkey

        hotkey = Hotkey(settings.hotkey, assistant.request_wake).start()
        if hotkey.error:
            print(f"Push-to-talk off: {hotkey.error}.")
            hotkey = None

    from jarvis import notices

    feed = None
    if "meetings" in settings.notices and settings.calendar_url:
        from jarvis.calendar_feed import CalendarFeed

        try:
            feed = CalendarFeed(settings.calendar_url, settings.data_dir / "calendar.ics")
        except ValueError:
            print("Meeting notices off: CALENDAR_URL is not a calendar link.")
    notifier = notices.build(settings.notices, lambda text: tts.say(text), settings.battery_warn, feed,
                             settings.meeting_warn)  # fmt: skip
    if notifier:
        notifier.start()

    keys = f", or press {settings.hotkey}" if hotkey else ""
    print(f"Ready in {time.perf_counter() - t0:.1f} s (STT {transcriber.name}). Say 'Hey Jarvis'{keys}.")
    from jarvis import crash

    crash_log = settings.data_dir / "crash.log"
    crash.install(crash_log)

    def restart_audio() -> None:  # a fresh input stream picks up a reconnected or changed microphone
        mic.stop()
        time.sleep(1.0)
        mic.start()
        endpointer.reset()
        assistant.set_state(assistant.state.__class__.IDLE)

    mic.start()
    try:
        crash.supervise(assistant.run, restart_audio, crash_log, say=print)
    except KeyboardInterrupt:
        print()
    finally:
        mic.stop()
        tts.close()
        if hotkey:
            hotkey.stop()
        if notifier:
            notifier.stop()
        if icon:
            icon.stop()
    return 0
