# toexif — drop folder → EXIF-renamed media + metadata sidecar (macOS)

Watches `~/toexif/` for images and videos. For each file dropped in, reads
the creation date/time from its metadata, renames the file to
`yyyymmddhhmmss.ext`, moves it to `output/`, writes all extracted metadata
to `meta/` as JSON, and sends any leftover original to the Trash.

```
~/toexif/                        ← drop images or videos here
├── output/                      ← renamed, organised media lands here
│       20240715143052.jpg
│       20240715143052-2.jpg     ← collision suffix if same second
│       20231124201500.mov
└── meta/                        ← one JSON sidecar per file
        20240715143052.json
        20240715143052-2.json
        20231124201500.json
```

## Repository contents

- `toexif_watcher.py` — the watcher script (Python + watchdog + ExifTool)
- `README.md` — this file
- `LICENSE` — MIT

## How the date is chosen

ExifTool reads everything the file knows about itself, and the script
picks the **first hit** from this priority list:

1. `DateTimeOriginal` — when the photo was actually taken (gold standard)
2. `CreateDate` — camera-recorded creation
3. `CreationDate` — QuickTime / iPhone video
4. `MediaCreateDate`, `TrackCreateDate` — video container timestamps
5. `DateTimeDigitized` — scan time
6. `GPSDateTime` — GPS-tagged timestamp
7. `ModifyDate`, `FileModifyDate`, `FileCreateDate` — filesystem fallbacks

Each JSON sidecar records which tag was used (`ChosenDateSource`) so you
can audit decisions later.

## Supported file types

**Images:** jpg, jpeg, png, tif, tiff, bmp, heic, heif, webp, gif, and the
RAW formats cr2, cr3, nef, arw, raf, dng, orf, rw2, pef, srw.

**Videos:** mov, mp4, m4v, avi, mkv, 3gp, mts, m2ts, wmv, flv, webm.

Edit `IMAGE_EXTS` / `VIDEO_EXTS` at the top of the script to adjust.

## One-time setup

### 1. Install ExifTool
```bash
brew install exiftool
```

### 2. Create a Python venv and install dependencies
Same PEP 668 situation as the topdf script — Homebrew's Python won't let
`pip install` write into it without a venv:
```bash
python3 -m venv ~/.venvs/toexif
~/.venvs/toexif/bin/pip install --upgrade pip
~/.venvs/toexif/bin/pip install watchdog send2trash
```
(If you already made a venv for topdf and want to share it, just point
the script at that one instead — they don't conflict.)

### 3. Drop the script somewhere sensible
```bash
mkdir -p ~/bin
mv toexif_watcher.py ~/bin/
chmod +x ~/bin/toexif_watcher.py
```

## Run it

```bash
~/.venvs/toexif/bin/python ~/bin/toexif_watcher.py
```

You'll see:
```
10:31:30  INFO    Watching /Users/you/toexif
10:31:30  INFO      output → /Users/you/toexif/output
10:31:30  INFO      meta   → /Users/you/toexif/meta
10:31:30  INFO    Settle window: 1.0s. Ctrl-C to stop.
```

Drop a photo or video into `~/toexif/`. After 1 second of inactivity:
```
10:32:14  INFO    Batch of 1 file(s).
10:32:14  INFO    Processing IMG_4421.HEIC
10:32:14  INFO      Creation date: 2024-07-15 14:30:52  (source: ExifIFD:DateTimeOriginal)
10:32:14  INFO      Wrote metadata → 20240715143052.json
10:32:14  INFO      Moved file    → 20240715143052.HEIC
```

## Make it run at login (optional)

`~/Library/LaunchAgents/com.you.toexif.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
    <key>Label</key>            <string>com.you.toexif</string>
    <key>ProgramArguments</key> <array>
        <string>/Users/YOURNAME/.venvs/toexif/bin/python</string>
        <string>/Users/YOURNAME/bin/toexif_watcher.py</string>
    </array>
    <key>RunAtLoad</key>        <true/>
    <key>KeepAlive</key>        <true/>
    <key>StandardOutPath</key>  <string>/tmp/toexif.out.log</string>
    <key>StandardErrorPath</key><string>/tmp/toexif.err.log</string>
</dict></plist>
```

Then:
```bash
launchctl load ~/Library/LaunchAgents/com.you.toexif.plist
```

## Tuning knobs (top of the script)

| Variable          | What it does                                            |
|-------------------|---------------------------------------------------------|
| `WATCH_DIR`       | Where to watch. Defaults to `~/toexif`.                 |
| `SETTLE_SECONDS`  | How long to wait after the last drop before processing. |
| `IMAGE_EXTS`      | Image extensions to accept.                             |
| `VIDEO_EXTS`      | Video extensions to accept.                             |
| `DATE_TAG_PRIORITY` | Priority order for picking the creation date.         |

## Notes & caveats

- **Time zones** — the script strips timezone offsets and treats the
  date as wall-clock time (what your camera/phone showed when the shot
  was taken). For QuickTime videos, the `-api QuickTimeUTC=1` flag is
  applied so video timestamps are reported consistently rather than
  shifting based on the local TZ at processing time.
- **Sub-second precision** — discarded. Two photos in the same second
  get suffixed `-2`, `-3`, etc.
- **Burst photos** — handled via the collision suffix. Order within
  the burst follows alphabetical filename order, not capture order
  (since they're the same second anyway).
- **Recovering originals** — they go to macOS Trash (via the proper
  Finder API), so "Put Back" works and they hang around ~30 days.
- **Live Photos (.HEIC + .MOV pair)** — each file is processed
  independently. They'll get the same timestamp prefix; the `.MOV`
  will get a `-2` suffix if it's processed after the `.HEIC`. If you
  want them grouped, that's a follow-up feature.

## License

MIT — see [LICENSE](LICENSE).
