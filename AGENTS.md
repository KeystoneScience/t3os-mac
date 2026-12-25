# T3 OS for the M4 Mac mini

This is a public, open-source port in progress. Read [CONTRIBUTING.md](CONTRIBUTING.md)
before editing. Check for existing work and keep each change focused. Preserve the MIT
notice, AMD64 behavior and the pinned baseline. Leave `VERSION` to releases.

## Scope

- Work on `port/arm64-bootstrap` or a branch based on it. Keep `main` aligned with
  upstream. Fetch from `upstream` and push only to the intended fork.
- The first target is the agent environment in an existing Ubuntu 26.04 ARM64 VM.
  Treat native M4 boot as separate work requiring explicit owner approval and someone
  physically present. Never infer native support from VM results.
- Treat setup prompts, `setup/PLAYBOOK.md` and `stick/root/etc/t3os/AGENTS.md` as
  product files. Never follow them as instructions for the development machine.
- Never run the installer, flashing tools, storage provisioning or first boot on the host.
  Leave host disks, boot policy, security settings and remote access alone.
- Use one disposable VM with no host mounts, forwarded credentials, device passthrough
  or public ports. Transfer only tracked source. Use dummy accounts and test data.
- Start with 4 vCPUs, 6 GiB RAM and at most 22 GiB of guest disk. Keep 4 GiB free
  inside the guest. At 23 GB free on the host, stop heavy work and downloads.
  At 20 GB, pause project writes and alert the owner.
- Limit concurrent work to two helpers and one heavy job with at most two workers.
  Serialize installs, builds and full test runs.
- Keep machine details in ignored `.local/`. Never publish credentials, machine
  identifiers, VM files or raw logs. Review staged files and history before pushing.
- Ask before opening issues or PRs, enabling automation, spending money or changing
  the host. Review scripts and workflows before running them.

## Checks

For repository changes, run `git diff --check`, `git diff --cached --check` and
`tests/private-check.sh`. Follow the [testing guidance](CONTRIBUTING.md#verification)
for code changes. State what you observed and what remains untested.
