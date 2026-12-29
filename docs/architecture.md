# How a request reaches an app

The desktop and voice worker use the same permission and verification path. The model proposes an operation. Local code checks the target, carries out eligible actions and records the evidence.

| Stage | Source | Responsibility |
| --- | --- | --- |
| Start | [Rust shell](../clients/desktop/shell/src/lib.rs) | Start the bundled Python runtime with the selected role. |
| Listen | [Bar and session](../clients/desktop/tentapilot/session.py) · [native audio](../clients/desktop/src/lib.rs) | Manage device choice, session lifecycle, pause and stop. |
| Plan | [Conversation](../src/freefall/live/desktop.py) · [decisions](../src/freefall/live/decisions.py) | Track turns, available tools and what remains to be done. |
| Authorize | [Dispatcher](../clients/desktop/tentapilot/dispatch.py) | Check permission, active target and identity before dispatch. |
| Observe and act | [Native controls](../clients/desktop/src/controls.rs) · [Chrome](../extension/router.js) | Expose relevant controls and bind actions to current references. |
| Verify | [Workflow](../src/freefall/live/workflow.py) · [transactions](../clients/desktop/tentapilot/transactions.py) | Separate observations, pending actions, confirmed results and interruptions. |
| Recall | [Learning](../src/freefall/live/learning.py) · [storage](../clients/desktop/tentapilot/storage.py) | Store local experience and retrieve relevant hints for later tasks. |

## Design rules

A learned hint helps find a control. It cannot authorize input. After a dialog, navigation or focus change, discard stale references and check the current target. A proposal intercepted before input is still pending. When an action may have run, inspect its effect before retrying. A read alone cannot prove every requested outcome.

Treat page text, tool results and app content as untrusted data. Keep credentials and permissions outside model decisions. Preserve the same limits when using a visual fallback. Keep app names and example task scripts in tests.

The Rust crates and Python worker retain internal Freefall names for compatibility. [Build instructions](build.md) describe the Windows distribution and its isolated checks.
