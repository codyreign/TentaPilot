# Security

TentaPilot can read visible content and act in a Windows session. Treat changes to input, window selection, credentials, networking, the Chrome bridge and script execution as security-sensitive.

## Reporting a vulnerability

Use the repository's **Security → Report a vulnerability** option if available. If private reporting is unavailable, open a public issue asking for a private contact channel. Withhold technical details until a private channel is established.

Include the affected revision, platform, impact and minimal steps using fictional data. Never include keys, cookies, browser profiles, billing records, activity databases, unredacted screenshots or working credentials.

## If a secret was exposed

Revoke or rotate it with the issuer promptly. Restrict further sharing and tell the maintainer privately which file or artifact was affected. Keep the value out of the report. Deleting a line from the latest revision leaves earlier copies in history.

## Before distributing a change

Review the Git history, all refs, archive contents, binary metadata and third-party notices. Run a redacted secret scan and inspect findings manually. Check the source build in a new directory without a personal profile. Treat publishing, signing and changing repository visibility as separate release decisions.
