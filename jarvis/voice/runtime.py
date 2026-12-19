"""Build and run the voice assistant from settings (`jarvis --voice`)."""

from __future__ import annotations

import os
import threading
import time

from jarvis.config import Settings


def chime() -> None:
    import winsound

    threading.Thread(target=winsound.Beep, args=(988, 90), daemon=True).start()


class VoiceRuntime:
    """Every voice part (mic, wake word, STT, TTS, hotkey, notices) built from settings, run on any thread.

    `build_session(confirmer, admin_approver)` returns the Session voice turns go to. `wrap_handle` lets the app see
    each voice turn; `log` receives the console lines; `on_state` the listening state.
    """

    def __init__(self, settings: Settings, build_session, speak: bool = True, log=print, wrap_handle=None,
                 on_state=None):  # fmt: skip
        from jarvis.voice import stt as stt_mod
        from jarvis.voice.assistant import VoiceAssistant
        from jarvis.voice.audio import MicStream
        from jarvis.voice.confirm import VoiceConfirmer
        from jarvis.voice.endpoint import Endpointer, silero_vad
        from jarvis.voice.tts import NullTTS, SapiTTS
        from jarvis.voice.wake import WakeWord

        self.settings = settings
        self.log = log
        t0 = time.perf_counter()
        log("Loading voice models...")
        engine = "local" if settings.local_only else settings.stt_engine  # privacy mode: audio never leaves the laptop
        transcriber = stt_mod.build(engine, settings.stt_model, os.environ.get("GROQ_API_KEY", ""))
        self.tts = tts = SapiTTS(settings.tts_voice, settings.tts_rate) if speak else NullTTS()
        wake = WakeWord(threshold=settings.wake_threshold)
        self.endpointer = Endpointer(silero_vad())
        self.mic = MicStream()

        holder: dict = {}
        confirmer = VoiceConfirmer(
            speak=lambda text: tts.say(text, block=True),
            listen=lambda: holder["assistant"].listen_once(),
            log=log,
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
            log=log,
        )
        self.session = build_session(confirmer, admin)
        handle = wrap_handle(self.session.handle) if wrap_handle else self.session.handle
        self.assistant = assistant = VoiceAssistant(
            self.mic, wake, self.endpointer, transcriber, tts, handle, log=log, chime=chime,
            follow_up_s=settings.follow_up_s,
        )  # fmt: skip
        holder["assistant"] = assistant
        self._state_listeners = [on_state] if on_state else []
        assistant.on_state = self._state_changed

        self.hotkey = None
        if settings.hotkey:
            from jarvis.voice.hotkey import Hotkey

            self.hotkey = Hotkey(settings.hotkey, assistant.request_wake).start()
            if self.hotkey.error:
                log(f"Push-to-talk off: {self.hotkey.error}.")
                self.hotkey = None

        from jarvis import notices

        feed = None
        if "meetings" in settings.notices and settings.calendar_url:
            from jarvis.calendar_feed import CalendarFeed

            try:
                feed = CalendarFeed(settings.calendar_url, settings.data_dir / "calendar.ics")
            except ValueError:
                log("Meeting notices off: CALENDAR_URL is not a calendar link.")
        self.notifier = notices.build(settings.notices, lambda text: tts.say(text), settings.battery_warn, feed,
                                      settings.meeting_warn)  # fmt: skip
        keys = f", or press {settings.hotkey}" if self.hotkey else ""
        log(f"Ready in {time.perf_counter() - t0:.1f} s (STT {transcriber.name}). Say 'Hey Jarvis'{keys}.")

    def add_state_listener(self, listener) -> None:
        self._state_listeners.append(listener)

    def _state_changed(self, state) -> None:
        for listener in list(self._state_listeners):
            try:
                listener(state)
            except Exception:  # a display must not stop listening
                pass

    def set_paused(self, paused: bool) -> None:
        self.assistant.paused = paused
        if paused:
            self.tts.stop()
        self._state_changed(self.assistant.state)

    def run(self) -> None:
        """Blocks until stop(); restarts the microphone after audio errors."""
        from jarvis import crash

        crash_log = self.settings.data_dir / "crash.log"
        crash.install(crash_log)
        if self.notifier:
            self.notifier.start()

        def restart_audio() -> None:  # a fresh input stream picks up a reconnected or changed microphone
            self.mic.stop()
            time.sleep(1.0)
            self.mic.start()
            self.endpointer.reset()
            self.assistant.set_state(self.assistant.state.__class__.IDLE)

        self.mic.start()
        try:
            crash.supervise(self.assistant.run, restart_audio, crash_log, say=self.log)
        finally:
            self.close()

    def stop(self) -> None:
        self.assistant.shutdown()

    def close(self) -> None:
        self.mic.stop()
        self.tts.close()
        if self.hotkey:
            self.hotkey.stop()
            self.hotkey = None
        if self.notifier:
            self.notifier.stop()
            self.notifier = None


def run_voice(settings: Settings, build_session, tray: bool = True, speak: bool = True) -> int:
    """`jarvis --voice`: voice only, in the console, with the tray icon."""
    runtime = VoiceRuntime(settings, build_session, speak=speak)
    icon = None
    if tray:
        from jarvis.voice.tray import Tray

        icon = Tray(on_pause=runtime.set_paused, on_quit=runtime.stop).start()
        runtime.add_state_listener(icon.show)
    try:
        runtime.run()
    except KeyboardInterrupt:
        print()
    finally:
        if icon:
            icon.stop()
    return 0
