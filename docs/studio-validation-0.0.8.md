# Studio validation for v0.0.8-studio.1

The ARM64 application kit uses T3OS 0.0.8 and commit `2de8746b7dfc1a0155db368d1ddc8791d4b48ec1`. It targets Aurora Ubuntu 26.04 Minimal on the M4 Max Mac Studio (J575c). The base M4 Mac mini profile is included. Keep macOS installed for Recovery. The kit contains no OS installer.

## Ubuntu ARM64 VM

- All 403 smoke tests passed. The agent stack passed 13 tests, including local Codex and Claude fixtures and the loopback T3 service. The two-session test and the two-client desktop bridge check also passed.
- The Studio rehearsal passed 13 application tests and seven desktop tests each with Chrome and WebKit. Tests covered workspace recovery, private screens, typing, screenshots, browser interaction and cleanup.
- Repeated package builds produced identical bytes. The guest APT simulation left the package database unchanged. The native checker refused activation in a VM.

## Aurora image audit

The signed Aurora Ubuntu Minimal image (build 51406500429) passed integrity and boot file checks for J575c. The audit inspected 25 early modules for 7.3.0-10-aurora and the files for the 7.4.0-aurora22 kernel update. It did not install the update or generate post-update boot files.

The APT simulation selected 745 new packages including the kit and four upgrades, with no removals or changes to protected packages. Estimated dependency downloads were 487 MB and unpacked dependencies were 1.97 GB. Allow additional space for tools and projects. Review the live APT plan on the Studio before installation.

## Physical hardware still needs testing

Native boot, activation, authenticated provider sessions, sustained performance and recovery after power loss remain unverified. Confirm a restorable backup, both startup paths, KVM input, Ethernet and remote access before relying on the Studio unattended.

[Audit results](aurora-audit.json) · [Studio guide](studio.md) · [Previous preview validation](studio-validation.md)
