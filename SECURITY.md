# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability in SlopVet — including bypasses in
invisible or bidirectional Unicode detection (Trojan Source, rule `SV006`),
parser denial-of-service bugs, or unsafe file handling — please report it
privately instead of opening a public issue.

- **Email:** `contato@acoplum.com`
- **Subject prefix:** `[SECURITY] slopvet: <short summary>`

Please include:

- A minimal reproduction snippet or command.
- Affected version (`slopvet --version`) and Python version.
- Impact assessment and suggested remediation, if known.

## Response Expectations

- Acknowledgement of receipt within **3 business days**.
- Coordinated disclosure timeline agreed with the reporter before any public
  advisory or release notes are published.

## Supported Versions

During the pre-release MVP phase (`0.1.x`), security fixes are applied to the
latest commit on `main`.
