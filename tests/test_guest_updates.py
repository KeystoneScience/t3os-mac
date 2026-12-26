from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev"))
import guest_updates as updates


class UpdateTests(unittest.TestCase):
    def test_uv_uses_a_numeric_tag_for_the_pinned_release(self):
        pin = updates.guest_artifacts.plan("arm64")["uv"]
        asset = {"browser_download_url": pin["url"], "digest": pin["integrity"], "size": pin["bytes"]}
        release = {"tag_name": pin["version"], "assets": [asset], "draft": False, "prerelease": False}
        with patch.object(updates, "metadata", side_effect=[{"tag_name": "9.9.9"}, release]) as query:
            self.assertEqual(updates.check_github(pin), "9.9.9")
            self.assertTrue(query.call_args.args[0].endswith("/tags/" + pin["version"]))

    def test_github_latest_never_replaces_a_pin(self):
        pin = updates.guest_artifacts.plan("arm64")["t3"]
        asset = {"browser_download_url": pin["url"], "digest": pin["integrity"], "size": pin["bytes"]}
        release = {"tag_name": "v" + pin["version"], "assets": [asset], "draft": False, "prerelease": False}
        with patch.object(updates, "metadata", side_effect=[{"tag_name": "v9.9.9"}, release]) as query:
            self.assertEqual(updates.check_github(pin), "9.9.9")
            self.assertTrue(query.call_args.args[0].endswith("/tags/v" + pin["version"]))
        for bad in (dict(asset, digest="changed"), dict(asset, size=0), dict(asset, browser_download_url="other")):
            with patch.object(updates, "metadata", return_value=dict(release, assets=[bad])), self.assertRaises(ValueError):
                updates.check_github(pin)

    def test_codex_checks_the_platform_specific_archive(self):
        pin = updates.guest_artifacts.plan("arm64")["codex"]
        selected = pin["version"] + "-linux-arm64"
        dist = {"tarball": pin["url"], "integrity": pin["integrity"]}
        with patch.object(updates, "metadata", side_effect=[{"version": pin["version"]},
                                                           {"version": selected, "dist": dist}]) as query:
            self.assertEqual(updates.check_npm(pin, "-linux-arm64"), pin["version"])
            self.assertTrue(query.call_args.args[0].endswith("/" + selected))
        with patch.object(updates, "metadata", return_value={"version": pin["version"], "dist": dict(dist, integrity="bad")}):
            with self.assertRaises(ValueError):
                updates.check_npm(pin)

    def test_reject_unexpected_release_labels_and_untrusted_download_hosts(self):
        for value in ("latest", "1.2", "1.2.3-pre", 43, "1.2.3\nmore"):
            with self.assertRaises(ValueError):
                updates.version(value)
        with patch.object(updates, "metadata") as loader:
            for verify in (updates.check_npm, updates.check_github):
                with self.assertRaises(ValueError):
                    verify({"url": "https://example.org/other/-/test.tgz", "version": "1.2.3"})
            loader.assert_not_called()

    def test_amd64_queries_only_ubuntu_and_unknown_target_stops_before_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            with self.assertRaises(ValueError):
                updates.m4_apt.isolated_apt(base, base / "foreign", arch="riscv64")
            self.assertFalse((base / "foreign").exists())
        source = updates.m4_apt.source_definition("ubuntu", "amd64")
        self.assertIn("https://archive.ubuntu.com/ubuntu", source)
        self.assertNotIn("aurora", source)
        with self.assertRaises(ValueError):
            updates.m4_apt.source_definition("aurora", "amd64")

    def test_no_package_download_after_untrusted_index(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(updates.shutil, "copyfile"), \
                patch.object(updates.m4_release, "read_small", return_value=b"YWJj"), \
                patch.object(updates.m4_apt, "signed_index", side_effect=ValueError("bad keyring")), \
                patch.object(updates.m4_apt, "inspect_update") as inspect:
            with self.assertRaisesRegex(ValueError, "keyring"):
                updates.check_packages(Path(tmp), "arm64")
            inspect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
