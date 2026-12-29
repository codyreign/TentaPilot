# Contributing to TentaPilot

Start with the [build guide](docs/build.md) and [architecture map](docs/architecture.md). Automated assistants should also read [AGENTS.md](AGENTS.md).

## Report a problem

Describe the goal, your Windows and app versions, the shortest fictional example that reproduces it, what happened and what you expected. Mention whether a window changed or a connection dropped. Leave out names, addresses, personal paths, tabs, audio, raw logs, payment details and credentials. Use [private reporting](SECURITY.md) for security issues.

## Make a change

1. Choose one observable outcome. Reproduce the problem with a disposable fixture.
2. Fix the shared capability. Avoid special cases for a particular phrase, site or person.
3. Add a regression test plus a changed target, interruption or ambiguous-result case where relevant. Check that Stop still works and an uncertain write cannot silently repeat.
4. Run the [relevant checks](docs/build.md#checks). Report the environment, observed result, failures and anything left untested. For performance changes compare the same tasks and include retries.
5. Review the diff and staged file names. Keep credentials, generated identity files, user data, binaries and unrelated changes out of the patch. Retain license and attribution notices.

Use sample data for screenshots. The [capture script](clients/scripts/capture_docs.py) renders the actual interface with a temporary profile. Verify the result before including it.
