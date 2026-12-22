# Android Companion

The Android companion app (`android/`, package `com.mydive.companion`, Java, minSdk 26, target/compileSdk 34) mirrors the desktop indicator/status and lets the user send commands and hear the computer's spoken answers from the phone. It works over the internet through the desktop's HTTPS tunnel, not only on the local network.

## Current features

- **Main screen (redesigned in the desktop MyDive indicator style, one-screen compact layout):** header with connected computer name/status, a pulsing colored child-session dots row (`ChildDotsView`; tap opens the child-sessions screen) above a custom `IndicatorView` pill (dark rounded card, pulsing state dot, state label/detail, right-side actions badge, bottom wait-progress/session-context bar), a compact round push-to-talk «Говорить» button, the latest request and answer cards, and the typed-command input row. Everything fits the viewport height without a page scroll (`adjustResize` for the keyboard); the request and answer cards have flexible weighted heights and scroll internally (`transcript_scroll`/`answer_scroll`) when the text is long, resetting to the top on new content. Typography and paddings are compact, and the palette is a muted slate/dark-blue professional scheme (`#0A0F14` background, `#121922` cards, `#26313E` borders, `#5B84D6` accent, restrained semantic colors). The answer card has «Стоп» (stops phone playback of the current streamed answer without cancelling the desktop task) and «Повторить» (replays the latest complete spoken answer from the phone's local WAV cache; disabled until audio is received).
- **Separate screens via bottom navigation / back button:** «Журнал» shows a local session journal built from received snapshot/events (request, answer, notification, error and context/compaction entries with timestamps, up to 200 entries, local «Очистить»); «Сессии» lists active child sessions with activity color, name, role, current activity and context percentage; «Ещё» contains session context fill/usage (`context_text`/`context_progress`/`context_usage`), pause/resume (`toggle_pause`), «Остановить задачу» (`cancel`, also stops playback), compact context (`compact_context`), clear context (`clear_context`, confirmed) and Unpair.
- Push-to-talk voice input: press and hold the round «Говорить» button (turns green «Говорите…» while recording), release to send a 16 kHz mono 16-bit PCM WAV recording (`op="voice"`). The desktop transcribes it with the active STT module and queues the text as a normal user command; no phone wake word is required. A clip shorter than ~0.2 s is ignored. Typed text input (`op="command"`) stays on the main screen.
- Plays the computer's spoken answers on the phone: desktop speech emits `speech` (`start`/`end`/`stop`) and `audio` events containing base64url WAV chunks; `SpeechPlayer` plays them sequentially and stops on the desktop stop event or the answer «Стоп» button. `beginUtterance`/`enqueue`/`endUtterance` collect the latest utterance chunks and `replayLast`/`hasReplayAudio` power the local «Повторить» button.
- Pairing by QR code scan or pasted `mydive://pair?...` URI. The profile (desktop URL, name, pairing key) is stored locally encrypted with an Android Keystore-backed AES key (`SecureStore`). The desktop server/API/protocol is unchanged: the redesign uses the existing snapshot/events and RPC operations only.
- **Screen-lock and mute behavior:** while the Windows workstation is locked, the desktop ignores the computer microphone's wake word (input-desktop check + WTS session lock flag, forced re-check before any wake action), so the computer cannot be triggered by voice until unlocked. The desktop indicator's left-circle/tray mute toggle also disables wake-word/microphone listening on the computer; commands sent from the paired phone (typed `op="command"` and phone voice `op="voice"`, transcribed by desktop STT and queued as text commands) still execute while the computer is locked or muted.

## Desktop integration

- `src/mydive/companion/service.py` (`CompanionService`) owns the desktop identity, local encrypted RPC server, optional tunnel, event hub and callback wiring. `DesktopController` creates it at startup, publishes state/context/progress/wait progress/transcript/answer/notifications/errors/child sessions/speech events, and stops or reloads it when settings change or the app exits.
- Tray/indicator menu action «Подключить телефон…» opens the top-level `CompanionPairDialog` (`desktop/companion_ui.py`; parent `None` because `DesktopController` is a `QObject`, not a `QWidget`), which shows a QR code for the current HTTPS public URL, pairing URI, desktop name/id/key version, tunnel progress/error, connection state, «Копировать URI», «Повторить туннель» and «Новый ключ» (key rotation invalidates old QR codes).
- `runtime/voice.py` adds `VoiceAssistant.transcribe_remote_audio(wav_bytes)` (active STT, max 60 s, wake-prefix stripped) and `on_speech_event` streaming hooks around normal and interruptible speech playback.

## Pairing and transport security

- Pairing payload: `mydive://pair?v=1&id=<desktop_id>&name=<name>&url=<https-url>&key=<base64url-256-bit-key>&mode=<cloudflare|public|local>` (`companion/pairing.py`). Remote URLs must be absolute HTTPS without credentials/fragments; plain HTTP is accepted only in explicit `local` mode on loopback hosts.
- Public access: `companion.public_url` uses a fixed/reverse-proxied HTTPS URL with `mode="public"`. Otherwise `companion.tunnel = "cloudflare"` (default) runs a Cloudflare quick tunnel via `cloudflared.exe` (explicit `companion.cloudflared_path`, or auto-downloaded to `.mydive/bin/cloudflared.exe`) and maps the random `https://*.trycloudflare.com` URL into the QR code. `companion.tunnel = "none"` disables remote access unless `public_url` is set. The tunnel URL changes when restarted; rescan a fresh QR.
- Local RPC server binds `companion.host` (default `127.0.0.1`) and `companion.port` (default `39400`, falls back to a free port if busy). `GET /health` is unauthenticated and returns `ok`, `service`, `protocol` and server epoch time (`time`); `POST /api/v1/rpc` accepts only encrypted envelopes. The Android client calls `/health` before polling and synchronizes envelope timestamps to server time, so a phone clock offset does not cause false key failures.
- End-to-end encryption (`companion/crypto.py`, mirrored in Java `CompanionCrypto.java`): the phone and desktop share the 256-bit pairing key from the QR. Requests and responses are AES-256-GCM encrypted JSON envelopes with direction-specific keys derived by HKDF-SHA256 (`mydive-companion-v1` salt; `request`/`response` info), a 12-byte nonce, timestamp and AAD binding protocol version, timestamp, nonce and direction. The server enforces a 300 s timestamp window and a bounded replay-nonce guard (900 s TTL); tampered, replayed, wrong-key or wrong-direction envelopes are rejected with 401 carrying a diagnostic `reason` (logged in desktop activity and shown by the phone), while the phone signs/validates with the synchronized server clock. `CompanionCrypto.open(..., response=true)` derives the response key with `deriveKey(secret, !response)` (the derive helper's boolean means request), matching Python `direction="response"`. The tunnel/proxy only sees ciphertext and envelope metadata.
- Protocol limits: RPC body max 12 MiB, command max 8000 characters, voice audio max 4 MiB / 60 s, 16-bit mono WAV at 8000/16000/22050/44100/48000 Hz.
- Storage: desktop identity/key lives in `companion.path` (default `.mydive/companion.json`, untracked, never commit); phone profile is stored in app-private encrypted storage and removed on Unpair.

## RPC operations and events

- Operations: `ping`, `hello`, `snapshot`, `events` (long-poll with `since`/`timeout_s`; stale cursors get `reset=true` plus a fresh snapshot), `command` (`text`), `voice` (`audio` base64url WAV), `cancel`/`stop`, `pause`, `resume`, `toggle_pause`, `clear_context`, `compact_context`.
- Event types published by the desktop hub: `state`, `context`, `compacted`, `context_action`, `notification`, `error`, `speech`, `audio`. The hub keeps a bounded event ring (`companion.max_events`, default 150) and a current snapshot.
- Desktop callbacks wired in `DesktopController`: queue text command (`AssistantService.submit_text_command`), transcribe phone WAV (`AssistantService.transcribe_remote_audio`), cancel current task/answer, pause/resume/toggle, clear/compact context, and activity logging.

## Configuration (`[companion]`)

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Start the companion service in the desktop app. |
| `host` | `"127.0.0.1"` | Local bind address for the encrypted RPC server. |
| `port` | `39400` | Local RPC port (`0` = free port; busy port falls back to a free one). |
| `public_url` | `""` | Fixed public HTTPS URL (reverse proxy or named tunnel); overrides automatic tunnel. |
| `tunnel` | `"cloudflare"` | `cloudflare` quick tunnel or `none`. |
| `cloudflared_path` | `""` | Explicit `cloudflared.exe`; empty auto-downloads to `.mydive/bin`. |
| `name` | `""` | Desktop name shown on the phone; empty = computer hostname. |
| `path` | `".mydive/companion.json"` | Desktop identity/pairing key file (untracked). |
| `max_events` | `150` | Bounded event history size (10–1000). |

All keys are editable via the `settings` tool. Changing companion settings reloads the companion service (restarting server/tunnel and regenerating the QR when the URL changes).

## Building the Android APK

Requirements: JDK 17 and Android SDK platform 34 + build-tools (set `ANDROID_HOME` or `android/local.properties` with `sdk.dir=...`). Gradle wrapper is included.

```powershell
cd android
.\gradlew.bat assembleDebug
```

Output: `android\app\build\outputs\apk\debug\app-debug.apk`. For distribution copy it to `dist\companion\MyDiveCompanion-<version>.apk` (gitignored build artifact). The app version is in `android\app\build.gradle` (current `0.6.0`, `versionCode 5`).
At every release, also copy the APK to the user's Google Drive folder `G:\My Drive\Applications` with `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\copy_companion_to_drive.ps1` (reads `versionName` from `android/app/build.gradle`, copies `dist\companion\MyDiveCompanion-<version>.apk` when `G:` is mounted, and verifies SHA-256; pass `-Version` or `-ApkPath` to override).

## Tests

- `tests/test_companion.py` covers AES-GCM/HKDF envelopes, tamper/direction/expiry/replay rejection, pairing URI/QR validation, hub snapshot/dedup/long-poll/reset, encrypted RPC server and callbacks (commands, voice WAV validation/transcription, cancel/pause/resume/context), key rotation, invalid URL/disabled service, reload, tunnel URL parsing, voice speech-event streaming, remote transcription, pairing dialog QR/rotation, and selfcheck module availability.
- `tests/test_companion_android_ui.py` checks the Android redesign sources (custom `IndicatorView`/`ChildDotsView`, big round talk button, replay/stop buttons, separate journal/children/more screens, local journal and `SpeechPlayer` replay support, one-screen main layout with only the two in-card `ScrollView`s).
- Android Java crypto/wire format mirrors `companion/crypto.py` and `pairing.py`; the protocol version is `1`.

## Change plan

- Phone hands-free continuous listening with wake-word activation is planned for a future version; the current phone workflow is push-to-talk plus typed commands and live status/audio playback.
