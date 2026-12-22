"""Temporary Omarchy idle inhibition for the owner-attended pilot only."""
from contextlib import contextmanager
import json
import secrets
import subprocess
import time


NAME = "org.freedesktop.ScreenSaver"
PATH = "/org/freedesktop/ScreenSaver"


def status():
    return json.loads(subprocess.check_output(
        ["omarchy-shell", "idle", "status"], timeout=1, text=True))


def owner(bus):
    return bus.call_blocking("org.freedesktop.DBus", "/org/freedesktop/DBus",
                             "org.freedesktop.DBus", "GetNameOwner", "s", (NAME,), timeout=1)


@contextmanager
def hold(read=status):
    """Yield a live check. A private connection owns exactly one inhibitor."""
    import dbus

    tag = {"app": "Muse pilot", "reason": "Attended run " + secrets.token_hex(8)}
    initial = read()
    saved = initial["stayAwake"]

    def present():
        state = read()
        if (not state["stayAwakeStateLoaded"] or state["stayAwake"] != saved
                or state["screensaverStarted"] or state["processes"]["screensaver"]
                or state["processes"]["lock"]):
            raise RuntimeError("unsafe desktop state")
        return tag in state["appInhibitors"]

    def wait_for(expected):
        deadline = time.monotonic() + 3
        while present() != expected:
            if time.monotonic() >= deadline:
                raise RuntimeError("idle inhibitor transition unconfirmed")
            time.sleep(.05)

    if present():
        raise RuntimeError("inhibitor already present")
    bus = dbus.SessionBus(private=True)
    primary = None
    try:
        service = owner(bus)
        bus.call_blocking(service, PATH, NAME, "Inhibit", "ss",
                          (tag["app"], tag["reason"]), timeout=2)
        wait_for(True)

        def check():
            if not bus.get_is_connected() or owner(bus) != service or not present():
                raise RuntimeError("idle inhibitor lost")

        check()
        yield check
        check()
    except BaseException as exc:
        primary = exc
        raise
    finally:
        # Disconnect even if Inhibit timed out after the service accepted it.
        try:
            bus.close()
            wait_for(False)
        except Exception as exc:
            if primary is None:
                raise
            primary.add_note(f"idle cleanup failed: {type(exc).__name__}: {exc}")
