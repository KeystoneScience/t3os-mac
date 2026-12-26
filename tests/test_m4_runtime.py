from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev"))
import m4_runtime as runtime


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = Path(temp.name).resolve()
        self.base = self.top / "app"
        rc = self.top / "rc.xml"
        rc.write_text("<keyboard></keyboard><file>menu.xml</file>")
        self.enterContext(patch.object(runtime.install_guest, "OPENBOX", rc))
        self.enterContext(patch.object(runtime.shutil, "disk_usage",
                                       return_value=type("Space", (), {"free": 9 * 2**30})))
        self.tools = self.enterContext(patch.object(runtime, "verified_tools",
                                                  return_value={"uv": self.base / "tools/uv"}))
        self.calls = self.enterContext(patch.object(runtime.subprocess, "run",
                                                  return_value=subprocess.CompletedProcess([], 1)))
        self.old = "1" * 40
        self.new = "2" * 40

    def prepare(self, commit):
        with runtime.lock(self.base, "prepare"):
            return runtime.prepare(self.base, commit)

    def test_stage_verify_and_rollback_without_replacing_user_data(self):
        old = self.prepare(self.old)
        self.assertEqual(old, self.prepare(self.old))
        self.assertEqual(runtime.verify_release(self.base, self.old), old)
        settings = self.base / "state/codex/config.toml"
        settings.write_text('model = "custom"')
        file = self.base / "work/keep"
        file.write_text("ok")
        new = self.prepare(self.new)
        self.assertEqual(runtime.current(self.base), new)
        with runtime.lock(self.base, "use"):
            runtime.select(self.base, runtime.verify_release(self.base, self.old))
        self.assertEqual(runtime.current(self.base), old)
        self.assertEqual(settings.read_text(), 'model = "custom"')
        self.assertEqual(file.read_text(), "ok")
        self.assertEqual((old / "M4").read_text().strip(), "ubuntu-minimal")

    def test_failed_activation_keeps_the_current_release(self):
        old = self.prepare(self.old)
        self.tools.side_effect = ValueError("invalid runtime")
        with self.assertRaisesRegex(ValueError, "invalid runtime"):
            self.prepare(self.new)
        self.assertEqual(runtime.current(self.base), old)
        self.assertEqual(list((self.base / "releases").iterdir()), [old])

    def test_corrupt_release_fails_before_launch_or_rollback(self):
        old = self.prepare(self.old)
        new = self.prepare(self.new)
        (old / "bin/t3os").write_text("damaged")
        with self.assertRaises(ValueError):
            runtime.verify_release(self.base, self.old)
        self.assertEqual(runtime.current(self.base), new)
        (new / "runtime-bin/uv").unlink()
        with self.assertRaises(ValueError):
            runtime.command(self.base, "run", ["uv"])

    def test_active_workspace_failed_probe_and_attached_commands_block_updates(self):
        old = self.prepare(self.old)
        for rc in (0, 2):
            self.calls.return_value = subprocess.CompletedProcess([], rc)
            with self.assertRaisesRegex(ValueError, "workspace"):
                self.prepare(self.new)
        with runtime.lock(self.base, "run"), self.assertRaisesRegex(ValueError, "maintenance"):
            self.prepare(self.new)
        self.assertEqual(runtime.current(self.base), old)

    def test_no_rehearsal_download_or_storage_redirect(self):
        self.base.symlink_to(self.top)
        with self.assertRaises(ValueError):
            self.prepare(self.old)
        self.base.unlink()
        with runtime.lock(self.base, "prepare"):
            with self.assertRaises(ValueError):
                runtime.prepare(self.base, self.old, tools=self.top, fetch=True)
        (self.base / "current").symlink_to(self.top)
        with self.assertRaises(ValueError):
            self.prepare(self.new)
        self.tools.assert_not_called()

    def test_commands_use_release_and_preserve_literal_arguments(self):
        release = self.prepare(self.old)
        for name in ("workspace", "screen"):
            self.assertEqual(runtime.command(self.base, name, ["list"]), [release / "bin" / ("t3os-" + name), "list"])
        args = ["printf", "%s", "$HOME", ""]
        self.assertEqual(runtime.command(self.base, "run", args), [release / "bin/t3os-guest", *args])


if __name__ == "__main__":
    unittest.main()
