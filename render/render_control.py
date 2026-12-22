"""
Memory measurement and the worker governor for render/xyz_tiles.py --jobs dynamic.

No QGIS imports: everything here can be unit-tested and simulated
(render/tests/test_render_control.py).
"""

from __future__ import annotations

import ctypes
import re
import statistics
import subprocess
import sys
import time
from collections import deque
from dataclasses import dataclass, field
import os
from typing import Dict, List, Optional, Sequence, Tuple


def _meminfo_kb(text: str, key: str) -> Optional[int]:
    for line in text.splitlines():
        if not line.startswith(key):
            continue
        if len(line) > len(key) and line[len(key)] not in " \t":
            continue
        parts = line.split()
        if len(parts) >= 2:
            try:
                return int(parts[1])
            except ValueError:
                return None
    return None


def _swap_bytes_darwin() -> Tuple[int, int]:
    """(swap_total, swap_free) from sysctl vm.swapusage; zeros if unavailable."""
    try:
        out = subprocess.check_output(
            ["sysctl", "-n", "vm.swapusage"], text=True
        )
    except Exception:  # noqa: BLE001
        return 0, 0
    units = {"b": 1, "k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}

    def field(name: str) -> int:
        m = re.search(rf"{name}\s*=\s*([\d.]+)([BKMGT])", out, re.I)
        if not m:
            return 0
        return int(float(m.group(1)) * units[m.group(2).lower()])

    return field("total"), field("free")


def mem_bytes() -> Optional[Tuple[int, int, int, int]]:
    """(total, available, swap_total, swap_free) bytes, or None if unmeasurable."""
    plat = sys.platform
    try:
        if plat.startswith("linux"):
            with open("/proc/meminfo", encoding="utf-8") as fh:
                text = fh.read()
            total_kb = _meminfo_kb(text, "MemTotal:")
            avail_kb = _meminfo_kb(text, "MemAvailable:")
            swap_total_kb = _meminfo_kb(text, "SwapTotal:") or 0
            swap_free_kb = _meminfo_kb(text, "SwapFree:") or 0
            if total_kb and avail_kb is not None:
                return (
                    total_kb * 1024,
                    avail_kb * 1024,
                    swap_total_kb * 1024,
                    swap_free_kb * 1024,
                )
            return None
        if plat == "darwin":
            total_b = int(
                subprocess.check_output(
                    ["sysctl", "-n", "hw.memsize"], text=True
                ).strip()
            )
            vm = subprocess.check_output(["vm_stat"], text=True)
            page_size = 4096
            pages = {}
            for line in vm.splitlines():
                lower = line.lower()
                if "page size of" in lower:
                    m = re.search(r"(\d+)\s+bytes", line, re.I)
                    if m:
                        page_size = int(m.group(1))
                    continue
                if ":" not in line:
                    continue
                key, rest = line.split(":", 1)
                num = rest.strip().rstrip(".")
                num = num.replace(",", "").replace(".", "")
                try:
                    pages[key.strip().lower()] = int(num)
                except ValueError:
                    continue
            free = (
                pages.get("pages free", 0)
                + pages.get("pages inactive", 0)
                + pages.get("pages speculative", 0)
                + pages.get("pages purgeable", 0)
            )
            avail = free * page_size
            if total_b > 0:
                swap_total, swap_free = _swap_bytes_darwin()
                return total_b, avail, swap_total, swap_free
            return None
        if plat.startswith("win"):
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return None
            total = int(stat.ullTotalPhys)
            avail = int(stat.ullAvailPhys)
            # Commit charge minus physical is the pagefile part.
            swap_total = max(0, int(stat.ullTotalPageFile) - total)
            swap_free = min(swap_total, max(0, int(stat.ullAvailPageFile) - avail))
            return total, avail, swap_total, swap_free
    except Exception:  # noqa: BLE001
        return None
    return None


def mem_used_fraction() -> Optional[float]:
    """Return 1 - available/total, or None if RAM cannot be measured."""
    info = mem_bytes()
    if info is None:
        return None
    total, avail = info[0], info[1]
    if total <= 0:
        return None
    return max(0.0, min(1.0, 1.0 - avail / total))


def process_pss_bytes(pid: int) -> Optional[int]:
    """Peak-relevant process weight: PSS on Linux, RSS elsewhere."""
    if pid <= 0:
        return None
    plat = sys.platform
    try:
        if plat.startswith("linux"):
            try:
                with open(f"/proc/{pid}/smaps_rollup", encoding="utf-8") as fh:
                    text = fh.read()
                pss_kb = _meminfo_kb(text, "Pss:")
                if pss_kb is not None:
                    return pss_kb * 1024
            except FileNotFoundError:
                pass
            with open(f"/proc/{pid}/status", encoding="utf-8") as fh:
                text = fh.read()
            rss_kb = _meminfo_kb(text, "VmRSS:")
            if rss_kb is not None:
                return rss_kb * 1024
            return None
        if plat == "darwin":
            out = subprocess.check_output(
                ["ps", "-o", "rss=", "-p", str(pid)], text=True
            ).strip()
            if not out:
                return None
            return int(out.split()[0]) * 1024
        if plat.startswith("win"):
            PROCESS_QUERY_INFORMATION = 0x0400
            PROCESS_VM_READ = 0x0010
            handle = ctypes.windll.kernel32.OpenProcess(
                PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid
            )
            if not handle:
                return None
            try:

                class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
                    _fields_ = [
                        ("cb", ctypes.c_ulong),
                        ("PageFaultCount", ctypes.c_ulong),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t),
                        ("PrivateUsage", ctypes.c_size_t),
                    ]

                counters = PROCESS_MEMORY_COUNTERS_EX()
                counters.cb = ctypes.sizeof(counters)
                ok = ctypes.windll.psapi.GetProcessMemoryInfo(
                    handle, ctypes.byref(counters), counters.cb
                )
                if not ok:
                    return None
                return int(counters.WorkingSetSize)
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        return None
    return None


def format_mib(n: int) -> str:
    return f"{n / (1024 * 1024):.0f} MiB"


def read_psi_totals(path: str = "/proc/pressure/memory") -> Optional[Tuple[int, int]]:
    """Cumulative memory stall time (some, full) in µs from Linux PSI, or None."""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return None
    some = full = None
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        total = next((p[6:] for p in parts if p.startswith("total=")), None)
        if total is None:
            continue
        try:
            value = int(total)
        except ValueError:
            continue
        if parts[0] == "some":
            some = value
        elif parts[0] == "full":
            full = value
    if some is None or full is None:
        return None
    return some, full


# --------------------------------------------------------------------------
# Memory governor for --jobs dynamic
#
# Design:
# - Pressure is judged on fresh signals only: MemAvailable, the PSI stall time
#   accumulated over the last few seconds, and the swap *rate* (never the
#   absolute swap level: swapped-out pages stay swapped after RAM frees up,
#   which would otherwise stop one worker after another).
# - Soft pressure holds back new metatiles; idle workers are retired.
# - Hard pressure stops exactly one worker, then waits until fresh samples
#   show the effect before deciding again.
# - New metatiles and workers are admitted against a budget: what is
#   available now, minus what running metatiles are still expected to grow
#   (p90 of observed peaks per zoom and metatile size), minus a reserve.
# --------------------------------------------------------------------------

MiB = 1024 * 1024
GiB = 1024 * MiB

# Pressure thresholds (fractions of total RAM / stall time per wall time).
HARD_AVAILABLE = 0.05
SOFT_AVAILABLE = 0.12
PSI_HARD_FULL = 0.10
PSI_SOFT_SOME = 0.20
# Swap only counts while RAM is also getting tight; it is a rate, not a level.
SWAP_CONTEXT_AVAILABLE = 0.20
SWAP_RATE_SOFT = 16 * MiB  # bytes/s
SWAP_RATE_HARD = 64 * MiB  # bytes/s
PSI_WINDOW_S = 3.0
SWAP_WINDOW_S = 10.0
HISTORY_S = 15.0

# Keep this share of RAM out of every budget (desktop, Postgres, page cache).
RESERVE_FRACTION = 0.10
# After stopping a worker, wait for fresh samples before the next decision.
SETTLE_S = 4.0
# No growth for this long after any pressure (prevents flapping).
COOLDOWN_S = 20.0

# Estimates used before anything was measured.
DEFAULT_WORKER_BASE = int(1.2 * GiB)  # QGIS + project loaded, idle
# Growth while rendering one metatile, before any metatile was measured.
# Conservative (the pre-layer-group renderer reached ~3.5 GiB at 8x8) so the
# first workers cannot overcommit; measured values replace it within seconds
# at high zooms. Measured with layer groups: z13 1.4 GiB, z14 0.8, z15+ < 0.5.
DEFAULT_PEAK_DELTA = int(3.0 * GiB)
PEAK_WINDOW = 20
PEAK_MIN_SAMPLES = 3
PEAK_QUANTILE = 0.9


@dataclass
class MemSample:
    t: float
    total: int
    available: int
    swap_used: Optional[int] = None
    psi_some_us: Optional[int] = None
    psi_full_us: Optional[int] = None

    @property
    def available_frac(self) -> float:
        return self.available / self.total if self.total > 0 else 1.0


def take_sample(now: Optional[float] = None) -> Optional[MemSample]:
    info = mem_bytes()
    if info is None or info[0] <= 0:
        return None
    total, avail, swap_total, swap_free = info
    psi = read_psi_totals()
    return MemSample(
        t=time.time() if now is None else now,
        total=total,
        available=avail,
        swap_used=max(0, swap_total - swap_free) if swap_total > 0 else None,
        psi_some_us=psi[0] if psi else None,
        psi_full_us=psi[1] if psi else None,
    )


@dataclass
class PressureReading:
    level: str  # "ok" | "soft" | "hard"
    reason: str
    available_frac: float
    some_frac: Optional[float] = None
    full_frac: Optional[float] = None
    swap_rate: Optional[float] = None


class PressureMeter:
    """Classify memory pressure from a short history of samples."""

    def __init__(self) -> None:
        self.samples: deque = deque()

    def reset(self) -> None:
        """Forget history, e.g. after stopping a worker: rates restart fresh."""
        self.samples.clear()

    def _older(self, now: float, age: float) -> Optional[MemSample]:
        """Newest sample at least `age` old, else the oldest one at least 1 s old."""
        best = None
        for s in self.samples:
            if now - s.t >= age:
                best = s
        if best is None and self.samples and now - self.samples[0].t >= 1.0:
            best = self.samples[0]
        return best

    def add(self, sample: MemSample) -> PressureReading:
        now = sample.t
        while self.samples and now - self.samples[0].t > HISTORY_S:
            self.samples.popleft()
        some_frac = full_frac = swap_rate = None
        ref = self._older(now, PSI_WINDOW_S)
        if (
            ref is not None
            and sample.psi_some_us is not None
            and ref.psi_some_us is not None
            and now > ref.t
        ):
            span_us = (now - ref.t) * 1e6
            some_frac = max(0.0, (sample.psi_some_us - ref.psi_some_us) / span_us)
            full_frac = max(0.0, (sample.psi_full_us - ref.psi_full_us) / span_us)
        ref = self._older(now, SWAP_WINDOW_S)
        if (
            ref is not None
            and sample.swap_used is not None
            and ref.swap_used is not None
            and now > ref.t
        ):
            swap_rate = (sample.swap_used - ref.swap_used) / (now - ref.t)
        self.samples.append(sample)

        avail = sample.available_frac
        swap_context = avail < SWAP_CONTEXT_AVAILABLE
        reading = PressureReading("ok", "", avail, some_frac, full_frac, swap_rate)
        if avail < HARD_AVAILABLE:
            reading.level, reading.reason = "hard", f"RAM available {avail:.0%}"
        elif full_frac is not None and full_frac >= PSI_HARD_FULL:
            reading.level = "hard"
            reading.reason = f"all tasks stalled on memory {full_frac:.0%} of the time"
        elif swap_rate is not None and swap_context and swap_rate >= SWAP_RATE_HARD:
            reading.level = "hard"
            reading.reason = (
                f"swapping {swap_rate / MiB:.0f} MiB/s at {avail:.0%} RAM available"
            )
        elif avail < SOFT_AVAILABLE:
            reading.level, reading.reason = "soft", f"RAM available {avail:.0%}"
        elif some_frac is not None and some_frac >= PSI_SOFT_SOME:
            reading.level = "soft"
            reading.reason = f"tasks stalled on memory {some_frac:.0%} of the time"
        elif swap_rate is not None and swap_context and swap_rate >= SWAP_RATE_SOFT:
            reading.level = "soft"
            reading.reason = (
                f"swapping {swap_rate / MiB:.0f} MiB/s at {avail:.0%} RAM available"
            )
        return reading


def render_area_tiles(size: int, gutter: int = 1) -> int:
    """Rendered area of a metatile core `size` incl. gutter, in tiles."""
    return (size + 2 * gutter) ** 2


class PeakEstimator:
    """Expected memory growth while rendering one metatile, per (zoom, size)."""

    def __init__(self, gutter: int = 1) -> None:
        self.gutter = gutter
        self.deltas: Dict[Tuple[int, int], deque] = {}
        self.bases: deque = deque(maxlen=PEAK_WINDOW)

    def record(self, z: int, size: int, delta: int) -> None:
        if delta <= 0:
            return
        self.deltas.setdefault((z, size), deque(maxlen=PEAK_WINDOW)).append(delta)

    def record_base(self, pss: int) -> None:
        if pss > 0:
            self.bases.append(pss)

    def base(self) -> int:
        if len(self.bases) >= 2:
            return int(statistics.median(self.bases))
        return DEFAULT_WORKER_BASE

    @staticmethod
    def _quantile(values: Sequence[int]) -> int:
        ordered = sorted(values)
        idx = min(len(ordered) - 1, int(round(PEAK_QUANTILE * (len(ordered) - 1))))
        return ordered[idx]

    def expected(self, z: int, size: int) -> int:
        bucket = self.deltas.get((z, size))
        if bucket and len(bucket) >= PEAK_MIN_SAMPLES:
            return self._quantile(bucket)
        # Same zoom, other metatile size: scale by rendered area.
        same_zoom = [
            (s, b) for (zz, s), b in self.deltas.items() if zz == z and len(b) >= PEAK_MIN_SAMPLES
        ]
        if same_zoom:
            s, b = max(same_zoom, key=lambda item: len(item[1]))
            scale = render_area_tiles(size, self.gutter) / render_area_tiles(s, self.gutter)
            return int(self._quantile(b) * scale)
        # Nearest zoom with data (zoom changes slowly in a Hilbert-ordered run).
        known = [
            (abs(zz - z), zz, s, b)
            for (zz, s), b in self.deltas.items()
            if len(b) >= PEAK_MIN_SAMPLES
        ]
        if known:
            _d, _zz, s, b = min(known, key=lambda item: (item[0], -len(item[3])))
            scale = render_area_tiles(size, self.gutter) / render_area_tiles(s, self.gutter)
            return max(int(self._quantile(b) * scale), DEFAULT_PEAK_DELTA // 2)
        if bucket:
            return max(max(bucket), DEFAULT_PEAK_DELTA)
        return DEFAULT_PEAK_DELTA


@dataclass
class WorkerView:
    """What the governor needs to know about one worker process."""

    pid: int
    state: str  # "starting" | "idle" | "busy"
    pss: int = 0
    # Bytes the worker may still grow: until its expected peak while busy,
    # until the idle base while starting.
    reserve: int = 0
    busy_since: Optional[float] = None


@dataclass
class Plan:
    dispatch_limit: int  # max metatiles running + queued
    spawn: int = 0
    retire: int = 0
    kill_pid: Optional[int] = None
    size_cap: int = 8
    events: List[Tuple[str, str]] = field(default_factory=list)


class MemoryGovernor:
    """Decide worker count, dispatch and emergency stops from memory readings."""

    def __init__(
        self,
        *,
        max_jobs: int,
        metatile,
        min_metatile: int,
        estimator: PeakEstimator,
    ) -> None:
        self.max_jobs = max(1, max_jobs)
        # int (same size at every zoom) or MetatileSizes (size per zoom).
        self.sizes = MetatileSizes.parse(metatile)
        self.metatile = self.sizes.max
        self.min_metatile = max(1, min(min_metatile, self.metatile))
        self.size_cap = self.metatile
        self.estimator = estimator
        self.last_pressure = -1e18
        self.settle_until = 0.0
        self.victim_pid: Optional[int] = None
        self.episode: Optional[str] = None  # level of the current pressure episode
        self.kills = 0
        self.shrinks = 0
        self.logged_last_worker = False
        # Concurrency right after the last pressure; kept (not grown) while cooling.
        self.hold_level = max_jobs

    def _zoom_size(self, z: Optional[int]) -> int:
        """Metatile size the next metatiles of zoom z get under the current cap."""
        full = self.sizes.at(z) if z is not None else self.metatile
        return min(self.size_cap, full)

    # -- external events -------------------------------------------------
    def note_worker_lost(self, now: float) -> None:
        """A worker died on its own (e.g. kernel OOM killer): settle first."""
        self.last_pressure = now
        self.settle_until = max(self.settle_until, now + SETTLE_S)

    # -- main decision ---------------------------------------------------
    def plan(
        self,
        now: float,
        sample: MemSample,
        reading: PressureReading,
        workers: Sequence[WorkerView],
        *,
        queued: int,
        pending: int,
        next_zoom: Optional[int],
    ) -> Plan:
        busy = [w for w in workers if w.state == "busy"]
        idle = [w for w in workers if w.state == "idle"]
        starting = [w for w in workers if w.state == "starting"]
        committed = len(busy) + queued
        plan = Plan(dispatch_limit=committed, size_cap=self.size_cap)
        hold = Plan(dispatch_limit=len(busy) + queued, size_cap=self.size_cap)

        # 1. After stopping a worker, wait until it is gone and fresh samples exist.
        if self.victim_pid is not None:
            if any(w.pid == self.victim_pid for w in workers):
                return hold
            self.victim_pid = None
        if now < self.settle_until:
            return hold

        exp = (
            self.estimator.expected(next_zoom, self._zoom_size(next_zoom))
            if next_zoom is not None
            else 0
        )
        reserved = sum(max(0, w.reserve) for w in workers) + queued * exp
        headroom = sample.available - reserved - RESERVE_FRACTION * sample.total

        if reading.level == "hard":
            self.last_pressure = now
            self._enter_episode("hard", reading, len(busy), plan)
            self.hold_level = max(1, len(busy))
            plan.dispatch_limit = len(busy)  # nothing new, drop nothing queued
            if not workers:
                # Nothing of ours runs, so we are not the cause; never stall the run.
                if pending:
                    plan.spawn = 1
                    plan.dispatch_limit = 1
                    plan.events.append(
                        ("WARN", f"{reading.reason} with no worker running; starting one anyway")
                    )
                    self.settle_until = now + SETTLE_S
                return plan
            if idle:
                plan.retire = len(idle)
                plan.events.append(
                    ("WARN", f"{reading.reason}; stopping {len(idle)} idle worker(s)")
                )
                self.settle_until = now + SETTLE_S
                return plan
            victims = starting or busy
            if len(busy) + len(starting) > 1:
                victim = max(victims, key=lambda w: (w.pss, w.busy_since or now))
                plan.kill_pid = victim.pid
                self.victim_pid = victim.pid
                self.settle_until = now + SETTLE_S
                self.kills += 1
                alive = len(workers)
                plan.events.append(
                    (
                        "WARN",
                        f"{reading.reason}; stopping worker pid={victim.pid} "
                        f"({victim.pss / MiB:.0f} MiB, {victim.state}); "
                        f"workers {alive} → {alive - 1}; its metatile is re-queued",
                    )
                )
                plan.dispatch_limit = max(0, len(busy) - (1 if victim.state == "busy" else 0))
                self.hold_level = max(1, plan.dispatch_limit)
                return plan
            # One worker left: shrink what it gets next, never stop it. If it is
            # not rendering yet, the pressure is not ours and smaller metatiles
            # would not help; it still gets one metatile so the run never stalls.
            # Halve what the next metatiles really get: the cap may be above
            # the size of the zoom being rendered (e.g. 16 while z17 uses 8).
            current = self._zoom_size(next_zoom)
            if busy and current > self.min_metatile:
                old = current
                self.size_cap = max(self.min_metatile, current // 2)
                self.shrinks += 1
                plan.size_cap = self.size_cap
                plan.events.append(
                    (
                        "WARN",
                        f"{reading.reason} with a single worker; metatile size "
                        f"{old}x{old} → {self.size_cap}x{self.size_cap} for the next metatiles",
                    )
                )
                self.settle_until = now + SETTLE_S
            elif busy and not self.logged_last_worker:
                self.logged_last_worker = True
                plan.events.append(
                    (
                        "WARN",
                        f"{reading.reason}; one worker at the smallest metatile "
                        f"({self._zoom_size(next_zoom)}x{self._zoom_size(next_zoom)}) is left, letting it run",
                    )
                )
            plan.dispatch_limit = max(len(busy), 1 if pending else 0)
            return plan

        if reading.level == "soft":
            self.last_pressure = now
            self._enter_episode("soft", reading, len(busy), plan)
            # Hold: running metatiles finish, nothing new starts.
            plan.dispatch_limit = len(busy) + queued
            self.hold_level = max(1, len(busy))
            if idle and pending:
                plan.retire = 1
            if committed == 0 and pending:
                # Nothing of ours is running, so we are not the cause: keep one going.
                plan.dispatch_limit = 1
                if not workers:
                    plan.spawn = 1
            return plan

        # 3. No pressure.
        self.logged_last_worker = False
        if self.episode is not None:
            plan.events.append(("INFO", "Memory pressure is over; admitting new metatiles by budget again"))
            self.episode = None
        cooling = now - self.last_pressure < COOLDOWN_S

        if (
            next_zoom is not None
            and self.size_cap < self.sizes.at(next_zoom)
            and not cooling
        ):
            bigger = self.size_cap * 2
            if headroom >= self.estimator.expected(next_zoom, min(bigger, self.sizes.at(next_zoom))):
                old = self.size_cap
                self.size_cap = min(self.metatile, bigger)
                plan.size_cap = self.size_cap
                exp = self.estimator.expected(next_zoom, self._zoom_size(next_zoom))
                plan.events.append(
                    ("INFO", f"RAM fits again; metatile size {old}x{old} → "
                     f"{self._zoom_size(next_zoom)}x{self._zoom_size(next_zoom)}")
                )

        free_workers = max(0, len(idle) + len(starting) - queued)
        base = self.estimator.base()
        add = spawn = 0
        h = headroom
        if cooling:
            # Keep the concurrency that was sustainable, replace finished
            # metatiles, but do not grow or start workers yet.
            add = max(0, min(self.hold_level, len(workers)) - committed)
            add = min(add, pending, free_workers)
        while not cooling and committed + add < self.max_jobs and add < pending:
            needs_worker = free_workers == 0
            cost = exp + (base if needs_worker else 0)
            if h < cost:
                break
            h -= cost
            add += 1
            if needs_worker:
                spawn += 1
            else:
                free_workers -= 1
        if committed + add == 0 and pending:
            # Always keep one metatile going, even if the budget says no.
            add = 1
            if not idle and not starting:
                spawn = 1
        plan.dispatch_limit = committed + add
        plan.spawn = min(spawn, max(0, self.max_jobs - len(workers)))
        if plan.spawn and next_zoom is not None:
            plan.events.append(
                (
                    "INFO",
                    f"Starting {plan.spawn} worker(s): {max(0, headroom) / GiB:.1f} GiB "
                    f"in budget, ~{exp / MiB:.0f} MiB per z{next_zoom} "
                    f"{self._zoom_size(next_zoom)}x{self._zoom_size(next_zoom)} metatile + ~{base / MiB:.0f} MiB per "
                    f"worker; {len(busy)} rendering, {len(workers) + plan.spawn} workers",
                )
            )
        return plan

    def _enter_episode(self, level: str, reading: PressureReading, busy: int, plan: Plan) -> None:
        if self.episode is None or (level == "hard" and self.episode != "hard"):
            if level == "soft":
                plan.events.append(
                    (
                        "INFO",
                        f"Memory pressure ({reading.reason}): holding back new metatiles, "
                        f"{busy} still rendering",
                    )
                )
            self.episode = level


# ---------------------------------------------------------------------------
# Metatile size per zoom
# ---------------------------------------------------------------------------
# Larger metatiles render less gutter per tile (8x8 renders 10x10 tiles,
# 16x16 renders 18x18: 56 % vs 27 % extra area) and run the per-layer setup
# less often, so z20 got ~24 % faster with 16 (benchmark 2026-12-03). At low
# zooms there are only a handful of very heavy metatiles; bigger ones would
# leave workers idle, so they keep 8.
DEFAULT_METATILE_SPEC = "8,18:16"


class MetatileSizes:
    """Metatile size per zoom, parsed from "N" or "N,Z:M[,Z:M...]".

    "8" is 8 at every zoom; "8,18:16" is 8 below z18 and 16 from z18 on.
    """

    def __init__(self, base: int, steps: Optional[Dict[int, int]] = None) -> None:
        if base < 1:
            raise ValueError(f"metatile size must be at least 1 (got {base})")
        for z, m in (steps or {}).items():
            if z < 0 or m < 1:
                raise ValueError(f"invalid metatile step {z}:{m}")
        self.base = base
        self.steps = dict(sorted((steps or {}).items()))

    @classmethod
    def parse(cls, spec) -> "MetatileSizes":
        if isinstance(spec, MetatileSizes):
            return spec
        if isinstance(spec, int):
            return cls(spec)
        parts = [p.strip() for p in str(spec).split(",") if p.strip()]
        if not parts:
            raise ValueError("empty metatile spec")
        try:
            base = int(parts[0])
            steps: Dict[int, int] = {}
            for part in parts[1:]:
                z, sep, m = part.partition(":")
                if not sep:
                    raise ValueError
                steps[int(z)] = int(m)
        except ValueError:
            raise ValueError(
                f'invalid metatile spec "{spec}" (use N or N,Z:M, e.g. 8,18:16)'
            ) from None
        return cls(base, steps)

    def at(self, z: int) -> int:
        size = self.base
        for zoom, m in self.steps.items():
            if z >= zoom:
                size = m
        return size

    @property
    def max(self) -> int:
        return max([self.base, *self.steps.values()])

    def __str__(self) -> str:
        return ",".join([str(self.base), *(f"{z}:{m}" for z, m in self.steps.items())])

    def describe(self, zmin: int, zmax: int) -> str:
        """Readable sizes for a zoom range, e.g. "8 (z13-17), 16 (z18-20)"."""
        runs: List[Tuple[int, int, int]] = []
        for z in range(zmin, zmax + 1):
            m = self.at(z)
            if runs and runs[-1][2] == m:
                runs[-1] = (runs[-1][0], z, m)
            else:
                runs.append((z, z, m))
        if len(runs) == 1:
            return str(runs[0][2])
        return ", ".join(
            f"{m} (z{a})" if a == b else f"{m} (z{a}-{b})" for a, b, m in runs
        )


# --------------------------------------------------------------------------
# Metatiles rendered in smaller pieces under memory pressure
# --------------------------------------------------------------------------

# File in --out listing metatiles that were rendered as smaller pieces under
# memory pressure; --resume renders them again at full size.
REDUCED_MANIFEST = ".srk-reduced-metatiles.txt"


def meta_key(mt) -> Tuple[int, int, int, int, int]:
    """Identity of a metatile core (z, x0, y0, x1, y1)."""
    return (mt.z, mt.x0, mt.y0, mt.x1, mt.y1)


class ReducedMetatiles:
    """Metatiles rendered as smaller pieces under memory pressure (per --out).

    Their labels may be cut at the inner piece borders, so --resume renders
    them again at full size and removes them from the list.
    """

    def __init__(self, out_dir: str) -> None:
        self.path = os.path.join(out_dir, REDUCED_MANIFEST)
        self.keys: set = set()
        self.dirty = False
        try:
            with open(self.path, encoding="utf-8") as fh:
                for line in fh:
                    parts = line.strip().split("/")
                    if len(parts) == 5:
                        try:
                            self.keys.add(tuple(int(p) for p in parts))
                        except ValueError:
                            continue
        except OSError:
            pass

    def __contains__(self, mt) -> bool:
        return meta_key(mt) in self.keys

    def add(self, mt) -> None:
        key = meta_key(mt)
        if key in self.keys:
            return
        self.keys.add(key)
        # Append right away so an interrupted run still knows about it.
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write("/".join(str(v) for v in key) + "\n")
        except OSError:
            self.dirty = True

    def resolve(self, mt) -> None:
        key = meta_key(mt)
        if key in self.keys:
            self.keys.discard(key)
            self.dirty = True

    def save(self) -> None:
        if not self.dirty:
            return
        try:
            if self.keys:
                tmp = f"{self.path}.tmp{os.getpid()}"
                with open(tmp, "w", encoding="utf-8") as fh:
                    for key in sorted(self.keys):
                        fh.write("/".join(str(v) for v in key) + "\n")
                os.replace(tmp, self.path)
            elif os.path.exists(self.path):
                os.remove(self.path)
            self.dirty = False
        except OSError:
            pass
