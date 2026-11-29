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
To work on Sia from a checkout (macOS; Python 3.11+; the app needs the Command Line Tools, `xcode-select --install`):

```bash
git clone https://github.com/Suman7495/sia.git && cd sia
conda create -n sia python=3.11 && conda activate sia   # or any Python 3.11+ environment
make install     # the exact versions in requirements.lock, plus Sia in editable mode
make check       # ruff, mypy and pytest (also what CI runs)
```

You also need [Ollama](https://ollama.com/download) with a model: `ollama pull qwen3:8b`. Then:

| Command | What it does |
|---------|--------------|
| `sia` | Chat in the terminal |
| `make dev` | Run this checkout's server and app next to the installed ones (own port 18927 and data folder `/tmp/sia-dev`) |
| `make app-test` | The macOS app's tests |
| `make format` | Auto-format and fix import order |

**Trying the installer without touching your real install.** `sia setup` and `sia uninstall` stop the running server and app, so point them at scratch locations first:

```bash
export SIA_DATA_DIR=/tmp/sia-try SIA_APP_DIR=/tmp/sia-try/app SIA_SERVER_PORT=18928
sia setup        # installs Ollama and qwen3:8b if missing, and records what it added
sia uninstall    # removes only what setup recorded; an Ollama you had before stays
```

Settings are environment variables starting with `SIA_` (see `src/sia/config.py`).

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
