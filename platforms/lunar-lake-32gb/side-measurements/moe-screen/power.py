"""Observed, attended performance hold and one conflict-checked restoration."""
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import time

SERVICE = "org.freedesktop.UPower.PowerProfiles"
OBJECT = "/org/freedesktop/UPower/PowerProfiles"
BUS = "org.freedesktop.DBus"
PROPERTIES = "org.freedesktop.DBus.Properties"
TAG = "local.arena.moe-screen"
AC = Path("/sys/class/power_supply/AC/online")


def persist(path, row):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(row) + "\n")
    tmp.replace(path)


def load(path):
    return json.loads(path.read_text())


def snapshot(bus):
    owner = str(bus.get_name_owner(SERVICE))
    values = bus.call_blocking(owner, OBJECT, PROPERTIES, "GetAll", "s", (SERVICE,), timeout=1)
    if str(bus.get_name_owner(SERVICE)) != owner:
        raise RuntimeError("power daemon owner changed")
    return dict(owner=owner, profile=str(values["ActiveProfile"]),
                holds=[str(hold["ApplicationId"]) for hold in values["ActiveProfileHolds"]],
                ac=AC.read_text().strip() == "1")


class Observation:
    def __init__(self, initial):
        if not initial["ac"] or initial["holds"]:
            raise RuntimeError("unsafe power baseline")
        self.initial = initial
        self.stage = "before"
        self.problem = None
        self.released_profile = None
        self.corrected = False

    def conflict(self, reason):
        if self.problem is None:
            self.problem = reason

    def observe(self, sample, *, exited=False, intent=False):
        if not sample["ac"]:
            self.conflict("AC lost")
        if sample["owner"] != self.initial["owner"]:
            self.conflict("power daemon changed")
        holds, profile = sample["holds"], sample["profile"]
        if holds and holds != [TAG]:
            self.conflict("competing hold")
        elif holds == [TAG]:
            if self.stage == "released" or profile != "performance":
                self.conflict("unexpected hold or profile")
            elif self.stage == "before":
                self.stage = "held"
        elif self.stage == "held":
            if not exited:
                self.conflict("performance hold released before worker exit")
            self.stage = "released"
            self.released_profile = profile
            if profile not in (self.initial["profile"], "balanced"):
                self.conflict("unexpected profile after release")
        elif self.stage == "before" and profile != self.initial["profile"]:
            self.conflict("profile changed before hold")
        elif self.stage == "released":
            if intent and profile == self.initial["profile"]:
                self.corrected = True
            expected = self.initial["profile"] if self.corrected else self.released_profile
            if profile != expected:
                self.conflict("profile changed after hold")


def current(state):
    row = load(state / "power.json")
    if time.monotonic() - row["time"] > 2:
        raise RuntimeError("power observation is stale")
    if row["problem"]:
        raise RuntimeError(row["problem"])
    return row


def watch(state, run_dir):
    import dbus
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib

    DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus(private=True)
    loop = GLib.MainLoop()
    events = socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM | socket.SOCK_NONBLOCK, 15)
    events.bind((0, 1))
    history = None
    fd = None
    failure = None
    last_sample = None
    last_transition = None

    def publish(sample):
        nonlocal last_sample, last_transition
        now = time.monotonic()
        if last_sample is not None and now - last_sample > 2:
            history.conflict("power observation gap")
        last_sample = now
        transition = dict(stage=history.stage, problem=history.problem, **sample)
        persist(state / "power.json", dict(time=now, **transition))
        if transition != last_transition:
            with (run_dir / "power-transitions.jsonl").open("a") as out:
                print(json.dumps(dict(time=now, **transition)), file=out)
            last_transition = transition

    def poll():
        nonlocal fd, failure
        try:
            if (state / "observer.stop").exists():
                loop.quit()
                return False
            if fd is None and (state / "worker.pid").exists():
                fd = os.pidfd_open(int((state / "worker.pid").read_text()))
            exited = fd is not None and bool(select.select([fd], [], [], 0)[0])
            sample = snapshot(bus)
            history.observe(sample, exited=exited, intent=(state / "restore.intent").exists())
            publish(sample)
        except Exception as exc:
            failure = exc
            loop.quit()
            return False
        return True

    def supply(*_):
        try:
            while True:
                try:
                    fields = events.recv(65536).split(b"\0")
                except BlockingIOError:
                    break
                if b"POWER_SUPPLY_NAME=AC" in fields and b"POWER_SUPPLY_ONLINE=0" in fields:
                    history.conflict("AC lost")
        except OSError:
            history.conflict("power event stream failed")
        return poll()

    def changed(interface, values, invalidated, **_):
        if interface != SERVICE or history is None:
            return
        if invalidated and set(invalidated) & {"ActiveProfile", "ActiveProfileHolds"}:
            history.conflict("power event evidence invalidated")
        if "ActiveProfileHolds" in values:
            holds = [str(x["ApplicationId"]) for x in values["ActiveProfileHolds"]]
            if holds and holds != [TAG]:
                history.conflict("competing hold")
            if not holds and history.stage == "held":
                exited = fd is not None and bool(select.select([fd], [], [], 0)[0])
                if not exited:
                    history.conflict("performance hold released before worker exit")
        if "ActiveProfile" in values and history.stage == "released":
            profile = str(values["ActiveProfile"])
            permitted = (state / "restore.intent").exists() and profile == history.initial["profile"]
            if profile != history.released_profile and not permitted:
                history.conflict("profile changed after hold")
        elif "ActiveProfile" in values and history.stage == "before":
            profile = str(values["ActiveProfile"])
            if profile not in (history.initial["profile"], "performance"):
                history.conflict("profile changed before hold")
        elif "ActiveProfile" in values and history.stage == "held":
            profile = str(values["ActiveProfile"])
            exited = fd is not None and bool(select.select([fd], [], [], 0)[0])
            if profile != "performance" and not exited:
                history.conflict("performance profile changed before worker exit")
        poll()

    def owner_changed(*_):
        if history is not None:
            history.conflict("power daemon changed")
            poll()

    try:
        bus.add_signal_receiver(changed, signal_name="PropertiesChanged", dbus_interface=PROPERTIES,
                                bus_name=SERVICE, path=OBJECT)
        bus.add_signal_receiver(owner_changed, signal_name="NameOwnerChanged", dbus_interface=BUS,
                                bus_name=BUS, path="/org/freedesktop/DBus", arg0=SERVICE)
        initial = snapshot(bus)
        history = Observation(initial)
        persist(state / "baseline.json", initial)
        persist(run_dir / "power-baseline.json", initial)
        publish(initial)
        GLib.io_add_watch(events.fileno(), GLib.IO_IN | GLib.IO_ERR | GLib.IO_HUP, supply)
        GLib.timeout_add(250, poll)
        loop.run()
        if failure is not None:
            raise failure
    finally:
        if fd is not None:
            os.close(fd)
        events.close()
        bus.close()


def verify_released(sample, baseline, *, expected=None):
    if (not sample["ac"] or sample["owner"] != baseline["owner"] or sample["holds"]
            or expected is not None and sample["profile"] != expected):
        raise RuntimeError("power check failed; no profile change permitted")


def restore(state, run_dir, read, write, *, pause=time.sleep, clock=time.monotonic):
    """Run after the wrapper, using an independently surviving observer."""
    baseline = load(state / "baseline.json")
    initial = baseline["profile"]
    end = clock() + 10
    while current(state)["stage"] != "released":
        if clock() >= end:
            raise RuntimeError("performance hold release not observed")
        pause(.05)
    sample = read()
    verify_released(sample, baseline)
    profile = sample["profile"]
    persist(run_dir / "power-released.json", sample)
    if current(state)["profile"] != profile:
        raise RuntimeError("power observer disagrees with daemon")
    correction = profile != initial
    if correction:
        if profile != "balanced":
            raise RuntimeError("unexpected released profile")
        pause(.2)
        if current(state)["profile"] != profile:
            raise RuntimeError("power profile changed during cleanup")
        verify_released(read(), baseline, expected=profile)
        (state / "restore.intent").touch(exist_ok=False)
        write(initial)
    verify_released(read(), baseline, expected=initial)
    pause(5)
    if current(state)["profile"] != initial:
        raise RuntimeError("post-restore observer mismatch")
    verify_released(read(), baseline, expected=initial)
    persist(run_dir / "power-result.json", {"result": "restored" if correction else "matched"})


if __name__ == "__main__":
    state = Path(sys.argv[2])
    if sys.argv[1] == "watch":
        watch(state, Path(sys.argv[3]))
    elif sys.argv[1] == "restore":
        import dbus

        with_bus = dbus.SystemBus(private=True)
        try:
            restore(state, Path(sys.argv[3]), lambda: snapshot(with_bus),
                    lambda profile: subprocess.run(["powerprofilesctl", "set", profile],
                                                   check=True, timeout=3))
        finally:
            with_bus.close()
