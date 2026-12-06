"""Tests for automatic backups (app/backup.py).

Run from the project root with:  python tests/test_backup.py
Everything happens in a temporary folder.  On Windows it also runs the
Shell (MTP) copy path against a normal folder, which goes through the same
PowerShell + CopyHere code a TP-7 or phone uses.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import backup  # noqa: E402
from app.backup import BackupJob, BackupStore  # noqa: E402


def _write(p: Path, text: str, mtime: float | None = None) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    if mtime:
        os.utime(p, (mtime, mtime))
    return p


def _all_files(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
            for p in root.rglob("*") if p.is_file()}


def test_paths_and_names() -> None:
    assert backup.is_shell_path(r"This PC\TP-7 MTP Device\TP-7 MTP Device")
    assert not backup.is_shell_path(r"D:\Recordings")
    assert not backup.is_shell_path(r"\\server\share")
    assert not backup.is_shell_path("/tmp/x")
    assert backup.name_from_source(r"This PC\TP-7 MTP Device\TP-7 MTP Device") == "TP-7"
    assert backup.name_from_source(r"D:\Field Recordings") == "Field Recordings"
    assert backup.name_from_source("E:\\") == "E"
    print("✓ device paths are recognised and get a short name")


def _run(job: BackupJob, store: BackupStore) -> backup.Result:
    return backup.run_job(job, store)


def _folder_cycle(kind_source: str, src: Path, dest: Path, store: BackupStore) -> None:
    job = store.add(BackupJob(name="t", source=kind_source, dest=str(dest)))
    old = time.time() - 3600
    _write(src / "a.wav", "one", old)
    _write(src / "sub" / "deep" / "b.wav", "two", old)

    r = _run(job, store)
    assert (r.copied, r.failed) == (2, 0), (r.copied, r.failed, r.errors)
    assert _all_files(dest) == {"a.wav": "one", "sub/deep/b.wav": "two"}, _all_files(dest)

    r = _run(job, store)
    assert (r.copied, r.failed) == (0, 0) and r.words() == "Up to date"

    # a new file, a changed file, and a deleted file on the source
    _write(src / "c.wav", "three")
    _write(src / "a.wav", "one, longer now")
    (src / "sub" / "deep" / "b.wav").unlink()
    r = _run(job, store)
    assert (r.copied, r.changed, r.failed) == (2, 1, 0), (r.copied, r.changed, r.errors)
    files = _all_files(dest)
    assert files["a.wav"] == "one, longer now"
    assert files["c.wav"] == "three"
    assert files["sub/deep/b.wav"] == "two", "a file gone from the source stays in the backup"
    olds = [k for k in files if k.startswith(backup.OLDER + "/")]
    assert len(olds) == 1 and olds[0].endswith("/a.wav") and files[olds[0]] == "one", olds
    assert not (dest / backup.INCOMING).exists()

    # someone deletes a file from the backup folder: it comes back
    (dest / "c.wav").unlink()
    r = _run(job, store)
    assert r.copied == 1 and (dest / "c.wav").read_text(encoding="utf-8") == "three"

    # the source was never touched
    assert _all_files(src) == {"a.wav": "one, longer now", "c.wav": "three"}


def test_folder_backup() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        store = BackupStore(t / "data")
        _folder_cycle(str(t / "src"), t / "src", t / "dest", store)
        assert store.load()[0].name == "t"
    print("✓ folder backup copies new and changed files, keeps old versions, deletes nothing")


def test_missing_source_and_bad_dest() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        store = BackupStore(t / "data")
        job = store.add(BackupJob(name="gone", source=str(t / "nope"), dest=str(t / "dest")))
        r = _run(job, store)
        assert r.missing and r.words().startswith("Not connected")
        (t / "src").mkdir()
        inside = store.add(BackupJob(name="loop", source=str(t / "src"), dest=str(t / "src" / "bk")))
        try:
            _run(inside, store)
        except backup.BackupError:
            pass
        else:
            raise AssertionError("a backup folder inside its own source must be refused")
    print("✓ an unplugged source waits; a backup inside its own source is refused")


def test_store_and_service() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        store = BackupStore(t / "data")
        _write(t / "src" / "x.txt", "x")
        job = store.add(BackupJob(name="svc", source=str(t / "src"), dest=str(t / "dest")))
        done = []
        svc = backup.BackupService(store, on_done=lambda j, r: done.append(r)).start()
        deadline = time.time() + 15
        while not done and time.time() < deadline:
            time.sleep(0.1)
        assert done and done[0].copied == 1, done
        j = store.load()[0]
        assert j.last_ok and j.last_result.startswith("Saved 1 new file")
        # not due again for an hour: a poke does not copy again
        svc.poke(0)
        time.sleep(1.5)
        assert len(done) == 1
        # "Back up now" runs it even though it isn't due
        svc.run_now(job.id)
        deadline = time.time() + 10
        while len(done) < 2 and time.time() < deadline:
            time.sleep(0.1)
        assert len(done) == 2 and done[1].words() == "Up to date"
        svc.stop()
        store.remove(job.id)
        assert store.load() == [] and (t / "dest" / "x.txt").exists(), "removing a job keeps its files"
    print("✓ the background runner backs up at start, on request, and not before it's due")


def test_shell_copy_on_windows() -> None:
    if not backup.IS_WINDOWS:
        print("- Shell (MTP) copy check skipped (not Windows)")
        return
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        store = BackupStore(t / "data")
        src = t / "src"
        src.mkdir()
        # a "This PC\..." style path must at least resolve "This PC" itself
        kids = backup.shell_children("This PC")
        assert kids, "This PC shows nothing through the Shell"
        assert not backup.source_present(r"This PC\No Such Device 123\Storage")
        # force the Shell route on a normal folder: same code a TP-7 uses
        orig = backup.is_shell_path
        backup.is_shell_path = lambda s: True
        try:
            job = BackupJob(name="shell", source=str(src), dest=str(t / "dest"))
            assert job.kind == "shell"
            _write(src / "big.bin", "z" * 3_000_000)
            r = _run(job, store)
            assert (r.copied, r.failed) == (1, 0), r.errors
            (src / "big.bin").unlink()
            _folder_cycle(str(src), src, t / "dest2", store)
        finally:
            backup.is_shell_path = orig
    print("✓ Shell (MTP) copy works through PowerShell")


if __name__ == "__main__":
    test_paths_and_names()
    test_folder_backup()
    test_missing_source_and_bad_dest()
    test_store_and_service()
    test_shell_copy_on_windows()
    print("All backup tests passed.")
