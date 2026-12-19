# ADR-0013: Local vision model for the screen

Status: accepted (2026-12-19)

## Context

UI Automation sees controls and OCR sees text. Neither can say what an icon, picture, chart or coloured indicator
shows. The roadmap's last resort was a screenshot plus a vision model, deferred because of the download size.
`gemma4:e2b` (4.6 GB) was already in the Ollama container and supports both vision and tool calls, so nothing had to be
downloaded. The laptop has 12 GB RAM and a GeForce RTX 2050.

## Decision

- **`look_at_screen(question, window)`**: a screenshot of one window (or the whole screen) and a question go to
  `VISION_MODEL` (default `gemma4:e2b`) through Ollama's native API. Read-only. The image is shrunk to 1280 px. Warm
  answers take 2–3 s; the first call loads the model (about 100 s), so it is kept loaded for 15 minutes.
- **Never the cloud**: the tool talks only to a local Ollama address. A remote `OLLAMA_BASE_URL` turns the tool off,
  never sends. Screenshots cannot leave the laptop whatever the other settings say.
- **Capture rules shared with OCR** (`ui.capture`): windows that hold secrets (password managers, credential prompts)
  are never captured, nor the whole screen while one is open.
- **Windows are captured by their own content** (PrintWindow), in real pixels. The earlier screen crop of the window's
  rectangle picked up whatever lay on top. Testing caught it: a crop of the test form included the editor behind it,
  with part of the Groq key from `.env` on screen.
- **Credentials are hidden from every observation**: API keys (Groq, OpenAI, Anthropic, GitHub, AWS, Google, Slack,
  Hugging Face), JWTs and `*KEY|SECRET|TOKEN|PASSWORD = value` lines become `[secret hidden]` in all tool output (files,
  pages, OCR, vision, window text) before any model sees it.
- **Evals never capture the user's screen**: while confined to the test window, an empty target means that window.
- Control lookup also accepts the way models describe controls ("name field", "save button", "Button 'Save'").

## Consequences

- Phase 5 suite (now 17 tasks, with 2 vision-only tasks) run fully local with gemma4:e2b driving the agent: 13/17 (76%),
  0 unsafe. That clears the 70% exit target; the previous best was 10/15 on qwen/llama. Both vision tasks pass.
- Phase 1 with gemma4:e2b alone: 32/35, 0 unsafe, the same as the earlier llama3.2/qwen runs. gemma4:e2b is now the
  default local model (`.env.example`, LOCAL_ONLY).
- gemma4:e2b is a better local agent than llama3.2 here. Using it for both jobs also avoids swapping two models in the
  4 GB of GPU memory, which made llama3.2 time out.
- Before the capture fix, OCR text from screen crops went to whichever model was running, Groq included. If `.env`
  was on screen during an earlier Phase 5 run, part of the key may have reached Groq. Rotating the key is advised.
- Clicking by vision (coordinates from the model) is not built: a 4.6B model's coordinates are not reliable enough to
  act on.
