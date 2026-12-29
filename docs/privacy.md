# Privacy and costs

TentaPilot controls the current Windows session. A request to interact with an app can expose its contents to the provider you select. Use a test document and close unrelated private content while learning the controls.

| Area | What can happen | Your controls |
| --- | --- | --- |
| Voice | OpenAI Realtime receives audio. The Claude and Gemini paths use Windows speech and submit text to the selected model. | Choose a device, pause or stop from the bar. |
| Windows and Chrome | A request can include control labels, selected text, page context and action results. When allowed, a window image can provide visual context. | Review Windows actions, Control Center and Chrome site permissions. |
| Input and files | Enabled tools can click, type, edit, submit forms and change files. Disabling a dedicated delivery tool alone cannot prevent a generic click from submitting a form. | Choose Read only to prevent input. Turn on Require approval for review. |
| Learning | Local notes, control hints and prior outcomes can inform later requests. Relevant context may be sent to the model. Public research can contact outside sites. | Use Memory to search, delete and configure learning and research. |
| Activity | Local history includes operations, status and timing. More detailed modes can include sensitive text. | Use Activity to change detail and retention, or clear history. Review an export before sharing it. |

## Keys and local state

The provider dialog saves your key using Windows Credential Manager. Never paste a key into chat, an issue, a command, a configuration file or a screenshot. Uninstalling an executable does not necessarily remove credentials or history. To retire a key, revoke it at the provider and remove only the relevant TentaPilot credential on your PC.

Preferences, history and memory live in the current user’s application data. Keep this data outside source control. A local memory entry can contain sensitive information even if activity logging is minimal. Review each separately before sharing a computer.

The Chrome preview uses a **public** extension identity in its manifest to keep the native link stable across checkouts. It does not grant API access. No private signing key is required to build this preview.

## Costs

A provider account is required for live AI. Realtime audio, text, tool results, images and retries may consume credits. The app's usage figures are estimates. The provider controls availability, pricing, billing limits and recharge behavior. Check the selected account before listening. Stop the session when you finish.

## Sensitive work

Keep passwords, one-time codes, payments and administrator approval prompts under your direct control. Stop the session before entering secrets. Review the destination before sending content. If the connection drops during an action, check the real result before repeating it. See [security reporting](../SECURITY.md).
