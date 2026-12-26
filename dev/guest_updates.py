import base64
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

import guest_artifacts
import m4_apt
import m4_release
import ubuntu_tools

AURORA_KEY = ("https://raw.githubusercontent.com/aurora-silicon/ubuntu-aurora/"
              "be0bc74335c507b8a77993522deab16abe7d7a4a/packages/aurora-archive-keyring/keys/aurora-ubuntu-archive.asc")
GITHUB = "https://api.github.com/repos/"
NPM = "https://registry.npmjs.org/"


def metadata(url):
    return json.loads(m4_release.read_small(None, url, 4 * 2**20))


def version(value):
    if not isinstance(value, str) or not re.fullmatch(guest_artifacts.VERSION, value):
        raise ValueError("Unexpected publisher version")
    return value


def check_github(pin):
    location = urlsplit(pin["url"])
    match = re.fullmatch(r"/([\w.-]+/[\w.-]+)/releases/download/v([^/]+)/[^/]+", location.path)
    if location.netloc != "github.com" or not match or match[2] != pin["version"]:
        raise ValueError("Unexpected GitHub download location")
    url = GITHUB + match[1] + "/releases/"
    data = metadata(url + "latest")
    latest = version(data["tag_name"].removeprefix("v"))
    if latest != pin["version"]:
        data = metadata(url + "tags/v" + pin["version"])
    if data["tag_name"] != "v" + pin["version"] or data["draft"] or data["prerelease"]:
        raise ValueError("Pinned GitHub release unavailable")
    asset, = [a for a in data["assets"] if a["browser_download_url"] == pin["url"]]
    if asset["size"] != pin["bytes"] or asset["digest"] != pin["integrity"]:
        raise ValueError("GitHub asset size or digest changed")
    return latest


def check_npm(pin, suffix=""):
    url, separator, _ = pin["url"].partition("/-/")
    if not separator or not url.startswith(NPM):
        raise ValueError("Unexpected npm download location")
    data = metadata(url + "/latest")
    latest = version(data["version"])
    selected = pin["version"] + suffix
    if selected != latest:
        data = metadata(url + "/" + selected)
    if (data["version"] != selected or data["dist"]["tarball"] != pin["url"]
            or data["dist"]["integrity"] != pin["integrity"]):
        raise ValueError("npm artifact or integrity changed")
    return latest


def publishers():
    pins = guest_artifacts.plan("arm64")
    lock = json.loads(Path(__file__).with_name("playwright").joinpath("package-lock.json").read_text())
    for key, entry in lock["packages"].items():
        if key:
            pins[key.removeprefix("node_modules/")] = {"url": entry["resolved"], "version": entry["version"],
                                                       "integrity": entry["integrity"]}
    result = {}
    for name, pin in pins.items():
        try:
            latest = (check_github(pin) if pin["url"].startswith("https://github.com/") else
                      check_npm(pin, "-linux-arm64" if name == "codex" else ""))
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Could not verify publisher metadata for {name} ({type(exc).__name__})") from None
        result[name] = {"pinned": pin["version"], "published": latest, "matches": latest == pin["version"]}
    return result


def check_packages(work, arch):
    stage = work / arch
    base = stage / "apt"
    sources = stage / "etc/apt/sources.list.d"
    keys = stage / "usr/share/keyrings"
    for folder in (sources, keys, stage / "etc/apt/preferences.d", stage / "var/lib/dpkg"):
        folder.mkdir(parents=True)
    (stage / "var/lib/dpkg/status").touch()
    for name in (("ubuntu", "aurora") if arch == "arm64" else ("ubuntu",)):
        (sources / f"{name}.sources").write_text(m4_apt.source_definition(name, arch))
        path = keys / m4_apt.KEYRINGS[name][0]
        if name == "ubuntu":
            shutil.copyfile(Path("/usr/share/keyrings") / path.name, path)
        else:
            armor = m4_release.read_small(None, AURORA_KEY, 4096)
            body = b"".join(line for line in armor.splitlines() if line and not line.startswith((b"-", b"=")))
            path.write_bytes(base64.b64decode(body, validate=True))
    query = m4_apt.signed_index(stage, base, arch=arch)
    pins = ubuntu_tools.plan(arch)
    records = query("apt-cache", "--no-all-versions", "show", *(f"{name}:{arch}" for name in pins))
    ubuntu_tools.check_index(arch, pins, records)
    print(f"Signed Ubuntu {arch} index matches {len(pins)} package pins", flush=True)
    if arch == "arm64":
        kernel = m4_apt.feed_kernel(query)
        return m4_apt.inspect_update(base, query, kernel)


def main():
    guest_artifacts.guard()
    subprocess.run(["/usr/bin/systemd-detect-virt", "--vm", "--quiet"], check=True, timeout=5)
    os.umask(0o077)
    for event in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(event, guest_artifacts.interrupted)
    if shutil.disk_usage(Path.home()).free < 6 * 2**30:
        raise ValueError("Allow 6 GiB free for signed indexes and the prebuilt kernel")
    for arch in ("amd64", "arm64"):
        with tempfile.TemporaryDirectory(dir=Path.home()) as tmp:
            result = check_packages(Path(tmp), arch)
            if result:
                print(json.dumps(result, sort_keys=True), flush=True)
    releases = publishers()
    print(json.dumps(releases, sort_keys=True))
    print("Publisher metadata checked. No package installed or pin changed.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error) if isinstance(error, ValueError) else f"Update check failed ({type(error).__name__})")
