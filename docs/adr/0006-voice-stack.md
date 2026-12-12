# ADR-0006: Voice stack

Status: accepted (2026-12-12)

## Decision
All local by default, chosen for a laptop with little free disk and no CUDA libraries:

| Part | Choice | Size / speed measured |
|---|---|---|
| Wake word | openWakeWord, pretrained `hey_jarvis` (ONNX) | ~9 MB of models; 0 false wakes on 4 min of other speech except phrases containing "Jarvis" |
| End of speech | Silero VAD (bundled with openWakeWord), 0.8 s silence ends a request | 80 ms frames |
| Speech to text | faster-whisper `base`, CPU int8 (model already cached) | 0.6-0.8 s for a 2-4 s command; `small` 1.7 s |
| Text to speech | Windows SAPI voices (Zira, Hazel) | no download; interrupt in ~94 ms |
| Tray | pystray | state colour, pause, quit |

Options kept behind settings: `STT_ENGINE=groq` (hosted whisper-large-v3-turbo; audio leaves the machine), `STT_MODEL=small`, `FOLLOW_UP_S` (listen after a reply without the wake word; off by default to avoid acting on background talk).

A **fast path** (regex intents) sends about 15 of the 35 Phase 1 commands straight to their tool with no LLM call. It still goes through validation, the policy gate, confirmation and the audit log. Anything compound or unclear goes to the agent.

Barge-in: the wake word is checked on every frame, including while Jarvis is thinking or speaking. Saying it stops speech and discards the pending answer.

Spoken confirmation: Jarvis asks "Should I ...? Say yes or no." Only a clear yes with no negation counts; silence, noise or anything else is no.

## Not chosen (yet)
- GPU whisper: needs ~1 GB of CUDA pip packages; CPU `base` is already fast enough.
- Piper / Kokoro TTS: better voices, extra download. Easy to add behind the same `say/stop` interface.
- Porcupine: better accuracy, needs a licence key.

## Consequences
- Spoken file names are error-prone ("notes dot txt" becomes `notes.text`). Phase 3's file index should resolve names against real files.
- SAPI voices sound robotic; a TTS upgrade is a contained change.
