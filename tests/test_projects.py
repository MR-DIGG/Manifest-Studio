"""Tests for link-only projects (app/projects.py).

Run from the project root with:  python tests/test_projects.py
Everything happens in a temporary folder; no real files are touched.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import projects  # noqa: E402
from app.projects import CHANGED, MISSING, OK, ProjectStore  # noqa: E402


def _touch(p: Path, text: str = "x") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_create_link_save_reload() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        a = _touch(root / "media" / "clip.mp4", "video")
        b = _touch(root / "docs" / "notes.txt", "hello")
        store = ProjectStore(root / "projects")
        proj = store.create("Wedding Film 2026")
        added, errors = proj.add_many([a, b, root / "nope.txt"], group="Footage")
        assert len(added) == 2 and len(errors) == 1
        proj.add(a)  # linking twice keeps one link
        assert len(proj.links) == 2
        assert proj.groups == ["Footage"]
        store.save(proj)

        again = ProjectStore(root / "projects")
        assert len(again.projects) == 1
        p2 = again.projects[0]
        assert p2.name == "Wedding Film 2026" and len(p2.links) == 2
        assert p2.find(a) is not None and p2.find(a).size == 5
        # files were never moved
        assert a.exists() and b.exists()
        print("✓ projects save, reload and never move files")


def test_remove_and_delete_leave_files() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        a = _touch(root / "a.txt")
        store = ProjectStore(root / "projects")
        proj = store.create("P")
        proj.add(a)
        assert proj.remove(a) and not proj.links
        proj.add(a)
        store.save(proj)
        store.delete(proj)
        assert a.exists(), "deleting a project must not delete its files"
        assert not list((root / "projects").glob("*.json"))
        print("✓ unlinking and deleting a project leave files alone")


def test_states_and_relink_after_outside_rename() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        a = _touch(root / "raw" / "cam_A_001.mp4", "aaaa")
        b = _touch(root / "raw" / "cam_B_001.mp4", "bbbbbb")
        c = _touch(root / "raw" / "notes.txt", "n")
        store = ProjectStore(root / "projects")
        proj = store.create("P")
        proj.add_many([a, b, c])
        assert all(projects.check_link(l) == OK for l in proj.links)

        # changed on disk
        c.write_text("longer now", encoding="utf-8")
        # renamed in place (same identity)
        a2 = a.with_name("ceremony_A_001.mp4")
        os.rename(a, a2)
        # moved into a sibling folder
        (root / "sorted").mkdir()
        b2 = root / "sorted" / "cam_B_001.mp4"
        os.rename(b, b2)

        states = projects.check_project(proj)
        assert len(states[MISSING]) == 2 and len(states[CHANGED]) == 1

        fixed, still = projects.repair_project(proj)
        assert (fixed, still) == (2, 0), (fixed, still)
        assert proj.find(a2) is not None and proj.find(b2) is not None
        print("✓ missing files are found again after rename and move")


def test_name_and_size_fallback() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        a = _touch(root / "in" / "song.flac", "123456")
        proj = projects.Project(name="P")
        proj.add(a)
        proj.links[0].identity = ""  # e.g. a drive with no file IDs
        # copy elsewhere then delete the original: new identity, same name+size
        dest = _touch(root / "out" / "song.flac", "123456")
        a.unlink()
        fixed, still = projects.repair_project(proj, roots=[str(root)])
        assert (fixed, still) == (1, 0)
        assert projects.norm_path(proj.links[0].path) == projects.norm_path(dest)
        print("✓ falls back to name + size when there is no file ID")


def test_manual_relink_and_unfound() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        a = _touch(root / "x.pdf", "pdf")
        proj = projects.Project(name="P")
        link = proj.add(a)
        a.unlink()
        fixed, still = projects.repair_project(proj)
        assert (fixed, still) == (0, 1)
        new = _touch(root / "y.pdf", "other pdf")
        projects.relink(link, new)
        assert projects.check_link(link) == OK
        print("✓ unfound files stay missing until relinked by hand")


def test_rename_inside_app_updates_all_projects() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        a = _touch(root / "pic.jpg", "img")
        store = ProjectStore(root / "projects")
        p1, p2 = store.create("One"), store.create("Two")
        p1.add(a)
        p2.add(a)
        new = root / "renamed.jpg"
        os.rename(a, new)
        assert store.path_renamed(a, new) == 2
        reloaded = ProjectStore(root / "projects")
        assert all(p.find(new) for p in reloaded.projects)
        assert sorted(p.name for p in reloaded.projects_with(new)) == ["One", "Two"]  # same-moment order varies on Windows
        print("✓ a rename inside the app updates every project")


def test_damaged_file_is_skipped() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "projects"
        folder.mkdir()
        (folder / "bad.json").write_text("{not json", encoding="utf-8")
        store = ProjectStore(folder)
        store.create("Good")
        assert [p.name for p in ProjectStore(folder).projects] == ["Good"]
        print("✓ a damaged project file does not stop the others loading")


def test_nesting_wrap_and_rollup() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        f1 = _touch(root / "a.mp4", "1")
        f2 = _touch(root / "b.pdf", "22")
        f3 = _touch(root / "c.jpg", "333")
        store = ProjectStore(root / "projects")
        film, photos = store.create("Film"), store.create("Photos")
        film.add(f1)
        photos.add_many([f2, f3])
        film.add(f2)  # same file in two sub-projects
        for p in (film, photos):
            store.save(p)

        # wrap two projects into a new one, then wrap that again: no limit
        wedding = store.wrap([film, photos], "Wedding")
        life = store.wrap([wedding], "Life")
        for _ in range(50):
            life = store.wrap([life], "Level")
        assert [p.name for p in store.roots()] == ["Level"]
        assert len(store.ancestors(film)) == 52

        reloaded = ProjectStore(root / "projects")
        w = next(p for p in reloaded.projects if p.name == "Wedding")
        assert sorted(c.name for c in reloaded.children(w)) == ["Film", "Photos"]
        names = sorted(l.name for _, l in reloaded.all_links(w))
        assert names == ["a.mp4", "b.pdf", "c.jpg"], names  # b.pdf once
        film2 = next(p for p in reloaded.projects if p.name == "Film")
        crumb = [p.name for p in reloaded.path_of(film2)]
        assert crumb[-3:] == ["Life", "Wedding", "Film"] and len(crumb) == 53
        print("✓ projects nest without limit and roll files up")


def test_no_loops_and_delete_keeps_children() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        f = _touch(root / "a.txt")
        store = ProjectStore(root / "projects")
        top = store.create("Top")
        mid = store.create("Mid", parent=top)
        leaf = store.create("Leaf", parent=mid)
        leaf.add(f)
        store.save(leaf)
        for bad_parent in (top, mid, leaf):
            try:
                store.set_parent(top, bad_parent)
            except ValueError:
                pass
            else:
                raise AssertionError("a loop was allowed")
        assert store.can_nest(leaf, top) and not store.can_nest(mid, leaf)

        store.delete(mid)  # Leaf moves up to Top
        assert store.parent(leaf) is top and f.exists()
        store.delete(top, with_children=True)
        assert not store.projects and f.exists()

        # a hand-edited loop on disk is broken on load instead of hanging
        a, b = store.create("A"), store.create("B")
        a.parent_id, b.parent_id = b.id, a.id
        store.save(a)
        store.save(b)
        again = ProjectStore(root / "projects")
        assert again.roots(), "a loop must not hide every project"
        print("✓ loops are refused and deleting a parent keeps its sub-projects")


def run() -> None:
    test_create_link_save_reload()
    test_remove_and_delete_leave_files()
    test_states_and_relink_after_outside_rename()
    test_name_and_size_fallback()
    test_manual_relink_and_unfound()
    test_rename_inside_app_updates_all_projects()
    test_damaged_file_is_skipped()
    test_nesting_wrap_and_rollup()
    test_no_loops_and_delete_keeps_children()
    print("All project tests passed.")


if __name__ == "__main__":
    run()
