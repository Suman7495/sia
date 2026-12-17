<p align="center">
  <img src="assets/sia_banner.png" alt="Sia banner" width="100%">
</p>

# Sia: Your Agentic Chief of Staff

Sia is your AI chief of staff for Mac, built by a founder for founders. Delegate research, Linkedin outreach, email follow-ups, meeting summaries, fundraising, and everyday operational work so you can focus on building your company.

Sia understands what you're working on, connects to your apps, and executes tasks on your behalf.

Press the Right Option key from any app and delegate.

Local by default. Cloud optional.

## Features

| Feature | What it does |
|---------|--------------|
| Local and private | Runs on your Mac with a local model; cloud models are optional |
| Hotkey bar | Tap <kbd>⌥ Right Option</kbd> to ask or write from any app |
| Screen awareness | Sees the app, page and selection you are in (opt-in) |
| Chat and email reading | Understands Slack, Teams and the open Outlook email |
| Writing in any app | Writes, rewrites, translates and edits text in the field you are in |
| Web research | Answers with links to sources it actually read |
| Page and document reading | Summarizes or translates the open page or file |
| Lead generation | Company and people lists with LinkedIn and checked emails, as a spreadsheet |
| Email drafting | Drafts replies, follow-ups and new emails in your mailbox |
| Meeting recorder | Records calls and writes notes, action items and a follow-up draft |
| Data room creation | Organizes fundraising documents and lists what is missing |
| Market reports | Researches a market and writes a report |
| LinkedIn requests | Sends connection requests to strong leads at a human pace |
| Connected apps | Outlook, OneDrive, Teams, Notion, HubSpot and other MCP apps |
| Mac actions | Opens apps, websites and files, controls music |
| Weather | Current weather for a named place or your location |

## Requirements
- macOS 13.0+ (Ventura or later)

## Installation
```bash
curl -fsSL https://raw.githubusercontent.com/Suman7495/sia/main/install.sh | sh
```

## Usage

1. Open Sia by pressing <kbd>⌥ Right Option</kbd> on your Mac. Start by chatting.
2. On top right of Mac, click on the Sia icon and click on "Open Dashboard".

## Uninstall
1. Open Sia Dashboard by clicking on the Sia icon on top right of your Mac.
2. Click on "Uninstall Sia" button.

## Development Install
macOS, Python 3.11+, Command Line Tools (`xcode-select --install`).

```bash
git clone https://github.com/Suman7495/sia.git && cd sia
conda create -n sia python=3.11 -y && conda activate sia
make dev-install   # Sia and dependencies
make check         # ruff, mypy, pytest
make dev           # run this checkout's server and app beside the installed ones
```

Try the installer without touching your real install:

```bash
export SIA_DATA_DIR=/tmp/sia-try SIA_APP_DIR=/tmp/sia-try/app SIA_SERVER_PORT=18928
sia setup
sia uninstall
```

### Release
Merging to `main` releases by itself (patch bump, signed app, GitHub release).

```bash
git checkout develop && make check && git push origin develop
gh pr create --base main --head develop --fill
gh pr merge --merge        # releases the next patch version
```

Bigger step: put `[minor]` or `[major]` in a commit message of the merge, or run `gh workflow run release.yml -f level=minor`. Docs-, test- and CI-only merges are not released. Never tag by hand.

## Contributing
Contributions are welcome: open an issue or submit a PR.

## License
[MIT](/LICENSE)
