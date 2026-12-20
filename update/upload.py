#!/usr/bin/env python3
"""
Upload rendered tiles to the tile server (FTPS, no SSH needed).

Two methods:
  tar  Tiles are packed into tar archives (WebP is already compressed, so no
       compression), uploaded as a few large files and unpacked on the server
       by a short-lived PHP script (random name and token, deleted right
       after). Much faster than thousands of single FTP transfers. Needs PHP
       with PharData on the web host.
  ftp  Every tile is stored on its own, over several parallel FTPS connections.
UPLOAD_MODE=auto (default) uses tar when the server passed the PHP check
(`check`, result cached in update/state/server.json), else ftp; a failed
archive falls back to ftp for its tiles.

Uploaded tiles are checked (counts and bytes reported by the unpack script,
plus HTTP HEAD of a sample against PUBLIC_BASE_URL) and only then deleted
locally. The upload directory therefore always holds exactly the tiles still
to upload. An optional --meta file (e.g. meta.json with the data date) is
uploaded last, only after all tiles went up.

Settings come from update/.env (see update/.env.example) or the environment.

With --keep (full re-render of an area) the local tiles stay where they are;
uploaded tiles are listed in a --progress file instead, so an interrupted
upload continues with the rest. A plain FTP fallback for more than
FTP_FALLBACK_MAX tiles is not tried (it would take days); the upload stops and
can be resumed.

Usage (from repository root):
  update/upload.py check                       # login, list remote dir, PHP check
  update/upload.py push --dir render/update_tiles [--meta FILE] [--report FILE] [--dry-run]
  update/upload.py push --dir render/tiles --keep --progress FILE [--meta FILE]
"""

from __future__ import annotations

import argparse
import ftplib
import io
import json
import os
import queue
import random
import secrets
import ssl
import stat
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = REPO_ROOT / "update" / ".env"
STATE_DIR = REPO_ROOT / "update" / "state"
SERVER_STATE = STATE_DIR / "server.json"

TILE_SUFFIXES = {".webp", ".png", ".jpg"}
ARCHIVE_MAX_FILES = 3000
ARCHIVE_MAX_BYTES = 64 * 1024 * 1024
HEAD_SAMPLE = 40
FTP_FALLBACK_MAX = 20000
TAR_ATTEMPTS = 3
USER_AGENT = "strassenraumkarte-update/1.0"

PHP_TEMPLATE = r"""<?php
// Straßenraumkarte update: unpacks one tile archive, then the uploader deletes
// this file again. Random file name + token, valid for one upload only.
header('Content-Type: application/json');
header('Cache-Control: no-store');
$token = '__TOKEN__';
if (!isset($_GET['t']) || !hash_equals($token, (string)$_GET['t'])) {
    http_response_code(403);
    echo '{"ok":false,"error":"forbidden"}';
    exit;
}
if (isset($_GET['check'])) {
    echo json_encode(['ok' => true, 'php' => PHP_VERSION,
        'phar' => class_exists('PharData'), 'zip' => class_exists('ZipArchive'),
        'max_execution_time' => ini_get('max_execution_time')]);
    exit;
}
@set_time_limit(300);
$dir = __DIR__;
$name = isset($_GET['a']) ? basename((string)$_GET['a']) : '';
$out = ['ok' => false, 'files' => 0, 'bytes' => 0];
try {
    if (!preg_match('/^_srk_[a-f0-9]{16}_[0-9]+(_[0-9]+)?\.tar$/', $name)) throw new Exception('bad archive name');
    $archive = $dir . '/' . $name;
    if (!is_file($archive)) throw new Exception('archive missing');
    $phar = new PharData($archive);
    $prefix = 'phar://' . $archive . '/';
    $names = [];
    foreach (new RecursiveIteratorIterator($phar) as $f) {
        $n = substr($f->getPathname(), strlen($prefix));
        if (!preg_match('#^[0-9]{1,2}/[0-9]{1,7}/[0-9]{1,7}\.(webp|png|jpg)$#', $n)) throw new Exception('bad entry ' . $n);
        $names[] = $n;
    }
    $phar->extractTo($dir, null, true);
    unset($phar);
    foreach ($names as $n) {
        $out['files']++;
        $out['bytes'] += filesize($dir . '/' . $n);
    }
    @unlink($archive);
    $out['ok'] = true;
} catch (Throwable $e) {
    $out['error'] = $e->getMessage();
}
echo json_encode($out);
"""


def log(level: str, msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  [{level}] {msg}", flush=True)


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------


def load_env(remote_dir: str | None = None, public_url: str | None = None) -> dict:
    cfg = {}
    if ENV_FILE.is_file():
        mode = ENV_FILE.stat().st_mode
        if mode & (stat.S_IRWXG | stat.S_IRWXO):
            log("WARN", f"{ENV_FILE} is readable by others; run: chmod 600 {ENV_FILE}")
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            cfg[key.strip()] = value
    for key in ("FTP_HOST", "FTP_PORT", "FTP_USER", "FTP_PASSWORD", "FTP_REMOTE_DIR", "PUBLIC_BASE_URL", "UPLOAD_MODE", "FTP_PARALLEL", "TAR_PARALLEL", "FTP_TLS_VERIFY"):
        if os.environ.get(key):
            cfg[key] = os.environ[key]
    # an update area may target its own directory on the same account
    if remote_dir:
        cfg["FTP_REMOTE_DIR"] = remote_dir
    if public_url:
        cfg["PUBLIC_BASE_URL"] = public_url
    missing = [k for k in ("FTP_HOST", "FTP_USER", "FTP_PASSWORD", "FTP_REMOTE_DIR", "PUBLIC_BASE_URL") if not cfg.get(k)]
    if missing:
        raise SystemExit(f"Missing settings: {', '.join(missing)} (update/.env, see update/.env.example)")
    cfg["FTP_REMOTE_DIR"] = "/" + cfg["FTP_REMOTE_DIR"].strip("/")
    cfg["PUBLIC_BASE_URL"] = cfg["PUBLIC_BASE_URL"].rstrip("/")
    cfg.setdefault("UPLOAD_MODE", "auto")
    cfg["FTP_PARALLEL"] = max(1, int(cfg.get("FTP_PARALLEL") or 6))
    return cfg


# --------------------------------------------------------------------------
# FTP helpers
# --------------------------------------------------------------------------


def ftp_connect(cfg: dict) -> ftplib.FTP_TLS:
    ctx = ssl.create_default_context()
    if cfg.get("FTP_TLS_VERIFY", "1") == "0":  # local tests with a self-signed certificate only
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    ftp = ftplib.FTP_TLS(context=ctx, timeout=60)
    ftp.connect(cfg["FTP_HOST"], int(cfg.get("FTP_PORT") or 21))
    ftp.login(cfg["FTP_USER"], cfg["FTP_PASSWORD"])
    ftp.prot_p()
    return ftp


class DirCache:
    """Creates remote directories once (MKD errors for existing ones are fine)."""

    def __init__(self) -> None:
        self.known: set[str] = set()
        self.lock = threading.Lock()

    def ensure(self, ftp: ftplib.FTP, path: str) -> None:
        parts = PurePosixPath(path).parts
        cur = ""
        for part in parts[1:]:
            cur = f"{cur}/{part}"
            with self.lock:
                if cur in self.known:
                    continue
            try:
                ftp.mkd(cur)
            except ftplib.error_perm as exc:
                if not str(exc).startswith("550") and not str(exc).startswith("521"):
                    raise
            with self.lock:
                self.known.add(cur)


def ftp_store(ftp: ftplib.FTP, local: Path, remote: str) -> None:
    with local.open("rb") as fh:
        ftp.storbinary(f"STOR {remote}", fh)


def http_get(url: str, timeout: float = 120) -> tuple[int, bytes, dict]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers or {})


def http_head_size(url: str) -> int | None:
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT, "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            size = resp.headers.get("Content-Length")
            return int(size) if size is not None else None
    except (urllib.error.URLError, ValueError, TimeoutError):
        return None


# --------------------------------------------------------------------------
# PHP unpack helper
# --------------------------------------------------------------------------


class PhpHelper:
    """Uploads the unpack script under a random name; remove() deletes it."""

    def __init__(self, cfg: dict, ftp: ftplib.FTP) -> None:
        self.cfg = cfg
        self.ftp = ftp
        self.token = secrets.token_hex(24)
        self.tag = secrets.token_hex(8)
        self.name = f"_srk_{self.tag}.php"
        self.remote = f"{cfg['FTP_REMOTE_DIR']}/{self.name}"
        self.url = f"{cfg['PUBLIC_BASE_URL']}/{self.name}"
        body = PHP_TEMPLATE.replace("__TOKEN__", self.token).encode("utf-8")
        ftp.storbinary(f"STOR {self.remote}", io.BytesIO(body))

    def call(self, **params) -> dict:
        query = "&".join([f"t={self.token}"] + [f"{k}={v}" for k, v in params.items()])
        status, body, _ = http_get(f"{self.url}?{query}")
        try:
            data = json.loads(body.decode("utf-8", "replace"))
        except json.JSONDecodeError:
            data = {"ok": False, "error": f"HTTP {status}, no JSON: {body[:120]!r}"}
        data["http_status"] = status
        return data

    def remove(self) -> None:
        try:
            self.ftp.delete(self.remote)
        except ftplib.all_errors as exc:  # noqa: PERF203
            log("WARN", f"Could not delete {self.remote}: {exc} — delete it by hand")


# --------------------------------------------------------------------------
# check
# --------------------------------------------------------------------------


def cmd_check(args) -> int:
    cfg = load_env(args.remote_dir, args.public_url)
    log("INFO", f"Connecting to {cfg['FTP_HOST']} as {cfg['FTP_USER']} (FTPS)...")
    ftp = ftp_connect(cfg)
    log("INFO", f"Logged in. Server: {ftp.getwelcome()[:80]}")
    log("INFO", f"Login directory: {ftp.pwd()}")
    try:
        entries = sorted(ftp.nlst(cfg["FTP_REMOTE_DIR"]))
        log("INFO", f"{cfg['FTP_REMOTE_DIR']}: {len(entries)} entries, e.g. {', '.join(PurePosixPath(e).name for e in entries[:12])}")
    except ftplib.error_perm as exc:
        log("ERROR", f"Cannot list {cfg['FTP_REMOTE_DIR']}: {exc}")
        ftp.quit()
        return 1

    result = {"checked": time.strftime("%Y-%m-%dT%H:%M:%S"), "php": False, "phar": False}
    if not args.no_php:
        log("INFO", "PHP check: uploading a temporary script...")
        php = PhpHelper(cfg, ftp)
        try:
            data = php.call(check=1)
        finally:
            php.remove()
        log("INFO", f"PHP check result: {data}")
        result["php"] = bool(data.get("ok"))
        result["phar"] = bool(data.get("phar"))
        result["php_version"] = data.get("php")
    ftp.quit()
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    SERVER_STATE.write_text(json.dumps(result, indent=2))
    method = "tar (pack + unpack on the server)" if result["php"] and result["phar"] else "ftp (single files, parallel)"
    log("INFO", f"Upload method with UPLOAD_MODE=auto: {method}")
    return 0


# --------------------------------------------------------------------------
# push
# --------------------------------------------------------------------------


def collect_tiles(root: Path) -> list[Path]:
    files = []
    for p in root.rglob("*"):
        if p.is_file() and p.suffix in TILE_SUFFIXES:
            rel = p.relative_to(root).parts
            if len(rel) == 3 and all(part.split(".")[0].isdigit() for part in rel):
                files.append(p)
    files.sort()
    return files


def batches(files: list[Path]) -> list[list[Path]]:
    out, cur, size = [], [], 0
    for f in files:
        n = f.stat().st_size
        if cur and (len(cur) >= ARCHIVE_MAX_FILES or size + n > ARCHIVE_MAX_BYTES):
            out.append(cur)
            cur, size = [], 0
        cur.append(f)
        size += n
    if cur:
        out.append(cur)
    return out


def _pack(root: Path, part: list[Path]) -> tuple[io.BytesIO, int]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for f in part:
            tar.add(f, arcname=f.relative_to(root).as_posix())
    return buf, sum(f.stat().st_size for f in part)


def push_tar(cfg: dict, root: Path, files: list[Path], on_done=None) -> tuple[list[Path], list[Path]]:
    """Returns (uploaded, failed). on_done(part) is called after every archive
    that was unpacked completely.

    The upload bandwidth is the limit, so the work is overlapped: one thread
    packs the next archives while TAR_PARALLEL connections (default 2) upload
    and have them unpacked. A broken connection is opened again; every retry
    uses a fresh archive name (a timed-out attempt may still finish on the
    server and must not touch the new one)."""
    parts = batches(files)
    n_parts = len(parts)
    workers = max(1, min(int(cfg.get("TAR_PARALLEL") or 2), n_parts))
    ftp0 = ftp_connect(cfg)
    php = PhpHelper(cfg, ftp0)
    packed: queue.Queue = queue.Queue(maxsize=workers + 1)
    lock = threading.Lock()
    uploaded: list[Path] = []
    failed: list[Path] = []
    total_bytes = sum(f.stat().st_size for f in files)
    state = {"done_bytes": 0, "done": 0, "stop": False}
    t_all = time.time()

    def producer() -> None:
        try:
            for i, part in enumerate(parts, 1):
                if state["stop"]:
                    break
                packed.put((i, part) + _pack(root, part))
        except OSError as exc:
            log("ERROR", f"Packing stopped: {exc}")
        finally:
            for _ in range(workers):
                packed.put(None)

    def worker() -> None:
        ftp = None
        while True:
            item = packed.get()
            if item is None:
                break
            i, part, buf, local_bytes = item
            t0 = time.time()
            data: dict = {}
            ok = False
            for attempt in range(1, TAR_ATTEMPTS + 1):
                name = f"_srk_{php.tag}_{i}_{attempt}.tar"
                try:
                    if ftp is None:
                        ftp = ftp_connect(cfg)
                    buf.seek(0)
                    ftp.storbinary(f"STOR {cfg['FTP_REMOTE_DIR']}/{name}", buf)
                    data = php.call(a=name)
                except (*ftplib.all_errors, OSError) as exc:
                    data = {"ok": False, "error": str(exc)}
                ok = bool(data.get("ok") and data.get("files") == len(part) and data.get("bytes") == local_bytes)
                if ok:
                    break
                try:
                    if ftp is not None:
                        ftp.delete(f"{cfg['FTP_REMOTE_DIR']}/{name}")
                except (*ftplib.all_errors, OSError):
                    pass
                if attempt == TAR_ATTEMPTS:
                    break
                log("WARN", f"Archive {i}/{n_parts}: {data.get('error') or data} — retrying ({attempt}/{TAR_ATTEMPTS - 1})")
                try:
                    if ftp is not None:
                        ftp.close()
                except (*ftplib.all_errors, OSError):
                    pass
                ftp = None
                time.sleep(5 * attempt)
            with lock:
                if ok:
                    uploaded.extend(part)
                    state["done_bytes"] += local_bytes
                    state["done"] += 1
                    if on_done:
                        on_done(part)
                    el = time.time() - t_all
                    eta = el / state["done_bytes"] * (total_bytes - state["done_bytes"])
                    log("INFO", f"Archive {i}/{n_parts}: {len(part)} tiles, {local_bytes / 1e6:.1f} MB uploaded and unpacked ({time.time() - t0:.1f} s)"
                        + (f"; {state['done_bytes'] / total_bytes:.0%}, {state['done_bytes'] / 1e6 / el:.1f} MB/s, about {eta / 60:.0f} min left" if n_parts > 4 else ""))
                else:
                    failed.extend(part)
                    log("WARN", f"Archive {i}/{n_parts} failed ({data})")
        if ftp is not None:
            try:
                ftp.quit()
            except (*ftplib.all_errors, OSError):
                pass

    try:
        # the helper's connection is idle until the end; close it meanwhile
        ftp0.quit()
    except (*ftplib.all_errors, OSError):
        pass
    threads = [threading.Thread(target=producer, daemon=True)] + [threading.Thread(target=worker, daemon=True) for _ in range(workers)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        state["stop"] = True
        try:
            php.ftp = ftp_connect(cfg)
            php.remove()
            php.ftp.quit()
        except (*ftplib.all_errors, OSError) as exc:
            log("WARN", f"Could not remove the unpack script {php.name}: {exc} — delete it by hand")
    # tiles of archives never packed or handled count as not uploaded
    handled = set(uploaded) | set(failed)
    failed.extend(f for f in files if f not in handled)
    return uploaded, failed


def push_ftp(cfg: dict, root: Path, files: list[Path]) -> tuple[list[Path], list[Path]]:
    q: queue.Queue = queue.Queue()
    for f in files:
        q.put(f)
    uploaded: list[Path] = []
    failed: list[Path] = []
    lock = threading.Lock()
    dirs = DirCache()
    done = [0]
    total = len(files)
    t0 = time.time()

    def worker() -> None:
        ftp = None
        while True:
            try:
                f = q.get_nowait()
            except queue.Empty:
                break
            rel = f.relative_to(root).as_posix()
            remote = f"{cfg['FTP_REMOTE_DIR']}/{rel}"
            ok = False
            for attempt in range(3):
                try:
                    if ftp is None:
                        ftp = ftp_connect(cfg)
                    dirs.ensure(ftp, str(PurePosixPath(remote).parent))
                    ftp_store(ftp, f, remote)
                    ok = True
                    break
                except ftplib.all_errors as exc:
                    log("WARN", f"{rel}: {exc} (attempt {attempt + 1}/3)")
                    try:
                        if ftp is not None:
                            ftp.close()
                    except ftplib.all_errors:
                        pass
                    ftp = None
                    time.sleep(2 * (attempt + 1))
            with lock:
                (uploaded if ok else failed).append(f)
                done[0] += 1
                if done[0] % 500 == 0 or done[0] == total:
                    rate = done[0] / max(0.1, time.time() - t0)
                    log("INFO", f"FTP: {done[0]}/{total} tiles ({rate:.0f}/s)")
        if ftp is not None:
            try:
                ftp.quit()
            except ftplib.all_errors:
                pass

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(min(cfg["FTP_PARALLEL"], max(1, total)))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return uploaded, failed


def verify_http(cfg: dict, root: Path, files: list[Path]) -> list[str]:
    """HEAD a sample of uploaded tiles; returns the mismatches."""
    sample = files if len(files) <= HEAD_SAMPLE else random.sample(files, HEAD_SAMPLE)
    bad = []
    for f in sample:
        rel = f.relative_to(root).as_posix()
        size = http_head_size(f"{cfg['PUBLIC_BASE_URL']}/{rel}")
        if size != f.stat().st_size:
            bad.append(f"{rel} (local {f.stat().st_size}, server {size})")
    return bad


def remove_local(root: Path, files: list[Path]) -> None:
    for f in files:
        try:
            f.unlink()
        except FileNotFoundError:
            pass
    for d in sorted({p.parent for p in files} | {p.parent.parent for p in files}, key=lambda p: len(p.parts), reverse=True):
        try:
            if d != root:
                d.rmdir()
        except OSError:
            pass


def cmd_push(args) -> int:
    cfg = load_env(args.remote_dir, args.public_url)
    root = Path(args.dir).resolve()
    files = collect_tiles(root) if root.is_dir() else []
    progress = Path(args.progress) if args.progress else None
    if progress and progress.is_file():
        already = set(progress.read_text(encoding="utf-8").split())
        before = len(files)
        files = [f for f in files if f.relative_to(root).as_posix() not in already]
        log("INFO", f"Resuming: {before - len(files)} tiles already uploaded ({progress.name})")
    total_bytes = sum(f.stat().st_size for f in files)
    log("INFO", f"{len(files)} tiles ({total_bytes / 1e6:.1f} MB) in {root} → {cfg['FTP_HOST']}:{cfg['FTP_REMOTE_DIR']}")
    report = {"started": time.strftime("%Y-%m-%dT%H:%M:%S"), "tiles": len(files), "bytes": total_bytes, "ok": False}

    mode = cfg["UPLOAD_MODE"]
    if mode == "auto":
        server = json.loads(SERVER_STATE.read_text()) if SERVER_STATE.is_file() else {}
        mode = "tar" if server.get("php") and server.get("phar") else "ftp"
        if not SERVER_STATE.is_file():
            log("INFO", "No server check yet (update/upload.py check): using plain FTP")
    report["mode"] = mode
    if args.dry_run:
        log("INFO", f"Dry run: would upload {len(files)} tiles by {mode}" + (f", then {args.meta}" if args.meta else ""))
        return 0

    t0 = time.time()
    uploaded: list[Path] = []
    failed: list[Path] = files
    try:
        if files or args.meta:
            # fail fast when the server is unreachable; create the target directory
            ftp = ftp_connect(cfg)
            DirCache().ensure(ftp, cfg["FTP_REMOTE_DIR"])
            ftp.quit()
        if files:
            if mode == "tar":
                on_done = None
                if progress:
                    progress.parent.mkdir(parents=True, exist_ok=True)

                    def on_done(part: list[Path]) -> None:
                        with progress.open("a", encoding="utf-8") as fh:
                            fh.write("".join(f.relative_to(root).as_posix() + "\n" for f in part))

                uploaded, failed = push_tar(cfg, root, files, on_done)
                if failed and len(failed) > FTP_FALLBACK_MAX:
                    log("ERROR", f"{len(failed)} tiles failed in archives; too many for plain FTP. "
                        + ("Run again to resume." if progress else "They stay in the upload directory."))
                elif failed:
                    more, failed = push_ftp(cfg, root, failed)
                    uploaded += more
            else:
                uploaded, failed = push_ftp(cfg, root, files)
        else:
            failed = []
    except (*ftplib.all_errors, OSError) as exc:
        log("ERROR", f"Upload aborted: {exc}. Tiles stay in {root}.")
        report.update(error=str(exc), seconds=round(time.time() - t0, 1))
        if args.report:
            Path(args.report).parent.mkdir(parents=True, exist_ok=True)
            Path(args.report).write_text(json.dumps(report, indent=2))
        return 1

    bad = verify_http(cfg, root, uploaded) if uploaded else []
    report.update(uploaded=len(uploaded), failed=len(failed), http_mismatch=bad, seconds=round(time.time() - t0, 1))
    if failed or bad:
        log("ERROR", f"Upload incomplete: {len(failed)} failed, {len(bad)} size mismatches: {bad[:5]}. Tiles stay in {root}.")
    else:
        if args.keep:
            log("INFO", f"Uploaded {len(uploaded)} tiles in {time.time() - t0:.0f} s (local tiles kept).")
        else:
            remove_local(root, uploaded)
            log("INFO", f"Uploaded {len(uploaded)} tiles in {time.time() - t0:.0f} s; removed them locally.")
        if args.meta:
            ftp = ftp_connect(cfg)
            try:
                ftp_store(ftp, Path(args.meta), f"{cfg['FTP_REMOTE_DIR']}/{Path(args.meta).name}")
            finally:
                ftp.quit()
            log("INFO", f"Uploaded {Path(args.meta).name}")
            report["meta"] = Path(args.meta).name
        report["ok"] = True
        if progress:
            progress.unlink(missing_ok=True)  # complete: a later push starts afresh

    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="Test login, list the remote directory, check PHP for tar uploads")
    c.add_argument("--no-php", action="store_true", help="Skip the PHP check (uploads nothing)")
    u = sub.add_parser("push", help="Upload all tiles in --dir, then --meta")
    u.add_argument("--dir", required=True, help="Directory with {z}/{x}/{y} tiles")
    u.add_argument("--meta", help="File uploaded into the remote directory after all tiles")
    u.add_argument("--report", help="Write a JSON summary here")
    u.add_argument("--dry-run", action="store_true")
    u.add_argument("--keep", action="store_true", help="Do not delete uploaded tiles locally (full re-render)")
    u.add_argument("--progress", help="List of uploaded tiles: skipped when resuming, appended per archive")
    for sp in (c, u):
        sp.add_argument("--remote-dir", help="Override FTP_REMOTE_DIR (per update area)")
        sp.add_argument("--public-url", help="Override PUBLIC_BASE_URL (per update area)")
    args = p.parse_args(argv)
    return {"check": cmd_check, "push": cmd_push}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
