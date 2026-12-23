import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import runtime


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_inventory_detects_extra_modified_and_replaced_files(self):
        binary = self.root / "dummy"
        binary.write_bytes(b"fake")
        binary.chmod(0o700)
        before = runtime.inventory(self.root)
        entry = self.root / "new"
        entry.mkdir()
        self.assertNotEqual(before, runtime.inventory(self.root))
        entry.rmdir()
        self.assertEqual(before, runtime.inventory(self.root))
        binary.chmod(0o600)
        self.assertNotEqual(before, runtime.inventory(self.root))
        binary.chmod(0o700)
        binary.write_bytes(b"changed")
        self.assertNotEqual(before, runtime.inventory(self.root))
        binary.rename(entry)
        binary.symlink_to(entry)
        with self.assertRaisesRegex(RuntimeError, "unexpected path type"):
            runtime.inventory(self.root)

    def test_package_version_and_transaction_check(self):
        expected = {"kernel": "test", "packages": {"foo": "1"}}
        (self.root / "local").mkdir()
        with patch("runtime.platform.release", return_value="test"), \
                patch("runtime.subprocess.check_output", return_value="foo 1\n") as query:
            baseline = runtime.verify_platform(expected, self.root)
            (self.root / "local/foo-2").mkdir()
            self.assertNotEqual(runtime.stable_database(self.root), baseline)
            query.return_value = "foo 2\n"
            with self.assertRaisesRegex(RuntimeError, "package version changed: foo"):
                runtime.verify_platform(expected, self.root)
            (self.root / "db.lck").touch()
            with self.assertRaisesRegex(RuntimeError, "package transaction"):
                runtime.verify_platform(expected, self.root)
