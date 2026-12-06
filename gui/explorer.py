"""The explorer window: a file explorer with projects.

Layout (mockup 01):
    top bar   — wordmark · search · New project
    left rail — Projects (a tree, nested without limit) · Locations
    middle    — breadcrumb + file list (a folder on disk, or a project)
    bottom    — status bar

A project only *links* to files (see app/projects.py); nothing here moves a
file into or out of a project.  Rename and delete act on the real file and
keep every project's links up to date.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, simpledialog, ttk

from app import backup, browse, executor, paths, projects
from app.projects import MISSING, ProjectStore

from . import theme

NAME_W = 360


class ExplorerApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        root.title("Manifest Studio")
        root.geometry("1280x800")
        root.minsize(960, 600)
        theme.apply_theme(root)
        self._style_extra()

        paths.ensure_data_dirs()
        self.store = ProjectStore()
        self.settings = browse.load_settings()
        self.settings.setdefault("pinned", [])
        self.backups = backup.BackupService()  # started by the tray bridge

        # what the middle shows: ("folder", path) or ("project", id)
        self.view: tuple[str, str] = ("folder", str(os.path.expanduser("~")))
        self.history: list[tuple[str, str]] = []
        self.rows: dict[str, dict] = {}  # list iid -> row info
        self._swatches: dict[str, tk.PhotoImage] = {}
        self._drag: dict | None = None

        self._build_menu()
        self._build_top()
        self._build_status()  # packed before the body so it always shows
        body = ttk.Frame(root)
        body.pack(fill="both", expand=True)
        self._build_rail(body)
        self._build_main(body)

        self.refresh_projects()
        self.show(self.view, remember=False)

    # ------------------------------------------------------------------
    # layout
    # ------------------------------------------------------------------
    def _style_extra(self) -> None:
        s = ttk.Style(self.root)
        s.configure("Top.TFrame", background=theme.SIDEBAR)
        s.configure("Brand.TLabel", background=theme.SIDEBAR, foreground=theme.TEXT,
                    font=(theme.FONT_MONO[0], 12))
        s.configure("Rail.Treeview", background=theme.SIDEBAR, fieldbackground=theme.SIDEBAR,
                    foreground=theme.SIDEBAR_FG, rowheight=26, borderwidth=0, font=theme.FONT)
        s.map("Rail.Treeview", background=[("selected", theme.ACCENT_SUBTLE)],
              foreground=[("selected", theme.ACCENT_TINT_FG)])
        s.layout("Rail.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        s.configure("RailHead.TLabel", background=theme.SIDEBAR, foreground=theme.MUTED,
                    font=(theme.FONT[0], 8, "bold"))
        s.configure("Crumb.TButton", background=theme.BG, foreground=theme.MUTED,
                    borderwidth=0, padding=(4, 2), font=theme.FONT)
        s.map("Crumb.TButton", foreground=[("active", theme.TEXT)], background=[("active", theme.BG)])
        s.configure("CrumbHere.TLabel", background=theme.BG, foreground=theme.TEXT, font=theme.FONT_BOLD)
        s.configure("Status.TLabel", background=theme.SIDEBAR, foreground=theme.MUTED,
                    font=theme.FONT_MONO_SMALL, padding=(12, 4))
        s.configure("RailAdd.TButton", background=theme.SIDEBAR, foreground=theme.MUTED,
                    borderwidth=1, padding=(8, 4))
        s.map("RailAdd.TButton", background=[("active", theme.ELEVATED)])

    def _build_menu(self) -> None:
        bar = tk.Menu(self.root)
        filem = tk.Menu(bar, tearoff=0)
        filem.add_command(label="New project…", command=self.new_project)
        filem.add_command(label="Pin a folder to Locations…", command=self.pin_folder)
        filem.add_command(label="Backups…", command=self.open_backups)
        filem.add_separator()
        filem.add_command(label="Exit", command=self.root.destroy)
        bar.add_cascade(label="File", menu=filem)
        viewm = tk.Menu(bar, tearoff=0)
        viewm.add_command(label="Back", command=self.back, accelerator="Alt+Left")
        viewm.add_command(label="Refresh", command=self.reload, accelerator="F5")
        viewm.add_separator()
        viewm.add_command(label="Classic window (sections and commands)…", command=self.open_classic)
        bar.add_cascade(label="View", menu=viewm)
        self.root.config(menu=bar)
        self.root.bind("<F5>", lambda e: self.reload())
        self.root.bind("<Alt-Left>", lambda e: self.back())

    def _build_top(self) -> None:
        top = ttk.Frame(self.root, style="Top.TFrame", padding=(14, 8))
        top.pack(fill="x")
        ttk.Label(top, text="manifest studio", style="Brand.TLabel").pack(side="left", padx=(0, 18))
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self.fill_list())
        ent = ttk.Entry(top, textvariable=self.search_var, width=48)
        ent.pack(side="left", fill="x", expand=True)
        ttk.Button(top, text="New project", style="Accent.TButton",
                   command=self.new_project).pack(side="right", padx=(14, 0))

    def _build_rail(self, parent) -> None:
        rail = ttk.Frame(parent, style="Sidebar.TFrame", padding=(8, 10), width=250)
        rail.pack(side="left", fill="y")
        rail.pack_propagate(False)

        ttk.Label(rail, text="PROJECTS", style="RailHead.TLabel").pack(anchor="w", padx=6, pady=(0, 4))
        self.ptree = ttk.Treeview(rail, style="Rail.Treeview", show="tree", selectmode="extended")
        self.ptree.pack(fill="both", expand=True)
        self.ptree.bind("<<TreeviewSelect>>", self._on_project_pick)
        self.ptree.bind("<Button-3>", self._project_menu)
        self.ptree.bind("<ButtonPress-1>", self._drag_start, add="+")
        self.ptree.bind("<B1-Motion>", self._drag_motion, add="+")
        self.ptree.bind("<ButtonRelease-1>", self._drag_drop, add="+")
        ttk.Button(rail, text="+ New project", style="RailAdd.TButton",
                   command=self.new_project).pack(fill="x", pady=(6, 14))

        ttk.Label(rail, text="LOCATIONS", style="RailHead.TLabel").pack(anchor="w", padx=6, pady=(0, 4))
        self.ltree = ttk.Treeview(rail, style="Rail.Treeview", show="tree", selectmode="browse", height=9)
        self.ltree.pack(fill="x")
        self.ltree.bind("<<TreeviewSelect>>", self._on_location_pick)
        self.ltree.bind("<Button-3>", self._location_menu)
        self.fill_locations()

    def _build_main(self, parent) -> None:
        main = ttk.Frame(parent)
        main.pack(side="left", fill="both", expand=True)
        self.crumbs = ttk.Frame(main, padding=(16, 10))
        self.crumbs.pack(fill="x")

        wrap = ttk.Frame(main)
        wrap.pack(fill="both", expand=True)
        cols = ("lives", "size", "modified")
        self.list = ttk.Treeview(wrap, columns=cols, style="Manifest.Treeview", selectmode="extended")
        self.list.heading("#0", text="Name", anchor="w")
        self.list.heading("lives", text="Lives in", anchor="w")
        self.list.heading("size", text="Size", anchor="e")
        self.list.heading("modified", text="Modified", anchor="w")
        self.list.column("#0", width=NAME_W, stretch=True)
        self.list.column("lives", width=320, stretch=True)
        self.list.column("size", width=90, anchor="e", stretch=False)
        self.list.column("modified", width=110, stretch=False)
        ys = ttk.Scrollbar(wrap, orient="vertical", command=self.list.yview)
        self.list.configure(yscrollcommand=ys.set)
        self.list.pack(side="left", fill="both", expand=True)
        ys.pack(side="right", fill="y")
        self.list.tag_configure("stripe", background=theme.ROW_STRIPE)
        self.list.tag_configure("dir", foreground=theme.ACCENT_TINT_FG)
        self.list.tag_configure("sub", foreground=theme.ACCENT_TINT_FG)
        self.list.tag_configure("missing", foreground=theme.WARN)
        self.list.bind("<Double-1>", self._on_open_row)
        self.list.bind("<Return>", self._on_open_row)
        self.list.bind("<Delete>", lambda e: self.delete_files())
        self.list.bind("<F2>", lambda e: self.rename_file())
        self.list.bind("<Button-3>", self._row_menu)
        self.list.bind("<<TreeviewSelect>>", lambda e: self.update_status())
        self.list.bind("<ButtonPress-1>", self._drag_start, add="+")
        self.list.bind("<B1-Motion>", self._drag_motion, add="+")
        self.list.bind("<ButtonRelease-1>", self._drag_drop, add="+")

    def _build_status(self) -> None:
        self.status = ttk.Label(self.root, style="Status.TLabel", anchor="w")
        self.status.pack(fill="x", side="bottom")

    # ------------------------------------------------------------------
    # rail: projects + locations
    # ------------------------------------------------------------------
    def _swatch(self, color: str) -> tk.PhotoImage:
        if color not in self._swatches:
            img = tk.PhotoImage(width=10, height=10)
            img.put(color, to=(0, 0, 10, 10))
            self._swatches[color] = img
        return self._swatches[color]

    def refresh_projects(self) -> None:
        open_ids = {i for i in self._all_tree_items(self.ptree) if self.ptree.item(i, "open")}
        sel = set(self.ptree.selection())
        self.ptree.delete(*self.ptree.get_children())

        def add(parent_iid: str, proj: projects.Project) -> None:
            count = len(self.store.all_links(proj))
            self.ptree.insert(parent_iid, "end", iid=proj.id, text=f" {proj.name}   {count}",
                              image=self._swatch(proj.color), open=proj.id in open_ids)
            for kid in self.store.children(proj):
                add(proj.id, kid)

        for p in self.store.roots():
            add("", p)
        keep = [i for i in sel if self.ptree.exists(i)]
        if keep:
            self.ptree.selection_set(keep)

    def _all_tree_items(self, tree: ttk.Treeview, parent: str = "") -> list[str]:
        out = []
        for i in tree.get_children(parent):
            out.append(i)
            out.extend(self._all_tree_items(tree, i))
        return out

    def fill_locations(self) -> None:
        self.ltree.delete(*self.ltree.get_children())
        for d in browse.drives():
            self.ltree.insert("", "end", iid="loc:" + d, text=f" {d}")
        for label, path in browse.standard_places():
            self.ltree.insert("", "end", iid="loc:" + path, text=f" {label}")
        for path in self.settings["pinned"]:
            if not self.ltree.exists("loc:" + path):
                self.ltree.insert("", "end", iid="loc:" + path, text=f" {os.path.basename(path.rstrip(os.sep)) or path}")

    def _on_project_pick(self, _e=None) -> None:
        sel = self.ptree.selection()
        if len(sel) == 1 and self.view != ("project", sel[0]):
            self.show(("project", sel[0]))

    def _on_location_pick(self, _e=None) -> None:
        sel = self.ltree.selection()
        if sel:
            self.show(("folder", sel[0][4:]))

    # ------------------------------------------------------------------
    # navigation
    # ------------------------------------------------------------------
    def show(self, view: tuple[str, str], remember: bool = True) -> None:
        if remember and view != self.view:
            self.history.append(self.view)
        self.view = view
        if view[0] == "folder" and self.ptree.selection():
            self.ptree.selection_remove(self.ptree.selection())
        if view[0] == "project" and self.ltree.selection():
            self.ltree.selection_remove(self.ltree.selection())
        if self.search_var.get():
            self.search_var.set("")
        self.fill_crumbs()
        self.fill_list()

    def back(self) -> None:
        if self.history:
            self.show(self.history.pop(), remember=False)

    def reload(self) -> None:
        self.store.load()
        self.refresh_projects()
        self.fill_crumbs()
        self.fill_list()

    def current_project(self) -> projects.Project | None:
        return self.store.get(self.view[1]) if self.view[0] == "project" else None

    def fill_crumbs(self) -> None:
        for w in self.crumbs.winfo_children():
            w.destroy()
        parts: list[tuple[str, tuple[str, str]]] = []
        if self.view[0] == "project":
            proj = self.current_project()
            if proj is None:
                self.view = ("folder", os.path.expanduser("~"))
                return self.fill_crumbs()
            parts.append(("Projects", ("", "")))
            parts += [(p.name, ("project", p.id)) for p in self.store.path_of(proj)]
        else:
            path = os.path.abspath(self.view[1])
            acc = []
            head = path
            while True:
                parent, tail = os.path.split(head)
                acc.append((tail or parent, head))
                if not tail or parent == head:
                    break
                head = parent
            parts += [(label, ("folder", p)) for label, p in reversed(acc)]
        for i, (label, target) in enumerate(parts):
            if i:
                ttk.Label(self.crumbs, text="›", style="Muted.TLabel").pack(side="left", padx=2)
            if i == len(parts) - 1:
                ttk.Label(self.crumbs, text=label, style="CrumbHere.TLabel").pack(side="left")
            elif target[0]:
                ttk.Button(self.crumbs, text=label, style="Crumb.TButton", width=0,
                           command=lambda t=target: self.show(t)).pack(side="left")
            else:
                ttk.Label(self.crumbs, text=label, style="Muted.TLabel").pack(side="left")

    # ------------------------------------------------------------------
    # the file list
    # ------------------------------------------------------------------
    def fill_list(self) -> None:
        self.list.delete(*self.list.get_children())
        self.rows.clear()
        needle = self.search_var.get().strip().lower()
        n = 0

        def put(text: str, values: tuple, info: dict, tags: tuple = ()) -> None:
            nonlocal n
            stripe = ("stripe",) if n % 2 else ()
            iid = self.list.insert("", "end", text=text, values=values, tags=tags + stripe)
            self.rows[iid] = info
            n += 1

        if self.view[0] == "project":
            proj = self.current_project()
            self.list.heading("lives", text="Lives in")
            for kid in self.store.children(proj):
                if needle and needle not in kid.name.lower():
                    continue
                count = len(self.store.all_links(kid))
                put(f"▸ {kid.name}", (f"project · {count} file{'' if count == 1 else 's'}", "", ""),
                    {"kind": "project", "id": kid.id}, ("sub",))
            for owner, link in self.store.all_links(proj):
                if needle and needle not in link.name.lower():
                    continue
                state = projects.check_link(link)
                where = link.folder if owner is proj else f"{link.folder}   (via {owner.name})"
                tags = ("missing",) if state == MISSING else ()
                name = f"⚠ {link.name}" if state == MISSING else link.name
                put(name, (where, browse.human_size(link.size), browse.fmt_time(link.mtime)),
                    {"kind": "link", "path": link.path, "owner": owner.id, "state": state}, tags)
        else:
            folder = self.view[1]
            self.list.heading("lives", text="Type")
            items, errors = browse.list_folder(folder, self.settings.get("show_hidden", False))
            for it in items:
                if needle and needle not in it.name.lower():
                    continue
                if it.is_dir:
                    put(f"▸ {it.name}", ("folder", "", browse.fmt_time(it.mtime)),
                        {"kind": "dir", "path": it.path}, ("dir",))
                else:
                    put(it.name, (it.ext[1:].upper() or "file", browse.human_size(it.size),
                                  browse.fmt_time(it.mtime)), {"kind": "file", "path": it.path})
            if errors:
                put(f"Can't open this folder: {errors[0]}", ("", "", ""), {"kind": "none"}, ("missing",))
        self.update_status()

    def update_status(self) -> None:
        files = [r for r in self.rows.values() if r["kind"] in ("file", "link")]
        total = 0
        drives = set()
        missing = 0
        for r in files:
            if r.get("state") == MISSING:
                missing += 1
                continue
            try:
                total += os.path.getsize(r["path"])
            except OSError:
                pass
            drives.add(browse.drive_of(r["path"]))
        bits = [f"{len(files)} files", browse.human_size(total)]
        if self.view[0] == "project" and drives:
            bits.append(f"on {len(drives)} drive{'s' if len(drives) != 1 else ''}")
        if missing:
            bits.append(f"{missing} missing")
        sel = len(self.list.selection())
        if sel:
            bits.append(f"{sel} selected")
        self.status.configure(text="  ·  ".join(bits))

    def selected_rows(self, kinds=("file", "link")) -> list[dict]:
        return [self.rows[i] for i in self.list.selection() if self.rows.get(i, {}).get("kind") in kinds]

    def _on_open_row(self, _e=None) -> None:
        sel = self.list.selection()
        if not sel:
            return
        row = self.rows.get(sel[0], {})
        if row.get("kind") == "dir":
            self.show(("folder", row["path"]))
        elif row.get("kind") == "project":
            self.select_project(row["id"])
        elif row.get("kind") in ("file", "link"):
            if row.get("state") == MISSING:
                self.find_missing()
            else:
                self.open_path(row["path"])

    def select_project(self, project_id: str) -> None:
        for anc in self.store.ancestors(self.store.get(project_id)):
            self.ptree.item(anc.id, open=True)
        self.ptree.selection_set(project_id)
        self.ptree.see(project_id)

    # ------------------------------------------------------------------
    # file actions
    # ------------------------------------------------------------------
    def open_path(self, path: str) -> None:
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.run(["open", path])
            else:
                subprocess.run(["xdg-open", path])
        except Exception as exc:  # noqa: BLE001
            messagebox.showinfo("Open", f"{path}\n\n({exc})")

    def show_on_disk(self) -> None:
        rows = self.selected_rows()
        if not rows:
            return
        path = rows[0]["path"]
        if sys.platform.startswith("win") and os.path.exists(path):
            subprocess.run(["explorer", "/select,", os.path.normpath(path)])
        else:
            self.show(("folder", os.path.dirname(path)))

    def link_to(self, project: projects.Project, file_paths: list[str]) -> None:
        added, errors = project.add_many(file_paths)
        self.store.save(project)
        self.refresh_projects()
        if errors:
            messagebox.showwarning("Add to project", "\n".join(errors[:10]))
        self.status.configure(text=f"Linked {len(added)} file(s) into {project.name}")

    def remove_from_project(self) -> None:
        rows = self.selected_rows(("link",))
        if not rows:
            return
        touched = {}
        for r in rows:
            owner = self.store.get(r["owner"])
            if owner and owner.remove(r["path"]):
                touched[owner.id] = owner
        for p in touched.values():
            self.store.save(p)
        self.refresh_projects()
        self.fill_list()

    def rename_file(self) -> None:
        rows = self.selected_rows()
        if len(rows) != 1 or rows[0].get("state") == MISSING:
            return
        old = rows[0]["path"]
        new_name = simpledialog.askstring("Rename", "New name:", initialvalue=os.path.basename(old),
                                          parent=self.root)
        if not new_name:
            return
        ok, msg = executor.live_rename(old, new_name)
        if not ok:
            messagebox.showwarning("Rename", msg)
            return
        self.store.path_renamed(old, os.path.join(os.path.dirname(old), new_name.strip()))
        self.refresh_projects()
        self.fill_list()

    def delete_files(self) -> None:
        rows = [r for r in self.selected_rows() if r.get("state") != MISSING]
        if not rows:
            return
        names = "\n".join("  • " + os.path.basename(r["path"]) for r in rows[:12])
        more = f"\n  …and {len(rows) - 12} more" if len(rows) > 12 else ""
        if not messagebox.askyesno("Move to Recycle Bin",
                                   f"Move {len(rows)} file(s) to the Recycle Bin?\n\n{names}{more}",
                                   icon="warning"):
            return
        errors = []
        for r in rows:
            ok, msg = executor.live_delete(r["path"])
            if not ok:
                errors.append(f"{os.path.basename(r['path'])}: {msg}")
        if errors:
            messagebox.showwarning("Delete", "\n".join(errors[:10]))
        self.refresh_projects()
        self.fill_list()

    def find_missing(self) -> None:
        proj = self.current_project()
        if not proj:
            return
        fixed_total, left_total = 0, 0
        for p in [proj] + self.store.descendants(proj):
            fixed, left = projects.repair_project(p)
            if fixed:
                self.store.save(p)
            fixed_total += fixed
            left_total += left
        self.refresh_projects()
        self.fill_list()
        msg = f"Found {fixed_total} file(s)."
        if left_total:
            msg += f"\n{left_total} still missing. Right-click one and choose Relink… to point it at the file."
        messagebox.showinfo("Find missing files", msg)

    def relink_file(self) -> None:
        rows = self.selected_rows(("link",))
        if len(rows) != 1:
            return
        owner = self.store.get(rows[0]["owner"])
        link = owner.find(rows[0]["path"]) if owner else None
        if not link:
            return
        new = filedialog.askopenfilename(title=f"Where is {link.name} now?",
                                         initialdir=link.folder if os.path.isdir(link.folder) else None)
        if not new:
            return
        projects.relink(link, new)
        self.store.save(owner)
        self.fill_list()

    def _row_menu(self, event) -> None:
        row = self.list.identify_row(event.y)
        if row and row not in self.list.selection():
            self.list.selection_set(row)
        rows = self.selected_rows()
        menu = tk.Menu(self.root, tearoff=0)
        if rows:
            missing = any(r.get("state") == MISSING for r in rows)
            if not missing:
                menu.add_command(label="Open", command=lambda: self.open_path(rows[0]["path"]))
                menu.add_command(label="Show on disk", command=self.show_on_disk)
            menu.add_cascade(label="Add to project", menu=self._project_picker(
                menu, lambda p: self.link_to(p, [r["path"] for r in rows if r.get("state") != MISSING])))
            menu.add_separator()
            if self.view[0] == "project":
                menu.add_command(label="Remove from project", command=self.remove_from_project)
                if missing:
                    menu.add_command(label="Find missing files", command=self.find_missing)
                    menu.add_command(label="Relink…", command=self.relink_file)
            if not missing:
                menu.add_command(label="Rename…", command=self.rename_file)
                menu.add_command(label="Delete (Recycle Bin)", command=self.delete_files)
        elif self.view[0] == "project":
            menu.add_command(label="Add files…", command=self.add_files_dialog)
        menu.tk_popup(event.x_root, event.y_root)

    def _project_picker(self, parent_menu: tk.Menu, action) -> tk.Menu:
        """A menu of every project, indented by depth."""
        m = tk.Menu(parent_menu, tearoff=0)

        def add(p: projects.Project, depth: int) -> None:
            m.add_command(label="    " * depth + p.name, command=lambda: action(p))
            for kid in self.store.children(p):
                add(kid, depth + 1)

        for p in self.store.roots():
            add(p, 0)
        if self.store.projects:
            m.add_separator()
        m.add_command(label="New project…", command=lambda: self._new_then(action))
        return m

    def _new_then(self, action) -> None:
        p = self.new_project()
        if p:
            action(p)

    def add_files_dialog(self) -> None:
        proj = self.current_project()
        if not proj:
            return
        files = filedialog.askopenfilenames(title=f"Add files to {proj.name}")
        if files:
            self.link_to(proj, list(files))
            self.fill_list()

    # ------------------------------------------------------------------
    # project actions
    # ------------------------------------------------------------------
    def new_project(self, parent: projects.Project | None = None) -> projects.Project | None:
        where = f" inside {parent.name}" if parent else ""
        name = simpledialog.askstring("New project", f"Name of the new project{where}:", parent=self.root)
        if not name or not name.strip():
            return None
        p = self.store.create(name, parent=parent)
        self.refresh_projects()
        self.select_project(p.id)
        return p

    def _picked_projects(self) -> list[projects.Project]:
        return [p for p in (self.store.get(i) for i in self.ptree.selection()) if p]

    def rename_project(self, p: projects.Project) -> None:
        name = simpledialog.askstring("Rename project", "New name:", initialvalue=p.name, parent=self.root)
        if name and name.strip():
            p.name = name.strip()
            self.store.save(p)
            self.refresh_projects()
            self.fill_crumbs()

    def recolor_project(self, p: projects.Project) -> None:
        color = colorchooser.askcolor(color=p.color, title=f"Colour for {p.name}", parent=self.root)[1]
        if color:
            p.color = color
            self.store.save(p)
            self.refresh_projects()

    def wrap_projects(self, picked: list[projects.Project]) -> None:
        name = simpledialog.askstring("Put in a new project",
                                      f"Name of the project that will hold {len(picked)} project(s):",
                                      parent=self.root)
        if not name or not name.strip():
            return
        outer = self.store.wrap(picked, name.strip())
        self.refresh_projects()
        self.select_project(outer.id)

    def move_project(self, p: projects.Project, parent: projects.Project | None) -> None:
        try:
            self.store.set_parent(p, parent)
        except ValueError as exc:
            messagebox.showwarning("Move project", str(exc))
            return
        self.refresh_projects()
        self.fill_crumbs()

    def delete_project(self, p: projects.Project) -> None:
        kids = self.store.descendants(p)
        msg = f"Delete the project “{p.name}”?\n\nYour files are not touched; only the project's list of links goes."
        if not kids:
            if not messagebox.askyesno("Delete project", msg, icon="warning"):
                return
            with_children = False
        else:
            ans = messagebox.askyesnocancel(
                "Delete project",
                msg + f"\n\nIt contains {len(kids)} sub-project(s).\n"
                      "Yes: delete them too.\nNo: keep them (they move up one level).",
                icon="warning")
            if ans is None:
                return
            with_children = ans
        self.store.delete(p, with_children=with_children)
        if self.view == ("project", p.id) or (self.view[0] == "project" and not self.store.get(self.view[1])):
            self.view = ("folder", os.path.expanduser("~"))
        self.refresh_projects()
        self.fill_crumbs()
        self.fill_list()

    def _project_menu(self, event) -> None:
        row = self.ptree.identify_row(event.y)
        if row and row not in self.ptree.selection():
            self.ptree.selection_set(row)
        picked = self._picked_projects() if row else []
        menu = tk.Menu(self.root, tearoff=0)
        if len(picked) == 1:
            p = picked[0]
            menu.add_command(label="New project inside…", command=lambda: self.new_project(p))
            menu.add_command(label="Add files…", command=lambda: (self.show(("project", p.id)), self.add_files_dialog()))
            menu.add_separator()
            menu.add_command(label="Rename…", command=lambda: self.rename_project(p))
            menu.add_command(label="Colour…", command=lambda: self.recolor_project(p))
            menu.add_command(label="Put in a new project…", command=lambda: self.wrap_projects([p]))
            movem = self._project_picker(menu, lambda target: self.move_project(p, target))
            movem.insert_command(0, label="Top level", command=lambda: self.move_project(p, None))
            menu.add_cascade(label="Move into", menu=movem)
            menu.add_separator()
            menu.add_command(label="Find missing files", command=lambda: (self.show(("project", p.id)), self.find_missing()))
            menu.add_command(label="Delete project…", command=lambda: self.delete_project(p))
        elif len(picked) > 1:
            menu.add_command(label=f"Put {len(picked)} projects in a new project…",
                             command=lambda: self.wrap_projects(picked))
        else:
            menu.add_command(label="New project…", command=self.new_project)
        menu.tk_popup(event.x_root, event.y_root)

    # ------------------------------------------------------------------
    # locations
    # ------------------------------------------------------------------
    def pin_folder(self, path: str | None = None) -> None:
        path = path or filedialog.askdirectory(title="Pin a folder to Locations")
        if path and path not in self.settings["pinned"]:
            self.settings["pinned"].append(path)
            browse.save_settings(self.settings)
            self.fill_locations()

    def _location_menu(self, event) -> None:
        row = self.ltree.identify_row(event.y)
        menu = tk.Menu(self.root, tearoff=0)
        path = row[4:] if row else ""
        if path in self.settings["pinned"]:
            menu.add_command(label="Unpin", command=lambda: self._unpin(path))
        menu.add_command(label="Pin current folder", command=lambda: self.pin_folder(
            self.view[1] if self.view[0] == "folder" else None))
        menu.add_command(label="Pin a folder…", command=self.pin_folder)
        menu.tk_popup(event.x_root, event.y_root)

    def _unpin(self, path: str) -> None:
        self.settings["pinned"].remove(path)
        browse.save_settings(self.settings)
        self.fill_locations()

    # ------------------------------------------------------------------
    # drag: files onto a project, or a project onto another project
    # ------------------------------------------------------------------
    def _drag_start(self, event) -> None:
        w = event.widget
        row = w.identify_row(event.y)
        self._drag = {"src": w, "row": row, "x": event.x_root, "y": event.y_root, "active": False}

    def _drag_motion(self, event) -> None:
        d = self._drag
        if not d or not d["row"]:
            return
        if not d["active"] and abs(event.x_root - d["x"]) + abs(event.y_root - d["y"]) > 8:
            d["active"] = True
            self.root.configure(cursor="hand2")

    def _drag_drop(self, event) -> None:
        d, self._drag = self._drag, None
        self.root.configure(cursor="")
        if not d or not d["active"]:
            return
        target_w = self.root.winfo_containing(event.x_root, event.y_root)
        if target_w is not self.ptree:
            return
        y = event.y_root - self.ptree.winfo_rooty()
        target_id = self.ptree.identify_row(y)
        target = self.store.get(target_id) if target_id else None
        if d["src"] is self.list:
            rows = [r for r in self.selected_rows() if r.get("state") != MISSING]
            if target and rows:
                self.link_to(target, [r["path"] for r in rows])
                if self.view[0] == "project":
                    self.fill_list()
        elif d["src"] is self.ptree:
            moving = self._picked_projects()
            for p in moving:
                if target is None or p.id != target.id:
                    self.move_project(p, target)

    # ------------------------------------------------------------------
    def open_backups(self) -> None:
        from .backups_window import open_backups

        open_backups(self.root, self.backups)

    def open_classic(self) -> None:
        from .app_window import FileManagerApp

        top = tk.Toplevel(self.root)
        FileManagerApp(top)
