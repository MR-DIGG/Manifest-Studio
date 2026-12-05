"""Tests for the Truly connection (app/truly.py).

Run from the project root with:  python tests/test_truly.py
Everything happens in a temporary folder; no real files are touched.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import projects, truly  # noqa: E402
from app.truly import ActionError, Actions  # noqa: E402


def _touch(p: Path, text: str = "x") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _setup(tmp: str):
    root = Path(tmp)
    for n in ["a.mp4", "b.mp4", "c.mov", "notes.txt"]:
        _touch(root / "media" / n, n)
    _touch(root / "media" / "sub" / "d.mp4", "dddd")
    acts = Actions(root / "projects", root / "undo.json")
    return root, acts


def _ok(acts, _cmd, **args):
    summary, output = acts.run(_cmd, args)
    return summary, output


def _fails(acts, _cmd, **args) -> str:
    try:
        acts.run(_cmd, args)
    except ActionError as exc:
        return str(exc)
    raise AssertionError(f"{_cmd} should have failed")


def test_toml_matches_commands() -> None:
    text = truly.render_connection("s" * 40, r"C:\x\ManifestStudio.exe")
    data = tomllib.loads(text)
    names = [a["name"] for a in data["actions"]]
    assert len(names) == 29 and len(set(names)) == 29
    assert sorted(names) == Actions(tempfile.mkdtemp()).names
    assert data["reach"]["url"] == f"http://127.0.0.1:{truly.PORT}"
    assert data["reach"]["start"] == "C:/x/ManifestStudio.exe"
    assert data["id"] == truly.CONNECTION_ID and data["secret"] == "s" * 40
    for a in data["actions"]:
        assert a["timeout_s"] <= 30
        assert (a["effect"] == "look") == (a["name"] in truly.LOOKS)
    print("✓ connection file lists exactly the 29 commands the app has")


def test_create_add_describe_search() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root, acts = _setup(tmp)
        _ok(acts, "create_project", name="Wedding Film 2026", color="green", note="Summer shoot")
        _ok(acts, "create_project", name="Ceremony", inside="wedding")
        s, _ = _ok(acts, "add_folder", project="Wedding Film 2026", folder=str(root / "media"),
                   include_subfolders=True, only="*.mp4, mov", group="Footage")
        assert "Linked 4 files" in s, s
        s, _ = _ok(acts, "add_files", project="Ceremony", files=str(root / "media" / "notes.txt"))
        assert "Linked 1 file" in s
        s, out = _ok(acts, "describe_project", project="Wedding Film 2026")
        assert "Summer shoot" in out and "Footage (4)" in out and "Ceremony" in out
        s, out = _ok(acts, "list_projects")
        assert "    - Ceremony" in out and "#3fb950" in out
        s, out = _ok(acts, "list_project_files", project="wedding film 2026 / ceremony")
        assert "notes.txt" in out
        s, out = _ok(acts, "list_project_files", project="Wedding Film 2026", include_subprojects=True)
        assert "5 files" in s
        s, out = _ok(acts, "search_projects", query="summer")
        assert "1 project" in s
        s, _ = _ok(acts, "find_projects_with_file", file=str(root / "media" / "a.mp4"))
        assert "1 project" in s
        _ok(acts, "create_project", name="Wedding Photos")
        msg = _fails(acts, "describe_project", project="wedding")
        assert "More than one" in msg and "Wedding Photos" in msg
        assert "No project" in _fails(acts, "describe_project", project="zzz")
        print("✓ projects are made, filled, described and found by name or path")


def test_changes_and_undo() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root, acts = _setup(tmp)
        _ok(acts, "create_project", name="Film")
        _ok(acts, "add_files", project="Film", files="\n".join(str(root / "media" / n) for n in ["a.mp4", "b.mp4"]))
        _ok(acts, "tag_files", project="Film", files="a.mp4", tag="status", value="final")
        _ok(acts, "move_to_group", project="Film", files="a.mp4\nb.mp4", group="Cuts")
        _ok(acts, "rename_group", project="Film", group="cuts", new_name="Edits")
        _ok(acts, "set_file_note", project="Film", file="b.mp4", note="too dark")
        _ok(acts, "rename_project", project="Film", new_name="Feature")
        p = acts.store.projects[0]
        assert p.name == "Feature" and p.links[0].tags == {"status": "final"}
        assert p.links[0].group == "Edits" and p.links[1].note == "too dark"
        s, out = _ok(acts, "undo_last", steps=2)
        assert "Undid 2" in s
        p = acts.store.projects[0]
        assert p.name == "Film" and p.links[1].note == "" and p.links[0].group == "Edits"
        _ok(acts, "untag_files", project="Film", files="a.mp4", tag="STATUS")
        assert acts.store.projects[0].links[0].tags == {}
        _ok(acts, "delete_group", project="Film", group="Edits")
        assert acts.store.projects[0].links[0].group == ""
        _ok(acts, "remove_files", project="Film", files="b.mp4")
        assert len(acts.store.projects[0].links) == 1
        _ok(acts, "undo_last")
        assert len(acts.store.projects[0].links) == 2
        assert os.path.isfile(root / "media" / "b.mp4")
        # create can be undone too
        _ok(acts, "create_project", name="Scratch")
        _ok(acts, "undo_last")
        assert [p.name for p in acts.store.projects] == ["Film"]
        steps = json.loads((root / "undo.json").read_text())
        assert len(steps) <= truly.UNDO_KEEP
        print("✓ changes work, and undo_last reverses them newest first")


def test_bin_and_move() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root, acts = _setup(tmp)
        _ok(acts, "create_project", name="Top")
        _ok(acts, "create_project", name="Mid", inside="Top")
        _ok(acts, "create_project", name="Leaf", inside="Mid")
        assert "inside itself" in _fails(acts, "move_project", project="Top", into="Leaf")
        _ok(acts, "move_project", project="Leaf", into="")
        assert acts.store.get(acts._project("Leaf").id).parent_id == ""
        _ok(acts, "move_project", project="Leaf", into="Mid")
        s, _ = _ok(acts, "delete_project", project="Mid")
        assert "moved up" in s
        assert acts._project("Leaf").parent_id == acts._project("Top").id
        s, out = _ok(acts, "list_projects", include_deleted=True)
        assert "In the bin (1)" in out and "Mid" in out
        s, _ = _ok(acts, "restore_project", project="mid")
        assert "inside Top" in s
        _ok(acts, "delete_project", project="Top", include_subprojects=True)
        assert acts.store.projects == []
        assert len(acts.store.binned()) == 3
        _ok(acts, "undo_last")
        assert len(acts.store.projects) == 3 and not acts.store.binned()
        print("✓ deleted projects go to the bin and come back; loops are refused")


def test_links_between_projects_and_repair() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root, acts = _setup(tmp)
        _ok(acts, "create_project", name="A")
        _ok(acts, "create_project", name="B")
        _ok(acts, "add_folder", project="A", folder=str(root / "media"))
        _ok(acts, "move_links", from_project="A", to_project="B", files="notes.txt", group="Docs")
        assert len(acts._project("A").links) == 3 and acts._project("B").links[0].group == "Docs"
        # a move Truly made herself
        new = root / "media" / "renamed.mp4"
        os.replace(root / "media" / "a.mp4", new)
        s, _ = _ok(acts, "file_moved", old_path=str(root / "media" / "a.mp4"), new_path=str(new))
        assert "1 project" in s
        # a move nobody told us about
        (root / "elsewhere").mkdir()
        os.replace(root / "media" / "b.mp4", root / "elsewhere" / "b2.mp4")
        s, out = _ok(acts, "find_missing_files", project="A", search_in=str(root / "elsewhere"))
        assert "1 file missing" in s and "Nothing was changed" in s
        s, out = _ok(acts, "repair_project", project="A", search_in=str(root / "elsewhere"))
        assert "Relinked 1 file" in s, s
        # changed file
        (root / "media" / "c.mov").write_text("longer now", encoding="utf-8")
        os.utime(root / "media" / "c.mov", (1, 1))
        s, _ = _ok(acts, "accept_changes", project="A")
        assert "1 changed file" in s
        # relink by hand, then drop the missing
        os.remove(root / "media" / "renamed.mp4")
        _ok(acts, "relink_file", project="A", file="renamed.mp4", new_path=str(root / "media" / "notes.txt"))
        os.remove(root / "media" / "c.mov")
        s, _ = _ok(acts, "remove_files", project="A", files="missing")
        assert "1 file" in s
        print("✓ links move between projects, follow moved files and are repaired")


def test_repair_only_sure_matches() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        f = _touch(root / "one" / "clip.mp4", "same")
        p = projects.Project("P")
        p.add(f)
        p.links[0].identity = ""  # as if on a drive with no file ids
        f.unlink()
        _touch(root / "x" / "clip.mp4", "same")
        _touch(root / "y" / "clip.mp4", "same")
        res = projects.search_moved(p.links, [str(root)])
        assert not res.found and len(res.unsure[0]) == 2
        fixed, left = projects.repair_project(p, roots=[str(root)])
        assert (fixed, left) == (0, 1)
        res = projects.search_moved(p.links, [str(root)], time_limit=0.0000001)
        assert res.timed_out or res.unsure  # tiny limit stops the walk
        print("✓ repair relinks a name + size match only when exactly one file fits")


def test_missing_notice() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root, acts = _setup(tmp)
        _ok(acts, "create_project", name="Film")
        _ok(acts, "add_folder", project="Film", folder=str(root / "media"))
        sent = []
        notify = lambda name, msg: sent.append((name, msg)) or True  # noqa: E731
        watch = root / "watch.json"
        truly.check_for_missing(root / "projects", watch, notify)
        assert not sent  # first look just remembers
        os.remove(root / "media" / "a.mp4")
        truly.check_for_missing(root / "projects", watch, notify)
        assert len(sent) == 1 and sent[0][0] == "files_went_missing" and "a.mp4" in sent[0][1]
        os.remove(root / "media" / "b.mp4")
        truly.check_for_missing(root / "projects", watch, notify)
        assert len(sent) == 1  # once a day per project
        print("✓ files_went_missing is sent once per project per day")


def test_listener_over_http() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root, acts = _setup(tmp)
        changed = []
        lis = truly.Listener(on_changed=lambda: changed.append(1), port=0, secret="k" * 32, actions=acts)
        lis.start()
        port = lis.server.server_address[1]

        def call(path, body=None, secret="k" * 32):
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={"X-Truly-Secret": secret, "Content-Type": "application/json"},
                                         method="GET" if body is None else "POST")
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        try:
            assert call("/truly/v1/health") == (200, {"ok": True, "app": "Manifest Studio", "version": truly.VERSION})
            code, r = call("/truly/v1/actions/create_project", {"truly_connection": 1, "request_id": "r1",
                                                               "action": "create_project", "args": {"name": "Hi"}})
            assert code == 200 and r["ok"] and "Made the project Hi" in r["summary"] and changed
            code, r = call("/truly/v1/actions/list_projects", {"args": {}}, secret="wrong" * 8)
            assert code == 403
            code, r = call("/truly/v1/actions/nope", {"args": {}})
            assert code == 404
            code, r = call("/truly/v1/actions/describe_project", {"args": {"project": "zzz"}})
            assert code == 200 and r["ok"] is False and "No project" in r["error"]
            code, r = call("/truly/v1/quit", {})
            assert r["ok"] is False  # the default refuses: no window to close
        finally:
            lis.stop()
        print("✓ the listener checks the secret and answers in Truly's format")


if __name__ == "__main__":
    test_toml_matches_commands()
    test_create_add_describe_search()
    test_changes_and_undo()
    test_bin_and_move()
    test_links_between_projects_and_repair()
    test_repair_only_sure_matches()
    test_missing_notice()
    test_listener_over_http()
    print("All Truly tests passed.")
