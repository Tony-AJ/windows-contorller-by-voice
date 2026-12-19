# ADR-0015: Admin actions behind the owner's voice and password

Status: accepted (2026-12-19)

## Context

Until now every SYSTEM-tier call (shutdown, services, firewall, installs) was refused. The owner wants a short list of
admin actions, allowed only for them: shut down or restart, install or uninstall apps (winget), start or stop Windows
services, and firewall on/off. A yes/no confirmation is not enough, because anyone near the laptop can say "yes", and
the model itself can be steered by a web page or a file (prompt injection). The laptop has no IR camera, fingerprint
reader or Windows Hello (`DeviceNotPresent`), so biometrics other than voice are not reliable; iris/face checks were
dropped.

## Decision

- **Voiceprint** (`jarvis --enroll-voice [DIR]`): the owner records 13 short lines (or imports audio files).
  - Speaker model: WeSpeaker ResNet34-LM (ONNX, 26.5 MB, VoxCeleb) on 80-bin Kaldi filterbanks with mean
    normalisation and no dither. Local only, CPU.
  - The voiceprint is the mean of the recordings' 256-d embeddings, saved in `.jarvis/voice/voiceprint.npz`.
  - Its pass mark is set per owner: a little under the owner's own leave-one-out match, kept between 0.55 and 0.70.
    In testing, a different voice scored at most 0.48 and the same voice about 0.86. The owner's real voiceprint:
    13 recordings, self-match 0.64-0.84, pass mark 0.65.
- **Admin password** (`jarvis --set-password`): always typed, never spoken (a spoken password would land in the
  transcript and STT logs). Only a salted scrypt hash (N=2^15, r=8, p=1) is stored, in `.jarvis/admin/password.json`.
  At least 8 characters; common ones refused. Five wrong tries lock it for 15 minutes, and the lock survives a restart.
  Changing it needs the current one.
- **Admin gate** (`jarvis --verify-me` tries it without doing anything):
  1. Jarvis shows (and in voice mode says) four fresh random digits: "Jarvis, verify me: seven four two nine". A
     recording of the owner from earlier cannot be replayed, because the digits change every time.
  2. Local faster-whisper must hear those digits in that order. The voice never goes to Groq, even when STT_ENGINE
     is groq.
  3. The voice must match the voiceprint.
  4. After two failed voice tries (a cold, a noisy room), the typed password: a terminal prompt, or in voice mode a
     small always-on-top password window.
- **Admin approver**: before every admin action the owner first says (or types) yes to the exact action, worded by
  the tool ("turn the Windows Firewall off for all networks (this leaves the computer less protected)"), then passes
  the gate. Nothing is cached: each admin action is checked on its own.
- **Agent rule**: admin tools are SYSTEM tier and marked `admin = True`. The policy still denies SYSTEM; only for an
  admin tool does the agent ask the approver. With no approver (evals, schedules, `--routine`), inside another
  action (a routine's step), or if the check itself crashes, the answer is no. Other SYSTEM calls (raw PowerShell
  that touches services, the registry or elevation) stay denied. Every check is in the audit log (`admin_gate`).
- **The actions** (`jarvis/tools/admin.py`), fixed command templates only:
  - `shutdown_pc`: `shutdown /s|/r /t N` with N from 30 s (default 60 s) to an hour, so "undo" (`shutdown /a`) can
    cancel it. Needs no elevation.
  - `install_app` / `uninstall_app`: winget, by exact package id only (`--id X --exact`, winget source), checked
    against a strict pattern and against `winget show` first. `find_package` (read only) looks ids up. The installer
    shows its own UAC prompt when it needs one.
  - `set_service` start/stop/restart: the name is resolved through `Get-Service` (passed in an environment variable),
    must match `[A-Za-z0-9_.-]+`, and then runs `net start|stop` elevated. Defender, the firewall service, Windows
    Update, RPC, the event log and other core services are never stopped. Undo starts/stops it again.
    `service_status` is read only.
  - `set_firewall` on/off for all or one profile: `netsh advfirewall set <profile> state on|off` elevated. Undo puts
    each profile back as it was. `firewall_status` is read only.
- **Elevation**: through the normal Windows UAC prompt (`Start-Process -Verb RunAs`), every time. Jarvis does not run
  as admin, keep admin credentials, or bypass UAC. A declined UAC prompt is reported and changes nothing.

## Consequences

- Admin actions need three things: the owner's yes, the owner's voice with fresh digits (or the password), and the
  UAC prompt. A web page that talks the model into "install X" reaches the owner's yes/no question, showing the exact
  package id.
- Voice is a convenience, not strong proof. A good live voice clone that says the right digits could pass; the UAC
  prompt and the spoken yes remain. Raise the pass mark or re-enrol if needed.
- `.jarvis/admin/password.json` and the voiceprint are as safe as the user account: malware running as the user could
  replace them. That malware could already do anything the user can, so this is accepted. Keep the account password
  and BitLocker on.
- Undo of an admin action (start the service again, firewall back on, cancel shutdown) runs without a new owner check,
  because it returns to a state the owner approved; elevation still shows UAC.
- New optional extra `speaker` (onnxruntime, huggingface_hub, kaldi-native-fbank, av). The model is downloaded once on
  first enrolment (26.5 MB).
