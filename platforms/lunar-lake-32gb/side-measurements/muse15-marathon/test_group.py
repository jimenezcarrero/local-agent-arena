"""Run with Delegate=yes in a disposable user service; uses no model or Pi."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from driver import Control, TurnGroup


class CgroupTests(unittest.TestCase):
    def test_sandbox_does_not_inherit_the_relay_control_socket(self):
        control = Control()
        with control.socket, control.relay_socket:
            ids = [os.readlink(f"/proc/self/fd/{fd.fileno()}")
                   for fd in (control.socket, control.relay_socket)]
            script = """
import os, sys
seen = set()
for fd in os.listdir('/proc/self/fd'):
    try:
        seen.add(os.readlink('/proc/self/fd/' + fd))
    except FileNotFoundError:
        pass
assert not (seen & set(sys.argv[1:]))
"""
            subprocess.run(
                ["/usr/bin/bwrap", "--unshare-user", "--unshare-pid", "--die-with-parent",
                 "--new-session", "--clearenv", "--ro-bind", "/usr", "/usr", "--symlink",
                 "usr/lib", "/lib64", "--proc", "/proc", "--dev", "/dev", "--chdir", "/",
                 "/usr/bin/python3", "-B", "-c", script, *ids],
                check=True, close_fds=True, timeout=5)

    def test_group_leader_exits_and_child_escapes_process_group(self):
        base = Path("/sys/fs/cgroup") / Path("/proc/self/cgroup").read_text().split("::", 1)[1].strip().lstrip("/")
        if not os.access(base, os.W_OK):
            self.skipTest("requires a delegated disposable cgroup")
        group = TurnGroup(base, f"dummy-{os.getpid()}")
        control = Control()
        with control.socket, control.relay_socket, tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "child"
            source = """
import os, subprocess, sys
from pathlib import Path
for fd in map(int, sys.argv[2:]):
    try:
        os.fstat(fd)
    except OSError:
        pass
    else:
        raise AssertionError("control descriptor inherited")
descendant = subprocess.Popen(['/usr/bin/sleep', '30'], start_new_session=True)
Path(sys.argv[1]).write_text(str(descendant.pid))
"""
            with tempfile.TemporaryFile() as output:
                proc = group.spawn([sys.executable, "-B", "-c", source, str(path),
                                    str(control.socket.fileno()), str(control.relay_socket.fileno())],
                                   stdout=output, stderr=subprocess.STDOUT)
                try:
                    self.assertEqual(proc.wait(timeout=2), 0)
                    self.assertTrue(path.is_file())
                    self.assertFalse(group.empty())
                    group.stop(proc, time.monotonic() + 5, lambda: None)
                    self.assertTrue(group.empty())
                finally:
                    if not group.empty():
                        (group.path / "cgroup.kill").write_text("1")
                    group.path.rmdir()
