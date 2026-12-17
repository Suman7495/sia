#!/usr/bin/env bash
# Checks that a built app is signed so that macOS keeps its Input Monitoring permission.
#
#   scripts/check_signature.sh build/Sia.app
#
# macOS ties the permission to the app's "designated requirement". An ad-hoc signature gives one
# that names the build itself (cdhash), so every rebuild asks again. A real certificate gives one that
# names the certificate, which stays the same across builds and releases. This fails if:
#   - the app is not signed, or is signed ad-hoc;
#   - app/signing-leaf.txt exists and the certificate's hash in it is not the one that signed the app
#     (someone replaced the certificate: every user would be asked again).
set -euo pipefail

APP="${1:?usage: check_signature.sh path/to/Sia.app}"
PINNED="$(cd "$(dirname "$0")/.." && pwd)/signing-leaf.txt"

REQUIREMENT="$(codesign -dr - "$APP" 2>&1 | sed -n 's/^designated => //p')"
if [[ -z "$REQUIREMENT" ]]; then
    echo "error: $APP is not signed" >&2
    exit 1
fi
if [[ "$REQUIREMENT" == *cdhash* ]] || [[ "$REQUIREMENT" != *"certificate leaf"* ]]; then
    echo "error: $APP is signed ad-hoc ($REQUIREMENT): macOS would ask for Input Monitoring again" >&2
    exit 1
fi
if [[ -f "$PINNED" ]]; then
    WANTED="$(tr -d '[:space:]' <"$PINNED" | tr 'A-F' 'a-f')"
    FOUND="$(printf '%s' "$REQUIREMENT" | sed -n 's/.*certificate leaf = H"\([0-9a-fA-F]*\)".*/\1/p' | tr 'A-F' 'a-f')"
    if [[ "$FOUND" != "$WANTED" ]]; then
        echo "error: $APP is signed with certificate $FOUND, but signing-leaf.txt says $WANTED." >&2
        echo "       A different certificate brings back the permission prompt for every user." >&2
        exit 1
    fi
fi
echo "signature ok: $REQUIREMENT"
