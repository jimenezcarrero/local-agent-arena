"""Single-use AC event gate, no profile hold or sleep inhibitor while unplugged."""
import os
from pathlib import Path
import socket
import time

os.chdir(Path(__file__).resolve().parent)
ac = Path("/sys/class/power_supply/AC/online")
with socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, 15) as events:
    events.bind((0, 1))
    deadline = time.monotonic() + 7200
    if ac.read_text().strip() != "1":
        print("Waiting up to two hours for the AC adapter.", flush=True)
    while ac.read_text().strip() != "1":
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SystemExit("AC window expired")
        events.settimeout(remaining)
        try:
            events.recv(16384)
        except TimeoutError:
            raise SystemExit("AC window expired")
print("AC connected; entering the temporary performance profile.", flush=True)
os.execvp("systemd-inhibit", ["systemd-inhibit", "--what=idle:sleep:handle-lid-switch",
          "--why=Inkling paired checkpoint experiment", "--", "powerprofilesctl", "launch",
          "--profile", "performance", "--reason", "Inkling checkpoint experiment",
          "--appid", "inkling-4v8", "--", "/usr/bin/python3", "-Bu", "ab.py"])
