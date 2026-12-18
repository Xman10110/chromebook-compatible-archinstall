#!/usr/bin/env bash
# Run as an unprivileged build user on vanilla Arch. Requires pacman via sudo.
set -euo pipefail
[[ $VBOOT_REV =~ ^[a-f0-9]{40}$ && $DEPTHCHARGE_REV =~ ^[a-f0-9]{40}$ ]]
mkdir -p build/installer
cp installer/*.py installer/post-hook build/installer/
for package in vboot depthcharge; do
    (
        cd "packages/$package"
        makepkg --cleanbuild --force --noconfirm
        sudo pacman -U --noconfirm ./*.pkg.tar.zst
        cp ./*.pkg.tar.zst ../../build/installer/
    )
done
cp /usr/lib/chromebook-depthcharge/depthcharge_tools/boards.ini build/installer/
printf 'vboot_reference %s\ndepthcharge-tools %s\n' "$VBOOT_REV" "$DEPTHCHARGE_REV" > build/installer/SOURCES
python -m unittest discover -s tests -v
# Exercise real binaries and test keys on a stock kernel and a disposable initramfs.
kernel=$(find /usr/lib/modules -name vmlinuz -print -quit)
test -s "$kernel"
printf 'smoke test\n' > build/init
(cd build && printf 'init\n' | bsdtar --format=newc -cf - -T - | gzip > initrd.gz)
mkdepthcharge --format zimage --kernel-start 0x100000 --set-init-size \
    --keydir /usr/share/vboot/devkeys --vmlinuz "$kernel" --initramfs build/initrd.gz \
    --cmdline 'root=PARTUUID=00000000-0000-0000-0000-000000000001 rw rootwait' -o build/test.vboot
futility vbutil_kernel --verify build/test.vboot --signpubkey /usr/share/vboot/devkeys/kernel_subkey.vbpubk
truncate -s 3G build/test-disk.img
python -c 'import sys; sys.path.insert(0,"installer"); import storage; print(storage.TABLE)' | sfdisk build/test-disk.img
cgpt add -i 1 -P 10 -S 1 -T 0 build/test-disk.img
test "$(cgpt show -i 1 -P build/test-disk.img)" = 10
