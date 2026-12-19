#!/usr/bin/env bash
# Release template. scripts/release.sh binds the HTTPS URL, hash and public key.
set -euo pipefail
umask 077
base='@URL@'
digest='@SHA256@'
if [[ "$base" != https://* ]]; then
    echo 'This is the source template. Download install.sh from a built GitHub release.' >&2
    exit 1
fi
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
cat > key.pem <<'KEY'
@PUBLIC_KEY@
KEY
for file in SHA256SUMS SHA256SUMS.sig installer.tar.gz; do
    curl -qfsSL --proto '=https' --proto-redir '=https' --retry 3 -o "$file" "$base/$file"
done
printf '%s  SHA256SUMS\n' "$digest" | sha256sum --check -
openssl pkeyutl -verify -pubin -inkey key.pem -rawin -in SHA256SUMS -sigfile SHA256SUMS.sig
sha256sum --check --ignore-missing SHA256SUMS
tar -xzf installer.tar.gz
python -E -s installer/install.py "$@" </dev/tty
