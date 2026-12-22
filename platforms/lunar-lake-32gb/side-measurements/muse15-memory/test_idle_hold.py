import sys
import unittest
from unittest.mock import Mock, patch

from idle_hold import hold


class TestHold(unittest.TestCase):
    def setUp(self):
        self.state = dict(stayAwake=False, stayAwakeStateLoaded=True,
                          screensaverStarted=False, processes=dict(screensaver=False, lock=False),
                          appInhibitors=[{"app": "other", "reason": "unrelated"}])
        self.service = "original"
        self.bus = Mock()
        self.bus.call_blocking.side_effect = self.call
        self.bus.close.side_effect = self.disconnect
        self.dbus = Mock()
        self.dbus.SessionBus.return_value = self.bus
        self.enterContext(patch.dict(sys.modules, dbus=self.dbus))

    def disconnect(self):
        del self.state["appInhibitors"][1:]

    def call(self, service, path, interface, method, signature, args, timeout):
        if method == "GetNameOwner":
            return self.service
        self.assertEqual((service, method, signature), ("original", "Inhibit", "ss"))
        self.state["appInhibitors"].append(dict(app=args[0], reason=args[1]))
        return 42

    def test_disconnect(self):
        with hold(lambda: self.state) as check:
            check()
            self.dbus.SessionBus.assert_called_once_with(private=True)
            self.assertEqual(len(self.state["appInhibitors"]), 2)
        self.bus.close.assert_called_once()
        self.assertEqual([x["app"] for x in self.state["appInhibitors"]], ["other"])

    def test_restart(self):
        with self.assertRaisesRegex(RuntimeError, "lost"):
            with hold(lambda: self.state) as check:
                self.service = "replacement"
                check()
        self.bus.close.assert_called_once()

    def test_missing_while_another_remains(self):
        with self.assertRaisesRegex(RuntimeError, "lost"):
            with hold(lambda: self.state) as check:
                self.state["appInhibitors"].pop()
                check()

    def test_locked(self):
        self.state["processes"]["lock"] = True
        with self.assertRaisesRegex(RuntimeError, "unsafe"):
            with hold(lambda: self.state):
                self.fail("entered while locked")
        self.dbus.SessionBus.assert_not_called()

    def test_cleanup_keeps_primary(self):
        self.bus.close.side_effect = RuntimeError("disconnect failed")
        with self.assertRaisesRegex(ValueError, "original stop") as caught:
            with hold(lambda: self.state):
                raise ValueError("original stop")
        self.assertIn("disconnect failed", caught.exception.__notes__[0])
