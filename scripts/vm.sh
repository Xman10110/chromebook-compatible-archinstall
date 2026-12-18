#!/usr/bin/env bash
# Run as a normal user on a test workstation. Only a fresh temporary disk is attached.
set -euo pipefail
iso=$(realpath -e "${1:?Pass the path of an x86_64 Arch Linux ISO}")
[[ -f "$iso" && $iso != *,* ]] || exit 1
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
truncate -s 32G "$work/target.raw"
qemu-system-x86_64 -machine q35,accel=kvm:tcg -cpu max -smp 4 -m 4096 \
    -smbios type=1,manufacturer=Google,product=Dedede \
    -drive "file=$iso,media=cdrom,readonly=on,format=raw" -boot d \
    -drive "file=$work/target.raw,if=none,id=target,format=raw" \
    -device nvme,serial=DISPOSABLE,drive=target \
    -nic user,model=e1000 -no-reboot
