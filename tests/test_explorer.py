"""Smoke test for the explorer window (gui/explorer.py).

Builds the real window against a temporary data folder, drives the main
actions without any dialogs, and checks the results.  Skips itself when no
display is available.  Run with:  python tests/test_explorer.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def run() -> None:
    try:
        import tkinter as tk
        root = tk.Tk()
    except Exception as exc:  # noqa: BLE001 - no Tk or no display
        print(f"- skipped explorer smoke test ({exc})")
        return

    from tkinter import messagebox, simpledialog

    from app import browse, paths, projects
    from gui import explorer

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        # point every data path at the temp folder (the classic window too)
        old = paths.DATA_DIR
        for name in dir(paths):
            val = getattr(paths, name)
            if isinstance(val, Path) and (val == old or old in val.parents):
                setattr(paths, name, tmp / "data" / val.relative_to(old))
        browse.SETTINGS_PATH = paths.DATA_DIR / "explorer.json"
        files = tmp / "files"
        files.mkdir()
        a = files / "clip.mp4"
        b = files / "notes.txt"
        a.write_text("aaa", encoding="utf-8")
        b.write_text("bb", encoding="utf-8")

        answers: list[str] = []
        simpledialog.askstring = lambda *a_, **k: answers.pop(0)
        messagebox.askyesno = lambda *a_, **k: True
        messagebox.askyesnocancel = lambda *a_, **k: False
        messagebox.showinfo = messagebox.showwarning = lambda *a_, **k: None

        app = explorer.ExplorerApp(root)
        root.update()

        # browse a folder
        app.show(("folder", str(files)))
        names = sorted(app.list.item(i, "text") for i in app.list.get_children())
        assert names == ["clip.mp4", "notes.txt"], names

        # create projects, link files, nest
        answers += ["Film", "Wedding"]
        film = app.new_project()
        app.link_to(film, [str(a), str(b)])
        wedding = app.new_project()
        app.move_project(film, wedding)
        assert app.store.parent(film) is wedding
        app.show(("project", wedding.id))
        rows = list(app.rows.values())
        assert [r["kind"] for r in rows].count("project") == 1
        assert sum(r["kind"] == "link" for r in rows) == 2

        # loops are refused
        app.move_project(wedding, film)
        assert app.store.parent(wedding) is None

        # wrap upward
        answers += ["Life"]
        app.wrap_projects([wedding])
        life = next(p for p in app.store.projects if p.name == "Life")
        assert app.store.parent(wedding) is life
        assert len(app.store.all_links(life)) == 2

        # rename a file inside the app keeps the link
        app.show(("project", film.id))
        iid = next(i for i, r in app.rows.items() if r.get("path", "").endswith("notes.txt"))
        app.list.selection_set(iid)
        answers += ["renamed.txt"]
        app.rename_file()
        assert film.find(files / "renamed.txt") is not None
        assert (files / "renamed.txt").exists() and not b.exists()

        # remove from project leaves the file
        iid = next(i for i, r in app.rows.items() if r.get("path", "").endswith("clip.mp4"))
        app.list.selection_set(iid)
        app.remove_from_project()
        assert film.find(a) is None and a.exists()

        # delete a parent: children move up
        app.delete_project(wedding)
        assert app.store.parent(film) is life and app.store.get(wedding.id) is None

        # the classic window still opens
        app.open_classic()
        root.update()

        assert projects.ProjectStore(paths.PROJECTS_DIR).get(film.id) is not None
        root.destroy()
    print("✓ explorer window: browse, link, nest, wrap, rename, remove, delete")


if __name__ == "__main__":
    run()
