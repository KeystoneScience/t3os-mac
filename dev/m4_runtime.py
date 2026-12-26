from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import guest_artifacts as artifacts
import install_guest
from m4_elf import check_elf

SOURCE = Path(__file__).resolve().parents[1]
ID = re.compile("[0-9a-f]{40}")


def source_commit():
    version = dict(line.split("=", 1) for line in (SOURCE / "VERSION").read_text().splitlines())
    if not ID.fullmatch(version["commit"]) or version["version"] != "0.0.4":
        raise ValueError("Use the packaged T3 OS candidate built from a reviewed commit")
    return version["commit"]


def private(path, create=False):
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("Refusing redirected application storage")
    if create and not path.exists():
        path.mkdir(mode=0o700, parents=True)
    info = path.lstat()
    if not path.is_dir() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Expected a private application directory owned by this user")


def current(base):
    link = base / "current"
    if link.is_symlink():
        target = link.readlink()
        if (target.parent != base / "releases" or not ID.fullmatch(target.name)
                or target.resolve() != target or (target.exists() and not target.is_dir())):
            raise ValueError("Unexpected active release link")
        return target
    if link.exists():
        raise ValueError("Unmanaged path at current")
    return None


def workspace_manager(base, args):
    return [SOURCE / "guest/bin/t3os-workspace", "--manage-m4", base, *args]


@contextmanager
def lock(base, action):
    private(base, create=action == "prepare")
    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        writing = action in ("prepare", "use")
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if writing else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Close T3 OS sessions or wait for maintenance to finish") from None
        for name in ("state", "releases", "tools", "work"):
            private(base / name, create=action == "prepare")
        if writing:
            active = current(base)
            if active or (base / "state/workspaces.sock").exists():
                result = subprocess.run(workspace_manager(base, ["busy"]), timeout=12,
                                        capture_output=True)
                if result.returncode != 1:
                    raise ValueError("A workspace is running or its state is unknown")
        os.set_inheritable(fd, True)
        yield
    finally:
        os.close(fd)


def verified_tools(root, pins, fetch=False):
    private(root.parent)
    if root.resolve(strict=True) != root or not root.is_dir() or root.stat().st_uid != os.getuid():
        raise ValueError("Unexpected runtime store")
    targets = {}
    for name, pin in pins.items():
        target = artifacts.check_tool(name, pin, fetch, root=root)
        binary = target.parent / pin["entry"] if name == "t3" else target
        for path in artifacts.verified_binaries(name, binary):
            check_elf(path)
        targets[name] = target
    targets["uvx"] = targets["uv"].with_name("uvx")
    targets["bunx"] = targets["bun"]
    return targets


def tree_hash(directory):
    value = hashlib.sha256()
    for path, (mode, data) in sorted(install_guest.inventory(directory).items()):
        if path == Path("SHA256"):
            continue
        row = [str(path), mode, data.hex() if isinstance(data, bytes) else str(data)]
        value.update(json.dumps(row).encode() + b"\n")
    return value.hexdigest()


def verify_tree(directory):
    private(directory)
    record = directory / "SHA256"
    if (not ID.fullmatch(directory.name) or record.is_symlink() or not record.is_file()
            or record.read_text() != tree_hash(directory) + "\n"
            or (directory / "COMMIT").read_text() != directory.name + "\n"
            or not (directory / "M4").is_file()):
        raise ValueError("Release files changed. Refusing to activate")


def verify_release(base, commit, *, tools=None):
    if not ID.fullmatch(commit):
        raise ValueError("Expected a full commit SHA")
    target = base / "releases" / commit
    verify_tree(target)
    targets = verified_tools(tools or base / "tools", artifacts.plan("arm64", lock=target / "runtimes.json"))
    for name, path in targets.items():
        link = target / "runtime-bin" / name
        if not link.is_symlink() or link.readlink() != path:
            raise ValueError(f"Unexpected runtime link for {name}")
    return target


def select(base, target):
    if target.parent != base / "releases":
        raise ValueError("Expected a managed release")
    verify_tree(target)
    current(base)
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        link = Path(tmp) / "current"
        link.symlink_to(target)
        link.replace(base / "current")


def prepare(base, commit, *, tools=None, fetch=False):
    if not ID.fullmatch(commit):
        raise ValueError("Expected a full commit SHA")
    if shutil.disk_usage(base).free < 5 * 2**30:
        raise ValueError("Need at least 5 GiB free for staging")
    if tools is not None and fetch:
        raise ValueError("Rehearsal uses existing tools only")
    pins = artifacts.plan("arm64")
    targets = verified_tools(tools or base / "tools", pins, fetch)
    final = base / "releases" / commit

    def link(directory):
        artifacts.link_tools(directory, targets, base=base)

    with tempfile.TemporaryDirectory(dir=base) as tmp:
        stage = Path(tmp) / commit
        stage.mkdir(mode=0o700)
        install_guest.stage(stage, commit, base=base, link=link, guide=SOURCE / "native/GUIDE.md")
        (stage / "M4").write_text("ubuntu-minimal\n")
        shutil.copyfile(artifacts.LOCK, stage / "runtimes.json")
        checksum = tree_hash(stage)
        (stage / "SHA256").write_text(checksum + "\n")
        if final.is_symlink() or (final.exists() and not final.is_dir()):
            raise ValueError("Unmanaged release path")
        install_guest.configure_agents(base, guide_source=stage / "GUIDE.md")
        if fetch:
            install_guest.prepare_vite(stage, base)
        if final.exists():
            try:
                verify_tree(final)
            except (ValueError, OSError):
                private(final)
                backup = Path(tempfile.mkdtemp(prefix="recovered-", dir=base)) / commit
                final.rename(backup)
                try:
                    stage.rename(final)
                except BaseException:
                    backup.rename(final)
                    raise
        else:
            stage.rename(final)
        select(base, final)
    return final


def command(base, action, args):
    if action == "workspace" and args and args[0] in ("list", "attach", "close"):
        return workspace_manager(base, args)
    release = current(base)
    if not release:
        raise ValueError("Run t3os-m4 prepare first")
    verify_tree(release)
    binary = release / "bin"
    if action in ("workspace", "screen"):
        return [binary / ("t3os-" + action), *args]
    if action == "desktop":
        args = ["--desktop", *args]
    elif action == "doctor":
        args = ["t3os", "doctor", *args]
    elif action == "mcp":
        args = ["/usr/bin/python3", release / "lib/t3os/desktop_mcp.py"]
    return [binary / "t3os-guest", *args]
