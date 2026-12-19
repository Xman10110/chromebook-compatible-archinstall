# Recovery kit for stock Depthcharge

Use this on an x86_64 Chromebook in Developer Mode. Keep the original installation or an independent verified backup until you have tested the USB. A recovery drive can hold the live system, Submarine, offline tools and disk images. **Never flash another ISO or ChromeOS recovery image onto a drive holding your only backup.**

## Prepare a USB on Linux

Download `create-recovery-usb.sh` from the [v0.2 release](https://github.com/Xman10110/chromebook-compatible-archinstall/releases). Use an authenticated copy of the release. Compare its SHA-256 with the release build log via a trusted channel. The embedded checksum protects the payload against accidental corruption. The script itself runs as root.

Use a recent Linux host with Bash, Python 3.11+, GNU coreutils, tar, bsdtar, util-linux, e2fsprogs and udev. Check the USB path each time. An example below uses `/dev/sdb`. **Creation erases the entire selected USB.** Unmount all of its partitions first. Do not use your current boot drive.

1. Obtain a [signed x86_64 Arch ISO](https://archlinux.org/download/) and verify its signature. Download and check the x86_64 [Submarine build](https://developer.fyralabs.com/submarine/guide_arch). Use its ZIP or kernel partition file, never its whole-disk binary.
2. Review the detected model, serial, capacity and partition preview. For a full installation use Archiso with Archinstall 4.5. Backup and repair are independent of that library.
3. Run the second invocation only when ready to format. The builder checks the device again after typed confirmation.

```bash
lsblk -o PATH,SIZE,MODEL,SERIAL,TRAN,LABEL,MOUNTPOINTS
sudo bash create-recovery-usb.sh /dev/sdb --iso arch.iso --submarine submarine.kpart --dry-run
sudo bash create-recovery-usb.sh /dev/sdb --iso arch.iso --submarine submarine.kpart
```

Both inputs can instead be HTTPS URLs with corresponding `--iso-sha256` and `--submarine-sha256` values from a trusted channel. ZIP checksums cover the ZIP itself. Downloads require curl and temporary space for both files. Local files are trusted inputs and accept the same optional checksums. Use `bash recovery.sh --usb` if you renamed the USB builder.

The builder expects a USB disk of at least 8 GiB with 512-byte logical sectors. It checks for two independent ISO9660 and FAT filesystems in the Archiso partition table, preserves their UUIDs, adds a 16 MiB ChromeOS kernel partition and formats the remaining space as ext4 labeled `ARCH_BACKUP`. It verifies the payloads and GPT, then installs `recovery/launcher`. Allow more space than the full internal disk for backups.

### Upgrade an existing USB without reformatting

Use this for a drive already made with the four-partition layout above, including the original one-off prototype. Confirm the fourth partition belongs to the selected USB. Mount it read-write at an empty location. Only the launcher is created or replaced. Existing images stay in place. A disk with a detected `ARCH_BACKUP` label is protected against whole-disk operations.

```bash
sudo mkdir -p /run/backup
sudo mount /dev/sdb4 /run/backup
sudo bash create-recovery-usb.sh /dev/sdb --update /run/backup --dry-run
sudo bash create-recovery-usb.sh /dev/sdb --update /run/backup
sudo umount /run/backup
```

## From Archiso

Choose external boot, then the ordinary Arch Linux live entry in Submarine. At the root console, check that exactly one partition has the backup label and mount it outside `/mnt`.

```bash
lsblk -o PATH,SIZE,MODEL,LABEL,FSTYPE,MOUNTPOINTS
mkdir -p /run/backup
mount -L ARCH_BACKUP /run/backup
bash /run/backup/recovery/launcher
```

For restore only, use `mount -o ro -L ARCH_BACKUP /run/backup` instead. The launcher checks and extracts its payload into temporary storage. No connection is needed for recovery. To use the same tools without creating the USB, download `recovery.sh` beforehand and run it using Bash. A new Arch installation still requires package mirrors.

### Whole-disk images

The following commands are alternatives to the numbered menu. The disk picker shows all supported drives. Select the **entire internal disk**, for example `/dev/mmcblk1`, after checking its size and partitions. Leave its partitions unmounted and swap inactive. Hardware boot areas such as `mmcblk1boot0` and `mmcblk1boot1` are excluded.

```bash
tool=/run/backup/recovery/launcher
bash "$tool" --backup /run/backup
```

Backups include the partition table, signed kernel, OS, credentials and potentially deleted data. They are compressed, **not encrypted**. Store copies securely. Use a separate physical partition with room for the original disk plus a margin. Each backup gets a new directory under `backups/` containing `disk.img.zst`, its SHA-256 file, `metadata.json` and `partitions.json`. Wait for the full comparison against the original disk. Never restore a `.partial` directory.

Select an image through the menu or set its exact path below. Verification asks for a disk to check the expected byte count. It does not compare against that disk's current contents. The restore operation first checks integrity and capacity, then writes the entire selected destination and compares the resulting bytes with the decompressed stream.

```bash
image=/run/backup/backups/REPLACE-WITH-DIRECTORY/disk.img.zst
bash "$tool" --verify-backup "$image"
bash "$tool" --restore-disk "$image" --dry-run
bash "$tool" --restore-disk "$image"
```

**Only restore to the original device or equivalent hardware. This destroys every partition on the selected target.** Leave power connected. New backups require the same board definition, logical sector size and exact size. Older raw images such as `/run/backup/arch-dedede.img.zst` require a matching `.img.zst.sha256` file from `sha256sum` with the image basename. There is no board metadata for these, so confirm the displayed board manually. Checksums cannot authenticate a malicious image.

After a verified restore, leave the backup directory, unmount and power down. Remove the USB and boot the internal disk in Developer Mode.

```bash
cd /
umount /run/backup
poweroff
```

### Troubleshooting and boot repair

- **Wrong disk or busy device** — Check `lsblk`, `findmnt` and `swapon --show`. Keep the backup mounted and the internal disk unmounted. Never force a busy live drive offline.
- **Interrupted backup** — Start a new backup with enough space. Keep previous complete directories until the replacement passes verification.
- **Integrity or size mismatch** — Stop and locate the matching complete image, checksum and destination. Do not pad, truncate or force a restore.
- **Interrupted restore** — Remain in Archiso. Check power and connections, then repeat the entire verified restore from the intact image.
- **Unknown board** — Run `bash "$tool" --diagnose --report /run/backup/hardware.json`. Reports omit serial numbers and PARTUUIDs. Review before sharing. Existing report files are never overwritten.
- **Kernel update failed** — Use the commands below on a trusted installation. Recovery mounts the root and runs its programs as root. These operations leave the partition layout intact.

| Option | Effect |
| --- | --- |
| `--recover verify` | Check the installed kernel against the saved signed image |
| `--recover diagnose` | Check flags, images, IDs, hook and kernel files with the installed v0.2 helper |
| `--recover rebuild` | Regenerate the initramfs and repack the kernel |
| `--recover restore` | Restore only the saved kernel image. Does not roll back modules or the full system |
| `--recover repair` | Reinstall both bundled boot packages and helper, regenerate config from detected IDs and board, rebuild and verify |

Example: `bash "$tool" --recover repair`. Repair expects the original two-partition layout and working Arch root, pacman, stock kernel, mkinitcpio, Python and runtime dependencies. It cannot reconstruct a lost root filesystem. Config and hook customizations may be overwritten. For a report from the installed system use `sudo chromebook-boot diagnose --report /root/boot.json`.
