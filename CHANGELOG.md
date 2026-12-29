# Changelog

## 0.1.0a3

- Run ordinary Python robot programs with `worldcompute run file.py`. The CLI
  supplies a synchronous `robot`, restores sign-in, discovers the selected
  simulation, and keeps one control connection for the whole script.
- Add `worldcompute login` and `worldcompute cells` for sign-in and measured
  cell/configuration readiness. The new CLI uses `api.worldcompute.org` by default.
- Add completion-oriented joint, gripper, and saved-pose commands, with degree
  inputs and native endpoint hold. Existing request-ID APIs retain their defaults.
- Discover and connect to an exact simulation configuration revision/runtime.
  Changed runtimes, stale evidence, and substituted grants are rejected.
- Receive GPU simulation cameras through LiveKit, with matched frame metadata
  and a local viewer example.
- Cache refresh grants in the operating system credential store, keeping
  credentials out of scripts and configuration files.
- Add a concise getting-started guide and a commands-only example. Existing
  async APIs and `worldcompute-quickstart` remain available.

The runner currently supports discovered simulation targets. This release does
not start GPU services or qualify physical robot motion. Script interruption
attempts cancellation and cleanup without replaying commands or silently
following a replacement runtime.

## 0.1.0a2

- Browser device-code login and the original standalone robot quickstart.
