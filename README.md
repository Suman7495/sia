<p align="center">
  <img src="assets/sia_banner.png" alt="Sia banner" width="100%">
</p>

# Sia: Your AI Chief of Staff
Sia is your AI chief of staff: built by a founder for founders. It runs locally on your Mac, with no data sent to the cloud. Tasks include lead generation, data room creation,email response drafting, meeting transcription and summarization, and more.


## Features
- **Local and private:** It runs on your machine. No data is sent to any cloud server.
- **Hotkey chat:** Tap <kbd>⌥ Right Option</kbd> of your Mac, and Sia opens up.
- **Lead Generation:** Generate leads for your business including email addresses, LinkedIn profiles, and more.
- **Unread Email Response Drafting:** Draft responses to your unread emails.
- **Meeting Transcripts and Summaries:** Transcribe your meetings and summarize you with key takeaways.
- **Data Room for Fundraising:** Create your data room for fundraising.


## Installation
```bash
curl -fsSL https://raw.githubusercontent.com/Suman7495/sia/main/install.sh | sh
```

### Development install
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

## Usage

1. Open Sia by pressing <kbd>⌥ Right Option</kbd> on your Mac. Start by chatting.
2. On top right of Mac, click on the Sia icon and click on "Open Dashboard".


## Uninstall
1. Open Sia Dashboard by clicking on the Sia icon on top right of your Mac.
2. Click on "Uninstall Sia" button.


## Contributing
Contributions are welcome: open an issue or submit a pull request.

## License
[MIT](/LICENSE)
