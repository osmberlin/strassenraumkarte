#!/usr/bin/env python3
"""
Local preview server for render/preview.html.

Serves XYZ tiles and preview.html, lists local PBFs under data/osm, can
start ./run.sh with a bbox + data source chosen in the UI, and can overlay
a second local XYZ tile directory for comparison.

A run started here writes directly into its logs/srk-*.log and lives in its
own session, so stopping or restarting this server does not end it; a
restarted server finds it again via logs/preview-run.json and follows the log.

Usage (from repository root):
  ./render/preview_server.py
  # then open http://127.0.0.1:8000/preview.html
"""

from __future__ import annotations

import json
import math
import mimetypes
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

REPO_ROOT = Path(__file__).resolve().parent.parent
TILES_DIR = REPO_ROOT / "render" / "tiles"
PREVIEW_HTML = REPO_ROOT / "render" / "preview.html"
OSM_DIR = REPO_ROOT / "data" / "osm"
RUN_SCRIPT = REPO_ROOT / "run.sh"

HOST = os.environ.get("PREVIEW_HOST", "127.0.0.1")
PORT = int(os.environ.get("PREVIEW_PORT", "8000"))

BBOX_RE = re.compile(
    r"^-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?$"
)
GEOFABRIK_RE = re.compile(
    r"^https://download\.geofabrik\.de/[A-Za-z0-9_./-]+\.osm\.pbf$"
)

_run_lock = threading.Lock()
_compare_lock = threading.Lock()
_pick_lock = threading.Lock()
_compare_root: Path | None = None

# The pipeline runs in its own session and writes straight into its log file
# (SRK_LOG_FILE), never into a pipe of this server. A server restart or crash
# therefore cannot kill a run; the server only follows the file. The state
# file lets a restarted server find and follow a run that is still going.
LOGS_DIR = REPO_ROOT / "logs"
EXPORTS_DIR = REPO_ROOT / "render" / "exports"
PRESETS_FILE = REPO_ROOT / "render" / "presets.json"
IMAGE_SIZE_RE = re.compile(r"^[1-9][0-9]{0,5}x[1-9][0-9]{0,5}$")
IMAGE_NAME_RE = re.compile(r"^[A-Za-z0-9ÄÖÜäöüß_.+-][A-Za-z0-9ÄÖÜäöüß _.+-]{0,119}$")
PRESET_BBOX_RE = re.compile(
    r"^-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?$"
)
RUN_STATE_FILE = LOGS_DIR / "preview-run.json"
RUN_MARKER = "srk-preview-run"
LOG_LINES_KEPT = 5000
LINE_SPLIT_RE = re.compile(r"\r\n|\r|\n")
# Metatile size: N for every zoom, or N,Z:M[,Z:M...] (M from zoom Z on).
METATILE_RE = re.compile(r"^[1-9][0-9]*(,[0-9]+:[1-9][0-9]*)*$")

_run_state: dict = {
    "running": False,
    "pid": None,
    "run_id": None,
    "log_file": None,
    "exit_file": None,
    "started_at": None,
    "finished_at": None,
    "exit_code": None,
    "command": None,
    "lines": [],
    # Lines dropped from the front of "lines"; keeps client offsets stable.
    "line_base": 0,
}
_run_proc: subprocess.Popen | None = None

def _json_bytes(payload: dict, status: int = 200) -> tuple[int, bytes, str]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return status, body, "application/json; charset=utf-8"


def list_local_pbfs() -> list[dict]:
    OSM_DIR.mkdir(parents=True, exist_ok=True)
    files = []
    for path in sorted(OSM_DIR.iterdir()):
        if not path.is_file():
            continue
        name = path.name
        if not (name.endswith(".osm.pbf") or name.endswith(".pbf")):
            continue
        # Skip temporary extracts produced by the pipeline
        if name.startswith("extract_"):
            continue
        files.append(
            {
                "name": name,
                "path": f"data/osm/{name}",
                "size": path.stat().st_size,
            }
        )
    return files


def resolve_data_source(data: str) -> tuple[str | None, str | None]:
    """Return (resolved_arg_for_run_sh, error)."""
    data = (data or "").strip()
    if not data:
        return None, "data is required"

    if data.startswith("http://") or data.startswith("https://"):
        if not GEOFABRIK_RE.match(data):
            return (
                None,
                "Only https://download.geofabrik.de/.../*.osm.pbf URLs are allowed",
            )
        return data, None

    # Local path relative to repo root, must stay under data/osm
    rel = data.lstrip("./")
    if not rel.startswith("data/osm/"):
        return None, "Local data must be under data/osm/"
    candidate = (REPO_ROOT / rel).resolve()
    try:
        candidate.relative_to(OSM_DIR.resolve())
    except ValueError:
        return None, "Local data path escapes data/osm/"
    if not candidate.is_file():
        return None, f"File not found: {rel}"
    return str(candidate.relative_to(REPO_ROOT)), None


def parse_bbox(bbox: str) -> tuple[str | None, str | None]:
    bbox = (bbox or "").strip()
    if not bbox:
        return None, "bbox is required"
    if not BBOX_RE.match(bbox):
        return None, "bbox must be xmin,ymin,xmax,ymax (WGS84)"
    parts = [float(x) for x in bbox.split(",")]
    xmin, ymin, xmax, ymax = parts
    if not (-180 <= xmin < xmax <= 180 and -90 <= ymin < ymax <= 90):
        return None, "bbox coordinates out of range or unordered"
    # Keep original formatting precision from client
    return bbox, None


def append_log(line: str) -> None:
    lines = _run_state["lines"]
    lines.append(line.rstrip("\n"))
    # Cap memory usage for long runs
    if len(lines) > LOG_LINES_KEPT:
        drop = len(lines) - LOG_LINES_KEPT
        del lines[:drop]
        _run_state["line_base"] += drop


def _save_run_state() -> None:
    keys = (
        "pid",
        "run_id",
        "log_file",
        "exit_file",
        "started_at",
        "finished_at",
        "exit_code",
        "command",
        "running",
    )
    data = {k: _run_state.get(k) for k in keys}
    try:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        tmp = RUN_STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(RUN_STATE_FILE)
    except OSError:
        pass


def _pid_is_our_run(pid: int | None) -> bool:
    """True while the run's session leader (the bash wrapper) is alive."""
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return False
    cmdline = Path(f"/proc/{pid}/cmdline")
    if cmdline.exists():
        try:
            return RUN_MARKER.encode() in cmdline.read_bytes()
        except OSError:
            return False
    return True  # no /proc (macOS): trust the pid


def _read_exit_code(exit_file: str | None) -> int | None:
    if not exit_file:
        return None
    try:
        return int(Path(exit_file).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _follow_run(run_id: str, proc: subprocess.Popen | None) -> None:
    """Tail the run's log file until the run has ended and the file is drained."""
    log_path = Path(_run_state["log_file"])
    pid = _run_state["pid"]
    pos = 0
    rest = ""
    draining = False
    while True:
        chunk = b""
        try:
            with log_path.open("rb") as fh:
                fh.seek(pos)
                chunk = fh.read()
        except OSError:
            pass
        if chunk:
            pos += len(chunk)
            parts = LINE_SPLIT_RE.split(rest + chunk.decode("utf-8", errors="replace"))
            rest = parts.pop()
            with _run_lock:
                if _run_state["run_id"] != run_id:
                    return
                for part in parts:
                    if part.strip():
                        append_log(part)
            continue
        alive = proc.poll() is None if proc is not None else _pid_is_our_run(pid)
        if not alive:
            if draining:
                break
            draining = True  # one more read for output written just before exit
            continue
        time.sleep(0.5)
    code = proc.returncode if proc is not None else None
    if code is None:
        code = _read_exit_code(_run_state.get("exit_file"))
    with _run_lock:
        if _run_state["run_id"] != run_id:
            return
        if rest.strip():
            append_log(rest)
        _run_state["running"] = False
        _run_state["exit_code"] = code
        _run_state["finished_at"] = time.time()
        _run_state["pid"] = None
        append_log(
            f"[preview] run.sh exited with code {code}"
            if code is not None
            else "[preview] run.sh ended (exit code unknown)"
        )
        _save_run_state()


def reattach_run() -> None:
    """Pick up a run started by an earlier server process (if any)."""
    try:
        data = json.loads(RUN_STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    log_file = data.get("log_file")
    if not data.get("run_id") or not log_file or not Path(log_file).is_file():
        return
    alive = bool(data.get("running")) and _pid_is_our_run(data.get("pid"))
    with _run_lock:
        _run_state.update(
            {
                "running": alive,
                "pid": data.get("pid") if alive else None,
                "run_id": data["run_id"],
                "log_file": log_file,
                "exit_file": data.get("exit_file"),
                "started_at": data.get("started_at"),
                "finished_at": data.get("finished_at"),
                "exit_code": data.get("exit_code"),
                "command": data.get("command"),
                "lines": [],
                "line_base": 0,
            }
        )
    if alive:
        print(f"Following running pipeline (pid {data.get('pid')}): {log_file}")
        threading.Thread(target=_follow_run, args=(data["run_id"], None), daemon=True).start()
    elif data.get("running"):
        # Ended while no server was watching: replay its log once.
        threading.Thread(target=_follow_run, args=(data["run_id"], None), daemon=True).start()


def resolve_out_dir(raw: str | None) -> tuple[Path | None, str | None]:
    """Tile output directory for --out; None = default (render/tiles).

    Relative paths are taken relative to the repository root. The directory may
    not exist yet (the renderer creates it), but an existing path must be a
    directory.
    """
    if raw is None or str(raw).strip() == "":
        return None, None
    path = Path(str(raw).strip()).expanduser()
    if not path.is_absolute():
        path = REPO_ROOT / path
    try:
        path = path.resolve()
    except OSError as exc:
        return None, f"Invalid output directory: {exc}"
    if path.exists() and not path.is_dir():
        return None, f"Output path is not a directory: {path}"
    if path == TILES_DIR.resolve():
        return None, None
    return path, None


def _clean_preset(item) -> tuple[dict | None, str | None]:
    if not isinstance(item, dict):
        return None, "preset must be an object"
    label = str(item.get("label") or "").strip()[:80]
    if not label:
        return None, "preset needs a label"
    bbox = re.sub(r"\s+", "", str(item.get("bbox") or ""))
    if not PRESET_BBOX_RE.match(bbox):
        return None, f"{label}: invalid bbox"
    pid = str(item.get("id") or "").strip()[:80]
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", pid or ""):
        pid = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "preset"
    out: dict = {"id": pid, "label": label, "bbox": bbox}
    data = str(item.get("data") or "").strip()
    if data:
        out["data"] = data[:500]
    for key in ("zmin", "zmax"):
        val = item.get(key)
        if val is not None and val != "":
            try:
                out[key] = int(val)
            except (TypeError, ValueError):
                return None, f"{label}: {key} must be an integer"
    image = item.get("image")
    if isinstance(image, dict):
        img: dict = {}
        for key in ("format", "orientation", "file_format", "name"):
            if image.get(key) not in (None, ""):
                img[key] = str(image[key])[:120]
        for key in ("width", "height", "quality"):
            if image.get(key) not in (None, ""):
                try:
                    img[key] = int(image[key])
                except (TypeError, ValueError):
                    return None, f"{label}: image {key} must be an integer"
        if image.get("dpi") not in (None, ""):
            try:
                img["dpi"] = float(image["dpi"])
            except (TypeError, ValueError):
                return None, f"{label}: image dpi must be a number"
        out["image"] = img
    return out, None


def _clean_image_format(item) -> tuple[dict | None, str | None]:
    if not isinstance(item, dict):
        return None, "format must be an object"
    label = str(item.get("label") or "").strip()[:80]
    if not label:
        return None, "format needs a label"
    try:
        w, h = int(item.get("width")), int(item.get("height"))
        dpi = float(item.get("dpi") or 300)
    except (TypeError, ValueError):
        return None, f"{label}: width/height/dpi must be numbers"
    if w < 1 or h < 1 or not (10 <= dpi <= 2400):
        return None, f"{label}: size >= 1 px and dpi 10-2400 required"
    fid = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "format"
    return {"id": "custom-" + fid, "label": label, "width": w, "height": h, "dpi": dpi}, None


def presets_info() -> tuple[dict, int]:
    """Saved pipeline presets and image formats (render/presets.json).

    "presets": null means the file has none yet; the page then uses its
    built-in list.
    """
    if not PRESETS_FILE.is_file():
        return {"ok": True, "presets": None, "image_formats": [], "file": str(PRESETS_FILE)}, 200
    try:
        data = json.loads(PRESETS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "error": f"{PRESETS_FILE}: {exc}"}, 500
    return {
        "ok": True,
        "presets": data.get("presets"),
        "image_formats": data.get("image_formats") or [],
        "file": str(PRESETS_FILE),
    }, 200


def save_presets(payload: dict) -> tuple[dict, int]:
    raw_presets = payload.get("presets")
    raw_formats = payload.get("image_formats") or []
    if not isinstance(raw_presets, list) or not isinstance(raw_formats, list):
        return {"ok": False, "error": "presets and image_formats must be lists"}, 400
    presets, ids = [], set()
    for item in raw_presets:
        preset, err = _clean_preset(item)
        if err:
            return {"ok": False, "error": err}, 400
        base, n = preset["id"], 2
        while preset["id"] in ids:
            preset["id"] = f"{base}-{n}"
            n += 1
        ids.add(preset["id"])
        presets.append(preset)
    formats, fids = [], set()
    for item in raw_formats:
        fmt, err = _clean_image_format(item)
        if err:
            return {"ok": False, "error": err}, 400
        if fmt["id"] in fids:
            return {"ok": False, "error": f"duplicate format {fmt['label']!r}"}, 400
        fids.add(fmt["id"])
        formats.append(fmt)
    text = json.dumps({"presets": presets, "image_formats": formats}, ensure_ascii=False, indent=2)
    tmp = PRESETS_FILE.with_suffix(".json.tmp")
    tmp.write_text(text + "\n", encoding="utf-8")
    os.replace(tmp, PRESETS_FILE)
    return presets_info()


def start_run(
    data: str,
    bbox: str,
    *,
    refresh: bool = False,
    skip_render: bool = False,
    render_only: bool = False,
    zmin: int | None = None,
    zmax: int | None = None,
    tile_format: str | None = None,
    quality: int | None = None,
    jobs: int | str | None = None,
    metatile: str | None = None,
    inside: bool = False,
    resume: bool = False,
    out: str | None = None,
    image: str | None = None,
    image_dpi: float | None = None,
    image_name: str | None = None,
) -> tuple[dict, int]:
    global _run_proc

    if render_only and skip_render:
        return {
            "ok": False,
            "error": "--render-only and --skip-render cannot be used together",
        }, 400

    bbox_ok, err = parse_bbox(bbox)
    if err:
        return {"ok": False, "error": err}, 400

    out_dir, err = resolve_out_dir(out)
    if err:
        return {"ok": False, "error": err}, 400
    if image:
        if not IMAGE_SIZE_RE.match(image):
            return {"ok": False, "error": "image size must be WIDTHxHEIGHT in pixels"}, 400
        if image_name and not IMAGE_NAME_RE.match(image_name):
            return {
                "ok": False,
                "error": "File name: only letters, digits, spaces and _ . + - are allowed",
            }, 400
        if out_dir is None:
            # render/tiles typed explicitly is kept; empty means render/exports.
            out_dir = (
                TILES_DIR.resolve() if out and str(out).strip() else EXPORTS_DIR
            )
    elif tile_format == "tif":
        return {"ok": False, "error": "tif is only available for image export"}, 400

    if render_only:
        cmd = [str(RUN_SCRIPT), "--render-only", "--bbox", bbox_ok]
    else:
        resolved, err = resolve_data_source(data)
        if err:
            return {"ok": False, "error": err}, 400
        cmd = [str(RUN_SCRIPT), "--data", resolved, "--bbox", bbox_ok]
        if refresh:
            cmd.append("--refresh")
        if skip_render:
            cmd.append("--skip-render")
    if image:
        cmd.extend(["--image", image])
        if image_dpi is not None:
            cmd.extend(["--image-dpi", f"{image_dpi:g}"])
        if image_name:
            cmd.extend(["--image-name", image_name])
        # Zoom range, metatiles, --inside and --resume only apply to tiles.
        zmin = zmax = metatile = None
        inside = resume = False
    if zmin is not None:
        cmd.extend(["--zmin", str(zmin)])
    if zmax is not None:
        cmd.extend(["--zmax", str(zmax)])
    if tile_format is not None:
        cmd.extend(["--format", tile_format])
    if quality is not None:
        cmd.extend(["--quality", str(quality)])
    if jobs is not None:
        cmd.extend(["--jobs", str(jobs)])
    if metatile is not None:
        cmd.extend(["--metatile", metatile])
    if inside:
        cmd.append("--inside")
    if resume:
        cmd.append("--resume")
    if out_dir is not None:
        cmd.extend(["--out", str(out_dir)])

    with _run_lock:
        if _run_state["running"]:
            return {"ok": False, "error": "A run is already in progress"}, 409
        stamp = time.strftime("%Y%m%d-%H%M%S")
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        log_file = LOGS_DIR / f"srk-{stamp}.log"
        exit_file = LOGS_DIR / f".srk-{stamp}.exit"
        command = " ".join(cmd)
        _run_state.update(
            {
                "running": True,
                "pid": None,
                "run_id": stamp,
                "log_file": str(log_file),
                "exit_file": str(exit_file),
                "started_at": time.time(),
                "finished_at": None,
                "exit_code": None,
                "command": command,
                "lines": [],
                "line_base": 0,
            }
        )

    env = os.environ.copy()
    # log_tee.sh sees SRK_LOG_FILE and does not tee: run.sh writes the file directly.
    env["SRK_LOG_FILE"] = str(log_file)
    env["SRK_EXIT_FILE"] = str(exit_file)
    # The wrapper records run.sh's exit code for a server that reattaches later.
    # A trap handler (not an ignored signal) lets it outlive SIGTERM/SIGINT long
    # enough to write the code, while run.sh still receives the signal.
    wrapper = [
        "bash",
        "-c",
        'trap ":" INT TERM HUP; "$@"; code=$?; echo "$code" > "$SRK_EXIT_FILE"; exit "$code"',
        RUN_MARKER,
        *cmd,
    ]
    try:
        with log_file.open("ab") as fh:
            fh.write(
                (
                    f"{time.strftime('%Y-%m-%d %H:%M:%S')}  [INFO] Logging to {log_file} "
                    f"(started from preview server)\n"
                    f"{time.strftime('%Y-%m-%d %H:%M:%S')}  [INFO] Command: {command}\n"
                ).encode("utf-8")
            )
            proc = subprocess.Popen(
                wrapper,
                cwd=str(REPO_ROOT),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError as exc:
        with _run_lock:
            _run_state["running"] = False
            _run_state["exit_code"] = 1
            _run_state["finished_at"] = time.time()
            append_log(f"[preview] Failed to start: {exc}")
        return {"ok": False, "error": str(exc)}, 500

    with _run_lock:
        _run_proc = proc
        _run_state["pid"] = proc.pid
        _save_run_state()

    threading.Thread(target=_follow_run, args=(stamp, proc), daemon=True).start()
    return {
        "ok": True,
        "pid": proc.pid,
        "command": command,
        "log_file": str(log_file),
    }, 202


def stop_run() -> tuple[dict, int]:
    with _run_lock:
        pid = _run_state["pid"]
        if not _run_state["running"] or not pid:
            return {"ok": False, "error": "No run in progress"}, 409
    try:
        os.killpg(pid, signal.SIGTERM)
        with _run_lock:
            append_log(f"[preview] Sent SIGTERM to process group {pid}")
    except ProcessLookupError:
        with _run_lock:
            append_log("[preview] Process already gone")
    return {"ok": True}, 200


def run_status(since: int = 0) -> dict:
    with _run_lock:
        lines = _run_state["lines"]
        base = _run_state["line_base"]
        start = max(0, since - base)
        return {
            "running": _run_state["running"],
            "pid": _run_state["pid"],
            "run_id": _run_state["run_id"],
            "log_file": _run_state["log_file"],
            "started_at": _run_state["started_at"],
            "finished_at": _run_state["finished_at"],
            "exit_code": _run_state["exit_code"],
            "command": _run_state["command"],
            "since": since,
            "next": base + len(lines),
            "lines": lines[start:],
        }


# preview.html requests tiles/{z}/{x}/{y}; bare /{z}/{x}/{y} still works.
TILE_PATH_RE = re.compile(r"^(?:/tiles)?/(\d+)/(\d+)/(\d+)\.(jpg|jpeg|png|webp)$", re.IGNORECASE)
COMPARE_TILE_PATH_RE = re.compile(
    r"^/compare/(\d+)/(\d+)/(\d+)\.(jpg|jpeg|png|webp)$", re.IGNORECASE
)
TILE_FORMATS = ("webp", "jpg", "png")
DEFAULT_START_ZOOM = 17


def tile_format_info(root: Path | None = None) -> dict:
    """Count tile files, suggest preview format, and locate a start view."""
    counts = {"webp": 0, "jpg": 0, "png": 0}
    directory = TILES_DIR if root is None else root
    if directory.is_dir():
        for path in directory.rglob("*"):
            if not path.is_file():
                continue
            ext = path.suffix.lower()
            if ext == ".webp":
                counts["webp"] += 1
            elif ext in (".jpg", ".jpeg"):
                counts["jpg"] += 1
            elif ext == ".png":
                counts["png"] += 1
    # Most files wins; webp breaks ties and is the empty-dir default.
    suggested = max(TILE_FORMATS, key=lambda f: (counts[f], f == "webp"))
    payload: dict = {**counts, "suggested": suggested}
    view = tile_start_view(directory)
    if view:
        payload.update(view)
    return payload


def tile_latlon_bounds(x: int, y: int, z: int) -> tuple[float, float, float, float]:
    """Return (west, south, east, north) in WGS84 for one XYZ tile."""
    n = 2**z
    west = x / n * 360.0 - 180.0
    east = (x + 1) / n * 360.0 - 180.0

    def ty_to_lat(ty: int) -> float:
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * ty / n))))

    north = ty_to_lat(y)
    south = ty_to_lat(y + 1)
    return west, south, east, north


def list_zoom_levels(root: Path) -> list[int]:
    zooms: list[int] = []
    try:
        for child in root.iterdir():
            try:
                if child.is_dir() and _dir_name_is_zoom(child.name):
                    zooms.append(int(child.name))
            except OSError:
                continue
    except OSError:
        return []
    zooms.sort()
    return zooms


def scan_zoom_extent(root: Path, z: int) -> dict | None:
    """Bounding box and centre of all tiles present at zoom z."""
    zdir = root / str(z)
    if not zdir.is_dir():
        return None
    x_min: int | None = None
    x_max: int | None = None
    y_min: int | None = None
    y_max: int | None = None
    count = 0
    try:
        xdirs = list(zdir.iterdir())
    except OSError:
        return None
    for xdir in xdirs:
        try:
            if not xdir.is_dir() or not xdir.name.isdigit():
                continue
        except OSError:
            continue
        x = int(xdir.name)
        try:
            files = xdir.iterdir()
        except OSError:
            continue
        for f in files:
            try:
                if not f.is_file():
                    continue
            except OSError:
                continue
            if f.suffix.lower() not in (".webp", ".jpg", ".jpeg", ".png"):
                continue
            if not f.stem.isdigit():
                continue
            y = int(f.stem)
            if x_min is None:
                x_min = x_max = x
                y_min = y_max = y
            else:
                x_min = min(x_min, x)
                x_max = max(x_max, x)
                y_min = min(y_min, y)
                y_max = max(y_max, y)
            count += 1
    if count == 0 or x_min is None or x_max is None or y_min is None or y_max is None:
        return None
    west, _, _, north = tile_latlon_bounds(x_min, y_min, z)
    _, south, east, _ = tile_latlon_bounds(x_max, y_max, z)
    return {
        "zoom": z,
        "center": [(south + north) / 2.0, (west + east) / 2.0],
        "bounds": [west, south, east, north],
        "tiles": count,
    }


def tile_start_view(
    root: Path, preferred_zoom: int = DEFAULT_START_ZOOM
) -> dict | None:
    """
    Start view at preferred zoom if that zoom has tiles, else the closest
    zoom that does. Centre is the geographic middle of the tile bbox.
    """
    zooms = list_zoom_levels(root)
    if not zooms:
        return None
    ordered: list[int] = []
    if preferred_zoom in zooms:
        ordered.append(preferred_zoom)
    for z in sorted(zooms, key=lambda zoom: (abs(zoom - preferred_zoom), zoom)):
        if z not in ordered:
            ordered.append(z)
    for z in ordered:
        ext = scan_zoom_extent(root, z)
        if ext:
            return {**ext, "zooms": zooms}
    return None


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def resolve_tile_file(root: Path, z: str, x: str, y: str, ext: str) -> Path | None:
    """Resolve z/x/y.ext under root, with format fallback. z/x/y are digits only."""
    ext = ext.lower()
    if ext == "jpeg":
        ext = "jpg"
    suffixes = [ext] + [s for s in TILE_FORMATS if s != ext]
    try:
        root_resolved = root.resolve()
    except OSError:
        return None
    for suffix in suffixes:
        candidate = root / z / x / f"{y}.{suffix}"
        try:
            if not candidate.is_file():
                continue
            resolved = candidate.resolve()
        except OSError:
            continue
        if _is_under(resolved, root_resolved):
            return resolved
    return None


def resolve_tile_path(url_path: str) -> Path | None:
    """
    Resolve z/x/y.ext under TILES_DIR.

    If the requested extension is missing, fall back across webp/jpg/png so
    mixed-format directories still display after a format switch.
    """
    m = TILE_PATH_RE.match(url_path)
    if not m:
        return None
    z, x, y, ext = m.groups()
    return resolve_tile_file(TILES_DIR, z, x, y, ext)


def resolve_compare_tile_path(url_path: str) -> Path | None:
    m = COMPARE_TILE_PATH_RE.match(url_path)
    if not m:
        return None
    with _compare_lock:
        root = _compare_root
    if root is None:
        return None
    z, x, y, ext = m.groups()
    return resolve_tile_file(root, z, x, y, ext)


def _dir_name_is_zoom(name: str) -> bool:
    return name.isdigit() and 0 <= int(name) <= 30


def quick_tile_info(root: Path) -> dict:
    """Cheap XYZ-layout hint without walking the whole tree."""
    counts = {"webp": 0, "jpg": 0, "png": 0}
    zoom_levels: list[int] = []
    sampled = 0
    try:
        children = list(root.iterdir())
    except OSError:
        children = []
    for child in children:
        try:
            if not child.is_dir() or not _dir_name_is_zoom(child.name):
                continue
        except OSError:
            continue
        zoom_levels.append(int(child.name))
        if sampled >= 40:
            continue
        try:
            xdirs = [p for p in child.iterdir() if p.is_dir()]
        except OSError:
            continue
        for xdir in xdirs[:4]:
            try:
                files = xdir.iterdir()
            except OSError:
                continue
            for f in files:
                try:
                    if not f.is_file():
                        continue
                except OSError:
                    continue
                ext = f.suffix.lower()
                if ext == ".webp":
                    counts["webp"] += 1
                elif ext in (".jpg", ".jpeg"):
                    counts["jpg"] += 1
                elif ext == ".png":
                    counts["png"] += 1
                else:
                    continue
                sampled += 1
                if sampled >= 40:
                    break
            if sampled >= 40:
                break
    zoom_levels.sort()
    looks = bool(zoom_levels)
    suggested = max(TILE_FORMATS, key=lambda f: (counts[f], f == "webp"))
    return {
        "looks_like_tiles": looks,
        "zoom_levels": zoom_levels,
        "sample_counts": counts,
        "suggested": suggested if looks else None,
    }


def fs_shortcuts() -> list[dict]:
    items = []
    home = Path.home()
    if home.is_dir():
        items.append({"id": "home", "label": "Home", "path": str(home)})
    render_dir = REPO_ROOT / "render"
    if render_dir.is_dir():
        items.append({"id": "render", "label": "render/", "path": str(render_dir)})
    if TILES_DIR.is_dir():
        items.append(
            {"id": "tiles", "label": "Current tiles", "path": str(TILES_DIR)}
        )
    items.append({"id": "repo", "label": "Project", "path": str(REPO_ROOT)})
    return items


def default_browse_path() -> Path:
    render_dir = REPO_ROOT / "render"
    if render_dir.is_dir():
        return render_dir
    home = Path.home()
    if home.is_dir():
        return home
    return Path("/")


def browse_fs(raw_path: str | None) -> tuple[dict, int]:
    raw = (raw_path or "").strip()
    if raw:
        path = Path(raw).expanduser()
    else:
        path = default_browse_path()
    try:
        path = path.resolve()
    except OSError as exc:
        return {"ok": False, "error": str(exc)}, 400
    if not path.exists():
        return {"ok": False, "error": f"Path not found: {path}"}, 404
    if not path.is_dir():
        return {"ok": False, "error": f"Not a directory: {path}"}, 400

    parent = str(path.parent) if path.parent != path else None
    dirs: list[dict] = []
    read_error = None
    try:
        children = list(path.iterdir())
    except PermissionError:
        children = []
        read_error = "No permission to read this directory"
    except OSError as exc:
        children = []
        read_error = str(exc)

    for child in sorted(children, key=lambda p: p.name.lower()):
        try:
            if not child.is_dir():
                continue
        except OSError:
            continue
        dirs.append({"name": child.name, "path": str(child)})

    payload = {
        "ok": True,
        "path": str(path),
        "parent": parent,
        "dirs": dirs,
        "shortcuts": fs_shortcuts(),
        **quick_tile_info(path),
    }
    if read_error:
        payload["error"] = read_error
    return payload, 200


def compare_info() -> dict:
    with _compare_lock:
        root = _compare_root
    if root is None:
        return {"ok": True, "path": None, "suggested": None, "looks_like_tiles": False}
    info = quick_tile_info(root)
    return {"ok": True, "path": str(root), **info}


def set_compare_dir(raw_path: str | None) -> tuple[dict, int]:
    global _compare_root
    if raw_path is None or str(raw_path).strip() == "":
        with _compare_lock:
            _compare_root = None
        return {"ok": True, "path": None, "suggested": None, "looks_like_tiles": False}, 200

    path = Path(str(raw_path).strip()).expanduser()
    try:
        path = path.resolve()
    except OSError as exc:
        return {"ok": False, "error": str(exc)}, 400
    if not path.exists():
        return {"ok": False, "error": f"Path not found: {path}"}, 404
    if not path.is_dir():
        return {"ok": False, "error": f"Not a directory: {path}"}, 400

    info = quick_tile_info(path)
    with _compare_lock:
        _compare_root = path
    payload = {"ok": True, "path": str(path), **info}
    if not info["looks_like_tiles"]:
        payload["warning"] = (
            "No XYZ tiles (z/x/y.{webp|jpg|png}) found in this directory"
        )
    return payload, 200


class _DialogCancel(Exception):
    """User closed the native folder dialog without a choice."""


class _DialogUnavailable(Exception):
    """No GUI folder dialog could be shown."""


def _normalize_start_dir(raw: str | None) -> str:
    if raw and str(raw).strip():
        p = Path(str(raw).strip()).expanduser()
        try:
            if p.is_dir():
                return str(p.resolve())
            if p.parent.is_dir():
                return str(p.parent.resolve())
        except OSError:
            pass
    with _compare_lock:
        root = _compare_root
    if root is not None:
        try:
            if root.is_dir():
                return str(root)
        except OSError:
            pass
    return str(default_browse_path())


def _dialog_filename(start: str) -> str:
    return start if start.endswith(os.sep) else start + os.sep


def _run_folder_dialog(cmd: list[str]) -> str:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            env=os.environ.copy(),
        )
    except OSError as exc:
        raise _DialogUnavailable(str(exc)) from exc
    err = (proc.stderr or "").strip()
    err_l = err.lower()
    if proc.returncode != 0:
        if any(
            s in err_l
            for s in (
                "cannot open display",
                "no display",
                "no module named",
                "importerror",
            )
        ):
            raise _DialogUnavailable(err or "dialog unavailable")
        raise _DialogCancel
    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    if not lines:
        raise _DialogCancel
    return lines[-1]


def _pick_zenity(start: str) -> str:
    exe = shutil.which("zenity")
    if not exe:
        raise _DialogUnavailable("zenity not found")
    return _run_folder_dialog(
        [
            exe,
            "--file-selection",
            "--directory",
            "--title=Choose tile directory",
            f"--filename={_dialog_filename(start)}",
        ]
    )


def _pick_kdialog(start: str) -> str:
    exe = shutil.which("kdialog")
    if not exe:
        raise _DialogUnavailable("kdialog not found")
    return _run_folder_dialog(
        [exe, "--getexistingdirectory", start, "Choose tile directory"]
    )


def _pick_yad(start: str) -> str:
    exe = shutil.which("yad")
    if not exe:
        raise _DialogUnavailable("yad not found")
    return _run_folder_dialog(
        [
            exe,
            "--file-selection",
            "--directory",
            "--title=Choose tile directory",
            f"--filename={_dialog_filename(start)}",
        ]
    )


_TK_PICK_SCRIPT = """
import sys
from tkinter import Tk, filedialog
start = sys.argv[1] if len(sys.argv) > 1 else ""
root = Tk()
root.withdraw()
try:
    root.attributes("-topmost", True)
except Exception:
    pass
path = filedialog.askdirectory(
    initialdir=start or None,
    title="Choose tile directory",
    mustexist=True,
)
try:
    root.destroy()
except Exception:
    pass
if path:
    sys.stdout.write(path)
"""


def _pick_tk(start: str) -> str:
    return _run_folder_dialog([sys.executable, "-c", _TK_PICK_SCRIPT, start])


def pick_directory(start: str | None) -> tuple[dict, int]:
    """Open a native OS folder dialog; return the chosen path (localhost only)."""
    if not _pick_lock.acquire(blocking=False):
        return {"ok": False, "error": "A folder dialog is already open"}, 409
    try:
        start_dir = _normalize_start_dir(start)
        for picker in (_pick_zenity, _pick_kdialog, _pick_yad, _pick_tk):
            try:
                path = picker(start_dir)
                return {"ok": True, "cancelled": False, "path": path}, 200
            except _DialogCancel:
                return {"ok": True, "cancelled": True, "path": None}, 200
            except _DialogUnavailable:
                continue
        return {
            "ok": False,
            "fallback": True,
            "error": "No system dialog available (zenity, kdialog or tkinter).",
        }, 501
    finally:
        _pick_lock.release()


# --- Snapshots (fixed example images, render/snapshots.py) -------------------

SNAPSHOT_CONFIG = REPO_ROOT / "render" / "snapshots.json"
SNAPSHOT_SCRIPT = REPO_ROOT / "render" / "snapshots.py"
SNAPSHOT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
SNAPSHOT_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\.(jpg|jpeg|png|webp)$", re.IGNORECASE)
SNAPSHOT_DEFAULTS = {"width": 1108, "height": 878, "quality": 90, "dpi": 300}

_snap_lock = threading.Lock()
_snap_state: dict = {
    "running": False,
    "pid": None,
    "exit_code": None,
    "started_at": None,
    "finished_at": None,
    "command": None,
    "ids": [],
    "lines": [],
}
_snap_proc: subprocess.Popen | None = None


def _read_snapshot_config() -> dict:
    if not SNAPSHOT_CONFIG.is_file():
        return {"defaults": dict(SNAPSHOT_DEFAULTS), "snapshots": []}
    cfg = json.loads(SNAPSHOT_CONFIG.read_text(encoding="utf-8"))
    cfg.setdefault("defaults", {})
    cfg.setdefault("snapshots", [])
    return cfg


def snapshot_out_dir(cfg: dict) -> Path:
    """Image directory: "out_dir" relative to the config file (as in snapshots.py)."""
    return (SNAPSHOT_CONFIG.parent / str(cfg.get("out_dir") or ".")).resolve()


def snapshot_info() -> tuple[dict, int]:
    try:
        cfg = _read_snapshot_config()
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "error": f"{SNAPSHOT_CONFIG}: {exc}"}, 500
    defaults = {**SNAPSHOT_DEFAULTS, **cfg["defaults"]}
    images = {}
    out_dir = snapshot_out_dir(cfg)
    for snap in cfg["snapshots"]:
        name = snap.get("file") or f"{snap.get('id')}.jpg"
        path = out_dir / name
        if path.is_file():
            images[str(snap.get("id"))] = int(path.stat().st_mtime)
    return {
        "ok": True,
        "config": str(SNAPSHOT_CONFIG.relative_to(REPO_ROOT)),
        "out_dir": str(out_dir.relative_to(REPO_ROOT)) if out_dir.is_relative_to(REPO_ROOT) else str(out_dir),
        "defaults": defaults,
        "snapshots": cfg["snapshots"],
        "images": images,
    }, 200


def _clean_snapshot(raw: dict, defaults: dict) -> tuple[dict | None, str | None]:
    """Validate one snapshot from the UI; keep only fields that differ from defaults."""
    if not isinstance(raw, dict):
        return None, "snapshot must be an object"
    sid = str(raw.get("id", "")).strip()
    if not SNAPSHOT_ID_RE.match(sid):
        return None, f"invalid id {sid!r} (letters, digits, _ and -)"
    name = str(raw.get("file") or f"{sid}.jpg").strip()
    if not SNAPSHOT_FILE_RE.match(name):
        return None, f"{sid}: invalid file name {name!r} (name.jpg/.png/.webp, no folders)"
    try:
        lat, lon = (float(v) for v in raw.get("center", []))
        zoom = float(raw.get("zoom"))
    except (TypeError, ValueError):
        return None, f"{sid}: center [lat, lon] and zoom must be numbers"
    if not (-85 <= lat <= 85 and -180 <= lon <= 180):
        return None, f"{sid}: center out of range"
    if not 0 <= zoom <= 24:
        return None, f"{sid}: zoom must be 0-24"
    out: dict = {"id": sid, "file": name}
    title = str(raw.get("title") or "").strip()
    if title:
        out["title"] = title[:200]
    out["center"] = [round(lat, 7), round(lon, 7)]
    out["zoom"] = int(zoom) if zoom == int(zoom) else round(zoom, 3)
    for key, lo, hi in (("width", 16, 8192), ("height", 16, 8192), ("quality", 1, 100), ("dpi", 1, 2400)):
        if raw.get(key) in (None, ""):
            continue
        try:
            val = int(raw[key])
        except (TypeError, ValueError):
            return None, f"{sid}: {key} must be an integer"
        if not lo <= val <= hi:
            return None, f"{sid}: {key} must be {lo}-{hi}"
        if val != defaults.get(key):
            out[key] = val
    return out, None


def save_snapshot_config(payload: dict) -> tuple[dict, int]:
    try:
        cfg = _read_snapshot_config()
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "error": f"{SNAPSHOT_CONFIG}: {exc}"}, 500
    defaults = {**SNAPSHOT_DEFAULTS, **cfg["defaults"]}
    raw = payload.get("snapshots")
    if not isinstance(raw, list):
        return {"ok": False, "error": "snapshots must be a list"}, 400
    snaps, ids, files = [], set(), set()
    for item in raw:
        snap, err = _clean_snapshot(item, defaults)
        if err:
            return {"ok": False, "error": err}, 400
        if snap["id"] in ids:
            return {"ok": False, "error": f"duplicate id {snap['id']!r}"}, 400
        if snap["file"].lower() in files:
            return {"ok": False, "error": f"duplicate file {snap['file']!r}"}, 400
        ids.add(snap["id"])
        files.add(snap["file"].lower())
        snaps.append(snap)
    cfg["snapshots"] = snaps
    SNAPSHOT_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    tmp = SNAPSHOT_CONFIG.with_suffix(".json.tmp")
    text = json.dumps(cfg, ensure_ascii=False, indent=2)
    # Keep "center": [lat, lon] on one line.
    text = re.sub(r'"center": \[\s*([^,\s]+),\s*([^\]\s]+)\s*\]', r'"center": [\1, \2]', text)
    tmp.write_text(text + "\n", encoding="utf-8")
    os.replace(tmp, SNAPSHOT_CONFIG)
    return snapshot_info()


def _follow_snapshots(proc: subprocess.Popen) -> None:
    assert proc.stdout is not None
    for raw in proc.stdout:
        line = raw.decode("utf-8", "replace").rstrip("\n")
        with _snap_lock:
            _snap_state["lines"].append(line)
            if len(_snap_state["lines"]) > 2000:
                del _snap_state["lines"][:-2000]
    code = proc.wait()
    with _snap_lock:
        _snap_state["running"] = False
        _snap_state["exit_code"] = code
        _snap_state["finished_at"] = time.time()


def start_snapshots(payload: dict) -> tuple[dict, int]:
    global _snap_proc
    source = str(payload.get("source") or "tiles")
    if source not in ("qgis", "tiles"):
        return {"ok": False, "error": "source must be qgis or tiles"}, 400
    ids = payload.get("ids") or []
    if not isinstance(ids, list) or not all(isinstance(i, str) and SNAPSHOT_ID_RE.match(i) for i in ids):
        return {"ok": False, "error": "ids must be a list of snapshot ids"}, 400
    cmd = [sys.executable, str(SNAPSHOT_SCRIPT), "--config", str(SNAPSHOT_CONFIG), "--source", source]
    if source == "tiles":
        cmd += ["--tiles", str(TILES_DIR)]
    if ids:
        cmd += ["--only", *ids]
    with _snap_lock:
        if _snap_state["running"]:
            return {"ok": False, "error": "Snapshots are already being rendered"}, 409
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(REPO_ROOT),
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
        except OSError as exc:
            return {"ok": False, "error": str(exc)}, 500
        _snap_proc = proc
        _snap_state.update(
            running=True,
            pid=proc.pid,
            exit_code=None,
            started_at=time.time(),
            finished_at=None,
            command=" ".join(cmd),
            ids=list(ids),
            lines=[],
        )
    threading.Thread(target=_follow_snapshots, args=(proc,), daemon=True).start()
    return {"ok": True, "pid": proc.pid}, 202


def stop_snapshots() -> tuple[dict, int]:
    with _snap_lock:
        if not _snap_state["running"] or _snap_proc is None:
            return {"ok": False, "error": "No snapshot render in progress"}, 409
        _snap_proc.terminate()
    return {"ok": True}, 200


def snapshot_status(since: int = 0) -> dict:
    with _snap_lock:
        lines = _snap_state["lines"]
        return {
            **{k: v for k, v in _snap_state.items() if k != "lines"},
            "next": len(lines),
            "lines": lines[max(0, since):],
        }


def resolve_snapshot_image(url_path: str) -> Path | None:
    """/snapshots/<file> → image file of a configured snapshot."""
    name = url_path[len("/snapshots/"):]
    if not SNAPSHOT_FILE_RE.match(name):
        return None
    try:
        path = snapshot_out_dir(_read_snapshot_config()) / name
    except (OSError, json.JSONDecodeError):
        return None
    return path if path.is_file() else None


def tile_content_type(path: Path) -> str:
    if path.suffix.lower() == ".webp":
        return "image/webp"
    return mimetypes.guess_type(str(path))[0] or "application/octet-stream"


class PreviewHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(TILES_DIR), **kwargs)

    def log_message(self, fmt: str, *args) -> None:
        # Quieter default: skip tile GETs noise somewhat by only logging API / errors
        path = args[0] if args else ""
        if isinstance(path, str) and ("/api/" in path or "preview" in path):
            super().log_message(fmt, *args)

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length else b"{}"
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def _client_is_local(self) -> bool:
        addr = self.client_address[0]
        return addr in ("127.0.0.1", "::1", "localhost")

    def _reject_nonlocal_fs(self) -> bool:
        if self._client_is_local():
            return False
        status, body, ctype = _json_bytes(
            {"ok": False, "error": "Filesystem API is only available from localhost"},
            403,
        )
        self._send(status, body, ctype)
        return True

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/api/pbfs":
            status, body, ctype = _json_bytes({"files": list_local_pbfs()})
            self._send(status, body, ctype)
            return
        if parsed.path == "/api/tiles/info":
            status, body, ctype = _json_bytes(tile_format_info())
            self._send(status, body, ctype)
            return
        if parsed.path == "/api/fs/browse":
            if self._reject_nonlocal_fs():
                return
            qs = parse_qs(parsed.query)
            raw_path = qs.get("path", [""])[0] or ""
            result, code = browse_fs(raw_path)
            status, body, ctype = _json_bytes(result, code)
            self._send(status, body, ctype)
            return
        if parsed.path == "/api/presets":
            result, code = presets_info()
            status, body, ctype = _json_bytes(result, code)
            self._send(status, body, ctype)
            return
        if parsed.path in ("/api/compare", "/api/compare/info"):
            status, body, ctype = _json_bytes(compare_info())
            self._send(status, body, ctype)
            return
        if parsed.path == "/api/run/status":
            qs = parsed.query
            since = 0
            for part in qs.split("&"):
                if part.startswith("since="):
                    try:
                        since = max(0, int(part.split("=", 1)[1]))
                    except ValueError:
                        since = 0
            status, body, ctype = _json_bytes(run_status(since))
            self._send(status, body, ctype)
            return
        if parsed.path == "/api/snapshots":
            result, code = snapshot_info()
            status, body, ctype = _json_bytes(result, code)
            self._send(status, body, ctype)
            return
        if parsed.path == "/api/snapshots/status":
            try:
                since = max(0, int(parse_qs(parsed.query).get("since", ["0"])[0]))
            except ValueError:
                since = 0
            status, body, ctype = _json_bytes(snapshot_status(since))
            self._send(status, body, ctype)
            return
        if parsed.path.startswith("/snapshots/"):
            image = resolve_snapshot_image(parsed.path)
            if image is None:
                self.send_error(404, "Snapshot image not found")
                return
            self._send(200, image.read_bytes(), tile_content_type(image))
            return
        if parsed.path.startswith("/compare/"):
            tile_path = resolve_compare_tile_path(parsed.path)
            if tile_path is not None:
                ctype = tile_content_type(tile_path)
                data = tile_path.read_bytes()
                self._send(200, data, ctype)
                return
            self.send_error(404, "Compare tile not found")
            return
        tile_path = resolve_tile_path(parsed.path)
        if tile_path is not None:
            ctype = tile_content_type(tile_path)
            data = tile_path.read_bytes()
            self._send(200, data, ctype)
            return
        if parsed.path in ("/", "/preview.html"):
            self._send(200, PREVIEW_HTML.read_bytes(), "text/html; charset=utf-8")
            return
        return super().do_GET()

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        try:
            payload = self._read_json()
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            status, body, ctype = _json_bytes({"ok": False, "error": str(exc)}, 400)
            self._send(status, body, ctype)
            return

        if parsed.path == "/api/run":
            zmin = payload.get("zmin")
            zmax = payload.get("zmax")
            if zmin is not None:
                try:
                    zmin = int(zmin)
                except (TypeError, ValueError):
                    status, body, ctype = _json_bytes(
                        {"ok": False, "error": "zmin must be an integer"}, 400
                    )
                    self._send(status, body, ctype)
                    return
            if zmax is not None:
                try:
                    zmax = int(zmax)
                except (TypeError, ValueError):
                    status, body, ctype = _json_bytes(
                        {"ok": False, "error": "zmax must be an integer"}, 400
                    )
                    self._send(status, body, ctype)
                    return
            tile_format = payload.get("format")
            if tile_format is not None:
                tile_format = str(tile_format).lower()
                if tile_format == "jpeg":
                    tile_format = "jpg"
                if tile_format == "tiff":
                    tile_format = "tif"
                if tile_format not in ("webp", "png", "jpg", "tif"):
                    status, body, ctype = _json_bytes(
                        {"ok": False, "error": "format must be webp, png, jpg or tif"}, 400
                    )
                    self._send(status, body, ctype)
                    return
            quality = payload.get("quality")
            if quality is not None:
                try:
                    quality = int(quality)
                except (TypeError, ValueError):
                    status, body, ctype = _json_bytes(
                        {"ok": False, "error": "quality must be an integer"}, 400
                    )
                    self._send(status, body, ctype)
                    return
                if quality < 0 or quality > 100:
                    status, body, ctype = _json_bytes(
                        {"ok": False, "error": "quality must be 0-100"}, 400
                    )
                    self._send(status, body, ctype)
                    return
            jobs = payload.get("jobs")
            if jobs is not None and jobs != "":
                if isinstance(jobs, str) and jobs.strip().lower() == "dynamic":
                    jobs = "dynamic"
                else:
                    try:
                        jobs = int(jobs)
                    except (TypeError, ValueError):
                        status, body, ctype = _json_bytes(
                            {"ok": False, "error": "jobs must be 'dynamic' or an integer >= 1"},
                            400,
                        )
                        self._send(status, body, ctype)
                        return
                    if jobs < 1:
                        status, body, ctype = _json_bytes(
                            {"ok": False, "error": "jobs must be 'dynamic' or >= 1"},
                            400,
                        )
                        self._send(status, body, ctype)
                        return
            else:
                jobs = None
            metatile = payload.get("metatile")
            if metatile is not None and str(metatile).strip() != "":
                metatile = re.sub(r"\s+", "", str(metatile))
                if not METATILE_RE.match(metatile):
                    status, body, ctype = _json_bytes(
                        {
                            "ok": False,
                            "error": "metatile must be N or N,Z:M (e.g. 8,18:16)",
                        },
                        400,
                    )
                    self._send(status, body, ctype)
                    return
            else:
                metatile = None
            image = payload.get("image")
            image_dpi = None
            image_name = None
            if isinstance(image, dict):
                try:
                    iw, ih = int(image.get("width")), int(image.get("height"))
                    image_dpi = float(image.get("dpi") or 300)
                except (TypeError, ValueError):
                    status, body, ctype = _json_bytes(
                        {"ok": False, "error": "image width/height/dpi must be numbers"}, 400
                    )
                    self._send(status, body, ctype)
                    return
                if iw < 1 or ih < 1 or not (10 <= image_dpi <= 2400):
                    status, body, ctype = _json_bytes(
                        {"ok": False, "error": "image size >= 1 px and dpi 10-2400 required"},
                        400,
                    )
                    self._send(status, body, ctype)
                    return
                image_name = str(image.get("name") or "").strip() or None
                image = f"{iw}x{ih}"
            else:
                image = None
            out = payload.get("out")
            if out is not None and str(out).strip() != "":
                # A custom output path writes outside render/tiles: local clients only.
                if self._reject_nonlocal_fs():
                    return
                out = str(out)
            else:
                out = None
            result, code = start_run(
                str(payload.get("data", "")),
                str(payload.get("bbox", "")),
                refresh=bool(payload.get("refresh", False)),
                skip_render=bool(payload.get("skip_render", False)),
                render_only=bool(payload.get("render_only", False)),
                zmin=zmin,
                zmax=zmax,
                tile_format=tile_format,
                quality=quality,
                jobs=jobs,
                metatile=metatile,
                inside=bool(payload.get("inside", False)),
                resume=bool(payload.get("resume", False)),
                out=out,
                image=image,
                image_dpi=image_dpi,
                image_name=image_name,
            )
            status, body, ctype = _json_bytes(result, code)
            self._send(status, body, ctype)
            return

        if parsed.path == "/api/run/stop":
            result, code = stop_run()
            status, body, ctype = _json_bytes(result, code)
            self._send(status, body, ctype)
            return

        if parsed.path in ("/api/snapshots", "/api/snapshots/render", "/api/snapshots/stop"):
            if self._reject_nonlocal_fs():
                return
            if parsed.path == "/api/snapshots":
                result, code = save_snapshot_config(payload)
            elif parsed.path == "/api/snapshots/render":
                result, code = start_snapshots(payload)
            else:
                result, code = stop_snapshots()
            status, body, ctype = _json_bytes(result, code)
            self._send(status, body, ctype)
            return

        if parsed.path == "/api/presets":
            if self._reject_nonlocal_fs():
                return
            result, code = save_presets(payload)
            status, body, ctype = _json_bytes(result, code)
            self._send(status, body, ctype)
            return

        if parsed.path == "/api/compare":
            if self._reject_nonlocal_fs():
                return
            result, code = set_compare_dir(payload.get("path"))
            status, body, ctype = _json_bytes(result, code)
            self._send(status, body, ctype)
            return

        if parsed.path == "/api/fs/pick":
            if self._reject_nonlocal_fs():
                return
            result, code = pick_directory(
                payload.get("start") or payload.get("path")
            )
            status, body, ctype = _json_bytes(result, code)
            self._send(status, body, ctype)
            return

        status, body, ctype = _json_bytes({"ok": False, "error": "Not found"}, 404)
        self._send(status, body, ctype)

    def end_headers(self) -> None:
        # Allow opening from another local origin if needed
        self.send_header("Access-Control-Allow-Origin", "*")
        super().end_headers()

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()


def main() -> None:
    mimetypes.add_type("application/json", ".json")
    if not TILES_DIR.is_dir():
        raise SystemExit(f"Tiles directory missing: {TILES_DIR}")
    if not PREVIEW_HTML.is_file():
        raise SystemExit(f"Preview page missing: {PREVIEW_HTML}")
    if not RUN_SCRIPT.is_file():
        raise SystemExit(f"run.sh missing: {RUN_SCRIPT}")

    reattach_run()
    server = ThreadingHTTPServer((HOST, PORT), PreviewHandler)
    print(f"Preview: http://{HOST}:{PORT}/preview.html")
    print(f"Tiles:   {TILES_DIR}")
    print(f"PBFs:    {OSM_DIR}")
    print(
        "API:     GET /api/pbfs  GET /api/fs/browse  POST /api/fs/pick  POST /api/compare  "
        "POST /api/run  GET /api/run/status  POST /api/run/stop  GET|POST /api/presets\n"
        "         GET|POST /api/snapshots  POST /api/snapshots/render  "
        "GET /api/snapshots/status  POST /api/snapshots/stop"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
        with _run_lock:
            if _run_state["running"]:
                print(
                    f"The pipeline keeps running (pid {_run_state['pid']}), log: "
                    f"{_run_state['log_file']}. Restart this server to follow it again."
                )
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
