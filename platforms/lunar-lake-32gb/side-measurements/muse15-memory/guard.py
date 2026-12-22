"""Offline and live decision rule for one Muse server. All sizes in KiB."""


class Guard:
    def __init__(self):
        self.reason = None
        self.last_ns = self.counted_ns = None
        self.previous_swap = self.counted_in = None
        self.previous_in = None
        self.low = self.growth = 0

    def stop(self, reason):
        if self.reason is None:
            self.reason = reason
        return self.reason

    def sample(self, now_ns, available, swap, pages_in, *, teardown=False):
        """Log raw samples in the caller, including those during teardown."""
        if teardown or self.reason is not None:
            return self.reason
        if any(type(x) is not int or x < 0 for x in (now_ns, available, swap, pages_in)):
            return self.stop("invalid telemetry")
        if self.last_ns is not None and now_ns <= self.last_ns:
            return self.stop("nonmonotonic sample")
        if self.last_ns is not None and now_ns - self.last_ns > 10_000_000_000:
            return self.stop("sample deadline")
        self.last_ns = now_ns
        if self.previous_in is not None and pages_in < self.previous_in:
            return self.stop("counter reset")
        self.previous_in = pages_in
        if swap >= 65536:
            return self.stop("server swap limit")
        if self.counted_in is not None and pages_in - self.counted_in >= 4096:
            return self.stop("system swap-in")
        # Extra boundary reads cannot reset a baseline or advance a streak.
        if self.counted_ns is not None and now_ns - self.counted_ns < 5_000_000_000:
            return None
        self.counted_ns, self.counted_in = now_ns, pages_in
        self.low = self.low + 1 if available < 1024**2 else 0
        growing = self.previous_swap is not None and swap - self.previous_swap >= 4096
        self.growth = self.growth + 1 if growing else 0
        self.previous_swap = swap
        if self.low >= 2:
            return self.stop("low memory")
        if self.growth >= 3:
            return self.stop("continued server swap growth")
        return None
