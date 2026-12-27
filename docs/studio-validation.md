# Studio candidate validation

Local revision `3b7c5876af72be71c82758586c9ad9dd098b3025` extends the T3OS M4 application fork at `c5122d47f38a1585ca53b44edbf9ec44f4bd8089`. The fork uses upstream T3OS 0.0.4. The kit contains the ARM64 agent application and a read-only checker. It does not install Ubuntu or replace macOS. Do not use the PC flash scripts.

## Verified on the build laptop

- The isolated Ubuntu 26.04 ARM64 VM passed 338 smoke tests. Repeated builds of the application produced the same SHA-256. The package has no maintainer scripts. The checker rejected a corrupted package and refused native activation in a VM.
- Cached and fresh-download Studio rehearsals each passed 13 application tests plus seven desktop tests apiece on Chrome and WebKit. The fixtures exercised Codex and Claude tools without model requests, T3 pairing UI, restart and project persistence, two separate desktops, the Studio memory limit, workspace protection, rollback and damaged-release repair.
- Separate guest checks passed for Playwright, two host clients, TigerVNC and four simultaneous detached terminal workspaces with independent files. These are functional checks. Throughput with real models and heavy builds is unmeasured.
- All 23 VM diagnostics passed after restart and clock synchronization. An immediate startup check initially warned that the clock had not yet synchronized.
- The optional unit passed systemd syntax verification with the extracted executable path. A temporary VM variant using the guest launcher and guest paths served only 127.0.0.1 on start and restart, then stopped and was removed. No persistent service was enabled.
- The pinned Aurora Ubuntu Minimal image passed catalog, signature, metadata, payload and filesystem checks. The audit inspected Studio-specific boot files and 25 early modules for 7.3.0-10-aurora and separately inspected the 7.4.0-aurora22 update kernel. It did not generate post-update boot files. See [audit results](aurora-audit.json).
- APT simulation against the pinned image selected 745 new packages including this kit and four upgrades, with no removals or protected changes. The dependency estimate was 487 MB to download and 1.97 GB unpacked, excluding separately downloaded tools and project storage. Use the live plan on the Studio.

## Still requires the physical Studio

Confirm the board identity, available space and backup before native installation. Test both startup paths, current firmware and kernel, graphics, networking, disk unlock, time sync, provider sessions, remote access and service recovery after a power cycle. No physical host was repartitioned or enrolled. The native application and service have not run on the Studio.
