<p align="center">
  <img src="assets/tentapilot.png" alt="TentaPilot’s waving purple octopus" width="104">
</p>
<h1 align="center">TentaPilot</h1>
<p align="center"><strong>Use your voice to work across Windows apps and Chrome.</strong></p>
<p align="center">Windows x64 &nbsp; · &nbsp; Source preview &nbsp; · &nbsp; Rust + Python &nbsp; · &nbsp; MIT</p>

<p align="center">
  <img src="docs/screenshots/voice-bar.png" width="720" alt="TentaPilot listening through a USB headset with separate voice meters, Pause, Stop and Settings">
</p>

<p align="center">
  <a href="#get-started">Get started</a> &nbsp; · &nbsp;
  <a href="docs/guide.md">App guide</a> &nbsp; · &nbsp;
  <a href="docs/privacy.md">Privacy and costs</a> &nbsp; · &nbsp;
  <a href="docs/build.md">Build and test</a> &nbsp; · &nbsp;
  <a href="AGENTS.md">Agent setup</a>
</p>

Ask TentaPilot to find a window, write a first draft, or look something up in an open tab. Follow up with a correction while the work is in progress. The floating bar shows who is speaking and keeps Pause and Stop within reach.

> “Start a new document and write three ideas for a rainy afternoon.”<br>
> “Make the second one shorter.”<br>
> “Save a copy on my desktop as Weekend ideas.”

These are examples to try in a scratch document. Success depends on the app, its available controls, the model and your permissions. Review important changes before relying on them.

## Get started

This preview builds from source. You can build, open the interface and run the checks without an API key. **Live voice uses your own provider account and can incur charges.**

### With a coding agent

Open the repository in your preferred coding tool and give it this prompt.

```text
Read AGENTS.md. Check this machine, build TentaPilot and verify it without a key.
Reuse installed tools. Ask before installing missing system tools. Leave my
accounts, browser and microphone alone. Show me where to open the finished app.
```

The [setup instructions](AGENTS.md) work as plain text in any tool. If your agent runs in a cloud workspace, use a Windows x64 machine for the native build.

### From PowerShell

Use **64-bit Python 3.11+ with pip**, **Rust 1.88+ for MSVC**, and **Visual Studio Build Tools** with Desktop development with C++ and a Windows SDK. Run these commands from the repository root.

```powershell
python -I -B clients/scripts/build_windows.py --check
python -I -B clients/scripts/build_windows.py
.\dist\TentaPilot\TentaPilot.exe
```

The first build downloads pinned dependencies and runs an offscreen self-test. Keep the whole output folder together. See [prerequisites, offline builds and troubleshooting](docs/build.md).

1. Open **Settings → Providers**. Choose OpenAI, Claude or Gemini and enter your key in the masked field. Never paste a key into a coding assistant.
2. Open **Settings → Control Center** and choose what TentaPilot may do. For a first session, turn on **Require approval** or start with **Read only**.
3. Check **Audio**, press **Listen**, and try a harmless request. Press **Stop** to end the session.

Chrome is optional. [Connect the companion](docs/guide.md#chrome) for more precise page controls and text editing.

## See what is happening

<table>
<tr>
<td width="50%" valign="top">
<h3>Choose what it can do</h3>
<a href="docs/screenshots/controls.png"><img src="docs/screenshots/controls.png" alt="Control Center showing twelve permissions and the Read only preset"></a>
<p>Limit window images, input, file access, device changes and more. Change permissions while idle.</p>
</td>
<td width="50%" valign="top">
<h3>Trace a request</h3>
<a href="docs/screenshots/activity.png"><img src="docs/screenshots/activity.png" alt="Activity with search, filters, a selected browser action and its verification details"></a>
<p>Filter by app or request, review issues and check which results the app could verify.</p>
</td>
</tr>
</table>

<img align="right" src="docs/screenshots/compact.png" width="82" alt="Compact floating octopus">

**Keep the screen clear.** Drag the bar out of the way or click the octopus to collapse it. Click it again to expand. Progress messages and reduced motion are separate settings.

**Control what it remembers.** Search or remove local memories, turn control learning or research off, and clear activity separately. [See the settings and provider panels](docs/guide.md).

_Screenshots show the real Windows interface rendered offscreen with fictional activity and sample audio levels._

## Before giving it control

Windows actions start enabled on a fresh profile. The approval switch is separate and starts off. A click or keystroke can change data or send a message. Use **Read only** when you want to prevent input. Keep private windows out of the task and handle sign-ins and Windows security prompts yourself.

OpenAI uses Realtime audio. Claude and Gemini use Windows speech with a text-based model connection. Provider support varies. Read [what can leave your computer](docs/privacy.md) before using personal data.

## Development

[Architecture](docs/architecture.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Reproducing screenshots](docs/build.md#screenshots)

## License and credits

TentaPilot is an independent Windows project based on [Freefall](https://github.com/walidboulanouar/freefall/tree/4ddb9ab5ba59b7576f63ae4d8a7423344bd25bee). Thanks to the Freefall contributors for the Realtime adapter, protocol, capture and input code. The [MIT license](LICENSE) preserves both copyright notices. See [third-party credits](clients/desktop/CREDITS.txt) for the components distributed with the Windows app.
