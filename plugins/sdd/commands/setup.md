---
description: Diagnose spectra CLI installation status and show setup instructions
model: sonnet
---
<!-- markdownlint-disable-file MD041 -->

Run the following to check the spectra CLI status:

```bash
if ! command -v spectra >/dev/null 2>&1; then echo '[FAIL] spectra: not installed'; elif spectra --version; then echo '[OK] spectra: --version exited 0'; else echo '[FAIL] spectra: installed but --version failed'; fi
```

```bash
(set -o pipefail; spectra schemas 2>&1 | head -10) || echo "spectra schemas failed or unavailable"
```

```bash
if command -v spectra; then spectra impl || echo '[INFO] spectra: no impl subcommand'; fi
```

Report the results:

- `[OK] spectra: --version exited 0` with a version line above it: show the version and confirm the CLI is ready. The full spectra workflow (propose, analyze, validate, archive) is available.
- `[OK] spectra: --version exited 0` but no version line above it: report as anomalous — binary may be a broken wrapper.
- When the CLI is ready, also say which implementation is on PATH. Judge by the `spectra impl` output, not by the version:
  - A `Mode:` line means OpenSpectra. `oss` runs OpenSpectra itself; `oracle` and `shadow` return results from
    the Spectra.app binary, so the version shown above is Spectra.app's.
  - `[INFO] spectra: no impl subcommand` means Spectra.app, or OpenSpectra older than v0.14.0. Both work with
    this plugin. Mention that OpenSpectra is the recommended one; do not tell the user to uninstall anything.
- `[FAIL] spectra: installed but --version failed`: binary exists but is broken (corrupted install, Gatekeeper block, wrong arch).
  Show the actual output and do NOT recommend a fresh install — advise the user to investigate the existing binary first.
- `[FAIL] spectra: not installed`: binary is absent. Print the following setup guidance:

  ```text
  spectra CLI is not installed. To enable the full Spectra workflow:

  OpenSpectra (recommended; macOS and Linux, x86_64 and arm64):
    cargo install spectra-cli

    No Rust toolchain? Use a prebuilt binary:
    https://github.com/heyu-ai/yibi-stack/blob/main/plugins/sdd/README.md#prerequisites

  Spectra.app (alternative; macOS and Windows desktop app, proprietary):
    macOS:   brew install --cask spectra-app
    Windows: https://github.com/kaochenlong/spectra-app/releases

    On macOS, launch Spectra.app once after installing; the binary is typically symlinked at
    ~/.local/bin/spectra.

  Run `which spectra` to confirm the actual path on your machine.

  Without the CLI, the spectra-amplifier methodology and all openspec templates in this
  plugin still work; only the archive/validate/analyze sub-flows are unavailable.
  ```
