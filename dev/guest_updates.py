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
GOOGLE_KEY = "https://dl.google.com/linux/linux_signing_key.pub"
CHROME = Path(__file__).with_name("chrome-arm64.lock")


def metadata(url):
    return json.loads(m4_release.read_small(None, url, 4 * 2**20))


def version(value):
    if not isinstance(value, str) or not re.fullmatch(guest_artifacts.VERSION, value):
        raise ValueError("Unexpected publisher version")
    return value


def check_github(pin):
    location = urlsplit(pin["url"])
    match = re.fullmatch(r"/([\w.-]+/[\w.-]+)/releases/download/([^/]+)/[^/]+", location.path)
    if location.netloc != "github.com" or not match or match[2].removeprefix("v") != pin["version"]:
        raise ValueError("Unexpected GitHub download location")
    url = GITHUB + match[1] + "/releases/"
    data = metadata(url + "latest")
    tag = data["tag_name"]
    latest = version(tag.removeprefix("v") if isinstance(tag, str) else tag)
    if latest != pin["version"]:
        data = metadata(url + "tags/" + match[2])
    if data["tag_name"] != match[2] or data["draft"] or data["prerelease"]:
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


def publisher_pins():
    pins = guest_artifacts.plan("arm64")
    lock = json.loads(Path(__file__).with_name("playwright").joinpath("package-lock.json").read_text())
    for key, entry in lock["packages"].items():
        if key:
            pins[key.removeprefix("node_modules/")] = {"url": entry["resolved"], "version": entry["version"],
                                                       "integrity": entry["integrity"]}
    return pins


def compare(pinned, latest):
    return {"pinned": pinned, "published": latest, "matches": latest == pinned}


def check_publisher(name, pin):
    latest = (check_github(pin) if pin["url"].startswith("https://github.com/") else
              check_npm(pin, "-linux-arm64" if name == "codex" else ""))
    return compare(pin["version"], latest)


def check_ubuntu(arch, pins, records):
    candidates = ubuntu_tools.index_candidates(arch, records)
    results = {}
    for name, (pinned, digest) in pins.items():
        latest, checksum = candidates[name]
        if not (re.fullmatch(r"[0-9][a-zA-Z0-9.+:~-]{0,127}", latest or "")
                and re.fullmatch("[0-9a-f]{64}", checksum or "")):
            raise ValueError("Invalid Ubuntu package record")
        if latest == pinned and checksum != digest:
            raise ValueError(f"{name}:{arch} changed digest at the pinned version")
        results[name] = compare(pinned, latest)
    return results


def check_chrome(query):
    pinned, size, digest = CHROME.read_text().split()
    version_pattern = r"[0-9]+(?:\.[0-9]+){3}-[0-9]+"
    if (not re.fullmatch(version_pattern, pinned) or not 0 < int(size) <= 256 * 2**20
            or not re.fullmatch("[0-9a-f]{64}", digest)):
        raise ValueError("Invalid Chrome pin")
    record = query("apt-cache", "--no-all-versions", "show", "google-chrome-stable:arm64")
    fields = dict(line.split(": ", 1) for line in record.splitlines() if line[:1].isalpha() and ": " in line)
    latest = fields["Version"]
    if (not re.fullmatch(version_pattern, latest) or fields["Package"] != "google-chrome-stable"
            or fields["Architecture"] != "arm64" or not 0 < int(fields["Size"]) <= 256 * 2**20
            or fields["Filename"] != f"pool/main/g/google-chrome-stable/google-chrome-stable_{latest}_arm64.deb"
            or not re.fullmatch("[0-9a-f]{64}", fields["SHA256"])):
        raise ValueError("Unexpected Chrome package record")
    if latest == pinned and (fields["SHA256"] != digest or fields["Size"] != size):
        raise ValueError("Chrome release size or digest changed")
    return compare(pinned, latest)


def check_packages(work, arch, channel="platform"):
    names = m4_apt.index_sources(arch, channel)
    stage = work / (arch + "-" + channel)
    base = stage / "apt"
    sources = stage / "etc/apt/sources.list.d"
    keys = stage / "usr/share/keyrings"
    for folder in (sources, keys, stage / "etc/apt/preferences.d", stage / "var/lib/dpkg"):
        folder.mkdir(parents=True)
    (stage / "var/lib/dpkg/status").touch()
    for name in names:
        (sources / f"{name}.sources").write_text(m4_apt.source_definition(name, arch))
        path = keys / m4_apt.KEYRINGS[name][0]
        if name == "ubuntu":
            shutil.copyfile(Path("/usr/share/keyrings") / path.name, path)
        elif name == "chrome":
            path.write_bytes(m4_release.read_small(None, GOOGLE_KEY, 65536))
        else:
            armor = m4_release.read_small(None, AURORA_KEY, 4096)
            body = b"".join(line for line in armor.splitlines() if line and not line.startswith((b"-", b"=")))
            path.write_bytes(base64.b64decode(body, validate=True))
    query = m4_apt.signed_index(stage, base, arch=arch, channel=channel)
    if channel == "chrome":
        return {"google-chrome-stable": check_chrome(query)}
    pins = ubuntu_tools.plan(arch)
    records = query("apt-cache", "--no-all-versions", "show", *(f"{name}:{arch}" for name in pins))
    results = {"ubuntu-" + arch: check_ubuntu(arch, pins, records)}
    if arch == "arm64":
        kernel = m4_apt.feed_kernel(query)
        results["aurora-kernel"] = m4_apt.inspect_update(base, query, kernel)
    return results


def check_all():
    failed = []

    def collect(name, check):
        try:
            result = check()
        except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as error:
            failed.append(name)
            result = {name: {"status": "failed", "error": type(error).__name__}}
        print(json.dumps(result, sort_keys=True), flush=True)

    for arch, channel in (("amd64", "platform"), ("arm64", "platform"), ("arm64", "chrome")):
        if shutil.disk_usage(Path.home()).free < 6 * 2**30:
            raise ValueError("Allow 6 GiB free for signed indexes and the prebuilt kernel")
        with tempfile.TemporaryDirectory(dir=Path.home()) as tmp:
            collect(f"{channel}-{arch}", lambda: check_packages(Path(tmp), arch, channel))
    for name, pin in publisher_pins().items():
        collect(name, lambda: {name: check_publisher(name, pin)})
    if failed:
        raise ValueError("Update checks failed for " + ", ".join(failed))


def main():
    guest_artifacts.guard()
    subprocess.run(["/usr/bin/systemd-detect-virt", "--vm", "--quiet"], check=True, timeout=5)
    os.umask(0o077)
    for event in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(event, guest_artifacts.interrupted)
    check_all()
    print("Publisher metadata checked. No package installed or pin changed.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error) if isinstance(error, ValueError) else f"Update check failed ({type(error).__name__})")
