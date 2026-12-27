#!/usr/bin/env python3
"""
Incremental tile update for the update areas in update/areas.json.

Per area:
  1. Tiles left over from a failed upload go up first (with their meta.json).
  2. Checks: free RAM, low CPU load over a few minutes, free disk space.
     Not met → exit code 75 ("try again later").
  3. Download the area's Geofabrik extract. Same OSM timestamp as the
     published state → nothing to do.
  4. Import + SQL processing (data/data_preparation.sh, --refresh) into the
     standard database. With "clip": {"relation": <OSM relation id>,
     "fade_m": <metres>, "line": true|false} the map is limited to that
     boundary (data outside boundary + fade dropped, labels cut, only tiles
     touching that area rendered, fade to the background outside the
     boundary, with "line" the boundary drawn as a dash-dot line). Changing
     the clip needs a --rebuild. With "parking": "<TILDA region slug>" in the area,
     street parking is downloaded from TILDA first (--parking; API key in
     data/.env, see data/.env.example).
  5. Snapshot the render tables and compare with the published state
     (update/render_diff.py) → boxes of the changed features.
  6. Tiles touched by the changes (update/tile_list.py) are rendered in
     small blocks (render_tiles.sh --tile-list --adaptive-blocks: per metatile
     the cheapest quadtree blocks down to 2x2 that cover the listed tiles,
     about half the render time of whole metatiles). Pattern symbols are drawn
     unclipped, so a tile looks the same in a block as in a full render. Every
     rendered tile is compared with the local tile set; only tiles whose
     pixels differ go into the upload directory render/update_tiles/<area>/
     and the local tile set.
  7. The new state becomes the published one; meta.json with the data date
     is written; tiles and meta.json are uploaded (update/upload.py). The
     upload directory is empty afterwards unless the upload failed; then the
     next run uploads the rest first.

Every upload records the content hash of each tile on the server in
update/state/<area>/remote_tiles.sqlite; tiles whose hash matches are not
uploaded again. A full rebuild (--rebuild) uploads its tiles while it renders
(upload.py push --follow-until), so mostly only the last tiles and meta.json
are left when the render ends; with the manifest only the tiles that changed
go up.

Every run is recorded in update/state/<area>/runs.json (for the preview) with
its files in update/state/<area>/runs/<run id>/. Logs: logs/srk-update-*.log.

Exit codes: 0 done (or nothing to do), 75 conditions not met / busy (try again
later), 1 error.

Usage (from repository root):
  update/update.py                      # all enabled areas, now
  update/update.py --area berlin        # one area
  update/update.py --scheduled          # nightly run: only Saturday 03:00–06:59,
                                        # at most one successful run per day
  update/update.py --check-only         # only the resource checks
  update/update.py --skip-checks        # manual run without resource checks
  update/update.py --area berlin --rebuild
                                        # full re-render + upload of all tiles
                                        # (new baseline); run again to resume
                                        # an unfinished upload
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
UPDATE_DIR = REPO_ROOT / "update"
STATE_DIR = UPDATE_DIR / "state"
AREAS_FILE = UPDATE_DIR / "areas.json"
QUEUE_ROOT = REPO_ROOT / "render" / "update_tiles"
OSM_DIR = REPO_ROOT / "data" / "osm"
LOG_DIR = REPO_ROOT / "logs"

EXIT_RETRY = 75

# Conditions for a run (override via environment)
MIN_RAM_GB = float(os.environ.get("UPDATE_MIN_RAM_GB", "20"))
MIN_DISK_GB = float(os.environ.get("UPDATE_MIN_DISK_GB", "5"))
MAX_CPU_BUSY = float(os.environ.get("UPDATE_MAX_CPU_BUSY", "30"))  # percent, average
CPU_SAMPLE_MIN = float(os.environ.get("UPDATE_CPU_SAMPLE_MIN", "3"))

# Nightly window (local time): weekday 5 = Saturday, start hours 3..6 (the
# Geofabrik extract of the previous day is usually out by 3:00)
SCHEDULE_WEEKDAY = 5
SCHEDULE_HOURS = range(3, 7)

_log_fh = None
_log_lock = threading.Lock()


def emit(line: str) -> None:
    """One line to the console and the log file (several steps may run at once)."""
    with _log_lock:
        print(line, flush=True)
        if _log_fh:
            _log_fh.write(line + "\n")
            _log_fh.flush()


def log(level: str, msg: str) -> None:
    emit(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  [{level}] {msg}")


def run_cmd(cmd: list[str], *, label: str, cwd: Path = REPO_ROOT, env: dict | None = None) -> None:
    """Run a step; its output goes to the console and the log file."""
    log("INFO", f"{label}: {' '.join(cmd)}")
    t0 = time.time()
    proc = subprocess.Popen(
        cmd, cwd=cwd, env={**os.environ, **(env or {})}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        # progress lines of the renderer use \r; keep the log readable
        line = line.rstrip("\n").split("\r")[-1]
        if line:
            emit(line)
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"{label} failed (exit {rc})")
    log("INFO", f"{label} done ({(time.time() - t0) / 60:.1f} min)")


# --------------------------------------------------------------------------
# Checks
# --------------------------------------------------------------------------


def mem_available_gb() -> float:
    with open("/proc/meminfo") as fh:
        for line in fh:
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1024 / 1024
    return 0.0


def cpu_times() -> tuple[int, int]:
    with open("/proc/stat") as fh:
        vals = [int(v) for v in fh.readline().split()[1:]]
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)  # idle + iowait
    return idle, sum(vals)


def cpu_busy_percent(minutes: float) -> float:
    """Average CPU use over the given time (all cores)."""
    idle0, total0 = cpu_times()
    time.sleep(max(1.0, minutes * 60))
    idle1, total1 = cpu_times()
    total = total1 - total0
    return 100.0 * (1 - (idle1 - idle0) / total) if total > 0 else 0.0


def disk_free_gb(path: Path) -> float:
    path.mkdir(parents=True, exist_ok=True)
    return shutil.disk_usage(path).free / 1024**3


def run_checks() -> tuple[bool, dict]:
    res = {
        "ram_gb": round(mem_available_gb(), 1),
        "disk_gb": round(disk_free_gb(QUEUE_ROOT), 1),
    }
    ok = True
    if res["ram_gb"] < MIN_RAM_GB:
        log("WARN", f"Check: only {res['ram_gb']} GB RAM available (need {MIN_RAM_GB:g})")
        ok = False
    if res["disk_gb"] < MIN_DISK_GB:
        log("WARN", f"Check: only {res['disk_gb']} GB free disk for tiles (need {MIN_DISK_GB:g})")
        ok = False
    if ok:
        log("INFO", f"Check: measuring CPU load for {CPU_SAMPLE_MIN:g} min...")
        res["cpu_busy"] = round(cpu_busy_percent(CPU_SAMPLE_MIN), 1)
        res["ram_gb_after"] = round(mem_available_gb(), 1)
        if res["cpu_busy"] > MAX_CPU_BUSY:
            log("WARN", f"Check: CPU {res['cpu_busy']} % busy (max {MAX_CPU_BUSY:g})")
            ok = False
        if res["ram_gb_after"] < MIN_RAM_GB:
            log("WARN", f"Check: RAM dropped to {res['ram_gb_after']} GB")
            ok = False
    log("INFO" if ok else "WARN", f"Checks {'passed' if ok else 'not met'}: {res}")
    return ok, res


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------


def load_areas() -> list[dict]:
    return json.loads(AREAS_FILE.read_text(encoding="utf-8"))["areas"]


def area_state(area: dict) -> Path:
    d = STATE_DIR / area["id"]
    d.mkdir(parents=True, exist_ok=True)
    return d


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def record_run(area: dict, run: dict) -> None:
    path = area_state(area) / "runs.json"
    runs = read_json(path, [])
    runs = [r for r in runs if r.get("id") != run["id"]] + [run]
    write_json(path, runs)


def published_timestamp(area: dict) -> str | None:
    sys.path.insert(0, str(UPDATE_DIR))
    import render_diff  # noqa: PLC0415

    try:
        conn = render_diff.connect()
        cur = conn.cursor()
        cur.execute(
            f"SELECT osm_timestamp FROM {render_diff.SCHEMA}.snapshot_meta WHERE area = %s AND slot = 'current'",
            (area["id"],),
        )
        row = cur.fetchone()
        return row[0] if row else None
    except Exception:  # noqa: BLE001 — schema missing on a fresh database
        return None


def osm_timestamp(pbf: Path) -> str:
    out = subprocess.check_output(
        ["osmium", "fileinfo", "-g", "header.option.osmosis_replication_timestamp", str(pbf)], text=True
    ).strip()
    if not out:
        out = subprocess.check_output(["osmium", "fileinfo", "-e", "-g", "data.timestamp.last", str(pbf)], text=True).strip()
    return out


def queue_dir(area: dict) -> Path:
    return QUEUE_ROOT / area["id"]


def queued_tiles(area: dict) -> int:
    d = queue_dir(area)
    return sum(1 for p in d.rglob("*") if p.is_file() and p.suffix in (".webp", ".png", ".jpg")) if d.is_dir() else 0


# --------------------------------------------------------------------------
# Steps
# --------------------------------------------------------------------------


def rebuild_pending_file(area: dict) -> Path:
    return area_state(area) / "rebuild_pending.json"


def manifest_file(area: dict) -> Path:
    """Content hashes of the area's tiles on the server (upload.py --manifest)."""
    return area_state(area) / "remote_tiles.sqlite"


class FollowUpload:
    """upload.py push --follow-until in the background: uploads the tiles of a
    full rebuild while they are rendered. stop() lets it upload the last ones
    and waits; kill() ends it at once (it deletes its unpack script)."""

    def __init__(self, area: dict, run_dir: Path, out: Path, progress: Path, since: float) -> None:
        self.stop_file = area_state(area) / "render_finished"
        self.stop_file.unlink(missing_ok=True)
        cmd = [
            sys.executable, str(UPDATE_DIR / "upload.py"), "push",
            "--dir", str(out), "--keep", "--progress", str(progress),
            "--manifest", str(manifest_file(area)),
            "--since", f"{since:.3f}", "--follow-until", str(self.stop_file),
            "--remote-dir", area["remote_dir"], "--public-url", area["public_url"],
            "--report", str(run_dir / "upload_follow.json"),
        ]
        log("INFO", f"Upload alongside the render: {' '.join(cmd)}")
        self.proc = subprocess.Popen(cmd, cwd=REPO_ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        self.pump = threading.Thread(target=self._pump, daemon=True)
        self.pump.start()

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            line = line.rstrip("\n")
            if line:
                emit(f"[upload] {line}")

    def stop(self) -> None:
        self.stop_file.touch()
        if self.proc.poll() is None:
            log("INFO", "Render done; waiting for the upload alongside it to finish its last tiles")
        rc = self.proc.wait()
        self.pump.join(timeout=10)
        self.stop_file.unlink(missing_ok=True)
        if rc != 0:
            log("WARN", f"Upload alongside the render ended with exit {rc}; the upload after it covers the rest")

    def kill(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.pump.join(timeout=10)
        self.stop_file.unlink(missing_ok=True)


def upload(area: dict, run_dir: Path, rebuild: dict | None = None) -> dict:
    """Upload the queue (or, for a full rebuild, its whole tile directory)."""
    meta = area_state(area) / "pending_meta.json"
    cmd = [
        sys.executable, str(UPDATE_DIR / "upload.py"), "push",
        "--dir", rebuild["dir"] if rebuild else str(queue_dir(area)),
        "--remote-dir", area["remote_dir"],
        "--public-url", area["public_url"],
        "--report", str(run_dir / "upload.json"),
        "--manifest", str(manifest_file(area)),
    ]
    if rebuild:
        cmd += ["--progress", rebuild["progress"]]
        if rebuild.get("keep"):
            cmd.append("--keep")
    if meta.is_file():
        # the remote file is always meta.json
        upload_meta = run_dir / "meta.json"
        shutil.copy(meta, upload_meta)
        cmd += ["--meta", str(upload_meta)]
    try:
        run_cmd(cmd, label="Upload")
        meta.unlink(missing_ok=True)
    except RuntimeError as exc:
        log("ERROR", str(exc))
    return read_json(run_dir / "upload.json", {"ok": False})


def update_area(area: dict, args, checks: dict) -> int:
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = area_state(area) / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    run = {"id": run_id, "started": datetime.now().astimezone().isoformat(timespec="seconds"), "status": "running", "checks": checks}
    record_run(area, run)
    t_start = time.time()

    def finish(status: str, **extra) -> int:
        run.update(status=status, finished=datetime.now().astimezone().isoformat(timespec="seconds"), minutes=round((time.time() - t_start) / 60, 1), **extra)
        record_run(area, run)
        if status in ("done", "no_new_data"):
            (area_state(area) / "last_done").write_text(datetime.now().strftime("%Y-%m-%d") + "\n")
        log("INFO" if status != "failed" else "ERROR", f"Area {area['id']}: {status}")
        return 1 if status == "failed" else 0

    try:
        # 1) leftovers of a failed upload (full rebuild first: it supersedes the queue)
        pending = read_json(rebuild_pending_file(area), None)
        if pending:
            log("INFO", f"Upload of a full rebuild ({pending.get('tiles', '?')} tiles in {pending['dir']}) is unfinished; continuing it")
            rep = upload(area, run_dir, rebuild=pending)
            run["leftover_upload"] = rep
            if not rep.get("ok"):
                return finish("upload_failed", error="upload of the full rebuild is still unfinished; the next run continues it")
            rebuild_pending_file(area).unlink(missing_ok=True)
            if args.rebuild:
                # only the upload was missing
                run["rebuild"] = True
                run["tiles"] = pending.get("tiles", 0)
                return finish("done", note="finished the upload of the earlier full rebuild")
        left = queued_tiles(area)
        if left:
            log("INFO", f"{left} tiles from an earlier run are still waiting for upload")
            rep = upload(area, run_dir)
            run["leftover_upload"] = rep
            if not rep.get("ok"):
                return finish("failed", error="upload of waiting tiles failed")

        # 3) new extract
        url = area["data"]
        pbf = OSM_DIR / Path(url).name
        tmp = OSM_DIR / f"download_{pbf.name}"  # osmium needs the .osm.pbf suffix
        OSM_DIR.mkdir(parents=True, exist_ok=True)
        run_cmd(["curl", "-f", "-L", "-sS", "-o", str(tmp), url], label="Download")
        ts = osm_timestamp(tmp)
        run["osm_timestamp"] = ts
        prev = published_timestamp(area)
        run["osm_timestamp_previous"] = prev
        log("INFO", f"Extract {ts} (published: {prev})")
        if prev and ts <= prev and not (args.force or args.rebuild):
            tmp.unlink(missing_ok=True)
            return finish("no_new_data")
        tmp.replace(pbf)

        # 4) import + processing
        prep = ["bash", str(REPO_ROOT / "data" / "data_preparation.sh"), "--data", str(pbf), "--bbox", area["bbox"], "--refresh"]
        if area.get("parking"):
            prep += ["--parking", area["parking"]]
            if area.get("parking_table"):
                prep += ["--parking-table", area["parking_table"]]
        clip = area.get("clip") or {}
        if clip.get("relation"):
            # limit to the boundary; the renderer then writes only tiles touching
            # boundary + fade (render_clip in the DB, see data/processing/sql/render_clip.sql)
            prep += ["--clip-relation", str(clip["relation"]), "--clip-fade", str(clip.get("fade_m", 250))]
            if clip.get("line"):
                prep.append("--clip-line")  # boundary drawn as a dash-dot line
        run_cmd(prep, label="Data preparation")

        # 5) snapshot + diff
        diff = [sys.executable, str(UPDATE_DIR / "render_diff.py")]
        run_cmd(diff + ["snapshot", "--area", area["id"], "--slot", "new", "--osm-timestamp", ts], label="Snapshot")
        if args.rebuild:
            return rebuild_area(area, args, run, run_dir, ts, finish)
        if prev is None:
            # first run of this area: nothing published to compare with
            run_cmd(diff + ["promote", "--area", area["id"]], label="Promote")
            return finish("baseline", note="first snapshot stored; no tiles rendered")
        run_cmd(diff + ["diff", "--area", area["id"], "--out", str(run_dir / "changes.geojson")], label="Diff")

        # 6) tiles
        run_cmd(
            [
                sys.executable, str(UPDATE_DIR / "tile_list.py"),
                "--changes", str(run_dir / "changes.geojson"),
                "--bbox", area["bbox"], "--zmin", str(area["zmin"]), "--zmax", str(area["zmax"]),
                "--buffer-m", str(area.get("buffer_m", 15)), "--buffer-px", str(area.get("buffer_px", 32)),
                "--out", str(run_dir / "tiles.txt"),
                "--summary", str(run_dir / "summary.json"),
                "--geojson", str(run_dir / "tiles.geojson"),
            ],
            label="Tile list",
        )
        summary = read_json(run_dir / "summary.json", {})
        run["changes"] = summary.get("changes", 0)
        run["tiles"] = summary.get("tiles", 0)
        run["tiles_per_zoom"] = summary.get("per_zoom", {})
        run["changed_tables"] = {
            t: v for t, v in summary.get("diff", {}).get("summary", {}).items() if v.get("removed") or v.get("added")
        }

        if run["tiles"]:
            staging = run_dir / "rendered"
            render = [
                "bash", str(REPO_ROOT / "render" / "render_tiles.sh"),
                "--bbox", area["bbox"], "--zmin", str(area["zmin"]), "--zmax", str(area["zmax"]),
                "--format", area.get("format", "webp"), "--quality", str(area.get("quality", 90)),
                "--metatile", str(area.get("metatile", "8,18:16")), "--gutter", str(area.get("gutter", 1)),
                # only the listed tiles, in the cheapest blocks (quadtree down to
                # 2x2); the renderer draws pattern symbols unclipped, so a tile
                # looks the same in a block as in a full-render metatile
                "--tile-list", str(run_dir / "tiles.txt"), "--adaptive-blocks",
                "--out", str(staging),
            ]
            t0 = time.time()
            run_cmd(render, label="Render")
            run["render_minutes"] = round((time.time() - t0) / 60, 1)
            # keep only tiles that really look different from the published ones
            local = REPO_ROOT / area["local_tiles"] if area.get("local_tiles") else None
            kept, dropped = drop_unchanged_tiles(staging, local)
            run["tiles_predicted"] = run["tiles"]
            run["tiles_predicted_per_zoom"] = run["tiles_per_zoom"]
            run["tiles_rendered"] = kept + dropped
            run["tiles"] = kept
            run["tiles_per_zoom"] = {
                d.name: sum(1 for p in d.rglob("*") if p.is_file())
                for d in sorted(staging.iterdir(), key=lambda p: int(p.name))
                if d.is_dir() and d.name.isdigit()
            } if staging.is_dir() else {}
            log("INFO", f"Rendered {kept + dropped} tiles; {kept} differ from the local tile set, {dropped} unchanged")
            # the updated tiles of this run (z/x/y per line), for the preview
            (run_dir / "updated_tiles.txt").write_text(
                "".join(
                    f"{p.relative_to(staging).with_suffix('').as_posix()}\n"
                    for p in sorted(staging.rglob("*")) if p.is_file()
                ),
                encoding="utf-8",
            )
            # into the upload queue (and the local tile set) only once complete
            for dest in filter(None, [queue_dir(area), REPO_ROOT / area["local_tiles"] if area.get("local_tiles") else None]):
                shutil.copytree(staging, dest, dirs_exist_ok=True)
            shutil.rmtree(staging)

        # 7) publish
        run_cmd(diff + ["promote", "--area", area["id"]], label="Promote")
        run_cmd(
            [
                sys.executable, str(UPDATE_DIR / "make_meta.py"),
                "--osm-timestamp", ts, "--tiles", str(run["tiles"]),
                "--out", str(area_state(area) / "pending_meta.json"),
            ],
            label="meta.json",
        )
        rep = upload(area, run_dir)
        run["upload"] = {k: rep.get(k) for k in ("ok", "mode", "uploaded", "failed", "seconds", "error")}
        if not rep.get("ok"):
            return finish("upload_failed", error="tiles stay in the upload directory; the next run uploads them first")
        return finish("done")
    except Exception as exc:  # noqa: BLE001
        log("ERROR", f"{type(exc).__name__}: {exc}")
        return finish("failed", error=str(exc))


def drop_unchanged_tiles(staging: Path, reference: Path | None) -> tuple[int, int]:
    """Delete rendered tiles that look exactly like the reference tile.

    Returns (kept, dropped). Without a reference tile set everything is kept.
    """
    tiles = [p for p in staging.rglob("*") if p.is_file()]
    if reference is None or not reference.is_dir():
        return len(tiles), 0
    from PIL import Image, ImageChops

    dropped = 0
    for tile in tiles:
        ref = reference / tile.relative_to(staging)
        if not ref.is_file():
            continue
        same = tile.read_bytes() == ref.read_bytes()
        if not same:
            try:
                with Image.open(tile) as a, Image.open(ref) as b:
                    a, b = a.convert("RGBA"), b.convert("RGBA")
                    # getbbox() of an RGBA image looks at alpha only by default
                    same = a.size == b.size and ImageChops.difference(a, b).getbbox(alpha_only=False) is None
            except OSError:
                same = False
        if same:
            tile.unlink()
            dropped += 1
    for d in sorted((p for p in staging.rglob("*") if p.is_dir()), key=lambda p: -len(p.parts)):
        if not any(d.iterdir()):
            d.rmdir()
    return len(tiles) - dropped, dropped


def rebuild_area(area: dict, args, run: dict, run_dir: Path, ts: str, finish) -> int:
    """Full re-render of the area from the data just prepared, all tiles
    uploaded. Renders straight into the local tile set (no copy: it is as
    large as the whole tile set) and uploads from there without deleting."""
    run["rebuild"] = True
    local = REPO_ROOT / area["local_tiles"] if area.get("local_tiles") else None
    out = local or queue_dir(area)
    out.mkdir(parents=True, exist_ok=True)
    progress = area_state(area) / "rebuild_progress.txt"
    progress.unlink(missing_ok=True)
    log("INFO", f"Full rebuild: rendering {area['bbox']} z{area['zmin']}–{area['zmax']} into {out}")
    render = [
        "bash", str(REPO_ROOT / "render" / "render_tiles.sh"),
        "--bbox", area["bbox"], "--zmin", str(area["zmin"]), "--zmax", str(area["zmax"]),
        "--format", area.get("format", "webp"), "--quality", str(area.get("quality", 90)),
        "--metatile", str(area.get("metatile", "8,18:16")), "--gutter", str(area.get("gutter", 1)),
        "--out", str(out),
    ]
    t0 = time.time()
    # tiles go up while the render runs (only for a local tile set: the
    # upload keeps its tiles; a queue directory would be emptied afterwards)
    follow = FollowUpload(area, run_dir, out, progress, since=t0 - 1) if local else None
    try:
        run_cmd(render, label="Render")
    except BaseException:
        if follow:
            follow.kill()
        if local:
            log("ERROR", f"Render aborted: {out} now mixes new and old tiles"
                + (" (and the server, as far as they were uploaded)" if follow else "")
                + "; run the rebuild again (unchanged tiles are not uploaded again)")
        raise
    run["render_minutes"] = round((time.time() - t0) / 60, 1)
    if follow:
        follow.stop()
        run["upload_follow"] = read_json(run_dir / "upload_follow.json", None)
    per_zoom = {}
    for z in range(int(area["zmin"]), int(area["zmax"]) + 1):
        zd = out / str(z)
        per_zoom[str(z)] = sum(1 for p in zd.rglob("*") if p.is_file()) if zd.is_dir() else 0
    run["tiles_per_zoom"] = per_zoom
    run["tiles"] = run["tiles_rendered"] = sum(per_zoom.values())
    # the rendered data is now the published state; the upload may follow later
    diff = [sys.executable, str(UPDATE_DIR / "render_diff.py")]
    run_cmd(diff + ["promote", "--area", area["id"]], label="Promote")
    run_cmd(
        [
            sys.executable, str(UPDATE_DIR / "make_meta.py"),
            "--osm-timestamp", ts, "--tiles", str(run["tiles"]),
            "--out", str(area_state(area) / "pending_meta.json"),
        ],
        label="meta.json",
    )
    pending = {"dir": str(out), "progress": str(progress), "keep": bool(local), "tiles": run["tiles"], "run": run["id"]}
    write_json(rebuild_pending_file(area), pending)
    rep = upload(area, run_dir, rebuild=pending)
    run["upload"] = {k: rep.get(k) for k in ("ok", "mode", "uploaded", "failed", "seconds", "error")}
    if not rep.get("ok"):
        return finish("upload_failed", error="upload unfinished; the next run (or Rebuild again) continues it without rendering")
    rebuild_pending_file(area).unlink(missing_ok=True)
    return finish("done")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------


def in_schedule_window(now: datetime) -> bool:
    return now.weekday() == SCHEDULE_WEEKDAY and now.hour in SCHEDULE_HOURS


def main(argv=None) -> int:
    global _log_fh
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--area", action="append", help="Area id from update/areas.json (repeatable; default: all enabled)")
    p.add_argument("--scheduled", action="store_true", help="Nightly mode: only in the Saturday window, once per day")
    p.add_argument("--check-only", action="store_true", help="Only run the resource checks")
    p.add_argument("--skip-checks", action="store_true", help="Run without the resource checks")
    p.add_argument("--force", action="store_true", help="Process even if the extract is not newer than the published state")
    p.add_argument(
        "--rebuild", action="store_true",
        help="Full re-render of the area(s) given with --area and upload of all tiles (new baseline); "
        "continues an unfinished rebuild upload instead of rendering again",
    )
    args = p.parse_args(argv)
    if args.rebuild and (not args.area or args.scheduled):
        p.error("--rebuild needs --area and cannot be combined with --scheduled")

    areas = [a for a in load_areas() if (a["id"] in args.area if args.area else a.get("enabled", True))]
    if args.area and len(areas) != len(set(args.area)):
        print(f"Unknown area in {args.area}; known: {[a['id'] for a in load_areas()]}", file=sys.stderr)
        return 1

    now = datetime.now()
    if args.scheduled:
        if not in_schedule_window(now):
            print(f"{now:%Y-%m-%d %H:%M}: outside the nightly window (Saturday 03:00–06:59) — nothing to do")
            return 0
        today = now.strftime("%Y-%m-%d")

        def done_today(area: dict) -> bool:
            marker = area_state(area) / "last_done"
            return marker.is_file() and marker.read_text().strip() == today

        # failed runs are retried at the next hourly start; finished ones are not
        areas = [a for a in areas if not done_today(a)]
        if not areas:
            print("All areas already updated today — nothing to do")
            return 0

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock = open(STATE_DIR / "update.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Another update run is active — try again later")
        return EXIT_RETRY

    # Stopped (e.g. from the preview): end like an error, so the run is
    # recorded as failed instead of staying "running"
    def _on_term(signum, _frame):
        raise RuntimeError(f"stopped by signal {signum}")

    signal.signal(signal.SIGTERM, _on_term)

    LOG_DIR.mkdir(exist_ok=True)
    log_path = LOG_DIR / f"srk-update-{now:%Y%m%d-%H%M%S}.log"
    _log_fh = open(log_path, "a", encoding="utf-8")
    log("INFO", f"Update run ({'scheduled' if args.scheduled else 'manual'}), areas: {[a['id'] for a in areas]}, log: {log_path}")

    if args.skip_checks and not args.check_only:
        ok, checks = True, {"skipped": True}
    else:
        ok, checks = run_checks()
    if args.check_only:
        return 0 if ok else EXIT_RETRY
    if not ok:
        log("WARN", "Conditions not met — no update now")
        return EXIT_RETRY

    rc = 0
    for area in areas:
        log("INFO", f"=== Area {area['id']} ({area.get('name', '')}) ===")
        rc = max(rc, update_area(area, args, checks))
    log("INFO", f"Update run finished (exit {rc})")
    return rc


if __name__ == "__main__":
    sys.exit(main())
