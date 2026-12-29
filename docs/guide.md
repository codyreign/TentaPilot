# First run

Build and open [TentaPilot for Windows](build.md). Leave the microphone off while you choose a provider and review permissions.

## Choose a provider

Open the gear and select **Providers**. Pick an account type, enter your own API key in the masked field and choose **Save and use this key**. TentaPilot stores the key in Windows Credential Manager. You can replace the saved key in the same panel.

| Provider | Voice path | What you need |
| --- | --- | --- |
| OpenAI | Realtime audio | Access to the Realtime model shown in the panel |
| Claude | Windows speech recognition and synthesis | An Anthropic API key and an available Claude model ID |
| Gemini | Windows speech recognition and synthesis | A Google API key and an available Gemini model ID |

The selected model must be available to your account. Windows speech depends on the installed language and voices. A provider can charge for voice, text and images. [Read about privacy and costs](privacy.md).

<p align="center"><img src="screenshots/providers.png" width="465" alt="Model and API access panel with a blank, masked API key field"></p>

## Set boundaries

<img align="right" src="screenshots/settings.png" width="325" alt="Settings with audio, Chrome, activity, permissions, approval and motion options">

- **Windows actions** enables control. Switch it off for voice alone.
- **Control Center** lets you choose Read only or individually allow tools for navigation, input, files, devices and memory. Click **Save controls**.
- **Require approval** adds a review step. Turn it on before trying actions in an unfamiliar app.
- **Audio** lets you keep the Windows defaults or select a microphone and speaker. Use **Check devices** when you are ready to test the hardware.
- **Progress messages** displays short, silent updates. **Reduce motion** simplifies the animation.

The screenshot shows approval enabled as an example. A new profile starts with Windows actions and full control enabled, and approval off. Opening a different build under the same Windows user may reuse existing preferences.

<br clear="right">

## Try one request

Choose **Listen**. Wait until the bar says **Listening**, then ask “What time is it?” For a first editing task, use an empty disposable document and ask “Write a short list of picnic supplies.” Check the active window and result before adding another step.

- **Pause** temporarily suspends listening. **Resume** continues. The square **Stop** button ends the session. Use **Settings → Quit TentaPilot** to exit.
- Click the octopus to collapse or expand the bar. Drag either form to reposition it.
- If a message disappears, open **Settings → Activity** and choose **Latest session**. Select an event and **Trace request** to inspect what the app attempted and what it verified. Check the result yourself before retrying a send, save or other one-time action.
- Open **Settings → Memory** to search, remove a memory, review app learning or turn research off. Clearing activity and deleting memory are separate operations.

## Chrome

The companion is optional. It uses a native host and requires access to HTTP and HTTPS pages. Review the [manifest](../extension/manifest.json) first. Chrome controls site access and blocks some pages.

1. Keep the checkout in a stable location. Run [Set up Chrome.cmd](../Set%20up%20Chrome.cmd) for a walkthrough, or open Chrome’s Extensions page manually.
2. Enable Developer mode if you accept that choice. Select **Load unpacked** and choose the repository’s [extension folder](../extension). This is a development install.
3. In TentaPilot, choose **Settings → Chrome → Link only**. Wait for **Connected**. Use the same Chrome profile where you loaded the extension.
4. To stop using direct page access, select **Use Windows controls**. You can disable or remove the extension in Chrome.

If the connection stays pending, confirm the extension is enabled in the current profile, check its site permissions and link again from the current app location. Never turn off browser or Windows security features to troubleshoot.

## If a task stalls

Check **Activity → Issues** for the most recent step. Confirm the intended window is active and the relevant permission is enabled. Apps differ in how they expose controls. Custom canvases, secure prompts and administrator windows may require user input. For reports, use [sanitized examples](../CONTRIBUTING.md).
