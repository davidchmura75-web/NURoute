"""Weighted map editor (Tkinter).

Run:  python map.py [optional_map.json]

Edges carry a walking distance in meters. A "street crossing" edge also has the expected
wait for the walk signal, in seconds (the edge dialog can work it out from the light's cycle).

Modes (toolbar or keys):
  Select (S)  - drag nodes, double-click a node to rename / an edge to edit
  Node   (N)  - click empty space to place a node
  Building (B) - click empty space to place a named building (larger, purple, labelled)
  Edge   (E)  - click a node, then another node, to connect them (fixed weight by default;
                double-click the edge afterwards to change weight or make it probabilistic)
  Draw   (W)  - press on a node, sketch the edge's path, release on another node
                (drawing between already-connected nodes reshapes that edge)
  Delete (D)  - click a node or edge to delete itw
New edge weights: a fixed toolbar value, or "By length" - right-click an edge whose weight is
right and choose "Use as length ratio"; new edges then get weight = drawn length x that ratio.
Right-click any node or edge for a context menu. Delete key removes the selection.
Zoom: mouse wheel, Ctrl +/-, Ctrl+0 (100%), Ctrl+F (fit). Pan: drag empty space
(Select mode) or middle-mouse drag (any mode).
Background menu: put a semi-transparent image (e.g. a campus map) behind the graph.
"""

from __future__ import annotations

import math
import os
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from weighted_map import CROSSING, FIXED, Edge, WeightedMap, cycle_expected_wait, fmt, simplify_path

from map_view import COLORS, FILETYPES, MapViewMixin, node_fill

IMAGE_TYPES = [("Images", "*.png *.jpg *.jpeg *.gif *.bmp *.webp"), ("All files", "*.*")]


class BackgroundDialog(tk.Toplevel):
    """Non-modal window with live opacity / scale sliders for the background image."""

    def __init__(self, editor: MapEditor):
        super().__init__(editor)
        self.editor = editor
        self.title("Background image")
        self.resizable(False, False)
        self.transient(editor)
        m = editor.map
        self.opacity = tk.DoubleVar(value=round(m.bg_opacity * 100))
        self.scale = tk.DoubleVar(value=round(m.bg_scale * 100))

        frm = ttk.Frame(self, padding=10)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text=os.path.basename(m.background or ""), foreground="#666").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))
        for r, (label, var, lo, hi) in enumerate([("Opacity %", self.opacity, 0, 100),
                                                  ("Scale %", self.scale, 5, 400)], start=1):
            ttk.Label(frm, text=label).grid(row=r, column=0, sticky="e", padx=(0, 6))
            ttk.Scale(frm, from_=lo, to=hi, variable=var, length=220,
                      command=lambda v, var=var: (var.set(round(float(v))), self._apply())
                      ).grid(row=r, column=1, pady=3)
            ttk.Label(frm, textvariable=var, width=4).grid(row=r, column=2)
        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, columnspan=3, pady=(8, 0))
        ttk.Button(btns, text="Fit to window", command=self._fit).pack(side="left")
        ttk.Button(btns, text="Close", command=self.destroy).pack(side="left", padx=6)

    def _apply(self):
        m = self.editor.map
        op, sc = self.opacity.get() / 100, self.scale.get() / 100
        if (op, sc) != (m.bg_opacity, m.bg_scale):
            m.bg_opacity, m.bg_scale = op, sc
            self.editor._mark_dirty()

    def _fit(self):
        self.editor.fit_background()
        self.scale.set(round(self.editor.map.bg_scale * 100))


class EdgeDialog(simpledialog.Dialog):
    """Modal dialog to set an edge's distance, and whether it is a street crossing with a wait."""

    def __init__(self, parent, title: str, edge: Edge | None = None, default_weight: float = 1):
        self.edge = edge
        self.default_weight = default_weight
        self.result: dict | None = None
        super().__init__(parent, title)

    def body(self, master):
        e = self.edge
        self.kind = tk.StringVar(value=e.kind if e else FIXED)
        self.weight = tk.StringVar(value=fmt(e.weight) if e else fmt(self.default_weight))
        self.wait = tk.StringVar(value=fmt(round(e.wait, 2)) if e and e.is_crossing else "15")
        self.cycle = tk.StringVar(value="90")
        self.walk = tk.StringVar(value="30")

        ttk.Label(master, text="Distance (m):").grid(row=0, column=0, sticky="e", padx=(0, 4))
        self.w_entry = ttk.Entry(master, textvariable=self.weight, width=12)
        self.w_entry.grid(row=0, column=1, sticky="w", pady=2)

        ttk.Radiobutton(master, text="Path (just walking)", variable=self.kind,
                        value=FIXED, command=self._toggle).grid(row=1, column=0, columnspan=3,
                                                                sticky="w", pady=(8, 0))
        ttk.Radiobutton(master, text="Street crossing (traffic light)", variable=self.kind,
                        value=CROSSING, command=self._toggle).grid(row=2, column=0, columnspan=3,
                                                                   sticky="w")
        ttk.Label(master, text="Expected wait (s):").grid(row=3, column=0, sticky="e", padx=(20, 4))
        self.wait_entry = ttk.Entry(master, textvariable=self.wait, width=12)
        self.wait_entry.grid(row=3, column=1, sticky="w", pady=2)

        calc = ttk.LabelFrame(master, text="Work it out from the light's cycle", padding=6)
        calc.grid(row=4, column=0, columnspan=3, sticky="ew", padx=(20, 0), pady=(6, 0))
        self.calc_widgets = []
        for r, (label, var) in enumerate([("Full cycle (s):", self.cycle),
                                          ("Walk signal (s):", self.walk)]):
            ttk.Label(calc, text=label).grid(row=r, column=0, sticky="e", padx=(0, 4))
            ent = ttk.Entry(calc, textvariable=var, width=8)
            ent.grid(row=r, column=1, sticky="w", pady=1)
            self.calc_widgets.append(ent)
        btn = ttk.Button(calc, text="Use", width=5, command=self._use_cycle)
        btn.grid(row=0, column=2, rowspan=2, padx=(6, 0))
        self.calc_widgets.append(btn)
        self.calc_note = ttk.Label(calc, foreground="#666")
        self.calc_note.grid(row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))
        for v in (self.cycle, self.walk):
            v.trace_add("write", lambda *_: self._update_calc())
        self._toggle()
        return self.w_entry

    def _cycle_values(self):
        cycle, walk = float(self.cycle.get()), float(self.walk.get())
        if cycle <= 0 or not 0 <= walk <= cycle:
            raise ValueError
        return cycle, walk

    def _update_calc(self):
        try:
            cycle, walk = self._cycle_values()
            red = cycle - walk
            self.calc_note.config(text=f"Wait {fmt(round(red / cycle * 100))}% of the time, up to "
                                       f"{fmt(round(red, 1))} s → expected "
                                       f"{fmt(round(cycle_expected_wait(cycle, walk), 1))} s")
        except ValueError:
            self.calc_note.config(text="Walk signal must be between 0 and the full cycle.")

    def _use_cycle(self):
        try:
            self.wait.set(fmt(round(cycle_expected_wait(*self._cycle_values()), 2)))
        except ValueError:
            messagebox.showerror("Invalid cycle", "Walk signal must be between 0 and the full cycle.",
                                 parent=self)

    def _toggle(self):
        state = ["!disabled"] if self.kind.get() == CROSSING else ["disabled"]
        for w in [self.wait_entry, *self.calc_widgets]:
            w.state(state)
        self._update_calc()

    def validate(self):
        try:
            dist = float(self.weight.get())
            if dist < 0:
                raise ValueError("Distance must not be negative.")
            if self.kind.get() == FIXED:
                self.result = {"kind": FIXED, "weight": dist, "wait": 0.0}
            else:
                wait = float(self.wait.get())
                if wait < 0:
                    raise ValueError("Wait time must not be negative.")
                self.result = {"kind": CROSSING, "weight": dist, "wait": wait}
        except ValueError as exc:
            msg = str(exc) if "must" in str(exc) else "Please enter valid numbers."
            messagebox.showerror("Invalid edge", msg, parent=self)
            self.result = None
            return False
        return True


class MapEditor(MapViewMixin, tk.Tk):
    def __init__(self, path: str | None = None):
        super().__init__()
        self.geometry("1100x700")
        self.minsize(700, 450)

        self.map = WeightedMap()
        self.path: str | None = None
        self.dirty = False

        self.mode = tk.StringVar(value="select")
        self.directed = tk.BooleanVar(value=False)
        self.selected: tuple[str, int] | None = None   # ("node"|"edge", id)
        self.pending_src: int | None = None             # first node chosen in edge mode
        self.drag_node: int | None = None
        self.drag_moved = False
        self._init_view()
        self.bg_dialog: BackgroundDialog | None = None
        self.stroke: dict | None = None   # freehand edge being drawn: {"src": id, "pts": [...]}
        # New-edge defaults
        self.default_weight = tk.StringVar(value="1")
        self.ask_weight = tk.BooleanVar(value=False)
        self.by_length = tk.BooleanVar(value=False)   # new edge weight = length x map.length_ratio
        self.ratio_picks: list[int] | None = None     # edges picked for the length ratio (None = not picking)
        self.ratio_btn_text = tk.StringVar(value="Set ratio from edges")
        self.dot_size = tk.IntVar(value=100)   # % of normal node size (saved with the map)

        self._build_menu()
        self._build_toolbar()
        self._build_body()
        self._bind_keys()
        self._update_ratio_ui()
        self.protocol("WM_DELETE_WINDOW", self.on_quit)

        if path:
            self._load_path(path)
        self.redraw()

    # ------------------------------------------------------------------ UI
    def _build_menu(self):
        menubar = tk.Menu(self)
        filem = tk.Menu(menubar, tearoff=False)
        filem.add_command(label="New", accelerator="Ctrl+N", command=self.on_new)
        filem.add_command(label="Open...", accelerator="Ctrl+O", command=self.on_open)
        filem.add_separator()
        filem.add_command(label="Save", accelerator="Ctrl+S", command=self.on_save)
        filem.add_command(label="Save As New File...", accelerator="Ctrl+Shift+S", command=self.on_save_as)
        filem.add_separator()
        filem.add_command(label="Exit", command=self.on_quit)
        menubar.add_cascade(label="File", menu=filem)

        editm = tk.Menu(menubar, tearoff=False)
        editm.add_command(label="Delete Selected", accelerator="Del", command=self.delete_selected)
        editm.add_command(label="Clear Map", command=self.on_clear)
        menubar.add_cascade(label="Edit", menu=editm)

        viewm = tk.Menu(menubar, tearoff=False)
        viewm.add_command(label="Zoom In", accelerator="Ctrl+=", command=lambda: self.zoom_by(1.25))
        viewm.add_command(label="Zoom Out", accelerator="Ctrl+-", command=lambda: self.zoom_by(0.8))
        viewm.add_command(label="Actual Size (100%)", accelerator="Ctrl+0", command=self.reset_view)
        viewm.add_command(label="Fit Everything", accelerator="Ctrl+F", command=self.fit_view)
        menubar.add_cascade(label="View", menu=viewm)

        bgm = tk.Menu(menubar, tearoff=False)
        bgm.add_command(label="Set Image...", command=self.on_set_background)
        bgm.add_command(label="Opacity / Scale...", command=self.on_adjust_background)
        bgm.add_command(label="Fit to Window", command=self.fit_background)
        bgm.add_command(label="Remove Image", command=self.on_remove_background)
        menubar.add_cascade(label="Background", menu=bgm)

        self.config(menu=menubar)

    def _build_toolbar(self):
        bar = ttk.Frame(self, padding=(6, 4))
        bar.pack(side="top", fill="x")
        ttk.Label(bar, text="Mode:").pack(side="left")
        for text, value in [("Select (S)", "select"), ("Add Node (N)", "node"),
                            ("Add Building (B)", "building"),
                            ("Add Edge (E)", "edge"), ("Draw Edge (W)", "draw"),
                            ("Delete (D)", "delete")]:
            ttk.Radiobutton(bar, text=text, value=value, variable=self.mode,
                            command=self._mode_changed).pack(side="left", padx=4)
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Checkbutton(bar, text="Directed", variable=self.directed,
                        command=self._directed_changed).pack(side="left")
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Label(bar, text="Dot size %:").pack(side="left")
        spin = ttk.Spinbox(bar, from_=10, to=300, increment=10, width=5, textvariable=self.dot_size,
                           command=self._dot_size_changed)
        spin.pack(side="left", padx=(4, 0))
        spin.bind("<Return>", lambda e: (self._dot_size_changed(), self.canvas.focus_set()))
        spin.bind("<FocusOut>", lambda e: self._dot_size_changed())
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(bar, text="−", width=3, command=lambda: self.zoom_by(0.8)).pack(side="left")
        ttk.Button(bar, text="+", width=3, command=lambda: self.zoom_by(1.25)).pack(side="left", padx=(2, 0))
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(bar, text="Save As New File...", command=self.on_save_as).pack(side="left")

        # Second row: how new edges get their weight.
        bar2 = ttk.Frame(self, padding=(6, 0, 6, 4))
        bar2.pack(side="top", fill="x")
        ttk.Label(bar2, text="New edge distance (m):").pack(side="left")
        self.weight_entry = ttk.Entry(bar2, textvariable=self.default_weight, width=6)
        self.weight_entry.pack(side="left", padx=(4, 6))
        ttk.Checkbutton(bar2, text="By length", variable=self.by_length,
                        command=self._by_length_changed).pack(side="left")
        self.ratio_label = ttk.Label(bar2, foreground="#666")
        self.ratio_label.pack(side="left", padx=(4, 0))
        ttk.Button(bar2, textvariable=self.ratio_btn_text, command=self._ratio_button).pack(side="left", padx=(6, 0))
        ttk.Separator(bar2, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Checkbutton(bar2, text="Ask each time", variable=self.ask_weight).pack(side="left")

    def _build_body(self):
        paned = ttk.PanedWindow(self, orient="horizontal")
        paned.pack(fill="both", expand=True)

        self.canvas = tk.Canvas(paned, bg=COLORS["bg"], highlightthickness=0)
        paned.add(self.canvas, weight=4)

        side = ttk.Frame(paned, padding=6)
        paned.add(side, weight=1)
        ttk.Label(side, text="Edges", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        cols = ("from", "to", "type", "weight", "exp")   # exp = expected wait
        self.tree = ttk.Treeview(side, columns=cols, show="headings", selectmode="browse")
        for c, heading, w in zip(cols, ("From", "To", "Type", "Distance", "E[wait]"), (50, 50, 60, 110, 55)):
            self.tree.heading(c, text=heading)
            self.tree.column(c, width=w, anchor="center", stretch=(c == "weight"))
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self._tree_selected)
        self.tree.bind("<Double-1>", lambda e: self._edit_selected_edge())
        btns = ttk.Frame(side)
        btns.pack(fill="x", pady=(4, 0))
        ttk.Button(btns, text="Edit", command=self._edit_selected_edge).pack(side="left")
        ttk.Button(btns, text="Delete", command=self.delete_selected).pack(side="left", padx=4)
        ttk.Label(side, text="Crossing: distance + expected wait for the light", foreground="#666",
                  wraplength=260).pack(anchor="w", pady=(6, 0))

        self.status = ttk.Label(self, relief="sunken", anchor="w", padding=(6, 2))
        self.status.pack(side="bottom", fill="x")

        c = self.canvas
        c.bind("<Button-1>", self.on_click)
        c.bind("<B1-Motion>", self.on_drag)
        c.bind("<ButtonRelease-1>", self.on_release)
        c.bind("<Double-1>", self.on_double)
        c.bind("<Button-3>", self.on_right_click)
        self._bind_view_events()

    def _bind_keys(self):
        self.bind("<Control-n>", lambda e: self.on_new())
        self.bind("<Control-o>", lambda e: self.on_open())
        self.bind("<Control-s>", lambda e: self.on_save())
        self.bind("<Control-S>", lambda e: self.on_save_as())
        self.bind("<Delete>", lambda e: self.delete_selected())
        self.bind("<Escape>", lambda e: self._cancel())
        self.bind("<Return>", lambda e: self._finish_ratio_pick() if self.ratio_picks is not None else None)
        for seq in ("<Control-equal>", "<Control-plus>", "<Control-KP_Add>"):
            self.bind(seq, lambda e: self.zoom_by(1.25))
        for seq in ("<Control-minus>", "<Control-KP_Subtract>"):
            self.bind(seq, lambda e: self.zoom_by(0.8))
        self.bind("<Control-0>", lambda e: self.reset_view())
        self.bind("<Control-f>", lambda e: self.fit_view())
        for key, mode in (("s", "select"), ("n", "node"), ("b", "building"), ("e", "edge"), ("w", "draw"), ("d", "delete")):
            self.bind(f"<KeyPress-{key}>", lambda e, m=mode: self._set_mode(m))

    # ------------------------------------------------------------ helpers
    def _set_mode(self, mode):
        if isinstance(self.focus_get(), (tk.Entry, ttk.Entry)):
            return
        self.mode.set(mode)
        self._mode_changed()

    def _mode_changed(self):
        self.pending_src = None
        self._stop_ratio_pick()
        self._set_cursor()
        self.redraw()

    def _set_cursor(self):
        if self.ratio_picks is not None:
            self.canvas.config(cursor="target")
            return
        cursors = {"select": "arrow", "node": "crosshair", "building": "crosshair", "edge": "hand2", "draw": "pencil",
                   "delete": "X_cursor"}
        self.canvas.config(cursor=cursors[self.mode.get()])

    def _cancel(self):
        if self.ratio_picks is not None:
            self._stop_ratio_pick()
            self._set_cursor()
        self.pending_src = None
        self.selected = None
        self.redraw()

    def _directed_changed(self):
        new = self.directed.get()
        if not new and self.map.directed:
            pairs = {}
            for e in self.map.edges.values():
                key = frozenset((e.src, e.dst))
                if key in pairs:
                    messagebox.showwarning(
                        "Cannot switch", "Some node pairs have edges in both directions.\n"
                        "Delete one of each pair before making the map undirected.")
                    self.directed.set(True)
                    return
                pairs[key] = e
        self.map.directed = new
        self._mark_dirty()

    def _dot_size_changed(self):
        try:
            pct = min(max(int(float(self.dot_size.get())), 10), 300)
        except (ValueError, tk.TclError):
            pct = round(self.map.dot_scale * 100)
        self.dot_size.set(pct)
        if pct / 100 != self.map.dot_scale:
            self.map.dot_scale = pct / 100
            self._mark_dirty()

    def _update_ratio_ui(self):
        r = self.map.length_ratio
        self.ratio_label.config(text=f"(ratio: {r:.4g} per unit of length)" if r
                                else "(no ratio: right-click an edge > Use as length ratio)")
        self.weight_entry.state(["disabled"] if self.by_length.get() else ["!disabled"])

    def _by_length_changed(self):
        if self.by_length.get() and not self.map.length_ratio:
            messagebox.showinfo("Length ratio",
                                "Set a ratio first: right-click an edge whose weight is right and choose "
                                "'Use as length ratio' (or press 'Set ratio from edges').")
            self.by_length.set(False)
        self._update_ratio_ui()

    def _use_edge_as_ratio(self, eid):
        self._set_ratio_from_edges([eid])

    def _set_ratio_from_edges(self, eids) -> bool:
        """Length ratio = average of (weight / length) over the given edges."""
        ratios = []
        for eid in eids:
            e = self.map.edges.get(eid)
            if e is None:
                continue
            length = self.map.edge_length(e)
            if length > 0:
                ratios.append(e.weight / length)
        if not ratios:
            messagebox.showerror("Length ratio", "Pick at least one edge with a non-zero length.")
            return False
        self.map.length_ratio = sum(ratios) / len(ratios)
        self.by_length.set(True)
        self._update_ratio_ui()
        self._mark_dirty()
        if len(ratios) == 1:
            e = self.map.edges[eids[0]]
            a, b = self.map.nodes[e.src].name, self.map.nodes[e.dst].name
            msg = (f"Length ratio from {a}–{b}: distance {fmt(e.weight)} m over length "
                   f"{self.map.edge_length(e):.1f} = {self.map.length_ratio:.4g}.")
        else:
            msg = (f"Length ratio = average of {len(ratios)} edges (min {min(ratios):.4g}, "
                   f"max {max(ratios):.4g}) = {self.map.length_ratio:.4g}.")
        self.status.config(text=msg + " New edges now use it.")
        return True

    def _ratio_button(self):
        if self.ratio_picks is None:
            self._start_ratio_pick()
        else:
            self._finish_ratio_pick()

    def _start_ratio_pick(self):
        if not self.map.edges:
            messagebox.showinfo("Length ratio", "Draw an edge with a known weight first, then pick it.")
            return
        self.ratio_picks = []
        self.pending_src = None
        self.ratio_btn_text.set("Finish (0 picked)")
        self.canvas.config(cursor="target")
        self.canvas.focus_set()
        self.redraw()

    def _finish_ratio_pick(self):
        picks = self.ratio_picks or []
        if not picks:
            self.status.config(text="No edges picked yet. Click edges to add them (Esc to cancel).")
            return
        self._stop_ratio_pick()
        self._set_cursor()
        if not self._set_ratio_from_edges(picks):
            self.redraw()

    def _stop_ratio_pick(self):
        self.ratio_picks = None
        self.ratio_btn_text.set("Set ratio from edges")

    def _mark_dirty(self):
        self.dirty = True
        self.redraw()

    def _update_title(self):
        name = os.path.basename(self.path) if self.path else "Untitled"
        self.title(f"{'*' if self.dirty else ''}{name} - Weighted Map Editor")

    # ------------------------------------------------------------ drawing
    def redraw(self):
        c = self.canvas
        c.delete("all")
        self.draw_background()
        if not self.map.nodes and self.bg_image is None:
            c.create_text(c.winfo_width() / 2, c.winfo_height() / 2, fill="#999",
                          text="Press N (Add Node) and click to place nodes.\n"
                               "Press E (Add Edge), click two nodes to connect them.",
                          justify="center", font=("Segoe UI", 11))

        picks = set(self.ratio_picks or ())
        for e in self.map.edges.values():
            if e.id in picks:
                self.draw_edge(e, COLORS["edge_pick"], width=5)
                continue
            sel = self.selected == ("edge", e.id)
            color = COLORS["edge_sel"] if sel else (COLORS["edge_prob"] if e.is_crossing else COLORS["edge"])
            self.draw_edge(e, color, width=4 if sel else 2)

        for n in self.map.nodes.values():
            if self.pending_src == n.id:
                fill = COLORS["node_pending"]
            elif self.selected == ("node", n.id):
                fill = COLORS["node_sel"]
            else:
                fill = node_fill(n)
            self.draw_node(n, fill)

        self._refresh_tree()
        self._update_status()
        self._update_title()

    def _refresh_tree(self):
        self.tree.delete(*self.tree.get_children())
        arrow = "->" if self.map.directed else "--"
        for e in sorted(self.map.edges.values(), key=lambda e: e.id):
            self.tree.insert("", "end", iid=str(e.id), values=(
                self.map.nodes[e.src].name, f"{arrow} {self.map.nodes[e.dst].name}",
                "crossing" if e.is_crossing else "path", e.label(),
                f"{fmt(round(e.expected_wait(), 1))} s" if e.is_crossing else ""))
        if self.selected and self.selected[0] == "edge":
            iid = str(self.selected[1])
            if self.tree.exists(iid):
                self.tree.selection_set(iid)
                self.tree.see(iid)

    def _update_status(self):
        hints = {
            "select": "Drag nodes to move, drag empty space to pan. Double-click a node to rename "
                      "or an edge to change its distance / make it a crossing.",
            "node": "Click on empty space to add a node.",
            "building": "Click on empty space to add a building (you'll be asked for its name).",
            "edge": ("Click a second node to connect (Esc to cancel)." if self.pending_src is not None
                     else "Click the first node of the new edge."),
            "draw": "Press on a node, draw the path, release on another node. "
                    "Drawing over an existing edge reshapes it.",
            "delete": "Click a node or edge to delete it.",
        }
        hint = hints[self.mode.get()]
        if self.ratio_picks is not None:
            hint = (f"{len(self.ratio_picks)} edges picked. Click edges to add/remove them; "
                    "Enter or 'Finish' to average their distance ÷ length. Esc to cancel.")
        n_prob = sum(e.is_crossing for e in self.map.edges.values())
        n_bld = sum(n.building for n in self.map.nodes.values())
        self.status.config(text=f"{len(self.map.nodes)} nodes ({n_bld} buildings), {len(self.map.edges)} edges "
                                f"({n_prob} crossings)   |   Zoom {self.zoom:.0%}   |   "
                                f"{hint}")

    # ------------------------------------------------------- canvas events
    def on_click(self, event):
        self.canvas.focus_set()
        hit = self.item_at(event.x, event.y)
        mode = self.mode.get()

        if self.ratio_picks is not None:
            if hit and hit[0] == "edge":
                eid = hit[1]
                if eid in self.ratio_picks:
                    self.ratio_picks.remove(eid)
                else:
                    self.ratio_picks.append(eid)
                self.ratio_btn_text.set(f"Finish ({len(self.ratio_picks)} picked)")
                self.redraw()
            else:
                self.status.config(text="That's not an edge. Click edges to pick them (Enter to finish, Esc to cancel).")
            return

        if mode == "node":
            if hit is None:
                self.map.add_node(*self.s2w(event.x, event.y))
                self._mark_dirty()
            elif hit[0] == "node":
                self._start_drag(hit[1])

        elif mode == "building":
            if hit is None:
                x, y = self.s2w(event.x, event.y)
                name = simpledialog.askstring("New building", "Building name:", parent=self)
                if name and name.strip():
                    node = self.map.add_node(x, y, name=name.strip(), building=True)
                    self.selected = ("node", node.id)
                    self._mark_dirty()
            elif hit[0] == "node":
                self._start_drag(hit[1])

        elif mode == "edge":
            if hit is None or hit[0] != "node":
                self.pending_src = None
                self.redraw()
            elif self.pending_src is None:
                self.pending_src = hit[1]
                self.redraw()
            elif hit[1] == self.pending_src:
                self.pending_src = None
                self.redraw()
            else:
                self._create_edge(self.pending_src, hit[1])

        elif mode == "draw":
            if hit and hit[0] == "node":
                self.stroke = {"src": hit[1], "pts": [(event.x, event.y)]}

        elif mode == "delete":
            if hit:
                self._delete(hit)

        else:  # select
            self.selected = hit
            if hit and hit[0] == "node":
                self._start_drag(hit[1])
            elif hit is None:
                self._start_pan(event)
            self.redraw()

    def _start_drag(self, nid):
        self.drag_node = nid
        self.drag_moved = False

    def on_drag(self, event):
        if self.pan_start is not None:
            self._do_pan(event)
            return
        if self.stroke is not None:
            lx, ly = self.stroke["pts"][-1]
            if math.hypot(event.x - lx, event.y - ly) >= 3:
                self.stroke["pts"].append((event.x, event.y))
                self.canvas.create_line(lx, ly, event.x, event.y, fill=COLORS["edge_sel"], width=3,
                                        capstyle="round", tags=("stroke",))
            return
        if self.drag_node is None:
            return
        n = self.map.nodes[self.drag_node]
        n.x, n.y = self.s2w(event.x, event.y)
        self.drag_moved = True
        self.redraw()

    def on_release(self, event):
        if self.pan_start is not None:
            self._end_pan()
        if self.stroke is not None:
            stroke, self.stroke = self.stroke, None
            self.canvas.delete("stroke")
            hit = self.item_at(event.x, event.y)
            if hit and hit[0] == "node" and hit[1] != stroke["src"]:
                self._finish_drawn_edge(stroke["src"], hit[1], stroke["pts"])
            else:
                self.status.config(text="Drawing cancelled: release the stroke on a different node.")
        if self.drag_node is not None and self.drag_moved:
            self._mark_dirty()
        self.drag_node = None

    def on_double(self, event):
        if self.mode.get() != "select":
            return
        hit = self.item_at(event.x, event.y)
        if not hit:
            return
        if hit[0] == "node":
            self._rename_node(hit[1])
        else:
            self._edit_edge(hit[1])

    def on_right_click(self, event):
        hit = self.item_at(event.x, event.y)
        if not hit:
            return
        self.selected = hit
        self.redraw()
        menu = tk.Menu(self, tearoff=False)
        if hit[0] == "node":
            menu.add_command(label="Rename...", command=lambda: self._rename_node(hit[1]))
            is_bld = self.map.nodes[hit[1]].building
            menu.add_command(label="Make regular point" if is_bld else "Make building",
                             command=lambda: self._toggle_building(hit[1]))
            menu.add_command(label="Start edge from here",
                             command=lambda: (self.mode.set("edge"), self._mode_changed(),
                                              setattr(self, "pending_src", hit[1]), self.redraw()))
        else:
            menu.add_command(label="Edit distance / crossing...", command=lambda: self._edit_edge(hit[1]))
            menu.add_command(label="Use as length ratio", command=lambda: self._use_edge_as_ratio(hit[1]))
            if self.map.edges[hit[1]].points:
                menu.add_command(label="Make straight", command=lambda: self._straighten(hit[1]))
            menu.add_command(label="Redraw shape...",
                             command=lambda: (self.mode.set("draw"), self._mode_changed()))
        menu.add_separator()
        menu.add_command(label="Delete", command=lambda: self._delete(hit))
        menu.tk_popup(event.x_root, event.y_root)

    # ---------------------------------------------------------- operations
    def _new_edge_attrs(self, src, dst, points=()) -> dict | None:
        """Weight settings for a new edge: toolbar default or length x ratio; ask if 'Ask each time' is on."""
        if self.by_length.get() and self.map.length_ratio:
            weight = round(self.map.path_length(src, dst, points) * self.map.length_ratio, 2)
        else:
            try:
                weight = float(self.default_weight.get())
            except ValueError:
                messagebox.showerror("Invalid weight",
                                     f"'New edge distance' must be a number (got {self.default_weight.get()!r}).")
                return None
        if self.ask_weight.get():
            a, b = self.map.nodes[src].name, self.map.nodes[dst].name
            dlg = EdgeDialog(self, f"New edge {a} {'->' if self.map.directed else '--'} {b}",
                             default_weight=weight)
            return dlg.result
        # A fixed edge; double-click it later to change.
        return {"kind": FIXED, "weight": weight}

    def _create_edge(self, src, dst, points=None):
        self.pending_src = None
        if self.map.find_edge(src, dst):
            messagebox.showinfo("Edge exists", "These nodes are already connected in that direction.")
            self.redraw()
            return
        attrs = self._new_edge_attrs(src, dst, points or ())
        if not attrs:
            self.redraw()
            return
        edge = self.map.add_edge(src, dst, points=points or [], **attrs)
        self.selected = ("edge", edge.id)
        self._mark_dirty()

    def _finish_drawn_edge(self, src, dst, screen_pts):
        """Turn a freehand stroke into an edge shape (new edge, or reshape an existing one)."""
        # Drop the parts of the stroke inside the two node circles, then simplify.
        na, nb = self.map.nodes[src], self.map.nodes[dst]
        a, b = self.w2s(na.x, na.y), self.w2s(nb.x, nb.y)
        inner = [p for p in screen_pts
                 if math.hypot(p[0] - a[0], p[1] - a[1]) > self.node_radius(na)
                 and math.hypot(p[0] - b[0], p[1] - b[1]) > self.node_radius(nb)]
        simplified = simplify_path([a] + inner + [b], eps=2.5)[1:-1]
        points = [self.s2w(x, y) for x, y in simplified]

        existing = self.map.find_edge(src, dst)
        if existing:
            if existing.src != src:          # undirected edge stored the other way round
                points.reverse()
            existing.points = points
            self.selected = ("edge", existing.id)
            self._mark_dirty()
            self.status.config(text="Edge reshaped.")
        else:
            self._create_edge(src, dst, points)

    def _straighten(self, eid):
        self.map.edges[eid].points = []
        self._mark_dirty()

    def _edit_edge(self, eid):
        edge = self.map.edges[eid]
        a, b = self.map.nodes[edge.src].name, self.map.nodes[edge.dst].name
        dlg = EdgeDialog(self, f"Edit edge {a} {'->' if self.map.directed else '--'} {b}", edge)
        if dlg.result:
            for k, v in dlg.result.items():
                setattr(edge, k, v)
            self._mark_dirty()

    def _edit_selected_edge(self):
        sel = self.tree.selection()
        if sel:
            self._edit_edge(int(sel[0]))

    def _rename_node(self, nid):
        node = self.map.nodes[nid]
        name = simpledialog.askstring("Rename node", "Node name:", initialvalue=node.name, parent=self)
        if name and name.strip() and name.strip() != node.name:
            node.name = name.strip()
            self._mark_dirty()

    def _toggle_building(self, nid):
        node = self.map.nodes[nid]
        node.building = not node.building
        self._mark_dirty()

    def _delete(self, hit):
        kind, ident = hit
        if self.ratio_picks is not None:
            if kind == "edge" and ident in self.ratio_picks:
                self.ratio_picks.remove(ident)
            elif kind == "node":
                self.ratio_picks = [i for i in self.ratio_picks
                                    if ident not in (self.map.edges[i].src, self.map.edges[i].dst)]
            self.ratio_btn_text.set(f"Finish ({len(self.ratio_picks)} picked)")
        if kind == "node":
            self.map.remove_node(ident)
            if self.pending_src == ident:
                self.pending_src = None
        else:
            self.map.remove_edge(ident)
        if self.selected == hit or (kind == "node" and self.selected and self.selected[0] == "edge"
                                    and self.selected[1] not in self.map.edges):
            self.selected = None
        self._mark_dirty()

    def delete_selected(self):
        if isinstance(self.focus_get(), (tk.Entry, ttk.Entry)):
            return
        if self.selected:
            self._delete(self.selected)

    def _tree_selected(self, _event):
        sel = self.tree.selection()
        if sel and self.selected != ("edge", int(sel[0])):
            self.selected = ("edge", int(sel[0]))
            self.redraw()

    # ----------------------------------------------------------- background
    def on_set_background(self):
        path = filedialog.askopenfilename(title="Choose background image", filetypes=IMAGE_TYPES)
        if not path:
            return
        old = self.map.background
        self.map.background = os.path.abspath(path)
        if not self._load_background_image():
            self.map.background = old
            self._load_background_image()
            return
        self.fit_background()
        self.on_adjust_background()

    def fit_background(self):
        if self.bg_image is None:
            return
        self.update_idletasks()
        cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
        self.map.bg_scale = round(min(cw / self.bg_image.width, ch / self.bg_image.height), 3)
        self.zoom, self.off_x, self.off_y = 1.0, 0.0, 0.0
        self._mark_dirty()

    def on_adjust_background(self):
        if self.bg_image is None:
            messagebox.showinfo("Background", "Set a background image first (Background > Set Image...).")
            return
        if self.bg_dialog and self.bg_dialog.winfo_exists():
            self.bg_dialog.destroy()
        self.bg_dialog = BackgroundDialog(self)

    def on_remove_background(self):
        if self.map.background:
            self.map.background = None
            self._load_background_image()
            if self.bg_dialog and self.bg_dialog.winfo_exists():
                self.bg_dialog.destroy()
            self._mark_dirty()

    # ---------------------------------------------------------------- files
    def _confirm_discard(self) -> bool:
        """Return True if it's OK to throw away the current map."""
        if not self.dirty:
            return True
        ans = messagebox.askyesnocancel("Unsaved changes", "Save changes to the current map first?")
        if ans is None:
            return False
        if ans:
            return self.on_save()
        return True

    def _reset(self, new_map: WeightedMap, path: str | None):
        self.map = new_map
        self.path = path
        self.dirty = False
        self.selected = None
        self.pending_src = None
        self.directed.set(new_map.directed)
        self.dot_size.set(round(new_map.dot_scale * 100))
        self.by_length.set(bool(new_map.length_ratio) and self.by_length.get())
        self._update_ratio_ui()
        if self.bg_dialog and self.bg_dialog.winfo_exists():
            self.bg_dialog.destroy()
        self._load_background_image()
        self.update_idletasks()
        if new_map.nodes or self.bg_image is not None:
            self.fit_view()
        else:
            self.reset_view()

    def on_new(self):
        if self._confirm_discard():
            self._reset(WeightedMap(), None)

    def on_clear(self):
        if self.map.nodes and messagebox.askyesno("Clear map", "Remove all nodes and edges?"):
            old = self.map
            self.map = WeightedMap(directed=old.directed, background=old.background,
                                   bg_opacity=old.bg_opacity, bg_scale=old.bg_scale,
                                   dot_scale=old.dot_scale, length_ratio=old.length_ratio)
            self.selected = None
            self.pending_src = None
            self._mark_dirty()

    def on_open(self):
        if not self._confirm_discard():
            return
        path = filedialog.askopenfilename(title="Open map", filetypes=FILETYPES)
        if path:
            self._load_path(path)

    def _load_path(self, path):
        try:
            self._reset(WeightedMap.load(path), path)
        except Exception as exc:  # noqa: BLE001 - show any load problem to the user
            messagebox.showerror("Open failed", f"Could not open {path}:\n{exc}")

    def on_save(self) -> bool:
        if self.path is None:
            return self.on_save_as()
        return self._write(self.path)

    def on_save_as(self) -> bool:
        path = filedialog.asksaveasfilename(
            title="Save map as new file", defaultextension=".json", filetypes=FILETYPES,
            initialfile=os.path.basename(self.path) if self.path else "map.json")
        if not path:
            return False
        return self._write(path)

    def _write(self, path) -> bool:
        try:
            self.map.save(path)
        except OSError as exc:
            messagebox.showerror("Save failed", f"Could not save {path}:\n{exc}")
            return False
        self.path = path
        self.dirty = False
        self.redraw()
        self.status.config(text=f"Saved to {path}")
        return True

    def on_quit(self):
        if self._confirm_discard():
            self.destroy()


if __name__ == "__main__":
    MapEditor(sys.argv[1] if len(sys.argv) > 1 else None).mainloop()
