#!/usr/bin/env python3
"""
toexif_watcher.py — Watch ~/toexif/ for dropped images and videos, read
their creation date/time, rename to yyyymmddhhmmss, move to ./output/,
write all metadata as JSON to ./meta/, and send the original to Trash
(if it's still around after the move).

Requirements (install once — see SETUP.md):
    brew install exiftool
    python3 -m venv ~/.venvs/toexif
    ~/.venvs/toexif/bin/pip install watchdog send2trash
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from send2trash import send2trash
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
WATCH_DIR = Path.home() / "toexif"
OUTPUT_DIR = WATCH_DIR / "output"
META_DIR = WATCH_DIR / "meta"

# Wait this long after the last file-event before processing — gives the
# OS time to finish copying / writing large video files.
SETTLE_SECONDS = 1.0

# Extensions we'll handle. Anything else dropped in the folder is ignored.
IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".heic", ".heif",
    ".webp", ".gif", ".cr2", ".cr3", ".nef", ".arw", ".raf", ".dng",
    ".orf", ".rw2", ".pef", ".srw",
}
VIDEO_EXTS = {
    ".mov", ".mp4", ".m4v", ".avi", ".mkv", ".3gp", ".mts", ".m2ts",
    ".wmv", ".flv", ".webm",
}
MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS

# Ordered list of EXIF/metadata tags we'll consult, best → fallback.
# ExifTool returns these as strings like "2026:05:21 14:30:52" or with
# sub-second / timezone suffixes that we'll strip.
DATE_TAG_PRIORITY = [
    "DateTimeOriginal",      # when the photo was actually taken
    "CreateDate",            # camera-recorded creation
    "CreationDate",          # QuickTime / iPhone video
    "MediaCreateDate",       # video container
    "TrackCreateDate",       # video track
    "DateTimeDigitized",     # scan time
    "GPSDateTime",           # GPS-tagged timestamp
    "ModifyDate",            # last camera write
    "FileModifyDate",        # filesystem fallback
    "FileCreateDate",
]

# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("toexif")


def ensure_dirs() -> None:
    for d in (WATCH_DIR, OUTPUT_DIR, META_DIR):
        d.mkdir(parents=True, exist_ok=True)


def list_pending_media() -> list[Path]:
    """Top-level media files currently sitting in WATCH_DIR (sorted)."""
    return sorted(
        p
        for p in WATCH_DIR.iterdir()
        if p.is_file() and p.suffix.lower() in MEDIA_EXTS
    )


# ---------------------------------------------------------------------------
# ExifTool wrappers
# ---------------------------------------------------------------------------
def run_exiftool_json(path: Path) -> dict[str, Any]:
    """Return ALL metadata exiftool can extract, as a dict.

    Flags used:
      -j   JSON output
      -a   allow duplicate tags
      -G1  group names like 'EXIF:DateTimeOriginal' for clarity
      -s   short tag names (no description column)
      -api QuickTimeUTC=1   report QuickTime dates in UTC consistently
    """
    cmd = [
        "exiftool", "-j", "-a", "-G1", "-s",
        "-api", "QuickTimeUTC=1",
        str(path),
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    except FileNotFoundError:
        log.error("exiftool not found. Install with:  brew install exiftool")
        raise
    except subprocess.CalledProcessError as e:
        log.error("exiftool failed on %s: %s", path.name, e.stderr.strip())
        return {}

    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        log.warning("Could not parse exiftool JSON for %s", path.name)
        return {}

    # exiftool always returns a list of one dict for a single file.
    return data[0] if data else {}


# ---------------------------------------------------------------------------
# Date parsing
# ---------------------------------------------------------------------------
def _parse_exif_date(raw: str) -> datetime | None:
    """Parse one of exiftool's date strings into a datetime.

    Handles:
      '2026:05:21 14:30:52'
      '2026:05:21 14:30:52.123'
      '2026:05:21 14:30:52+02:00'
      '2026:05:21 14:30:52Z'
      '2026-05-21 14:30:52'
    """
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    # Drop sub-seconds: '...:52.123' → '...:52'
    if "." in s:
        head, _, tail = s.rpartition(".")
        # Only strip if the tail looks like milliseconds (digits, maybe + tz)
        if tail and tail[0].isdigit():
            # Re-attach any timezone marker that followed the ms.
            tz_start = next(
                (i for i, ch in enumerate(tail) if ch in "+-Z"), len(tail)
            )
            s = head + tail[tz_start:]
    # Strip timezone — we're storing as wall-clock time, which matches
    # how cameras/phones display "when the photo was taken".
    for sep in ("+", "-"):
        # Only strip TZ at the END (after the time component).
        idx = s.rfind(sep)
        if idx > 10 and s[idx:].count(":") <= 1:
            s = s[:idx]
            break
    s = s.rstrip("Z").strip()

    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S",
                "%Y:%m:%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def pick_creation_datetime(meta: dict[str, Any],
                           file_path: Path) -> tuple[datetime, str]:
    """Choose the best creation date from a metadata dict.

    Returns (datetime, source_tag). Falls back to filesystem mtime.
    """
    # exiftool returns keys like 'EXIF:DateTimeOriginal' or
    # 'QuickTime:CreateDate' — match on the tag suffix.
    for tag in DATE_TAG_PRIORITY:
        for full_key, val in meta.items():
            if full_key.split(":")[-1] == tag:
                dt = _parse_exif_date(str(val))
                if dt:
                    return dt, full_key

    # Fallback: filesystem modification time.
    mtime = datetime.fromtimestamp(file_path.stat().st_mtime)
    return mtime, "FileSystem:mtime"


# ---------------------------------------------------------------------------
# Renaming
# ---------------------------------------------------------------------------
def build_target_name(dt: datetime, suffix: str, output_dir: Path) -> Path:
    """yyyymmddhhmmss[.ext], with collision-safe '-N' suffix."""
    base = dt.strftime("%Y%m%d%H%M%S")
    candidate = output_dir / f"{base}{suffix.lower()}"
    n = 2
    while candidate.exists():
        candidate = output_dir / f"{base}-{n}{suffix.lower()}"
        n += 1
    return candidate


# ---------------------------------------------------------------------------
# Per-file pipeline
# ---------------------------------------------------------------------------
def process_one(src: Path) -> None:
    log.info("Processing %s", src.name)

    meta = run_exiftool_json(src)
    if not meta:
        log.warning("No metadata extracted from %s — using mtime.", src.name)

    dt, source_tag = pick_creation_datetime(meta, src)
    log.info("  Creation date: %s  (source: %s)",
             dt.strftime("%Y-%m-%d %H:%M:%S"), source_tag)

    target = build_target_name(dt, src.suffix, OUTPUT_DIR)
    meta_path = META_DIR / f"{target.stem}.json"

    # Augment the metadata blob with the bits we computed ourselves, so the
    # JSON file is self-describing.
    enriched = {
        "OriginalFilename": src.name,
        "RenamedTo": target.name,
        "ChosenCreationDateTime": dt.isoformat(),
        "ChosenDateSource": source_tag,
        "ProcessedAt": datetime.now().isoformat(timespec="seconds"),
        "Metadata": meta,
    }

    # Write the JSON sidecar FIRST. If anything below fails, we'd rather
    # leak a meta file than lose data — the source is still in place.
    meta_path.write_text(
        json.dumps(enriched, indent=2, ensure_ascii=False, default=str),
        encoding="utf-8",
    )
    log.info("  Wrote metadata → %s", meta_path.name)

    # Move (rename) the file into the output directory. shutil.move handles
    # cross-device moves; on the same volume it's just a rename.
    shutil.move(str(src), str(target))
    log.info("  Moved file    → %s", target.name)

    # "Trash the original file (if still existing)" — after a successful
    # move, the original path is gone, so this is a no-op on the happy path.
    # If something weird (a copy instead of a move, e.g. cross-volume race)
    # left a stub behind, we clean it up here.
    if src.exists():
        try:
            send2trash(str(src))
            log.info("  Trashed leftover original.")
        except OSError as e:
            log.warning("  Could not trash leftover %s: %s", src.name, e)


def process_batch() -> None:
    files = list_pending_media()
    if not files:
        return
    log.info("Batch of %d file(s).", len(files))
    for f in files:
        try:
            process_one(f)
        except Exception:
            log.exception("Failed on %s — leaving in place for retry.", f.name)


# ---------------------------------------------------------------------------
# File-system watcher with debounce
# ---------------------------------------------------------------------------
class DebouncedHandler(FileSystemEventHandler):
    def __init__(self) -> None:
        super().__init__()
        self._last_event = 0.0

    def on_any_event(self, event):
        if event.is_directory:
            return
        p = Path(event.src_path)
        # Ignore activity inside output/ and meta/
        if "output" in p.parts or "meta" in p.parts:
            return
        if p.suffix.lower() not in MEDIA_EXTS:
            return
        self._last_event = time.monotonic()

    def maybe_run(self) -> None:
        if self._last_event == 0.0:
            return
        if time.monotonic() - self._last_event >= SETTLE_SECONDS:
            self._last_event = 0.0
            process_batch()


def main() -> int:
    ensure_dirs()
    log.info("Watching %s", WATCH_DIR)
    log.info("  output → %s", OUTPUT_DIR)
    log.info("  meta   → %s", META_DIR)
    log.info("Settle window: %.1fs. Ctrl-C to stop.", SETTLE_SECONDS)

    if list_pending_media():
        log.info("Found pre-existing files — processing now.")
        process_batch()

    handler = DebouncedHandler()
    observer = Observer()
    observer.schedule(handler, str(WATCH_DIR), recursive=False)
    observer.start()
    try:
        while True:
            time.sleep(0.5)
            handler.maybe_run()
    except KeyboardInterrupt:
        log.info("Stopping…")
    finally:
        observer.stop()
        observer.join()
    return 0


if __name__ == "__main__":
    sys.exit(main())
