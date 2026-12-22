"""Offline and live decision rule for one Muse server. All sizes in KiB."""


class Guard:
    def __init__(self):
        self.reason = None
        self.previous_swap = 0
        self.previous_in = None
        self.low = self.growth = 0

    def stop(self, reason):
        if self.reason is None:
            self.reason = reason
        return self.reason

    def sample(self, available, swap, pages_in, *, teardown=False):
        """Log raw samples in the caller, including those during teardown."""
        if teardown or self.reason is not None:
            return self.reason
        if any(type(x) is not int or x < 0 for x in (available, swap, pages_in)):
            return self.stop("invalid telemetry")
        if self.previous_in is not None and pages_in < self.previous_in:
            return self.stop("counter reset")
        incoming = 0 if self.previous_in is None else pages_in - self.previous_in
        self.low = self.low + 1 if available < 1024**2 else 0
        self.growth = self.growth + 1 if swap - self.previous_swap >= 4096 else 0
        self.previous_in, self.previous_swap = pages_in, swap
        if self.low >= 2:
            return self.stop("low memory")
        if swap >= 65536:
            return self.stop("server swap limit")
        if self.growth >= 2:
            return self.stop("continued server swap growth")
        if incoming >= 4096:  # 16 MiB on the required 4 KiB page size
            return self.stop("system swap-in")
        return None
