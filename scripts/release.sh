#!/usr/bin/env bash
set -euo pipefail
[[ $1 =~ ^https://[a-zA-Z0-9./_-]+$ ]]
mkdir -p release
tar -C build -czf release/installer.tar.gz installer
cp build/installer/SOURCES release/SOURCES
keydir=$(mktemp -d)
trap 'rm -rf -- "$keydir"' EXIT
openssl genpkey -algorithm Ed25519 -out "$keydir/private.pem"
openssl pkey -in "$keydir/private.pem" -pubout -out "$keydir/public.pem"
# Embed the tested bundle so both the Linux builder and Archiso launcher work offline.
{
    cat <<'HEAD'
#!/usr/bin/env bash
# Chromebook recovery bundle
set -euo pipefail
umask 077
export RECOVERY_SCRIPT="$(realpath "$0")"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
base64 -d > "$work/payload" <<'PAYLOAD'
HEAD
    base64 release/installer.tar.gz
    echo PAYLOAD
    printf 'echo "%s  $work/payload" | sha256sum --check -\n' "$(sha256sum release/installer.tar.gz | cut -d' ' -f1)"
    cat <<'TAIL'
tar -xzf "$work/payload" -C "$work"
if [[ ${0##*/} == create-recovery-usb.sh || ${1:-} == --usb ]]; then
    if [[ ${1:-} == --usb ]]; then shift; fi
    python -B -E -s "$work/installer/usb.py" "$@"
else
    python -B -E -s "$work/installer/install.py" "$@"
fi
TAIL
} > release/recovery.sh
chmod +x release/recovery.sh
cp release/recovery.sh release/create-recovery-usb.sh
sha256sum release/{recovery,create-recovery-usb}.sh

(cd release && sha256sum installer.tar.gz recovery.sh create-recovery-usb.sh SOURCES > SHA256SUMS)
openssl pkeyutl -sign -inkey "$keydir/private.pem" -rawin -in release/SHA256SUMS -out release/SHA256SUMS.sig
python - "$1" "$keydir/public.pem" <<'PY'
from pathlib import Path
import sys, hashlib
digest = hashlib.sha256(Path("release/SHA256SUMS").read_bytes()).hexdigest()
script = Path("install.sh").read_text().replace("@URL@", sys.argv[1]).replace("@SHA256@", digest)
Path("release/install.sh").write_text(script.replace("@PUBLIC_KEY@", Path(sys.argv[2]).read_text().strip()))
PY
chmod +x release/install.sh
sha256sum release/install.sh
