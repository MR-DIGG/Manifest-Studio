"""Scanner probe-cache behaviour.

The scanner skips ffprobe for an unchanged media file by reusing the prior
entry — but ONLY when that prior entry actually holds media data.  A prior
record with empty media fields (e.g. ffprobe was missing when it was first
scanned) must be re-probed so the gap gets filled.

Run from the project root with:  python tests/test_scan_cache.py
Uses a temporary directory and a stubbed probe; never touches real files.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import mediainfo, scanner  # noqa: E402
from app.models import FileEntry  # noqa: E402

_FAKE_META = {
    "resolution": "1920x1080", "codec": "h264", "fps": "23.98",
    "duration": "0:30:00", "video_bitrate": "4 Mbps", "container": "matroska",
}


def run() -> None:
    calls = {"n": 0}
    real_extract = mediainfo.extract

    def counting_extract(path, ext):
        calls["n"] += 1
        return dict(_FAKE_META)

    mediainfo.extract = counting_extract  # stub: no real ffprobe needed
    try:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            work.mkdir()
            (work / "episode.mp4").write_bytes(b"not really a video")

            # --- fresh scan: nothing cached -> one probe --------------------
            first = scanner.scan_directories([str(work)], recursive=True)
            assert len(first) == 1, first
            entry = first[0]
            assert calls["n"] == 1, calls
            assert entry.resolution == "1920x1080"
            assert entry.codec == "h264"
            print("✓ fresh scan probes the file")

            # --- re-scan with a populated prior -> reused, no new probe -----
            scanner.scan_directories([str(work)], recursive=True, previous=first)
            assert calls["n"] == 1, "populated cache entry should be reused"
            print("✓ unchanged file with media data is reused (no re-probe)")

            # --- re-scan with a BLANK prior (never probed) -> re-probe ------
            blank = FileEntry(
                id=entry.id, current_dir=entry.current_dir,
                current_name=entry.current_name, ext=entry.ext,
                size_bytes=entry.size_bytes, modified=entry.modified,
                resolution="", codec="",
                extra={"created": "2020-01-01 00:00:00", "attributes": "A"},
            )
            again = scanner.scan_directories(
                [str(work)], recursive=True, previous=[blank])
            assert calls["n"] == 2, "blank cache entry must trigger a re-probe"
            assert again[0].resolution == "1920x1080"
            assert again[0].codec == "h264"
            print("✓ unchanged file with no media data is re-probed")

            # --- a blank prior with read_media off stays blank --------------
            calls["n"] = 0
            off = scanner.scan_directories(
                [str(work)], recursive=True, read_media=False, previous=[blank])
            assert calls["n"] == 0, "read_media=False must never probe"
            assert off[0].resolution == ""
            print("✓ read_media=False still skips probing entirely")

        print("\nSCAN CACHE TESTS PASSED")
    finally:
        mediainfo.extract = real_extract


if __name__ == "__main__":
    run()
