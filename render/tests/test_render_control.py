"""Tests for render/render_control.py (memory governor of xyz_tiles.py --jobs dynamic).

Run from the repository root:
  python3 -m unittest discover -s render/tests -v
"""

from __future__ import annotations

import os
import random
import tempfile
from collections import namedtuple
import sys
import unittest
from typing import List, Optional

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from render_control import (  # noqa: E402
    COOLDOWN_S,
    DEFAULT_PEAK_DELTA,
    GiB,
    MemSample,
    MemoryGovernor,
    MetatileSizes,
    MiB,
    PeakEstimator,
    PressureMeter,
    REDUCED_MANIFEST,
    ReducedMetatiles,
    SETTLE_S,
    WorkerView,
    read_psi_totals,
)

TOTAL = int(31.2 * GiB)


def sample(t: float, used_gib: float, swap_mib: float = 0, some=None, full=None) -> MemSample:
    return MemSample(
        t=t,
        total=TOTAL,
        available=TOTAL - int(used_gib * GiB),
        swap_used=int(swap_mib * MiB),
        psi_some_us=some,
        psi_full_us=full,
    )


def governor(max_jobs: int = 7, metatile: int = 8) -> MemoryGovernor:
    return MemoryGovernor(
        max_jobs=max_jobs, metatile=metatile, min_metatile=2, estimator=PeakEstimator()
    )


def busy(pid: int, pss_gib: float, reserve_gib: float = 0.0, since: float = 0.0) -> WorkerView:
    return WorkerView(pid, "busy", int(pss_gib * GiB), int(reserve_gib * GiB), since)


class PressureMeterTest(unittest.TestCase):
    def test_flat_swap_level_is_not_pressure(self):
        # The old controller's failure: swap +991 MiB stays after RAM was freed.
        meter = PressureMeter()
        for t in range(0, 30):
            reading = meter.add(sample(t, used_gib=23.0, swap_mib=991))
        self.assertEqual(reading.level, "ok")
        self.assertAlmostEqual(reading.swap_rate, 0.0)

    def test_swap_rate_counts_only_when_ram_is_tight(self):
        meter = PressureMeter()
        for t in range(0, 12):
            reading = meter.add(sample(t, used_gib=12.0, swap_mib=100 * t))
        self.assertEqual(reading.level, "ok")  # lots of RAM free: someone else swaps
        meter = PressureMeter()
        for t in range(0, 12):
            reading = meter.add(sample(t, used_gib=27.5, swap_mib=100 * t))
        self.assertEqual(reading.level, "hard")
        self.assertIn("swapping", reading.reason)

    def test_psi_uses_fresh_stall_time_not_averages(self):
        meter = PressureMeter()
        meter.add(sample(0, 20, some=0, full=0))
        reading = meter.add(sample(4, 20, some=int(2.0e6), full=int(1.0e6)))
        self.assertEqual(reading.level, "hard")  # stalled 25 % of the last 4 s
        meter.reset()
        reading = meter.add(sample(5, 20, some=int(2.0e6), full=int(1.0e6)))
        self.assertEqual(reading.level, "ok")  # no fresh window yet after reset
        reading = meter.add(sample(9, 20, some=int(2.0e6), full=int(1.0e6)))
        self.assertEqual(reading.level, "ok")  # no new stalls since the reset

    def test_available_thresholds(self):
        meter = PressureMeter()
        self.assertEqual(meter.add(sample(0, TOTAL / GiB * 0.97)).level, "hard")
        self.assertEqual(meter.add(sample(1, TOTAL / GiB * 0.91)).level, "soft")
        self.assertEqual(meter.add(sample(2, TOTAL / GiB * 0.70)).level, "ok")

    def test_read_psi_totals_parses_kernel_format(self):
        path = os.path.join(os.path.dirname(__file__), "_psi_fixture.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(
                "some avg10=1.00 avg60=0.50 avg300=0.10 total=12345\n"
                "full avg10=0.20 avg60=0.10 avg300=0.00 total=678\n"
            )
        try:
            self.assertEqual(read_psi_totals(path), (12345, 678))
        finally:
            os.remove(path)
        self.assertIsNone(read_psi_totals("/nonexistent/psi"))


class PeakEstimatorTest(unittest.TestCase):
    def test_default_then_quantile(self):
        est = PeakEstimator()
        self.assertEqual(est.expected(20, 8), DEFAULT_PEAK_DELTA)
        for v in [100, 200, 300, 400, 500, 600, 700, 800, 900, 1000]:
            est.record(20, 8, v * MiB)
        self.assertEqual(est.expected(20, 8), 900 * MiB)

    def test_smaller_metatile_scales_by_rendered_area(self):
        est = PeakEstimator(gutter=1)
        for _ in range(5):
            est.record(20, 8, 1000 * MiB)
        # 4x4 + gutter = 36 tiles vs 100 tiles for 8x8 + gutter.
        self.assertEqual(est.expected(20, 4), int(1000 * MiB * 36 / 100))

    def test_nearest_zoom_fallback(self):
        est = PeakEstimator()
        for _ in range(5):
            est.record(18, 8, 2 * GiB)
        self.assertEqual(est.expected(19, 8), 2 * GiB)


class GovernorTest(unittest.TestCase):
    def test_startup_spawns_by_budget(self):
        gov = governor()
        s = sample(0, used_gib=5.0)
        plan = gov.plan(0, s, PressureMeter().add(s), [], queued=0, pending=4, next_zoom=13)
        self.assertEqual(plan.spawn, 4)  # only 4 metatiles at z13
        self.assertEqual(plan.dispatch_limit, 4)
        plan = gov.plan(0, s, PressureMeter().add(s), [], queued=0, pending=500, next_zoom=20)
        self.assertEqual(plan.spawn, 5)  # unmeasured: 1.2 + 3.0 GiB each
        for _ in range(3):
            gov.estimator.record(20, 8, int(0.4 * GiB))
        plan = gov.plan(0, s, PressureMeter().add(s), [], queued=0, pending=500, next_zoom=20)
        self.assertEqual(plan.spawn, 7)  # measured: capped by max_jobs

    def test_budget_counts_expected_growth_of_running_metatiles(self):
        gov = governor()
        s = sample(0, used_gib=20.0)  # 11.2 GiB available
        workers = [busy(i, 1.5, reserve_gib=1.5) for i in range(1, 6)]
        # 11.2 - 5 * 1.5 reserved - 3.1 reserve fraction < 1.5 GiB for one more
        plan = gov.plan(0, s, PressureMeter().add(s), workers, queued=0, pending=100, next_zoom=20)
        self.assertEqual(plan.spawn, 0)
        self.assertEqual(plan.dispatch_limit, 5)

    def test_swap_jump_under_full_load_stops_one_worker(self):
        """Swap jumps by ~1 GiB, RAM 94 % used, 7 workers busy."""
        gov = governor()
        meter = PressureMeter()
        workers = [busy(100 + i, 3.0 + 0.1 * i, since=float(i)) for i in range(7)]
        kills = []
        swap = 0.0
        for t in range(0, 90):
            if t < 30:
                used, swap = 24.0 + t * 0.17, max(swap, (t - 20) * 100.0)  # climbs to ~29 GiB
            else:
                used = 23.5  # after one worker is gone, RAM stays here
            s = sample(float(t), used_gib=used, swap_mib=max(0.0, swap))
            plan = gov.plan(
                float(t), s, meter.add(s), workers, queued=0, pending=1000, next_zoom=20
            )
            if plan.kill_pid is not None:
                kills.append((t, plan.kill_pid))
                workers = [w for w in workers if w.pid != plan.kill_pid]
                meter.reset()
        self.assertEqual(len(kills), 1, kills)
        # The stopped worker is the one holding the most memory.
        self.assertEqual(kills[0][1], 106)
        self.assertEqual(gov.shrinks, 0)

    def test_soft_pressure_holds_and_retires_idle(self):
        gov = governor()
        s = sample(0, used_gib=28.0)  # 10 % available → soft
        workers = [busy(1, 3.0), busy(2, 3.0), WorkerView(3, "idle", int(1.2 * GiB))]
        plan = gov.plan(0, s, PressureMeter().add(s), workers, queued=0, pending=50, next_zoom=20)
        self.assertEqual(plan.dispatch_limit, 2)
        self.assertEqual(plan.retire, 1)
        self.assertIsNone(plan.kill_pid)
        self.assertEqual(plan.spawn, 0)

    def test_hard_pressure_prefers_idle_workers(self):
        gov = governor()
        s = sample(0, used_gib=30.0)
        workers = [busy(1, 3.0), WorkerView(2, "idle", int(1.5 * GiB))]
        plan = gov.plan(0, s, PressureMeter().add(s), workers, queued=0, pending=50, next_zoom=20)
        self.assertEqual(plan.retire, 1)
        self.assertIsNone(plan.kill_pid)

    def test_single_worker_is_never_stopped_but_shrinks_then_recovers(self):
        gov = governor()
        meter = PressureMeter()
        s = sample(0, used_gib=30.0)
        plan = gov.plan(0, s, meter.add(s), [busy(1, 4.0)], queued=0, pending=50, next_zoom=20)
        self.assertIsNone(plan.kill_pid)
        self.assertEqual(plan.size_cap, 4)
        # Still hard, but settling: no second shrink right away.
        s = sample(1, used_gib=30.0)
        plan = gov.plan(1, s, meter.add(s), [busy(1, 4.0)], queued=0, pending=50, next_zoom=20)
        self.assertEqual(plan.size_cap, 4)
        # Pressure gone and cooled down: size returns to 8x8.
        t = 1 + SETTLE_S + COOLDOWN_S + 1
        s = sample(t, used_gib=8.0)
        plan = gov.plan(t, s, meter.add(s), [busy(1, 2.0)], queued=0, pending=50, next_zoom=20)
        self.assertEqual(plan.size_cap, 8)

    def test_per_zoom_sizes_shrink_from_the_zoom_size_and_recover_to_it(self):
        gov = governor(metatile=MetatileSizes.parse("8,18:16"))
        self.assertEqual(gov.size_cap, 16)
        meter = PressureMeter()
        # z17 renders 8x8: a shrink must halve 8, not the 16 cap.
        s = sample(0, used_gib=30.0)
        plan = gov.plan(0, s, meter.add(s), [busy(1, 4.0)], queued=0, pending=50, next_zoom=17)
        self.assertEqual(plan.size_cap, 4)
        # Recovery at z20 grows step by step up to 16.
        t = SETTLE_S + COOLDOWN_S + 1
        s = sample(t, used_gib=6.0)
        plan = gov.plan(t, s, meter.add(s), [busy(1, 2.0)], queued=0, pending=50, next_zoom=20)
        self.assertEqual(plan.size_cap, 8)
        t += 1
        s = sample(t, used_gib=6.0)
        plan = gov.plan(t, s, meter.add(s), [busy(1, 2.0)], queued=0, pending=50, next_zoom=20)
        self.assertEqual(plan.size_cap, 16)

    def test_starting_single_worker_under_pressure_does_not_shrink(self):
        gov = governor()
        s = sample(0, used_gib=30.5)  # pressure from elsewhere while our worker loads
        workers = [WorkerView(1, "starting", int(0.5 * GiB), int(0.7 * GiB))]
        plan = gov.plan(0, s, PressureMeter().add(s), workers, queued=0, pending=10, next_zoom=20)
        self.assertEqual(plan.size_cap, 8)
        self.assertIsNone(plan.kill_pid)
        self.assertEqual(plan.dispatch_limit, 1)

    def test_no_worker_under_pressure_still_starts_one(self):
        gov = governor()
        s = sample(0, used_gib=30.5)  # someone else holds the memory
        plan = gov.plan(0, s, PressureMeter().add(s), [], queued=0, pending=10, next_zoom=20)
        self.assertEqual(plan.spawn, 1)
        self.assertEqual(plan.dispatch_limit, 1)

    def test_cooldown_keeps_but_does_not_grow_concurrency(self):
        gov = governor()
        meter = PressureMeter()
        s = sample(0, used_gib=28.0)  # soft with 3 busy
        workers = [busy(i, 2.0) for i in (1, 2, 3)]
        gov.plan(0, s, meter.add(s), workers, queued=0, pending=50, next_zoom=20)
        # One metatile finished: worker 3 idle, RAM fine, but still cooling down.
        workers = [busy(1, 2.0), busy(2, 2.0), WorkerView(3, "idle", int(1.2 * GiB))]
        s = sample(5, used_gib=10.0)
        plan = gov.plan(5, s, meter.add(s), workers, queued=0, pending=50, next_zoom=20)
        self.assertEqual(plan.dispatch_limit, 3)  # replace, do not grow
        self.assertEqual(plan.spawn, 0)


# --------------------------------------------------------------------------
# Simulation: workers with a heavy (2.4-3.8 GiB growth per z20 metatile,
# +60 MiB leak per metatile) or light memory profile, external load, swap
# that never shrinks, stalls when RAM runs out.
# --------------------------------------------------------------------------


class SimWorker:
    def __init__(self, pid: int, t: float) -> None:
        self.pid = pid
        self.started = t
        self.rss = 0.15 * GiB
        self.base = 1.0 * GiB
        self.job: Optional[dict] = None
        self.metas = 0

    @property
    def ready(self) -> bool:
        return self.rss >= self.base and self.job is None


def simulate(seed: int, *, metas: int, delta_gib: tuple, external_gib: float,
             spike_at: Optional[float] = None, spike_gib: float = 6.0) -> dict:
    rnd = random.Random(seed)
    gov = governor(max_jobs=7)
    est = gov.estimator
    meter = PressureMeter()
    workers: List[SimWorker] = []
    next_pid = 1000
    pending = metas
    queued = 0
    done = 0
    swap = 0.0
    psi_full = 0
    t = 0.0
    kills = []
    low_ticks = 0
    events = []
    while done < metas and t < 20000:
        # --- physics -----------------------------------------------------
        ext = external_gib * GiB
        if spike_at is not None and spike_at <= t < spike_at + 120:
            ext += spike_gib * GiB  # someone opens a big application for two minutes
        for w in workers:
            if w.rss < w.base and w.job is None:
                w.rss = min(w.base, w.rss + w.base / 14.0)  # 14 s project load
            elif w.job is not None:
                j = w.job
                frac = (t - j["t0"]) / j["dur"]
                if frac >= 1.0:
                    est.record(20, 8, int(j["delta"]))
                    w.base += 60 * MiB
                    w.rss = w.base
                    w.job = None
                    w.metas += 1
                    done += 1
                else:
                    w.rss = w.base + j["delta"] * min(1.0, frac / 0.7)
        used = ext + sum(w.rss for w in workers)
        stall = 0
        if used > 0.96 * TOTAL:
            excess = used - 0.96 * TOTAL
            swap += excess * 0.2
            stall = 600_000  # 60 % of the second stalled
        psi_full += stall
        avail = max(0.01 * TOTAL, TOTAL - used)
        if avail < 0.05 * TOTAL:
            low_ticks += 1
        # workers pick queued jobs
        for w in workers:
            if queued and w.ready:
                w.job = {"t0": t, "dur": rnd.uniform(8, 16),
                         "delta": rnd.uniform(*delta_gib) * GiB, "start": w.rss}
                queued -= 1
        # recycle after 20 metatiles
        for w in list(workers):
            if w.job is None and w.metas >= 20:
                workers.remove(w)
        # --- governor ----------------------------------------------------
        s = MemSample(t, TOTAL, int(avail), int(swap), psi_full, psi_full)
        reading = meter.add(s)
        views = []
        for w in workers:
            if w.job is not None:
                exp = w.job["start"] + est.expected(20, 8)
                views.append(WorkerView(w.pid, "busy", int(w.rss), int(max(0, exp - w.rss)), w.job["t0"]))
            elif w.rss >= w.base:
                views.append(WorkerView(w.pid, "idle", int(w.rss)))
            else:
                views.append(WorkerView(w.pid, "starting", int(w.rss), int(max(0, est.base() - w.rss))))
        running = sum(1 for w in workers if w.job is not None)
        plan = gov.plan(t, s, reading, views, queued=queued, pending=pending, next_zoom=20)
        events.extend(plan.events)
        if plan.kill_pid is not None:
            victim = next(w for w in workers if w.pid == plan.kill_pid)
            kills.append({"t": t, "avail": avail / TOTAL, "reason": reading.reason})
            if victim.job is not None:
                pending += 1
            workers.remove(victim)
            meter.reset()
        for _ in range(plan.retire):
            idle = [w for w in workers if w.ready]
            if idle:
                workers.remove(idle[-1])
        for _ in range(plan.spawn):
            workers.append(SimWorker(next_pid, t))
            next_pid += 1
        while pending and running + queued < plan.dispatch_limit:
            pending -= 1
            queued += 1
        t += 1.0
    return {"done": done, "t": t, "kills": kills, "low_ticks": low_ticks,
            "shrinks": gov.shrinks, "events": events}


class SimulationTest(unittest.TestCase):
    def test_light_profile_needs_no_stops(self):
        # ~0.2-0.5 GiB growth per z20 metatile (rendering in layer groups).
        r = simulate(1, metas=600, delta_gib=(0.15, 0.5), external_gib=5.5)
        self.assertEqual(r["done"], 600)
        self.assertEqual(r["kills"], [])
        self.assertEqual(r["shrinks"], 0)

    def test_heavy_profile_stays_safe_without_cascades(self):
        r = simulate(2, metas=600, delta_gib=(2.4, 3.8), external_gib=5.5)
        self.assertEqual(r["done"], 600)
        self.assertLessEqual(r["low_ticks"], 10)
        self.assertEqual(r["shrinks"], 0)
        for kill in r["kills"]:
            # Never stop a worker on stale signals while plenty of RAM is free.
            self.assertLess(kill["avail"], 0.15, kill)
        times = [k["t"] for k in r["kills"]]
        self.assertTrue(all(b - a >= SETTLE_S for a, b in zip(times, times[1:])), times)

    def test_external_spike_is_absorbed(self):
        r = simulate(3, metas=400, delta_gib=(2.4, 3.8), external_gib=5.5, spike_at=300)
        self.assertEqual(r["done"], 400)
        self.assertLessEqual(len(r["kills"]), 2, r["kills"])
        for kill in r["kills"]:
            self.assertLess(kill["avail"], 0.15, kill)

    def test_large_external_spike_stops_few_workers_one_at_a_time(self):
        r = simulate(4, metas=400, delta_gib=(2.4, 3.8), external_gib=5.5,
                     spike_at=300, spike_gib=12.0)
        self.assertEqual(r["done"], 400)
        self.assertGreaterEqual(len(r["kills"]), 1)  # the emergency path is exercised
        self.assertLessEqual(len(r["kills"]), 3, r["kills"])
        for kill in r["kills"]:
            self.assertLess(kill["avail"], 0.15, kill)
        times = [k["t"] for k in r["kills"]]
        self.assertTrue(all(b - a >= SETTLE_S for a, b in zip(times, times[1:])), times)

class MetatileSizesTest(unittest.TestCase):
    def test_parse_and_lookup(self):
        sizes = MetatileSizes.parse("8,18:16")
        self.assertEqual([sizes.at(z) for z in (13, 17, 18, 20)], [8, 8, 16, 16])
        self.assertEqual(sizes.max, 16)
        self.assertEqual(str(sizes), "8,18:16")
        self.assertEqual(sizes.describe(13, 20), "8 (z13-17), 16 (z18-20)")
        self.assertEqual(sizes.describe(18, 20), "16")
        self.assertEqual(MetatileSizes.parse("8").describe(15, 20), "8")
        self.assertEqual(MetatileSizes.parse(12).at(20), 12)
        steps = MetatileSizes.parse(" 8, 19:16 ,16:12")
        self.assertEqual([steps.at(z) for z in (15, 16, 18, 19)], [8, 12, 12, 16])

    def test_invalid_specs(self):
        for bad in ("", "0", "abc", "8,18", "8,18:0", "8,x:16"):
            with self.assertRaises(ValueError, msg=bad):
                MetatileSizes.parse(bad)


class ReducedMetatilesTest(unittest.TestCase):
    MT = namedtuple("MT", "z x0 y0 x1 y1")

    def test_add_persists_immediately_and_resolve_removes(self):
        with tempfile.TemporaryDirectory() as out:
            a, b = self.MT(20, 8, 16, 15, 23), self.MT(19, 0, 0, 7, 7)
            log = ReducedMetatiles(out)
            log.add(a)
            log.add(b)
            log.add(a)  # no duplicates
            # Another process (an interrupted run) sees both right away.
            again = ReducedMetatiles(out)
            self.assertIn(a, again)
            self.assertIn(b, again)
            again.resolve(a)
            again.save()
            self.assertNotIn(a, ReducedMetatiles(out))
            self.assertIn(b, ReducedMetatiles(out))
            again.resolve(b)
            again.save()
            self.assertFalse(os.path.exists(os.path.join(out, REDUCED_MANIFEST)))


if __name__ == "__main__":
    unittest.main()
