# Zero

Zero is Ahmad's personal voice assistant — a JARVIS-style agent running locally. Say the wake word, speak, and Zero answers in a British voice with tool access (shell, files, web) behind a spoken-confirmation safety gate, and persistent memory.

Runs on **Windows** (CUDA/NVIDIA) and **macOS** (CPU/MPS, no CUDA required).

## Quickstart

### Windows setup

#### Prerequisites

1. **Python 3.10** — Zero's venv targets 3.10.
2. **espeak-ng** — Required by Kokoro TTS. Download the MSI from https://github.com/espeak-ng/espeak-ng/releases and install it. Verify: `espeak-ng --version`.
3. **CUDA GPU** — faster-whisper uses CUDA for transcription. CUDA 12.1 and cuDNN 9 must be installed.
4. **Claude Code subscription** — Zero uses the Claude Code CLI (subscription auth). Do **NOT** set `ANTHROPIC_API_KEY` — Zero asserts this key is unset and will refuse to start if it is set (to avoid accidental per-token billing).

#### Install

```powershell
# From the repo folder, e.g. %USERPROFILE%\zero
py -3.10 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install torch --index-url https://download.pytorch.org/whl/cu121
python -c "import openwakeword; openwakeword.utils.download_models()"
```

### macOS setup

```bash
brew install python@3.10 espeak-ng portaudio
cd zero && python3.10 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pip install torch torchaudio          # plain (CPU/MPS) build, no CUDA index on Mac
python -c "import openwakeword; openwakeword.utils.download_models()"
python -m zero                         # say "hey zero"
bash install.sh                        # optional: autostart via LaunchAgent
```

**macOS notes:**
- STT runs on **CPU** (no CUDA), so it is slower. Consider setting `[stt] model = "tiny"` or `"base"` in `config.toml` for speed.
- Do **NOT** set `ANTHROPIC_API_KEY` — Zero uses the Claude Code subscription; a set key causes startup failure.
- The custom wake model `zero/models/hey_zero.onnx` is committed (force-added; `*.onnx` is otherwise gitignored), and `config.toml` uses it by default, so a fresh clone wakes on **"hey zero"**. To use openWakeWord's built-in model instead, set `[wake] model = "hey_jarvis"`.
- `[stt] device = "auto"` (the default) auto-selects CUDA on Windows/NVIDIA and CPU on Mac — no manual change needed.

### Run (interactive voice mode)

```powershell
# Confirm ANTHROPIC_API_KEY is NOT set
Remove-Item Env:ANTHROPIC_API_KEY -ErrorAction SilentlyContinue

cd $env:USERPROFILE\zero
.\.venv\Scripts\python.exe -m zero
```

Say **"hey zero"** to wake Zero, then speak your request. After a reply Zero keeps listening for about 6.5 s, so you can follow up without the wake word.

### Run (text dev mode — no microphone needed)

```powershell
.\.venv\Scripts\python.exe -m zero --text
```

Type at the `you>` prompt; Zero replies in text (no TTS).

### Demo mode (showing Zero to a room)

```bash
python -m zero --demo            # or set [demo] enabled = true in config.toml
```

Demo mode is for events and screen shares:

- **Read-only tools only:** `Read`, `Glob`, `Grep`, `WebSearch`. `Bash`, `Write`, `Edit` and `WebFetch` are removed from the SDK options (`tools` / `allowed_tools` / `disallowed_tools`) and refused by the gate too.
- **No private memory:** the personal profile is not built, the `remember`/`recall` memory tools are not loaded, Claude Code user settings/CLAUDE.md are not loaded (`setting_sources=[]`), file tools may not read `~/.claude`, the memory vault or `data/zero.db`, the HUD's VAULT API is switched off, and turns are not logged.
- **Wake word on every turn:** the ~6.5 s follow-up window is off, so Zero won't act on room chatter.
- **Neutral prompt:** only the voice/manner part of `prompts/zero.md` is used, plus a demo line telling Zero not to discuss anything personal.

### HUD

Open `http://127.0.0.1:9911` in a browser after starting Zero (or run `python3 serve-hud.py` for a HUD-only preview on the same port). The HUD shows the current state (idle / listening / thinking / speaking) and the last activity. The WebSocket server runs on port 8765.

Both servers bind to localhost only. The WebSocket accepts connections only from the HUD's own origin (`http://127.0.0.1:9911` / `http://localhost:9911`) or from non-browser local clients with no `Origin` header, so other websites open in your browser can't read transcripts. The HTTP server rejects any `Host` header other than `127.0.0.1` / `localhost` on its port (DNS-rebinding guard).

The VAULT view reads Claude Code memory from `~/.claude/projects/<home-dir slug>/memory` and the wiki vault from `~/projects/claude-memory-vault/wiki` (or `~/Desktop/projects/calude code meomry/wiki`). Override with `ZERO_MEMORY_DIR` / `ZERO_VAULT_DIR`.

### Autostart at logon

Run once (as Administrator if needed):

```powershell
powershell -File $env:USERPROFILE\zero\install.ps1
```

`install.ps1` uses `$env:ZERO_DIR` if set, otherwise `%USERPROFILE%\zero`.

This registers a `StartZero` scheduled task that launches Zero at logon using `pythonw.exe` (no console window). To start it immediately without logging out:

```powershell
Start-ScheduledTask StartZero
```

To remove the task:

```powershell
Unregister-ScheduledTask -TaskName StartZero -Confirm:$false
```

## File layout

```
zero/
  config.py       load config.toml -> typed Config
  audio.py        Mic capture + playback (sounddevice, 16 kHz)
  wake.py         WakeListener (openWakeWord; custom hey_zero model) + FrameBuffer
  stt.py          Recorder (silero-vad endpoint) + Transcriber (faster-whisper CUDA)
  voice.py        Voice.speak() — Kokoro bm_george British, sentence streaming
  memory.py       SQLite store + remember/recall MCP tools
  gate.py         classify(tool, input) -> ALLOW/CONFIRM/DENY + PreToolUse hook
  confirm.py      whole-word yes/no + exit-phrase matching on transcripts (pure)
  brain.py        Brain — ClaudeSDKClient on subscription, persona + memory + gate
  hud.py          WebSocket server (8765) + HTTP server (9911, serves ui/)
  hud_api.py      read-only HUD API + Origin/Host checks
  orchestrator.py Wake->listen->think->speak loop; confirm gate; supervises
  __main__.py     Entrypoint: python -m zero  (or  python -m zero --text)
ui/
  index.html      Minimal JARVIS HUD (monochrome; full WebGL is Plan 4)
prompts/
  zero.md         Zero persona system prompt
config.toml       All tuneable parameters
data/
  zero.db         SQLite memory + conversation log (auto-created on first run)
```

## Configuration

Edit `config.toml` to tune Zero's behaviour:

| Section | Key | Default | Notes |
|---------|-----|---------|-------|
| `[wake]` | `model` | `zero/models/hey_zero.onnx` | Custom "hey zero" model; `hey_jarvis` for the built-in |
| `[wake]` | `threshold` | `0.5` | Raise to reduce false triggers |
| `[stt]` | `model` | `base` | `tiny`/`base`/`small`/`medium`/`large-v3` |
| `[brain]` | `model` | `sonnet` | Daily driver (alias, resolved by the Claude Code CLI) |
| `[brain]` | `opus_model` | `opus` | Used for a turn that matches `escalate_on` |
| `[brain]` | `trivial_model` | `haiku` | Short chit-chat / acks |
| `[hud]` | `http_port` | `9911` | Keeps the 911 (Porsche) reference; >1024 so no root needed |
| `[gate]` | `confirm_patterns` / `never_patterns` | see file | Extra layer on top of the built-in gate |
| `[demo]` | `enabled` | `false` | Demo mode (see above) |

### Safety gate

Every tool call goes through `zero/gate.py`:

- **Bash defaults to CONFIRM** (Zero asks out loud). It is allowed silently only when every command in the line is on a small read-only allowlist (`ls`, `pwd`, `cat`/`head`/`tail`/`wc` on non-secret paths, `echo`, `date`, `whoami`, `which`, `uname`, `git status/log/diff/show/branch`) and there is no redirection, command substitution, background job or `sudo`. `bash -c`/`sh -c` strings and `$(...)` bodies are checked recursively.
- **DENY outright:** reading secrets (`~/.ssh`, `~/.aws`, keychains, `.env`, …), piping into a shell or interpreter (`curl … | sh`), recursive delete of `/` or home, disk tools (`mkfs`, `dd of=/dev/…`), shutdown/reboot.
- `Write`/`Edit` always confirm. `Read`/`Glob`/`Grep`/`WebSearch`/`WebFetch` are allowed (secret paths excepted). Fetched web content can try to steer later commands, which is why shell commands need a spoken yes.
- A spoken confirmation counts only if it is short (≤ 6 words), contains a whole-word yes ("yes", "do it", "go ahead", …) and no negation or hedge ("no", "not", "don't", "stop", "cancel", "wait", "never", "but", …). Silence is a no.

## ANTHROPIC_API_KEY — must be unset

Zero uses the Claude Code subscription (not direct API billing). If `ANTHROPIC_API_KEY` is present in the environment, Zero will raise `SubscriptionKeyError` at startup and refuse to run. This is intentional — it prevents accidental per-token charges.

To check: `$env:ANTHROPIC_API_KEY` should be empty or unset.

## Running tests

```powershell
pip install -r requirements-dev.txt

# Fast tests (no mic, GPU or Claude calls)
.\.venv\Scripts\python.exe -m pytest -m "not manual" tests/ -v

# Hardware/subscription smoke tests (mic, GPU, Claude)
.\.venv\Scripts\python.exe -m pytest -m manual tests/ -v
```

The `manual` marker is registered in `pytest.ini`. Some fast tests still load models on first run (openWakeWord, the sentence-transformers embedder), which may download them.

## What's next (follow-on plans)

- **Plan 2:** Semantic recall (embeddings), auto-capture memory from conversation, vault profile sync.
- **Plan 3:** Barge-in (interrupt speaking), full supervision/audit log, resilience polish.
- **Plan 4:** Full WebGL HUD (the real JARVIS look).
- **Task 11 (optional):** Custom "Zero" wake word (~1 hr synthetic training via openWakeWord Colab).
