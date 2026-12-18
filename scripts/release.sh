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
(cd release && sha256sum installer.tar.gz > SHA256SUMS)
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
