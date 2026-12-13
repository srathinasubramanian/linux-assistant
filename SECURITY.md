# Security policy

Linux Assistant runs commands on people's computers, so reports about its safety checks are
very welcome.

## What counts as a vulnerability

- A command or file access that changes the system, reveals secrets or contacts the network
  **without approval** (a way past the read-only parser in `assistant/safety.py`)
- A way for content the assistant reads (a file, web page or command output) to get commands run
  without the user's approval
- A way for another website or another user on the machine to control the web UI
- API keys or passwords leaking into chats, logs or the cloud model

The accepted limits listed in [docs/SAFETY.md](docs/SAFETY.md) ("Known limits") are not
vulnerabilities, but ideas to close them are welcome as normal issues.

## How to report

Use GitHub's private reporting: **Security → Report a vulnerability** on the repository page.
Include the command or input, what happened, and what you expected. Please give a reasonable
time to fix it before publishing details.

## Supported versions

Only the latest release on the `main` branch gets security fixes.
