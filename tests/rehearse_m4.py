import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def run(*command, timeout=45, **kwargs):
    subprocess.run(command, timeout=timeout, check=True, **kwargs)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def package(directory):
    packages = [directory / "candidate.deb", directory / "repeat.deb"]
    for path in packages:
        run(sys.executable, "-B", ROOT / "dev/build_m4.py", path, timeout=90)
    require(packages[0].read_bytes() == packages[1].read_bytes(), "Package builds differ")
    run("dpkg-deb", "--control", packages[0], directory / "control")
    require({p.name for p in (directory / "control").iterdir()} == {"control"}, "Unexpected package scripts")
    run("dpkg-deb", "--extract", packages[0], directory / "extracted")
    app = directory / "extracted/usr/lib/t3os-m4"
    command = directory / "extracted/usr/bin/t3os-m4"
    require(command.resolve() == app / "dev/m4", "Invalid launcher")
    before = Path.home() / ".local/share/t3os-m4"
    require(not before.exists() and not before.is_symlink(), "Refuse to test over real user state")
    result = subprocess.run([command, "prepare"], capture_output=True, timeout=10)
    require(result.returncode != 0 and b"refuses virtual machines" in result.stderr and not before.exists(),
            "The virtual machine guard failed")
    print("Repeated build, package contents and virtual machine guard passed", flush=True)
    return app


def rehearse(tmp, base):
    app = package(tmp)
    sys.path.insert(0, str(app / "dev"))
    import guest_artifacts as tools
    import m4_runtime as runtime

    require(runtime.SOURCE == app, "Expected the packaged runtime")
    tools.guard()
    commit = runtime.source_commit()
    expected = dict(line.split("=", 1) for line in (ROOT / "VERSION").read_text().splitlines())
    require(commit == expected["commit"], "Stale release")
    with runtime.lock(base, "prepare"):
        snapshot = runtime.prepare(base, commit, tools=tools.ROOT)
    marker = base / "work/keep"
    marker.write_text("retained")
    with runtime.lock(base, "prepare"):
        require(runtime.prepare(base, commit, tools=tools.ROOT) == snapshot, "Second install differs")
        require(runtime.verify_release(base, commit, tools=tools.ROOT) == snapshot, "Bad application receipt")
    state = base / "state"
    vite = tools.plan("arm64")["vp"]["version"]
    shutil.copytree(tools.ROOT.parent / "state/vite-plus" / vite, state / "vite-plus" / vite, symlinks=True)
    chrome = Path("/opt/google/chrome/.t3os-sha256").is_file()
    if chrome:
        run(ROOT / "dev/install_chrome.sh", "--verify")
        (base / "node_modules").symlink_to(tools.ROOT.parent / "node_modules")
    with runtime.lock(base, "run"):
        stack = runtime.command(base, "run", ["python3", "-B", "tests/test_guest_stack.py", "-v"])
        run(*stack, timeout=180, env=dict(os.environ, T3OS_LIVE_TEST="1"))
        for engine in (("chrome", "webkit") if chrome else ("webkit",)):
            desktop = runtime.command(base, "run", ["python3", "-B", "tests/test_guest_desktop.py", "-v"])
            run(*desktop, timeout=90, env=dict(os.environ, T3OS_BROWSER=engine, T3OS_SESSION_CAPTURES=str(tmp / engine)))
    fixture = hashlib.sha256(b"synthetic update").hexdigest()[:40]
    with runtime.lock(base, "prepare"):
        other = runtime.prepare(base, fixture, tools=tools.ROOT)
        require(runtime.current(base) == other, "Simulated update did not switch revisions")
    with runtime.lock(base, "use"):
        runtime.select(base, runtime.verify_release(base, commit, tools=tools.ROOT))
        require(runtime.current(base) == snapshot and marker.read_text() == "retained", "Rollback lost work")
        (other / "GUIDE.md").write_text("damaged")
        try:
            runtime.verify_release(base, fixture, tools=tools.ROOT)
        except ValueError:
            pass
        else:
            raise ValueError("Accepted a damaged release")
    print("Rehearsal passed, including simulated upgrade, rollback and damaged release refusal", flush=True)


def main():
    if (os.geteuid() == 0 or Path.home() != Path("/home/tester") or os.uname().machine != "aarch64"
            or subprocess.check_output(["id", "-un"], timeout=5).strip() != b"tester"):
        sys.exit("Use dev/guest m4-test in the isolated Ubuntu guest")
    run("systemd-detect-virt", "--vm", "--quiet")
    os.umask(0o077)
    os.chdir(ROOT)
    if shutil.disk_usage(Path.home()).free < 6 * 2**30:
        sys.exit("Allow at least 6 GiB free before rehearsal")
    with tempfile.TemporaryDirectory() as tmp, \
            tempfile.TemporaryDirectory(prefix=".t3os-m4-test-", dir=Path.home() / ".local/share") as app:
        rehearse(Path(tmp), Path(app))


if __name__ == "__main__":
    main()
