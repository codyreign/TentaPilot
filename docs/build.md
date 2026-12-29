# Build TentaPilot on Windows

**Goal** — open a working desktop bar without connecting an account. Building and testing require no model credentials. The build does not install a service, start Chrome or replace an existing installation.

## Before you start

| Component | What to install |
| --- | --- |
| Windows | Windows x64 with a standard user session |
| Python | [64-bit CPython](https://www.python.org/downloads/windows/) 3.11 or later with pip. Tk is optional for the Chrome helper. |
| Rust | [Rust with rustup](https://rustup.rs/), stable MSVC x64, version 1.88 or newer |
| Native tools | [Visual Studio Build Tools](https://visualstudio.microsoft.com/downloads/) with Desktop development with C++ and a Windows SDK |
| Browser tests | [Node.js](https://nodejs.org/) 22 or later with npm. Optional for a normal build. |

Open PowerShell at the repository root. If your Python launcher is `py -3`, use it instead of `python` throughout.

```powershell
python -I -B clients/scripts/build_windows.py --check
python -I -B clients/scripts/build_windows.py
```

The preflight prints the missing components. It accepts `--check --json` for coding agents. It checks your tools without downloading anything. The build fetches locked Rust dependencies, verifies an embedded CPython archive against its SHA-256 digest, installs hash-pinned Windows wheels into a staging directory and builds the native components. This separate interpreter keeps the packaged runtime independent of your global Python packages.

Look for **Built and self-tested**. Open `dist\TentaPilot\TentaPilot.exe`. Keep its adjacent files and folders together. Follow [first run](guide.md) when you want live voice.

### Repeat or recover

- **Existing output** — close the app only if needed. Build a separate copy with `--output dist/TentaPilot-next`. Use that path for the commands below. Keep the prior working folder until the new one passes.
- **Missing compiler or linker** — confirm the MSVC x64 toolchain, C++ workload and Windows SDK. Reopen a Developer PowerShell after installing them.
- **Hash mismatch** — discard only the suspect download, then fetch the pinned version from its original source. Never remove a hash check to make a build pass.
- **Package moved** — move the whole folder. Reconnect the Chrome companion from the new location if you use it.
- **Different OS** — the desktop app currently needs Windows. The JavaScript fixtures can run separately on a host with Node.

## Checks

Use a new output folder without a user session or ledger. These tests require no paid calls. The native suite leaves manual tests that need a real editable selection disabled.

```powershell
.\dist\TentaPilot\TentaPilot.exe --self-test | ConvertFrom-Json
.\dist\TentaPilot\brain\python\python.exe -I -B clients/scripts/check_planner.py
cargo test --manifest-path clients/Cargo.toml -p freefall-desktop --locked --release
```

On a machine with Node, also check the browser fixtures, the desktop panels and the packaged Chrome connection.

```powershell
npm ci --prefix clients/desktop/tests --ignore-scripts --no-audit --no-fund
node --test clients/desktop/tests/Browser.test.cjs clients/desktop/tests/Companion.test.cjs
python -I -B clients/scripts/check_headless.py dist/TentaPilot
```

The self-test draws the interface offscreen. The packaged checks verify file hashes and simulate browser messages. Neither establishes that a particular device, website, model or account works live.

## Offline builds

On a connected Windows x64 machine, prepare a new cache directory. Keep the same Cargo home for both steps, or transfer its registry cache to the offline environment.

```powershell
cargo fetch --locked --manifest-path clients/Cargo.toml --target x86_64-pc-windows-msvc
cargo fetch --locked --manifest-path clients/desktop/shell/Cargo.toml --target x86_64-pc-windows-msvc
python -I -B -m pip --isolated download --only-binary=:all: --no-deps --platform win_amd64 --python-version 3.13 --require-hashes --dest build/cache -r clients/desktop/requirements-worker.txt -r clients/desktop/requirements-windows.txt
Invoke-WebRequest https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip -OutFile build/cache/python-3.13.17-embed-amd64.zip
```

Build with `python -I -B clients/scripts/build_windows.py --offline build/cache`. The same pinned hashes apply. Optional npm-based tests need a separately populated npm cache.

## Screenshots

Use the staged interpreter to capture the real widgets with a temporary profile. The script supplies fictional actions, timestamps and audio levels. It does not capture the desktop.

```powershell
.\dist\TentaPilot\brain\python\python.exe -I -B clients/scripts/capture_docs.py build/screenshots
```

Check the rendered text, controls and metadata before copying approved images into `docs/screenshots`. Never upload your own activity history or provider settings.

## Distribution

This repository is a source preview. Review the [license](../LICENSE), [credits](../clients/desktop/CREDITS.txt), third-party notices, signing and installer requirements separately before distributing a compiled app. Never publish a working installation, a personal configuration or a build directory as source.
