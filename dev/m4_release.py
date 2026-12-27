import argparse
import base64
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys
import tempfile
import urllib.request
from urllib.parse import urlsplit
import zipfile

from m4_boards import BOARDS, DEFAULT_BOARD, stage2

REVISION = "6b5216615ed8d4fe8da1f206890ffde8d191a7cd"
PROFILE = "ubuntu-minimal"
BOARD = f"apple,{DEFAULT_BOARD}"
BUILD = 51406500429
CATALOG = ("https://raw.githubusercontent.com/aurora-silicon/aurora-distributions/"
           f"{REVISION}/site/installer/Profiles/{PROFILE}/channels/rc/catalog.signed.json")
CATALOG_SHA256 = "8221050f1c80c8fd1c69bc45663d210564be6f1d4971145f67751fb1e0c38023"
PUBLIC_KEY = bytes.fromhex("786d8cf29d9e52ab161f8c6b7c5fac3c7b99a6531f88f78798ea02a3ef85f4c3")
RELEASE = f"https://github.com/aurora-silicon/ubuntu-aurora/releases/download/payload-{PROFILE}-{BUILD}/"
METADATA = f"installer-data-{PROFILE}.json"
ARCHIVE = f"{PROFILE}-build-{BUILD}.zip"
STAGE1 = "esp/aurora/stage1.bin"
MACHO = "esp/aurora/stage1.macho"
STAGE2, CONFINED = stage2(DEFAULT_BOARD)


class ReleaseOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        if url.scheme != "https" or url.netloc != "release-assets.githubusercontent.com":
            raise ValueError("Unexpected release redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def read_small(path, url, limit):
    if path is None:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), ReleaseOnly())
        stream = opener.open(url, timeout=30)
    else:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError("Expected a regular metadata file")
        stream = path.open("rb")
    with stream:
        data = stream.read(limit + 1)
    if not 0 < len(data) <= limit:
        raise ValueError("Invalid metadata size")
    return data


def verify_signature(content, signature):
    with tempfile.TemporaryDirectory() as tmp:
        key, message, sig = (Path(tmp) / name for name in ("public.der", "catalog", "signature"))
        key.write_bytes(bytes.fromhex("302a300506032b6570032100") + PUBLIC_KEY)
        message.write_bytes(content)
        sig.write_bytes(signature)
        result = subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-keyform", "DER",
                                 "-inkey", key, "-rawin", "-in", message, "-sigfile", sig],
                                timeout=10, capture_output=True)
        if result.returncode:
            raise ValueError("Invalid catalog signature or unsupported OpenSSL version")


def model_board(model):
    identifier = model["deviceIdentifier"]
    for board in BOARDS:
        if identifier == f"apple,{board}":
            return board
    raise ValueError("Unsupported Apple board")


def select(envelope, board=DEFAULT_BOARD):
    if board not in BOARDS:
        raise ValueError("Unsupported Apple board")
    signed = json.loads(envelope)
    if signed["schema_version"] != 1:
        raise ValueError("Unknown Aurora envelope")
    content = base64.b64decode(signed["catalog"], validate=True)
    signature = base64.b64decode(signed["signature"], validate=True)
    if len(signature) != 64 or hashlib.sha256(content).hexdigest() != CATALOG_SHA256:
        raise ValueError("Catalog differs from the reviewed snapshot")
    verify_signature(content, signature)
    catalog = json.loads(content)
    if catalog["schemaVersion"] != 5 or catalog["channel"] != "rc":
        raise ValueError("Expected the Aurora Beta catalog")
    records = [m for m in catalog["models"] if m["deviceIdentifier"] == f"apple,{board}"]
    if len(records) != 1 or records[0]["status"] != "enabled":
        raise ValueError(f"Expected a single enabled apple,{board}")
    model = records[0]
    if model["installationProfile"] != PROFILE or model["evidenceRevision"] != f"image-build-{BUILD}":
        raise ValueError("Unexpected Aurora profile or build")
    for kind, expected in (("metadata", METADATA), ("payload", ARCHIVE)):
        item = model[kind + "Artifact"]
        if item["fileName"] != expected or item["sourceURL"] != RELEASE + expected or item["sizeBytes"] <= 0:
            raise ValueError(f"Unexpected {kind} asset")
    return model


def metadata(model, data):
    if (len(data) != model["metadataArtifact"]["sizeBytes"]
            or "sha256:" + hashlib.sha256(data).hexdigest() != model["metadataDigest"]):
        raise ValueError("Installer metadata does not match its signed catalog")
    board = model_board(model)
    member, confined = stage2(board)
    machine = board + "ap"
    row, = json.loads(data)["os_list"]
    versions = row["aurora_stage1"]["qualified_machines"].get(machine)
    confined_members = row["aurora_macho_boot"]["confined_members"]
    if not isinstance(versions, list) or not versions or not all(isinstance(v, str) and v for v in versions):
        raise ValueError(f"No Stage 1 stub versions for {machine}")
    if (row["installation_profile"] != PROFILE or row["layout_kind"] != "ubuntu-btrfs-v1"
            or row["package"] != ARCHIVE or row["next_object"] != "m1n1/boot.bin"
            or row["aurora_stage2"]["board_members"].get(machine) != member
            or row["aurora_macho_boot"]["stage1_member"] != MACHO
            or not isinstance(confined_members, list) or confined_members.count(confined) != 1):
        raise ValueError("Inconsistent M4 boot chain")
    esp, boot, root = row["partitions"]
    if (esp["source"] != "esp" or esp["format"] != "fat" or esp["copy_firmware"] is not True
            or boot["image"] != "boot.img" or root["image"] != "root.img" or root["expand"] is not True):
        raise ValueError("Unexpected Aurora filesystem layout")
    return row


def verify_bytes(stream, model):
    full = hashlib.sha256()
    total = 0
    for i, part in enumerate(model["payloadArtifact"]["parts"]):
        if part["fileName"] != f"{ARCHIVE}.part{i:02d}" or part["sizeBytes"] <= 0:
            raise ValueError("Invalid image part list")
        digest = hashlib.sha256()
        remaining = part["sizeBytes"]
        while remaining:
            block = stream.read(min(remaining, 2**20))
            if not block:
                raise ValueError("Truncated image")
            remaining -= len(block)
            total += len(block)
            full.update(block)
            digest.update(block)
        if "sha256:" + digest.hexdigest() != part["sha256"]:
            raise ValueError(f"Image part {i} failed verification")
    if (total != model["payloadArtifact"]["sizeBytes"] or stream.read(1)
            or "sha256:" + full.hexdigest() != model["payloadDigest"]):
        raise ValueError("Image does not match its signed catalog")


def check_members(package, row, board=DEFAULT_BOARD):
    files = {}
    for entry in package.infolist():
        name = entry.filename
        path = PurePosixPath(name)
        if (not path.parts or path.is_absolute() or ".." in path.parts or "\\" in name
                or str(path) != name.rstrip("/") or path in files or stat.S_ISLNK(entry.external_attr >> 16)):
            raise ValueError("Ambiguous or unsafe archive member")
        files[path] = entry.file_size
    for member in (STAGE1, MACHO, *stage2(board), "boot.img", "root.img"):
        if not files.get(PurePosixPath(member)):
            raise ValueError(f"Missing archive member {member}")
    for part in row["partitions"][1:]:
        if f'{files[PurePosixPath(part["image"])]}B' != part["size"]:
            raise ValueError("Image and partition metadata differ")


@contextmanager
def verified_zip(path, model, row):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != model["payloadArtifact"]["sizeBytes"]:
        raise ValueError("Expected a regular file of the pinned image size")
    with path.open("rb") as stream:
        verify_bytes(stream, model)
        with zipfile.ZipFile(stream) as package:
            check_members(package, row, model_board(model))
            yield package


def verify_payload(path, model, row):
    with verified_zip(path, model, row):
        pass


def release_data(args):
    if bool(args.catalog) != bool(args.metadata) or bool(args.fetch) == bool(args.catalog):
        raise ValueError("Use --fetch for metadata only, or supply --catalog and --metadata together")
    model = select(read_small(args.catalog, CATALOG, 512 * 1024), args.board)
    row = metadata(model, read_small(args.metadata, RELEASE + METADATA, 128 * 1024))
    return model, row


def audit(args):
    model, row = release_data(args)
    board = model_board(model)
    versions = row["aurora_stage1"]["qualified_machines"][board + "ap"]
    if args.stub and args.stub not in versions:
        raise ValueError(f"Stage 1 stub version not listed for {board}")
    if args.payload:
        verify_payload(args.payload, model, row)
    return {"board": model["deviceIdentifier"], "profile": PROFILE, "build": BUILD,
            "catalog": "signature and pin verified", "metadata": "verified",
            "stage1_stub_versions": versions, "stage2": stage2(board)[0],
            "payload_bytes": model["payloadArtifact"]["sizeBytes"],
            "payload": "verified" if args.payload else "not checked", "hardware": "untested"}


def main():
    parser = argparse.ArgumentParser(description="Audit Aurora Ubuntu Minimal without installing.")
    parser.add_argument("--board", choices=BOARDS, default=DEFAULT_BOARD)
    parser.add_argument("--fetch", action="store_true", help="read the public catalog and metadata over HTTPS")
    parser.add_argument("--catalog", type=Path, help="local catalog.signed.json")
    parser.add_argument("--metadata", type=Path, help="local installer-data-ubuntu-minimal.json")
    parser.add_argument("--payload", type=Path, help="optional complete release ZIP, never mounted or executed")
    parser.add_argument("--stub", help="optional stub firmware version from the installer")
    try:
        print(json.dumps(audit(parser.parse_args()), indent=2))
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        sys.exit(f"Release audit failed: {exc}" if isinstance(exc, ValueError) else
                 f"Release audit failed ({type(exc).__name__})")


if __name__ == "__main__":
    main()
