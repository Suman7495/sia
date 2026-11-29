#!/bin/sh
# Sia installer.
#
#   curl -fsSL https://raw.githubusercontent.com/Suman7495/sia/main/install.sh | sh
#
# Or read it first, then run it:
#
#   curl -fsSLO https://raw.githubusercontent.com/Suman7495/sia/main/install.sh
#   sh install.sh
#
# What it does, with no sudo:
#   1. Installs uv (https://docs.astral.sh/uv/) if you don't have it. uv brings its own Python.
#   2. Installs Sia with uv.
#   3. Runs `sia setup`: Ollama, the model, the server at login, and the macOS app.
#
# Anything you add is passed to `sia setup`:   sh install.sh --no-app
# To remove everything it added:                 sh install.sh --uninstall
#
# Environment:
#   SIA_REF=v0.1.0      install this git tag or branch instead of main
#   SIA_SOURCE=PATH     install from this path or URL instead of GitHub
#   SIA_DRY_RUN=1       print what would run, and do nothing
#
# Everything is inside main() so that a download cut short cannot run half a script.

set -eu

REPO="Suman7495/sia"
UV_INSTALLER="https://astral.sh/uv/install.sh"

say() {
    printf '%s\n' "$*"
}

fail() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}

# Runs a command, or only shows it when SIA_DRY_RUN is set.
run() {
    if [ -n "${SIA_DRY_RUN:-}" ]; then
        say "+ $*"
    else
        "$@"
    fi
}

check_system() {
    case "$(uname -s)" in
        Darwin | Linux) ;;
        *) fail "Sia supports macOS and Linux. On Windows, use WSL." ;;
    esac
    command -v curl >/dev/null 2>&1 || fail "curl is required."
}

ensure_uv() {
    if command -v uv >/dev/null 2>&1; then
        return
    fi
    say "Installing uv, a Python installer (it brings its own Python)..."
    if [ -n "${SIA_DRY_RUN:-}" ]; then
        say "+ curl -LsSf $UV_INSTALLER | sh"
        return
    fi
    curl -LsSf "$UV_INSTALLER" | sh
    PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
    command -v uv >/dev/null 2>&1 || fail "uv installed, but is not on PATH. Open a new terminal and run this again."
}

# Where `uv tool install` puts commands.
tool_bin() {
    if [ -n "${SIA_DRY_RUN:-}" ] && ! command -v uv >/dev/null 2>&1; then
        printf '%s' "<uv tool bin>"
    else
        uv tool dir --bin
    fi
}

main() {
    uninstall=0
    if [ "${1:-}" = "--uninstall" ]; then
        uninstall=1
        shift
    fi

    check_system
    ensure_uv
    bin="$(tool_bin)"

    if [ "$uninstall" = 1 ]; then
        if [ -x "$bin/sia" ] || [ -n "${SIA_DRY_RUN:-}" ]; then
            run "$bin/sia" uninstall
        fi
        run uv tool uninstall sia || true
        say "Sia is removed, with the Ollama and model it installed. An Ollama you had before Sia is left alone."
        return
    fi

    source="${SIA_SOURCE:-git+https://github.com/$REPO@${SIA_REF:-main}}"
    say "Installing Sia from $source"
    run uv tool install --force "$source"

    run "$bin/sia" setup "$@"

    case ":$PATH:" in
        *":$bin:"*) ;;
        *) say "To use the 'sia' command, add $bin to your PATH (uv tool update-shell does it for you)." ;;
    esac
}

main "$@"
