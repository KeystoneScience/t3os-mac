# M4 Max Mac Studio application trial

This branch adds the J575c / T6041 Studio to the M4 application port. It preserves the base M4 Mac mini. Aurora manages boot, firmware, drivers, kernel and partitions. Do not use the PC installer, write the guest image to disk or remove macOS. A VM rehearsal cannot establish native boot or unattended recovery.

## Prepare

1. Confirm the target is Mac16,9 (M4 Max). Have a verified independent backup, someone at the power button, a working local display and keyboard, and a recovery Mac. Test KVM video and input in Startup Options. See [Aurora Recovery](https://github.com/aurora-silicon/aurora-distributions/blob/main/docs/whole-disk.md).
2. The reference is [Aurora Installer Beta 3.1](https://github.com/aurora-silicon/aurora-installer/releases/tag/v0.2.0-beta.3.1), Beta channel, Ubuntu 26.04 Minimal, build 51406500429. Treat another build as a new validation target. Check live capacity and experimental hardware warnings in Aurora. After installation alongside macOS, apply Aurora updates and reboot. Confirm both boot paths and wired networking. Avoid Neural Engine jobs while [the M4 Max freeze](https://github.com/aurora-silicon/linux/issues/5712) remains open.
3. Use a dedicated, ordinary Linux account in a systemd login session. Verify the downloaded kit against its separately supplied SHA-256 before extracting. In the extracted t3os-m4-test folder run the following checks without sudo.

```sh
sha256sum -c SHA256SUMS
python3 -IB check.py
```

Require status `passed`, target `aurora-ubuntu-minimal-j575c`, chip `t6041`, and a simulated package plan. Stop on a blocked check. Review proposed changes with the following command. Reject removals, downgrades and changes to boot, storage, network, drivers or security packages.

```sh
apt-get -s --no-remove --no-install-recommends install ./t3os-m4.deb
```

## Activate only after reviewing the simulation

Install the same verified package. Check the final APT prompt. Only the package install requires elevated privileges. Preparation downloads pinned ARM64 user tools. WebKit works by default. Chrome must be installed separately on native Ubuntu. Use fixtures first and keep provider credentials outside the trial.

```sh
sudo apt-get --no-remove --no-install-recommends install ./t3os-m4.deb
t3os-m4 check
t3os-m4 prepare --fetch-tools
t3os-m4 verify
t3os-m4 doctor
t3os-m4 workspace start demo --desktop
t3os-m4 screen list
t3os-m4 workspace close demo
```

## Optional unattended T3 service

The accompanying user unit is opt-in. It binds to loopback and limits restarts. It discards server output to avoid logging access links. For diagnostics run the ExecStart command privately in the foreground with the unit stopped. Use the same user that prepared the application. From the folder containing the service template, check for an existing unit and port conflict before copying.

```sh
install -Dm644 t3os-studio.service ~/.config/systemd/user/t3os-studio.service
systemctl --user daemon-reload
systemctl --user start t3os-studio
systemctl --user is-active t3os-studio
ss -Hltn 'sport = :3773'
```

Confirm only 127.0.0.1 listens. Use an authenticated SSH tunnel over the private tailnet, for example `ssh -N -L 127.0.0.1:3773:127.0.0.1:3773 USER@LINUX-HOST`. Use `t3os-m4 run t3 pair` privately on the Studio. Never share the pairing token. Linux needs its own Tailscale enrollment and SSH keys. The macOS session is unavailable while Linux runs.

After successful access tests, enable the user unit with `systemctl --user enable t3os-studio`. For startup before login an administrator can enable lingering for the dedicated account using `loginctl enable-linger USER`. Track prior settings. Verify storage unlock, Ethernet, SSH, tailnet and paired T3 after logout, a cold boot and a supervised power recovery test. A passphrase prompt still requires an operator. Verify continued access before making Linux the default.

Start with four independent terminal worktrees, two build workers per job and two browser displays per controller. The Studio allows 4 GiB per display with a two-core cap. These are limits, not reservations. The displays share a user and cannot isolate mutually untrusted jobs. Compare successful jobs per hour and memory pressure before increasing concurrency. Avoid automatic sleep during agent work.

Before maintenance, stop the unit and close workspaces. Use `t3os-m4 status` and `t3os-m4 use COMMIT` to select a previously verified revision. To retire the service run `systemctl --user disable --now t3os-studio`, remove only the unit you installed and reload the user manager. Restore prior linger settings. User data survives package removal.

## Reproduce on an isolated ARM64 build guest

Use [guest setup](guest-setup.md) first. In the lead checkout run `dev/guest sync`, `dev/guest verify`, `dev/guest studio-test`, `dev/guest studio-audit` and `dev/guest m4-kit` sequentially. The audit needs 12 GiB free in the guest. It reads a signed snapshot and downloads a 2.88 GB image without mounting it. Studio and Mini audit receipts are separate. The resulting package supports both boards. Its native commands detect the actual board and refuse a VM.
