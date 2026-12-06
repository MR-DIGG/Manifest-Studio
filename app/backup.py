"""Automatic folder backups, including phones and recorders (MTP devices).

A *backup* copies everything from a source folder into a local backup folder.
It never changes or deletes anything in the source, and it never deletes
anything in the backup folder either:

* new files are copied in;
* a file that changed on the source is copied again, and the copy it replaces
  is kept in ``_older versions\\<date time>\\...`` inside the backup folder;
* a file that disappears from the source stays in the backup.

Sources come in two kinds:

* a normal folder with a drive letter (``D:\\Recordings``) or a network path
  (``\\\\server\\share``): read with ordinary Python file calls;
* a *shell* path such as ``This PC\\TP-7 MTP Device\\TP-7 MTP Device``.  Media
  devices that connect over MTP have no drive letter, so normal file calls
  cannot see them.  Windows Explorer can, through the Shell (the
  ``Shell.Application`` object).  We drive the Shell from Windows PowerShell,
  which ships with every Windows 10/11 PC, so no extra library is needed.
  Files are copied with the Shell's own copy (``Folder.CopyHere``) into a
  private ``.incoming`` folder, checked, then moved into place.

Jobs live in ``data/backups.json``; each job keeps a list of what it already
copied in ``data/backups/<id>.json`` and a plain log in ``data/backups/<id>.log``.

:class:`BackupService` runs the jobs on a background thread: when the app
starts, when a device is plugged in (the tray tells it), on each job's
schedule, and when asked ("Back up now").
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import paths

IS_WINDOWS = sys.platform == "win32"
INCOMING = ".incoming"
OLDER = "_older versions"
EVERY_CHOICES = [(30, "Every 30 minutes"), (60, "Every hour"), (180, "Every 3 hours"),
                 (720, "Every 12 hours"), (1440, "Once a day")]
ABSENT_RECHECK_S = 10 * 60   # look again for a missing device this often (besides plug-in events)
TICK_S = 30


class SourceMissing(Exception):
    """The source folder or device is not there right now (e.g. unplugged)."""


class BackupError(Exception):
    pass


# ---------------------------------------------------------------------------
# jobs
# ---------------------------------------------------------------------------
@dataclass
class BackupJob:
    name: str
    source: str
    dest: str
    every_minutes: int = 60
    enabled: bool = True
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    last_ok: str = ""        # when the last complete backup finished (ISO time)
    last_result: str = ""    # plain words for the window
    last_copied: int = 0

    @property
    def kind(self) -> str:
        return "shell" if is_shell_path(self.source) else "folder"


def is_shell_path(source: str) -> bool:
    """True for paths that only Windows Explorer understands (no drive letter)."""
    s = source.strip()
    if re.match(r"^[A-Za-z]:[\\/]", s) or s.startswith(("\\\\", "//")):
        return False
    if s.startswith("/"):  # a POSIX path (tests on Linux)
        return False
    return True


def default_dest(name: str) -> str:
    """Backups go next to the app, in ``Backups\\<name>``."""
    return str(paths.PROJECT_ROOT / "Backups" / safe_name(name))


def safe_name(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', " ", name).strip(" .")
    return cleaned or "Backup"


def name_from_source(source: str) -> str:
    parts = [p for p in re.split(r"[\\/]+", source.strip()) if p]
    if not parts:
        return "Backup"
    last = parts[-1]
    # "This PC\TP-7 MTP Device\TP-7 MTP Device" -> "TP-7"
    last = re.sub(r"\s*MTP Device\s*$", "", last, flags=re.I) or last
    return safe_name(last.rstrip(":"))


class BackupStore:
    """Reads and writes the list of backup jobs."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = Path(data_dir) if data_dir else paths.DATA_DIR
        self.path = self.data_dir / "backups.json"
        self.state_dir = self.data_dir / "backups"
        self._lock = threading.RLock()

    def load(self) -> list[BackupJob]:
        with self._lock:
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return []
            jobs = []
            known = set(BackupJob.__dataclass_fields__)
            for d in raw.get("jobs", []):
                try:
                    jobs.append(BackupJob(**{k: v for k, v in d.items() if k in known}))
                except TypeError:
                    continue
            return jobs

    def save(self, jobs: list[BackupJob]) -> None:
        with self._lock:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"jobs": [asdict(j) for j in jobs]}, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)

    def update(self, job_id: str, **changes) -> BackupJob | None:
        with self._lock:
            jobs = self.load()
            for j in jobs:
                if j.id == job_id:
                    for k, v in changes.items():
                        setattr(j, k, v)
                    self.save(jobs)
                    return j
            return None

    def add(self, job: BackupJob) -> BackupJob:
        with self._lock:
            jobs = self.load()
            jobs.append(job)
            self.save(jobs)
            return job

    def remove(self, job_id: str) -> None:
        """Forget a job.  The backed-up files are left exactly where they are."""
        with self._lock:
            self.save([j for j in self.load() if j.id != job_id])

    # per-job index of what was copied: rel -> {"size", "mod", "saved_as"}
    def index_path(self, job: BackupJob) -> Path:
        return self.state_dir / f"{job.id}.json"

    def load_index(self, job: BackupJob) -> dict[str, dict]:
        try:
            return json.loads(self.index_path(job).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save_index(self, job: BackupJob, index: dict[str, dict]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        p = self.index_path(job)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)

    def log(self, job: BackupJob, line: str) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            with open(self.state_dir / f"{job.id}.log", "a", encoding="utf-8") as fh:
                fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {line}\n")
        except OSError:
            pass


# ---------------------------------------------------------------------------
# reading sources
# ---------------------------------------------------------------------------
Listing = dict  # rel ("a/b.wav") -> (size, modified-text)


def list_folder_source(root: str) -> Listing:
    if not os.path.isdir(root):
        raise SourceMissing(root)
    out: Listing = {}
    base = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in (INCOMING,)]
        for fn in filenames:
            full = Path(dirpath) / fn
            try:
                st = full.stat()
            except OSError:
                continue
            rel = full.relative_to(base).as_posix()
            out[rel] = (st.st_size, f"{st.st_mtime:.0f}")
    return out


# The Shell helper.  Modes: check, children, list, copy.  Input is a JSON file;
# output is one JSON object per line.  Never moves or deletes anything on the
# source: it only ever calls CopyHere, into our own staging folder.
SHELL_SCRIPT = r"""
param([string]$Mode, [string]$InFile)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
$req = Get-Content -LiteralPath $InFile -Raw -Encoding UTF8 | ConvertFrom-Json
$shell = New-Object -ComObject Shell.Application

function Out-Json($o) { [Console]::Out.WriteLine(($o | ConvertTo-Json -Compress -Depth 4)); [Console]::Out.Flush() }

function Test-Dir($it) {
  if (-not $it.IsFolder) { return $false }
  if ($it.IsFileSystem) { try { return (Test-Path -LiteralPath $it.Path -PathType Container) } catch { return $true } }
  return $true
}

function Get-Name($it, [bool]$isDir) {
  $n = $null
  if (-not $isDir) { try { $n = $it.ExtendedProperty('System.FileName') } catch {} }
  if (-not $n) { $n = $it.Name }
  return [string]$n
}

function Resolve-Root([string]$path) {
  $p = $path.Trim().TrimEnd('\')
  if ($p -match '^[A-Za-z]:\\?$') { $p = $p.Substring(0,2) + '\' }
  if ($p -match '^[A-Za-z]:\\' -or $p.StartsWith('\\')) {
    if (-not (Test-Path -LiteralPath $p -PathType Container)) { return $null }
    return $shell.NameSpace($p)
  }
  $top = $shell.NameSpace(17)
  $parts = @($p -split '\\' | Where-Object { $_ -ne '' })
  if ($parts.Count -gt 0 -and (@('This PC', 'Computer', 'My Computer', $top.Title) -contains $parts[0])) {
    if ($parts.Count -gt 1) { $parts = @($parts[1..($parts.Count - 1)]) } else { $parts = @() }
  }
  $folder = $top
  foreach ($part in $parts) {
    $next = $null
    foreach ($it in $folder.Items()) {
      if ((Test-Dir $it) -and ($it.Name -ieq $part -or (Get-Name $it $false) -ieq $part)) { $next = $it.GetFolder; break }
    }
    if (-not $next) { return $null }
    $folder = $next
  }
  return $folder
}

function Get-Info($it) {
  $size = [int64]0
  try { $size = [int64]$it.Size } catch {}
  if ($size -le 0) { try { $s = $it.ExtendedProperty('System.Size'); if ($s) { $size = [int64]$s } } catch {} }
  $mod = ''
  try { $d = $it.ModifyDate; if ($d -and ([datetime]$d).Year -gt 1980) { $mod = ([datetime]$d).ToString('s') } } catch {}
  if (-not $mod) { try { $d = $it.ExtendedProperty('System.DateModified'); if ($d) { $mod = ([datetime]$d).ToString('s') } } catch {} }
  return @($size, $mod)
}

function Walk($folder, [string]$prefix) {
  foreach ($it in $folder.Items()) {
    $isDir = Test-Dir $it
    $name = Get-Name $it $isDir
    if ($prefix -eq '' -and $name -eq '.incoming') { continue }
    $rel = if ($prefix) { "$prefix/$name" } else { $name }
    if ($isDir) {
      $sub = $null; try { $sub = $it.GetFolder } catch {}
      if ($sub) { Walk $sub $rel }
    } else {
      $info = Get-Info $it
      Out-Json @{ rel = $rel; size = $info[0]; mod = $info[1] }
    }
  }
}

$root = Resolve-Root ([string]$req.root)
if (-not $root) { Out-Json @{ missing = $true }; exit 3 }

if ($Mode -eq 'check') { Out-Json @{ found = $true; title = [string]$root.Title }; exit 0 }

if ($Mode -eq 'children') {
  foreach ($it in $root.Items()) {
    if (Test-Dir $it) {
      $path = ''
      if ($it.IsFileSystem) { try { $path = [string]$it.Path } catch {} }
      Out-Json @{ name = [string]$it.Name; path = $path }
    }
  }
  exit 0
}

if ($Mode -eq 'list') { Walk $root ''; Out-Json @{ done = $true }; exit 0 }

if ($Mode -eq 'copy') {
  $folders = @{ '' = $root }
  $files = @{}
  function Get-Folder([string]$relDir) {
    if ($folders.ContainsKey($relDir)) { return $folders[$relDir] }
    $i = $relDir.LastIndexOf('/')
    $parentRel = if ($i -ge 0) { $relDir.Substring(0, $i) } else { '' }
    $name = $relDir.Substring($i + 1)
    $parent = Get-Folder $parentRel
    $found = $null
    if ($parent) {
      foreach ($it in $parent.Items()) {
        if ((Test-Dir $it) -and (Get-Name $it $true) -ieq $name) { $found = $it.GetFolder; break }
      }
    }
    $folders[$relDir] = $found
    return $found
  }
  function Get-File([string]$relDir, [string]$name) {
    if (-not $files.ContainsKey($relDir)) {
      $map = @{}
      $f = Get-Folder $relDir
      if ($f) { foreach ($it in $f.Items()) { if (-not (Test-Dir $it)) { $map[(Get-Name $it $false).ToLowerInvariant()] = $it } } }
      $files[$relDir] = $map
    }
    return $files[$relDir][$name.ToLowerInvariant()]
  }

  foreach ($job in $req.items) {
    try {
      $rel = [string]$job.rel
      $i = $rel.LastIndexOf('/')
      $dirRel = if ($i -ge 0) { $rel.Substring(0, $i) } else { '' }
      $item = Get-File $dirRel ($rel.Substring($i + 1))
      if (-not $item) { throw 'The file is no longer on the device.' }
      $stage = Join-Path ([string]$req.staging) ([string]$job.n)
      if (Test-Path -LiteralPath $stage) { Get-ChildItem -LiteralPath $stage -Force | Remove-Item -Force -Recurse }
      New-Item -ItemType Directory -Force -Path $stage | Out-Null
      $target = $shell.NameSpace($stage)
      # 4 no progress, 16 yes to all, 512 no "create folder?", 1024 no error popups
      $target.CopyHere($item, 4 + 16 + 512 + 1024)
      $expected = [int64]$job.size
      $lastSize = [int64]-1
      $lastChange = Get-Date
      while ($true) {
        Start-Sleep -Milliseconds 300
        $f = Get-ChildItem -LiteralPath $stage -File -Force | Select-Object -First 1
        if ($f) {
          $sz = [int64]$f.Length
          if ($sz -ne $lastSize) { $lastSize = $sz; $lastChange = Get-Date }
          $settled = ((Get-Date) - $lastChange).TotalSeconds -ge 1.5
          if (($expected -gt 0 -and $sz -eq $expected) -or ($expected -le 0 -and $settled)) {
            $free = $false
            try { $h = [System.IO.File]::Open($f.FullName, 'Open', 'Read', 'None'); $h.Close(); $free = $true } catch {}
            if ($free) { Out-Json @{ n = $job.n; ok = $true; file = $f.Name; size = $sz }; break }
          }
        }
        if (((Get-Date) - $lastChange).TotalSeconds -gt 180) { throw 'The copy stopped moving for 3 minutes.' }
      }
    } catch {
      Out-Json @{ n = $job.n; ok = $false; error = [string]$_.Exception.Message }
    }
  }
  Out-Json @{ done = $true }
  exit 0
}
"""


def _script_file() -> Path:
    folder = Path(tempfile.gettempdir()) / "ManifestStudio"
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / "shell-backup-helper.ps1"
    data = SHELL_SCRIPT.encode("utf-8-sig")  # BOM so Windows PowerShell 5.1 reads it as UTF-8
    try:
        if p.read_bytes() == data:
            return p
    except OSError:
        pass
    p.write_bytes(data)
    return p


def run_shell(mode: str, payload: dict, on_item: Callable[[dict], None] | None = None,
              stop: threading.Event | None = None) -> list[dict]:
    """Run the Shell helper; returns (or streams) its JSON lines.
    Raises SourceMissing when the device/folder is not there."""
    if not IS_WINDOWS:
        raise BackupError("Device backups only work on Windows.")
    script = _script_file()
    fd, infile = tempfile.mkstemp(prefix="ms-backup-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-ExecutionPolicy", "Bypass",
           "-File", str(script), "-Mode", mode, "-InFile", infile]
    out: list[dict] = []
    other: list[str] = []
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                encoding="utf-8", errors="replace",
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip().lstrip("\ufeff")
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                other.append(line)
                continue
            if not isinstance(obj, dict):
                continue
            if obj.get("missing"):
                proc.wait()
                raise SourceMissing(payload.get("root", ""))
            if on_item:
                on_item(obj)
            else:
                out.append(obj)
            if stop is not None and stop.is_set():
                proc.kill()
                break
        code = proc.wait()
    finally:
        try:
            os.remove(infile)
        except OSError:
            pass
    if code not in (0, None) and not out and other:
        raise BackupError(" ".join(other)[-400:])
    return out


def source_present(source: str) -> bool:
    if not is_shell_path(source):
        return os.path.isdir(source)
    try:
        run_shell("check", {"root": source})
        return True
    except SourceMissing:
        return False
    except (BackupError, OSError):
        return False


def shell_children(path: str) -> list[dict]:
    """Folders inside a shell path ("This PC" for the top).  [{name, path}]"""
    return run_shell("children", {"root": path})


def list_shell_source(source: str) -> Listing:
    out: Listing = {}
    done = False
    for obj in run_shell("list", {"root": source}):
        if obj.get("done"):
            done = True
        elif "rel" in obj:
            out[str(obj["rel"])] = (int(obj.get("size") or 0), str(obj.get("mod") or ""))
    if not done:
        raise BackupError("The device stopped answering while it was being read.")
    return out


# ---------------------------------------------------------------------------
# running a backup
# ---------------------------------------------------------------------------
@dataclass
class Result:
    copied: int = 0
    changed: int = 0
    failed: int = 0
    bytes: int = 0
    missing: bool = False
    errors: list[str] = field(default_factory=list)

    def words(self) -> str:
        if self.missing:
            return "Not connected, waiting for it"
        bits = []
        new = self.copied - self.changed
        if new:
            bits.append(f"{new} new file{'s' * (new != 1)}")
        if self.changed:
            bits.append(f"{self.changed} updated")
        if not bits and not self.failed:
            return "Up to date"
        text = "Saved " + " and ".join(bits) + f" ({human_size(self.bytes)})" if bits else ""
        if self.failed:
            text = (text + ". " if text else "") + f"{self.failed} file{'s' * (self.failed != 1)} could not be copied"
        return text


def human_size(n: int) -> str:
    size = float(n)
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "bytes" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} bytes"


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def run_job(job: BackupJob, store: BackupStore, progress: Callable[[str], None] | None = None,
            stop: threading.Event | None = None) -> Result:
    """Bring the backup folder up to date with the source.  Never deletes."""
    say = progress or (lambda _t: None)
    res = Result()
    dest = Path(job.dest)
    if job.kind == "folder":
        src = Path(job.source)
        if _inside(dest, src) or _inside(src, dest):
            raise BackupError("The backup folder can't be inside the folder it backs up (or the other way round).")
    say("Looking at the files…")
    try:
        listing = list_shell_source(job.source) if job.kind == "shell" else list_folder_source(job.source)
    except SourceMissing:
        res.missing = True
        return res

    dest.mkdir(parents=True, exist_ok=True)
    index = store.load_index(job)
    todo: list[tuple[str, int, str]] = []
    for rel, (size, mod) in sorted(listing.items()):
        known = index.get(rel)
        if known:
            saved = dest / known.get("saved_as", rel)
            if known.get("size") == size and known.get("mod") == mod and saved.exists():
                continue
        else:
            saved = dest / rel
            # already there from before (e.g. the list was lost): same size counts as saved
            if saved.exists() and size and saved.stat().st_size == size:
                index[rel] = {"size": size, "mod": mod, "saved_as": rel}
                continue
        todo.append((rel, size, mod))

    if not todo:
        store.save_index(job, index)
        return res
    need = sum(s for _r, s, _m in todo)
    try:
        free = shutil.disk_usage(dest).free
    except OSError:
        free = None
    if free is not None and need > free - 200 * 1024 * 1024:
        raise BackupError(f"Not enough free space: it needs {human_size(need)}, the disk has {human_size(free)}.")

    stamp = datetime.now().strftime("%Y-%m-%d %H%M%S")
    staging = dest / INCOMING
    staging.mkdir(parents=True, exist_ok=True)
    _hide(staging)

    def place(rel: str, size: int, mod: str, staged: Path) -> None:
        known = index.get(rel)
        if job.kind == "shell":  # keep the device's real file name (Explorer may hide extensions)
            folder = rel.rpartition("/")[0]
            saved_rel = f"{folder}/{staged.name}" if folder else staged.name
        else:
            saved_rel = rel
        final = dest / saved_rel
        changed = final.exists()
        if changed:  # keep the copy we are replacing
            keep = dest / OLDER / stamp / saved_rel
            keep.parent.mkdir(parents=True, exist_ok=True)
            os.replace(final, keep)
        final.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staged, final)
        index[rel] = {"size": size, "mod": mod, "saved_as": saved_rel}
        store.save_index(job, index)
        res.copied += 1
        res.changed += 1 if changed else 0
        res.bytes += size or final.stat().st_size

    try:
        if job.kind == "folder":
            for n, (rel, size, mod) in enumerate(todo, 1):
                if stop is not None and stop.is_set():
                    break
                say(f"Copying {n} of {len(todo)}: {rel}")
                staged = staging / f"{n}.part"
                try:
                    shutil.copy2(Path(job.source) / rel, staged)
                    place(rel, size, mod, staged)
                except OSError as exc:
                    res.failed += 1
                    res.errors.append(f"{rel}: {exc}")
        else:
            items = [{"n": n, "rel": rel, "size": size} for n, (rel, size, _m) in enumerate(todo, 1)]
            by_n = {n: (rel, size, mod) for n, (rel, size, mod) in enumerate(todo, 1)}
            say(f"Copying {len(todo)} file{'s' * (len(todo) != 1)}…")

            def got(obj: dict) -> None:
                n = obj.get("n")
                if n not in by_n:
                    return
                rel, size, mod = by_n[n]
                if obj.get("ok"):
                    staged = staging / str(n) / str(obj.get("file"))
                    try:
                        place(rel, size, mod, staged)
                        say(f"Copied {res.copied} of {len(todo)}: {rel}")
                    except OSError as exc:
                        res.failed += 1
                        res.errors.append(f"{rel}: {exc}")
                else:
                    res.failed += 1
                    res.errors.append(f"{rel}: {obj.get('error')}")

            run_shell("copy", {"root": job.source, "staging": str(staging), "items": items},
                      on_item=got, stop=stop)
            if res.copied + res.failed < len(todo) and not (stop is not None and stop.is_set()):
                left = len(todo) - res.copied - res.failed
                res.failed += left
                res.errors.append(f"{left} file(s) were not copied (the device may have been unplugged).")
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return res


def _hide(p: Path) -> None:
    if IS_WINDOWS:
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(str(p), 0x2)
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
# start with Windows (so backups keep running)
# ---------------------------------------------------------------------------
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "Manifest Studio"


def startup_command() -> str | None:
    if not (IS_WINDOWS and getattr(sys, "frozen", False)):
        return None
    return f'"{Path(sys.executable).resolve()}" --background'


def starts_with_windows() -> bool:
    if not IS_WINDOWS:
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_NAME)
        return True
    except OSError:
        return False


def set_start_with_windows(on: bool) -> bool:
    """Turn 'start in the tray when Windows starts' on or off.  True if it worked."""
    cmd = startup_command()
    if cmd is None:
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(k, RUN_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# the background runner
# ---------------------------------------------------------------------------
class BackupService:
    """Runs due backups on its own thread.

    ``poke()``          - something was plugged in or out: look again soon
    ``run_now(id=None)`` - back up now (one job, or all)
    ``status``          - {job id: plain words}, for the window
    ``on_done(job, result)`` is called on the service thread after each run.
    """

    def __init__(self, store: BackupStore | None = None,
                 on_done: Callable[[BackupJob, Result], None] | None = None) -> None:
        self.store = store or BackupStore()
        self.on_done = on_done
        self.status: dict[str, str] = {}
        self.running: str | None = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._forced: set[str] = set()
        self._next: dict[str, float] = {}
        self._present: dict[str, bool] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> "BackupService":
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="Backups", daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def poke(self, delay: float = 4.0) -> None:
        """A device came or went; check every job again shortly."""
        when = time.time() + delay
        with self._lock:
            for j in self.store.load():
                self._next[j.id] = min(self._next.get(j.id, when), when)
        self._wake.set()

    def run_now(self, job_id: str | None = None) -> None:
        with self._lock:
            ids = [job_id] if job_id else [j.id for j in self.store.load() if j.enabled]
            self._forced.update(ids)
        self._wake.set()

    # ----- thread ----------------------------------------------------------
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001 - never let the thread die
                self.status["_error"] = str(exc)
            self._wake.wait(TICK_S)
            self._wake.clear()

    def _tick(self) -> None:
        now = time.time()
        for job in self.store.load():
            if self._stop.is_set():
                return
            with self._lock:
                forced = job.id in self._forced
                self._forced.discard(job.id)
            if not job.enabled and not forced:
                self.status[job.id] = "Paused"
                continue
            if not forced and self._next.get(job.id, 0) > now:
                continue
            due = forced or _due(job, now)
            was_present = self._present.get(job.id)
            present = source_present(job.source)
            self._present[job.id] = present
            if not present:
                self.status[job.id] = "Not connected, waiting for it"
                self._next[job.id] = now + ABSENT_RECHECK_S
                continue
            if due or was_present is False:
                self._run(job)
            self._next[job.id] = _next_due(self.store, job.id, now)

    def _run(self, job: BackupJob) -> None:
        self.running = job.id
        self.store.log(job, f"Backup started: {job.source} -> {job.dest}")

        def progress(text: str) -> None:
            self.status[job.id] = text

        try:
            res = run_job(job, self.store, progress, self._stop)
        except (BackupError, OSError) as exc:
            res = Result(failed=1, errors=[str(exc)])
            words = f"Problem: {exc}"
        else:
            words = res.words()
        finally:
            self.running = None
        for e in res.errors[:50]:
            self.store.log(job, "  " + e)
        self.store.log(job, words)
        changes = {"last_result": words}
        if not res.missing and not res.failed:
            changes["last_ok"] = datetime.now().isoformat(timespec="seconds")
            changes["last_copied"] = res.copied
        self.store.update(job.id, **changes)
        self.status[job.id] = words
        if self.on_done:
            try:
                self.on_done(job, res)
            except Exception:  # noqa: BLE001
                pass


def _due(job: BackupJob, now: float) -> bool:
    if not job.last_ok:
        return True
    try:
        last = datetime.fromisoformat(job.last_ok).timestamp()
    except ValueError:
        return True
    return now - last >= job.every_minutes * 60


def _next_due(store: BackupStore, job_id: str, now: float) -> float:
    for j in store.load():
        if j.id == job_id:
            if not j.last_ok:
                return now + ABSENT_RECHECK_S  # last try failed: try again in a while
            try:
                return max(now + 60, datetime.fromisoformat(j.last_ok).timestamp() + j.every_minutes * 60)
            except ValueError:
                break
    return now + ABSENT_RECHECK_S
