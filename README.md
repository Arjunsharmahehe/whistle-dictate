<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://shieldcn.dev/header/gradient.svg?title=whistle-dictate&subtitle=Local+voice+dictation+for+Hyprland+with+Cactus+Whistle&align=center&mode=dark" />
    <img alt="whistle-dictate, local voice dictation for Hyprland with Cactus Whistle" src="https://shieldcn.dev/header/gradient.svg?title=whistle-dictate&subtitle=Local+voice+dictation+for+Hyprland+with+Cactus+Whistle&align=center&mode=light" />
  </picture>
</p>

<p align="center">
  <a href="https://github.com/Arjunsharmahehe/whistle-dictate"><img alt="GitHub stars" src="https://shieldcn.dev/github/stars/Arjunsharmahehe/whistle-dictate.svg?variant=secondary" /></a>
  <a href="https://github.com/Arjunsharmahehe/whistle-dictate/actions"><img alt="CI status" src="https://shieldcn.dev/github/ci/Arjunsharmahehe/whistle-dictate.svg?variant=secondary&branch=main" /></a>
  <a href="https://github.com/Arjunsharmahehe/whistle-dictate/commits/main"><img alt="last commit" src="https://shieldcn.dev/github/last-commit/Arjunsharmahehe/whistle-dictate.svg?variant=secondary" /></a>
  <a href="https://github.com/Arjunsharmahehe/whistle-dictate/releases/latest"><img alt="latest release" src="https://shieldcn.dev/github/v/release/Arjunsharmahehe/whistle-dictate.svg?variant=secondary" /></a>
  <a href="https://www.python.org/downloads/"><img alt="python 3.11+" src="https://shieldcn.dev/badge/python-3.11+-3776AB.svg?variant=secondary&logo=python" /></a>
  <a href="https://hyprland.org"><img alt="platform Hyprland Wayland" src="https://shieldcn.dev/badge/platform-hyprland_wayland-2EA043.svg?variant=secondary&logo=linux" /></a>
  <a href="https://github.com/Arjunsharmahehe/whistle-dictate/blob/main/LICENSE"><img alt="license MIT" src="https://shieldcn.dev/github/license/Arjunsharmahehe/whistle-dictate.svg?variant=secondary" /></a>
</p>

<p align="center"><em>Press a hotkey, speak, press again. Your words appear at the cursor. Local by default, with built-in cleanup and opt-in Groq cloud accuracy.</em></p>

<p align="center">
  <img src="docs/demo.gif" alt="Demo: hotkey starts the glass recording card, speaking, then transcribed text appears at the cursor" width="720" />
</p>

**whistle-dictate** is Hex-like voice dictation for Hyprland, in Python. By default it uses [Cactus Whistle](https://cactuscompute.com/blog/whistle), a 16.9 MB on-device model (en/de/fr/es/it/nl/pl), plus a bundled Unfiller cleanup tagger that removes fillers, repetitions, false starts and self-repairs before pasting. Everything runs locally and nothing leaves the machine. Groq's hosted Whisper (`whisper-large-v3-turbo`) is opt-in: set `allow_cloud = true` plus a `GROQ_API_KEY`, and when online it uses the cloud for higher accuracy, falling back to local on any failure. Live glass recording card, global toggle hotkey, paste at cursor. Inspired by [anomalyco/hex](https://github.com/anomalyco/hex). Hex only loads GGUF Parakeet/Whisper models via `transcribe.cpp`, while Whistle is a `.cact` for the Cactus engine, so this project exists.

## Contents

- [Where it works](#where-it-works)
- [Quickstart](#quickstart)
- [Hyprland binds](#hyprland-binds)
- [Usage](#usage)
- [Config](#config)
- [Backends](#backends)
- [Footprint](#footprint)
- [Troubleshooting](#troubleshooting)
- [Tests](#tests)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [License](#license)

## Where it works

| Environment | Status | Notes |
|---|---|---|
| Hyprland 0.57+ (Wayland, Linux) | ✅ Supported | Toggle binds, `wtype` typing, GTK glass card, Noctalia OSD |
| Other Wayland compositors | 🟡 Untested | `wtype` + `wl-copy` path is compositor agnostic |
| X11 / macOS / Windows | 🔲 Roadmap | Backend seams exist; contributions welcome |

Paste order on Linux: `wtype` (direct typing) then `wl-copy` + `hyprctl sendshortcut CTRL,V` (terminals get `CTRL_SHIFT,V`). If the keystroke never lands, the text stays in your clipboard with a nudge to press `Ctrl+V`.

## Quickstart

Requirements: Arch/Hyprland, Python 3.11+ via [uv](https://docs.astral.sh/uv/), PipeWire mic.

```bash
yay -S wtype wl-clipboard
/usr/bin/python3 -c "import gi, cairo; print('overlay deps ok')"  # Arch: python-gobject gtk3 python-cairo

git clone https://github.com/Arjunsharmahehe/whistle-dictate.git
cd whistle-dictate
uv sync
uv run whistle-dictate mic-test      # speak, bars should move
uv run whistle-dictate warm          # download whistle.cact (~16.9 MB) + preload cleanup
uv run whistle-dictate listen --duration 5   # end to end, no binds needed
```

Then wire the hotkey ([below](#hyprland-binds)): press it, speak, press again. Text appears at the cursor.

Step by step with expected outputs: [`docs/SETUP.md`](docs/SETUP.md).

## Hyprland binds

Toggle is recommended. Hyprland 0.57 Lua has no `bindr` hold to talk, and Hex docs agree release timing is unreliable with modifiers.

```ini
bind = ALT, Space, exec, ~/.local/bin/whistle-dictate toggle
bind = CTRL, Space, exec, ~/.local/bin/whistle-dictate toggle
bind = , End, exec, ~/.local/bin/whistle-dictate toggle

windowrule = float, title:^(wd-osd.*)$
windowrule = nofocus, title:^(wd-osd.*)$
```

Lua equivalent: `hl.bind("ALT + Space", hl.dsp.exec_cmd(WD .. " toggle"))`, plus `hl.exec_cmd(WD .. " warm")` at login so the first dictation is instant. Full example: [`hyprland.conf.example`](hyprland.conf.example).

Prefer keys without Alt where possible. Alt leaks to Electron apps and steals focus. Never hold modifiers during paste.

## Usage

```bash
whistle-dictate toggle                # one key: start, then stop+paste
whistle-dictate start                 # begin recording
whistle-dictate stop                  # stop + transcribe + paste
whistle-dictate stop --print          # print instead of only pasting
whistle-dictate cancel                # discard recording
whistle-dictate listen --duration 5   # blocking test (no binds needed)
whistle-dictate transcribe clip.wav [--words --json]
whistle-dictate status [--json]
whistle-dictate history [--limit 20]
whistle-dictate paste-last
whistle-dictate devices               # list mic devices
whistle-dictate mic-test              # live level meter
```

While recording, a top center glass card shows a pulsing dot, a live timer, and a 24 band spectrum. On stop it sweeps to transcribing, then fades. Pasted text is the confirmation. Errors and silence get a short card. Nothing steals focus and clicks pass through.

## Config

`~/.config/whistle-dictate/config.toml` (auto seeded on first run, see `config.example.toml`):

```toml
# language = "en"   # None = auto-detect (en/de/fr/es/it/nl/pl)
# keywords = ["Siobhan", "Krzysztof"]  # vocabulary biasing
# paste_method = "auto"  # auto | hyprland | wtype | clipboard | stdout
# transcriber = "auto"  # auto (cloud when allow_cloud=true, else local) | whistle | groq
# allow_cloud = true  # opt in to Groq cloud; default false = local only
# groq_api_key = "gsk_..."  # or export GROQ_API_KEY — https://console.groq.com/keys
# groq_model = "whisper-large-v3-turbo"  # or "whisper-large-v3" for best accuracy
# audio_source = "sounddevice"
# notifier = "auto"  # auto | noctalia | noop
# overlay = true     # false = headless, saves ~65 MB
# mic = null  # sounddevice index or name substring (see `devices`)
# sensitivity = 1.0  # spectrum gate strictness, 0.3..3.0
# cleanup = true   # built-in Unfiller filter; set false to disable
# cleanup_model = null  # optional ONNX dir override; default is bundled
# cleanup_profile = "safe"  # safe | strict
# cleanup_tokenizer = "pruned"  # bundled low-memory tokenizer
```

Get a key at https://console.groq.com/keys, then `export GROQ_API_KEY=gsk_...`
(or set `groq_api_key` in config; config wins over env, `chmod 600` the file).
Cloud is opt-in: also set `allow_cloud = true`. Without it — or without a key,
or offline — `auto` behaves exactly like `whistle`: local-only, nothing leaves
the machine. `transcriber = "whistle"` pins local-only even when cloud is
allowed.

`allow_cloud = false` is the default and the hard guarantee: the Groq path is
skipped even when a key is present, and even the connectivity probe is not
attempted. Everything stays local.

Verify the cloud path (opt-in; fallback is silent by design, so check explicitly):

```bash
whistle-dictate status --json   # groq.allowed=true, groq.effective=groq when online
whistle-dictate warm            # "whistle ready + Groq whisper-large-v3-turbo reachable"
whistle-dictate transcribe clip.wav --json  # "engine": "groq" on cloud, "fallback": true on local
```

### Built-in Unfiller cleanup

Cleanup is **enabled by default**: a local Unfiller tagger runs between the
speech-to-text result and the paste. It removes fillers, repetitions, false
starts and self-repairs by deleting spans only; it cannot rewrite, reorder or
insert words. A cleanup failure falls back to the raw transcript, so dictation
never fails because of it.

The Unfiller runtime and pruned ONNX int8 model are bundled in the package, so
no separate Unfiller checkout or optional install is needed:

```bash
uv sync
uv run whistle-dictate warm   # preloads Whistle and the bundled Unfiller model
```

To disable cleanup in `~/.config/whistle-dictate/config.toml`:

```toml
cleanup = false
```

`cleanup_profile = "safe"` is the default; `"strict"` keeps more ambiguous
lead-ins. Advanced users can override the bundled model with `cleanup_model`
or `UNFILLER_ONNX_DIR`. The bundled model supports `en`, `de`, `fr` and `hi`;
other languages pass through raw. The filter is text-only and never sends
audio anywhere. `status --json` shows `cleanup.{enabled,model,profile,tokenizer,runtime}`.
History lives in `~/.local/share/whistle-dictate/history.jsonl` (private, outside the repo). Ephemeral state in `$XDG_RUNTIME_DIR/whistle-dictate/`. Paste debug log at `~/.local/share/whistle-dictate/paste-debug.log`.

## Backends

Same flow on every OS, different backends. Only Hyprland/Linux is fully wired. Adding a platform is one file implementing the 2 to 4 method `Protocol` plus one factory line. `status --json` shows the resolved platform and backends.

| Surface | Today | Future |
|---|---|---|
| Transcription (`transcribers/`) | `auto` (local `whistle` by default; Groq `whisper-large-v3-turbo` when `allow_cloud = true` + online + key) | macOS Speech, Windows SAPI |
| Audio (`audio_sources/`) | `sounddevice` | coreaudio, wasapi |
| Paste (`paste_backends/`) | `hyprland` (wtype, wl-copy+hyprctl) | `pbcopy`+osascript, `clip`+SendKeys |
| Overlay (`overlays/`) | `gtk` on Linux, `noop` elsewhere | aqua/windows native card |
| Notify (`notifiers/`) | `noctalia` on Hyprland, `noop` elsewhere | notification center, toast |
| Cleanup (`cleanup/`) | built-in Unfiller ONNX int8, fail-open; disable with `cleanup = false` | other deletion-only taggers |

Details: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Footprint

Measured on this box, not marketing. No daemon, so idle is zero by construction.

| Phase | RAM | Notes |
|---|---|---|
| Idle | 0 MB | Every process exits after each run |
| Recording | ~165 MB | Worker ~100 (mic plus preloaded model) plus card ~65 |
| Cleanup on (default) | ~+100 MB | bundled ONNX int8 plus pruned tokenizer in the worker; 2–6 ms per short command |
| Transcribe peak | ~84 MB | Peak VmRSS transcribing a file |
| Disk | ~130 MB | venv 113 plus bundled cleanup model 17 |

Headless (`overlay = false`) drops the ~65 MB card. For reference, upstream: Whistle 16.9 MB, 11 ms TTFT, 1319 tok/s vs Whisper base 145 MB, 73 ms, 266 tok/s (10 s audio, M4 Pro).

## Troubleshooting

| Symptom | Fix |
|---|---|
| `mic-test` flat | `wpctl status`, unmute and pick input; then pin it with `mic = "<name>"` (see `devices`) |
| "press Ctrl+V" card | Compositor blocked the keystroke. Text is in the clipboard, press `Ctrl+V` (`Ctrl+Shift+V` in terminals) |
| No overlay card | `overlay = false` is set, or system python lacks `gi`/`cairo`. Headless mode still pastes |
| First run slow | Run `whistle-dictate warm` to download `whistle.cact` once |
| `already recording` stuck | `whistle-dictate cancel`, then `status` shows `"recording": false` |
| `status` shows engine `not installed` | `uv sync` |
| `cleanup` enabled but text unchanged / warning | Run `whistle-dictate warm`, check `status --json` → `cleanup.model` / `cleanup.runtime`; run `uv sync`; unsupported languages pass through raw; set `cleanup = false` to disable |
| Cloud transcriptions silently local (`"fallback": true`) | Check `groq.allowed` in `status` (opt in with `allow_cloud = true`); `transcribe file.wav --json` shows `fallback_error` (timeout, HTTP error, no key); fix that, then `warm` again |

## Tests

```bash
uv run python -m unittest discover -s tests -t .   # 103 tests, no mic/Hyprland/network needed
```

Stub engines and mocked subprocess throughout. Live smoke before pushing: `status`, file `transcribe`, `start` then `stop --print`, overlay reaps cleanly.

## Roadmap

- [ ] Publish to PyPI / `uv tool install`
- [x] CI (stdlib unittest matrix, 3.11 to 3.13)
- [ ] CI hardening (ruff + mypy)
- [x] Bundled Unfiller cleanup tagger, enabled by default and disableable with `cleanup = false`
- [ ] Sway/river smoke reports
- [ ] macOS / Windows paste + notifier backends
- [x] Whisper transcriber behind the same protocol (Groq `whisper-large-v3-turbo` / `whisper-large-v3`, auto fallback to local)

## Contributing

PRs welcome, especially new backends. See [`CONTRIBUTING.md`](CONTRIBUTING.md) for setup, the test loop, and the 20 line backend recipe.

## Privacy

<a id="privacy"></a>

Local by default. `allow_cloud = false` is the default: no Groq upload, no
connectivity probe, local Whistle only — even if a key is configured.
`transcriber = "whistle"` pins the same. Opt in with `allow_cloud = true`
plus a key: `auto` then sends the recorded clip to the Groq API when online
for higher-accuracy Whisper, and falls back to local on any failure;
`status --json` shows the effective path (`groq.effective`) without ever
printing the key.

## License

MIT, see [LICENSE](LICENSE). Thanks to [Cactus Whistle](https://cactuscompute.com/blog/whistle) for the tiny model and [anomalyco/hex](https://github.com/anomalyco/hex) for the interaction design. Bundled Unfiller runtime and model are Apache-2.0; see `whistle_dictate/_unfiller/LICENSE`.
