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
# What is installed is checked first: the release's manifest.json is signed with Sia's release key,
# whose public half is written below. The manifest lists the SHA-256 of the Python package, and the
# package is installed only if it matches. If the signature or the hash does not match, nothing is
# installed. (The first install can only trust this script and that key; later updates run
# `sia update`, which checks the same way with a certificate that is already on your Mac.)
#
# Environment:
#   SIA_REF=v0.1.0      install this release instead of the newest
#   SIA_SOURCE=PATH     install from this path or URL instead of a release. NOT VERIFIED: development only
#   SIA_DRY_RUN=1       print what would run, and do nothing
#   SIA_RELEASE_URL=URL where the release's files are (development and tests); the signature is still checked
#   SIA_RELEASE_KEY=PEM the public key to check with instead of the one below. Development and tests only
#
# Everything is inside main() so that a download cut short cannot run half a script.

set -eu

REPO="Suman7495/sia"
UV_INSTALLER="https://astral.sh/uv/install.sh"

# Sia's release key (the public half of the "Sia Signing" certificate). A test checks that it is the
# same key the installed Sia carries.
RELEASE_KEY="-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA0iaOyMIk63F0orFq/GDh
rV/z/+OtpCDsZKJ2YmbW0g/CVke4HOEgwRn2P5rf5IgmgIcvPp0MILW1Z63PQa2H
LXeayMnIHjixb1W/61mZmbN6q0vtScVhGc7NAO4lEABvksPhLKjPWs4tzY/GHAsn
1oz1ZWzWSNH6cgpYTcNp8s5fLkY14TwUuPsc2OYarWJkthx7CRVuSGxrgSkQCngm
bjXpMqawtJO2SfVchxXbBraopPPheJjLQ0KnO6kkQmt6BDmMsoLAc/4dRidOFHSa
HM38h50bKx6KgEviGker9SUdppOR59bgGV6gLwDhrqizyVF/851mj+sAe90p+gys
ewIDAQAB
-----END PUBLIC KEY-----"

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
    command -v openssl >/dev/null 2>&1 || fail "openssl is required to check the release."
    command -v shasum >/dev/null 2>&1 || command -v sha256sum >/dev/null 2>&1 || fail "shasum is required to check the release."
}

# The SHA-256 of a file, whichever tool the system has.
sha256_of() {
    if command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$1" | cut -d' ' -f1
    else
        sha256sum "$1" | cut -d' ' -f1
    fi
}

# Where the release's files are.
release_base() {
    if [ -n "${SIA_RELEASE_URL:-}" ]; then
        printf '%s' "$SIA_RELEASE_URL"
    elif [ -n "${SIA_REF:-}" ]; then
        printf '%s' "https://github.com/$REPO/releases/download/$SIA_REF"
    else
        printf '%s' "https://github.com/$REPO/releases/latest/download"
    fi
}

# Downloads one file of the release. Only https unless a development URL was given.
fetch() {
    if [ -n "${SIA_RELEASE_URL:-}" ]; then
        curl -fsSL "$1" -o "$2"
    else
        curl -fsSL --proto '=https' --tlsv1.2 "$1" -o "$2"
    fi
}

# Downloads the release into $1 and checks it. Sets WHEEL to the package's file name; fails, installing
# nothing, if anything is wrong.
fetch_release() {
    work="$1"
    base="$(release_base)"
    fetch "$base/manifest.json" "$work/manifest.json" || fail "Could not download the release's manifest."
    fetch "$base/manifest.json.sig" "$work/manifest.json.sig" || fail "Could not download the release's signature."

    printf '%s\n' "${SIA_RELEASE_KEY:-$RELEASE_KEY}" > "$work/key.pem"
    if ! openssl dgst -sha256 -verify "$work/key.pem" -signature "$work/manifest.json.sig" "$work/manifest.json" >/dev/null 2>&1; then
        fail "The release's signature is not Sia's. Nothing was installed."
    fi

    # The manifest is canonical JSON written by CI (one file per block), and its signature has just
    # been checked, so reading it line by line cannot be steered by anyone else.
    wheel="$(sed -n 's/^    "\(sia-[^"\/]*\.whl\)": {$/\1/p' "$work/manifest.json")"
    [ -n "$wheel" ] && [ "$(printf '%s\n' "$wheel" | wc -l | tr -d ' ')" = 1 ] || fail "The release lists no single Python package."
    for name in "$wheel" requirements.lock; do
        want="$(awk -v n="\"$name\": {" 'index($0, n) { getline; if (match($0, /"sha256": "[0-9a-f]+"/)) print substr($0, RSTART + 11, RLENGTH - 12); exit }' "$work/manifest.json")"
        [ "${#want}" = 64 ] || fail "The release does not list $name."
        fetch "$base/$name" "$work/$name" || fail "Could not download $name."
        [ "$(sha256_of "$work/$name")" = "$want" ] || fail "$name does not match the signed release. Nothing was installed."
    done
    WHEEL="$wheel"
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

    if [ -n "${SIA_SOURCE:-}" ]; then
        say "WARNING: installing from $SIA_SOURCE. This is NOT checked against Sia's release signature."
        run uv tool install --force "$SIA_SOURCE"
    elif [ -n "${SIA_DRY_RUN:-}" ]; then
        say "+ download and check the release at $(release_base)"
        say "+ uv tool install --force -c requirements.lock <the checked package>"
    else
        work="$(mktemp -d)"
        trap 'rm -rf "$work"' EXIT
        say "Downloading and checking the release..."
        fetch_release "$work"
        say "The release is signed by Sia: installing $WHEEL"
        # -c: every dependency at the version that was tested, not whatever is newest today.
        uv tool install --force -c "$work/requirements.lock" "$work/$WHEEL"
    fi

    run "$bin/sia" setup "$@"

    case ":$PATH:" in
        *":$bin:"*) ;;
        *) say "To use the 'sia' command, add $bin to your PATH (uv tool update-shell does it for you)." ;;
    esac
}

main "$@"
