# Changelog

All notable changes to whistle-dictate. Format follows Keep a Changelog; versioning is SemVer.

## [0.2.0] - 2026-12-20

- Built-in Unfiller filter (`cleanup = true` by default): bundled deletion-only ONNX int8 tagger runs between the speech-to-text result and paste; fails open to the raw transcript. Set `cleanup = false` to disable it
- Bundled Unfiller quality-v2 ONNX int8 model, pruned tokenizer, and Apache-2.0 runtime; no separate Unfiller checkout or optional `cleanup` extra required
- Config: `cleanup`, `cleanup_model`, `cleanup_profile` (`safe`/`strict`), `cleanup_tokenizer` (`pruned`/`full`); `status` reports the resolved setup and runtime availability; `warm` preloads it
- `transcriber = "auto"` (new default): Groq Whisper cloud (`whisper-large-v3-turbo`) when `allow_cloud = true`, online, and a `GROQ_API_KEY` is set; local Whistle fallback otherwise. Any cloud failure (timeout, HTTP error, empty transcript) falls back to local
- `allow_cloud` (default `false`, privacy-first): local Whistle only, no Groq request and no connectivity probe; set `true` to opt into the cloud. Fails closed on a non-boolean value
- New `groq` (cloud-only) and `whistle` (local-only) transcribers; `get_whistle()` stays local-only for back-compat
- Start-press connectivity probe (`net.is_online`, stdlib TCP, 1.5s default) so the worker skips the local preload when cloud will be used
- `status` reports `network.{online,probed}`, `groq.{allowed,configured,model,effective}`; `warm` preheats local + checks Groq reachability when cloud is allowed
- Config: `groq_api_key` (or `GROQ_API_KEY` env), `groq_model`, `groq_timeout`, `online_check_timeout`

## [0.1.0] - 2026-11-25

- Initial release: local Whistle dictation on Hyprland
- Global toggle hotkey, paste at cursor (`wtype` → `wl-copy`+`hyprctl`), terminal-aware `Ctrl+Shift+V`
- GTK/cairo glass recording card (system python, click-through, no focus steal)
- Config (`config.toml`), history (`history.jsonl`), devices/mic-test, warm autostart
- 52 stdlib tests, no mic/model/Hyprland needed
