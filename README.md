# Native Arch Linux installer for Chromebooks

Experimental x86_64 installer for stock Depthcharge firmware. It keeps Archinstall's menus for users, locale, desktop, networking and packages. It owns the disk layout, initramfs and developer-signed ChromeOS kernel. No custom firmware, AUR helper or system setuptools downgrade is needed.

**v0.2 is experimental. Start with a disposable external disk.** Installation erases the entire selected disk, including ChromeOS if you choose internal storage. Back up your data and prepare ChromeOS recovery media. Keep an independent Archiso and Submarine available for recovery.

## What has been tested

| Platform | Evidence |
| --- | --- |
| Intel Jasper Lake dedede, internal eMMC | v0.1 user-confirmed Archinstall setup, direct stock Depthcharge boot, kernel reinstall, verification and reboot |
| v0.2 backup and recovery | Disposable image tests. Physical restore and boot repair still need testing |
| v0.2 recovery USB | Sparse disk tests including the December 2026 Archiso. Physical USB boot still needs testing |
| Other x86_64 Chromebooks | Board detection only. Treat as untested |

## Choose an entry point

| Release asset | Use |
| --- | --- |
| `install.sh` | Small online launcher for Archiso |
| `recovery.sh` | Self-contained Archiso launcher with boot packages and board definitions |
| `create-recovery-usb.sh` | Same offline bundle named to open the USB builder on a Linux host |

All three come from [GitHub Releases](https://github.com/Xman10110/chromebook-compatible-archinstall/releases). Download the **v0.2** assets from a published release. See the [one-drive setup, backup, restore and troubleshooting guide](RECOVERY.md). The numbered menu accepts a task number and Enter. Press Enter on an empty prompt to exit. Use `--install` to go directly to Archinstall setup.

## Before installing

- Use an x86_64 Chromebook in Developer Mode that permits external boot and developer-signed kernels. Keep Developer Mode enabled. The installer does not change firmware flags or bypass management restrictions.
- The first target is the Intel Jasper Lake **dedede** family. Other x86_64 boards need matching DMI identifiers and a zImage load address and size limit in the bundled [upstream board database](https://github.com/alpernebbi/depthcharge-tools/blob/master/depthcharge_tools/boards.ini). A match is not proof of working hardware. ARM, encrypted roots and dual boot are outside this version.
- Boot a stock Archiso containing **Archinstall 4.5** through Submarine as described in [the original guide](initial%20guide.pdf). Connect to the internet, for example using `iwctl`. Check the version with `pacman -Q archinstall`. Use the root console and leave `/mnt` empty.
- Use a disk with 512-byte logical sectors and at least 8 GiB. Allow substantially more space for a desktop. USB, SD, eMMC and NVMe depend on firmware and Linux support.
- Separate media is simplest. To reuse the ISO disk, boot with `copytoram=y` and enough RAM for the live filesystem. The installer checks the overlay, the actual loop backing file, mounts, swap and storage holders. It refuses busy disks even when the boot parameter was supplied. If the ISO is still mounted or verification fails, use separate media. Do not force-unmount the live filesystem.

## Run a published release

The URL must point to a **release asset**. The source tree's `install.sh` is a template.

```bash
curl -fL https://github.com/Xman10110/chromebook-compatible-archinstall/releases/download/v0.2.0/install.sh -o /tmp/chromebook.sh && bash /tmp/chromebook.sh --dry-run
```

The preview checks dependencies, board data and the selected drive without partitioning. The installation checks connectivity before opening Archinstall. Check the serial number, size and existing filesystems. For a specific version, use `releases/download/v0.2.0/install.sh` with a published tag.

```bash
bash /tmp/chromebook.sh
```

Select **Install Arch Linux**, choose the disk and configure Archinstall. The disk, bootloader and kernel entries are locked. Add a user and choose networking for the installed system. Confirm the configuration, then type the exact erase phrase shown for the target. Cancelling before this prompt completes leaves the disk intact. Once partitioning starts, an error can leave a partial installation.

The installer creates a GPT with one 1 GiB raw ChromeOS kernel partition and an ext4 root using the rest. It mounts only the root, runs Archinstall without an EFI bootloader, installs the two project packages, builds the image and verifies the written bytes before enabling priority 10, success 1 and zero remaining tries. The root is identified by PARTUUID.

Wait for **Verified and unmounted** from this installer. Remove Submarine and any separate ISO device. Keep the installed disk attached. Use external boot (Ctrl+U) for USB/SD or internal boot (Ctrl+D) on a compatible device. An internal installation replaces ChromeOS. Audio, suspend and other model-specific Linux configuration may need additional work.

## Updates and recovery

As root in the installed system, run any of these commands.

```bash
chromebook-boot status
chromebook-boot diagnose --report /root/boot-report.json
chromebook-boot verify
chromebook-boot rebuild
chromebook-boot restore
```

The mkinitcpio post hook repacks the primary stock Linux image on regeneration, including ordinary kernel updates and `mkinitcpio -P`. The helper checks the root and kernel identities against `/etc/chromebook-boot.json`, limits the image size, verifies the developer signature and reads back the write. It stores current and previous signed images under `/var/lib/chromebook-boot`. The public ChromiumOS development keys provide format compatibility. Anyone with these keys can sign images.

**If a hook fails, verify before rebooting.** One kernel partition cannot provide atomic updates. A failed write can require external media. Restore uses the last committed copy when the partition differs from it, otherwise it uses the previous copy. Restoring an image does not restore old kernel modules, packages or user data. Prefer a fresh rebuild when possible.

Boot independent Archiso media, download the release script again, and use one of the following. Recovery executes programs from the selected root as root. Only select your own trusted installation.

```bash
bash /tmp/chromebook.sh --recover verify
bash /tmp/chromebook.sh --recover repair
bash /tmp/chromebook.sh --recover rebuild
bash /tmp/chromebook.sh --recover restore
```

Recovery does not repartition. It requires the installed helper and config. Rebuild regenerates the initramfs, while restore uses the saved image. Both verify the result and reapply the boot attributes. Repair can reinstall the project packages, helper, config and hook when the underlying Arch system, dependencies and kernel are intact. It also upgrades a v0.1 installation without repartitioning. The project packages are cached under `/var/cache/chromebook-boot` and are not updated by the official Arch repos.

## Build and publish on GitHub

1. Push the source tree including `.github/workflows/release.yml` to a public repository. Enable GitHub Actions.
2. Open **Actions → Build Chromebook installer → Run workflow**. Supply a fresh tag such as `v0.2.0`. For reproducible source selection, supply reviewed 40-character commits for [depthcharge-tools](https://github.com/alpernebbi/depthcharge-tools) and [vboot_reference](https://chromium.googlesource.com/chromiumos/platform/vboot_reference/). Empty fields resolve each upstream branch once per build. Both hashes are recorded in `SOURCES`.
3. The build runs on Arch Linux, builds the two PKGBUILDs, checks the Archinstall menu, tests the board definition and packs and verifies a real stock kernel with a small test initramfs. It also exercises cgpt on a sparse file. The release job creates a **draft** with the bootstrap, offline recovery launcher, USB builder, source revisions, bundle and signed checksum manifest. Review the build and assets before publishing. A draft is not anonymously downloadable.
4. For initial testing, publish a prerelease and use its explicit tag URL. Promote a stable release only after hardware validation. GitHub's latest URL excludes prereleases.

The generated bootstrap embeds the versioned HTTPS URL, manifest hash and a release-specific Ed25519 public key. It checks the downloaded manifest, signature and archive before extraction. The signing key is ephemeral. Trust starts with the bootstrap downloaded from GitHub. Verify its hash through an independent trusted channel if you need publisher authentication. The workflow prints the bootstrap SHA-256. No permanent signing secret is required.

## Validation

Run `python -m unittest discover -s tests -v` from the repository on Linux with Python 3.11+, Bash, OpenSSL, tar, Zstandard and util-linux. The tests use temporary files and mocked device operations. They do not select a physical disk.

For a disposable Archinstall test, run `bash scripts/vm.sh /path/to/archlinux.iso` with QEMU installed. The VM presents synthetic Google DMI data and an empty temporary NVMe disk. Boot the ISO, run the preview, exercise cancellation, then install to the serial **DISPOSABLE**. Decline reboot and run recovery verification while the guest is open. The temporary disk is deleted when QEMU exits. Standard QEMU firmware cannot test Depthcharge boot.

On dedede, first test an external SSD with a separate ISO, then repeat using verified RAM-backed media. Check direct boot without Submarine, `chromebook-boot verify`, a kernel update, `mkinitcpio -P`, a second boot and recovery. Validate internal installation last, with a full backup. Report failures with the release tag, board name, Archiso date and sanitized error output. Never post passwords or private configuration.
