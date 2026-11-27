"""Weighted map editor (Tkinter).

Run:  python map.py [optional_map.json]

Modes (toolbar or keys):
  Select (S)  - drag nodes, double-click a node to rename / an edge to edit
  Node   (N)  - click empty space to place a node
  Edge   (E)  - click a node, then another node, to connect them (fixed weight by default;
                double-click the edge afterwards to change weight or make it probabilistic)
  Draw   (W)  - press on a node, sketch the edge's path, release on another node
                (drawing between already-connected nodes reshapes that edge)
  Delete (D)  - click a node or edge to delete it
Right-click any node or edge for a context menu. Delete key removes the selection.
Zoom: mouse wheel, Ctrl +/-, Ctrl+0 (100%), Ctrl+F (fit). Pan: drag empty space
(Select mode) or middle-mouse drag (any mode).
Background menu: put a semi-transparent image (e.g. a campus map) behind the graph.
"""

from __future__ import annotations

import itertools
import math
import os
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from weighted_map import FIXED, PROBABILISTIC, Edge, WeightedMap, fmt, simplify_path

try:
    from PIL import Image, ImageTk
except ImportError:  # background images need Pillow: pip install pillow
    Image = ImageTk = None

NODE_R = 18
COLORS = {
    "bg": "#fafafa",
    "node": "#4a90d9",
    "node_sel": "#f5a623",
    "node_pending": "#7ed321",
    "node_outline": "#1f4e79",
    "edge": "#555555",
    "edge_prob": "#c0392b",
    "edge_sel": "#f5a623",
    "label_bg": "#ffffff",
}
FILETYPES = [("Map files", "*.json"), ("All files", "*.*")]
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


def _move_toward(p, q, dist):
    """Point `dist` from p in the direction of q (or p itself if q is closer than that)."""
    d = math.hypot(q[0] - p[0], q[1] - p[1])
    if d <= dist:
        return p
    return p[0] + (q[0] - p[0]) / d * dist, p[1] + (q[1] - p[1]) / d * dist


class EdgeDialog(simpledialog.Dialog):
    """Modal dialog to set an edge's weight (fixed or probabilistic)."""

    def __init__(self, parent, title: str, edge: Edge | None = None):
        self.edge = edge
        self.result: dict | None = None
        super().__init__(parent, title)

    def body(self, master):
        e = self.edge
        self.kind = tk.StringVar(value=e.kind if e else FIXED)
        self.weight = tk.StringVar(value=fmt(e.weight) if e else "1")
        self.low = tk.StringVar(value=fmt(e.low) if e else "1")
        self.high = tk.StringVar(value=fmt(e.high) if e else "5")
        self.p_high = tk.StringVar(value=fmt(e.p_high) if e else "0.5")

        ttk.Radiobutton(master, text="Fixed weight", variable=self.kind,
                        value=FIXED, command=self._toggle).grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(master, text="Weight:").grid(row=1, column=0, sticky="e", padx=(20, 4))
        self.w_entry = ttk.Entry(master, textvariable=self.weight, width=12)
        self.w_entry.grid(row=1, column=1, sticky="w", pady=2)

        ttk.Radiobutton(master, text="Probabilistic weight", variable=self.kind,
                        value=PROBABILISTIC, command=self._toggle).grid(row=2, column=0, columnspan=2,
                                                                        sticky="w", pady=(8, 0))
        self.prob_entries = []
        for r, (label, var) in enumerate([("Low:", self.low), ("High:", self.high),
                                          ("P(high):", self.p_high)], start=3):
            ttk.Label(master, text=label).grid(row=r, column=0, sticky="e", padx=(20, 4))
            ent = ttk.Entry(master, textvariable=var, width=12)
            ent.grid(row=r, column=1, sticky="w", pady=2)
            self.prob_entries.append(ent)

        self.expected = ttk.Label(master, foreground="#666")
        self.expected.grid(row=6, column=0, columnspan=2, sticky="w", pady=(8, 0))
        for v in (self.low, self.high, self.p_high):
            v.trace_add("write", lambda *_: self._update_expected())
        self._toggle()
        return self.w_entry if self.kind.get() == FIXED else self.prob_entries[0]

    def _toggle(self):
        fixed = self.kind.get() == FIXED
        self.w_entry.state(["!disabled"] if fixed else ["disabled"])
        for ent in self.prob_entries:
            ent.state(["disabled"] if fixed else ["!disabled"])
        self._update_expected()

    def _update_expected(self):
        if self.kind.get() == FIXED:
            self.expected.config(text="")
            return
        try:
            lo, hi, p = float(self.low.get()), float(self.high.get()), float(self.p_high.get())
            self.expected.config(text=f"Expected weight: {p * hi + (1 - p) * lo:g}")
        except ValueError:
            self.expected.config(text="Expected weight: —")

    def validate(self):
        try:
            if self.kind.get() == FIXED:
                self.result = {"kind": FIXED, "weight": float(self.weight.get())}
            else:
                lo, hi, p = float(self.low.get()), float(self.high.get()), float(self.p_high.get())
                if lo > hi:
                    raise ValueError("Low must be less than or equal to High.")
                if not 0 <= p <= 1:
                    raise ValueError("P(high) must be between 0 and 1.")
                self.result = {"kind": PROBABILISTIC, "low": lo, "high": hi, "p_high": p}
        except ValueError as exc:
            msg = str(exc) if "must" in str(exc) else "Please enter valid numbers."
            messagebox.showerror("Invalid edge", msg, parent=self)
            self.result = None
            return False
        return True


class MapEditor(tk.Tk):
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
        self.bg_image = None      # original PIL image (RGBA)
        self.bg_photo = None      # rendered Tk image at current opacity/scale
        self._bg_key = None
        self.bg_dialog: BackgroundDialog | None = None
        # View transform: screen = world * zoom + offset
        self.zoom = 1.0
        self.off_x = 0.0
        self.off_y = 0.0
        self.pan_start: tuple[float, float, float, float] | None = None
        self.stroke: dict | None = None   # freehand edge being drawn: {"src": id, "pts": [...]}
        # New-edge defaults
        self.default_weight = tk.StringVar(value="1")
        self.ask_weight = tk.BooleanVar(value=False)

        self._build_menu()
        self._build_toolbar()
        self._build_body()
        self._bind_keys()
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

        toolsm = tk.Menu(menubar, tearoff=False)
        toolsm.add_command(label="Sample Probabilistic Weights...", command=self.on_sample)
        menubar.add_cascade(label="Tools", menu=toolsm)
        self.config(menu=menubar)

    def _build_toolbar(self):
        bar = ttk.Frame(self, padding=(6, 4))
        bar.pack(side="top", fill="x")
        ttk.Label(bar, text="Mode:").pack(side="left")
        for text, value in [("Select (S)", "select"), ("Add Node (N)", "node"),
                            ("Add Edge (E)", "edge"), ("Draw Edge (W)", "draw"),
                            ("Delete (D)", "delete")]:
            ttk.Radiobutton(bar, text=text, value=value, variable=self.mode,
                            command=self._mode_changed).pack(side="left", padx=4)
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Checkbutton(bar, text="Directed", variable=self.directed,
                        command=self._directed_changed).pack(side="left")
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Label(bar, text="New edge weight:").pack(side="left")
        ttk.Entry(bar, textvariable=self.default_weight, width=6).pack(side="left", padx=(4, 6))
        ttk.Checkbutton(bar, text="Ask each time", variable=self.ask_weight).pack(side="left")
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(bar, text="−", width=3, command=lambda: self.zoom_by(0.8)).pack(side="left")
        ttk.Button(bar, text="+", width=3, command=lambda: self.zoom_by(1.25)).pack(side="left", padx=(2, 0))
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(bar, text="Save As New File...", command=self.on_save_as).pack(side="left")

    def _build_body(self):
        paned = ttk.PanedWindow(self, orient="horizontal")
        paned.pack(fill="both", expand=True)

        self.canvas = tk.Canvas(paned, bg=COLORS["bg"], highlightthickness=0)
        paned.add(self.canvas, weight=4)

        side = ttk.Frame(paned, padding=6)
        paned.add(side, weight=1)
        ttk.Label(side, text="Edges", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        cols = ("from", "to", "type", "weight", "exp")
        self.tree = ttk.Treeview(side, columns=cols, show="headings", selectmode="browse")
        for c, heading, w in zip(cols, ("From", "To", "Type", "Weight", "E[w]"), (50, 50, 55, 110, 55)):
            self.tree.heading(c, text=heading)
            self.tree.column(c, width=w, anchor="center", stretch=(c == "weight"))
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self._tree_selected)
        self.tree.bind("<Double-1>", lambda e: self._edit_selected_edge())
        btns = ttk.Frame(side)
        btns.pack(fill="x", pady=(4, 0))
        ttk.Button(btns, text="Edit", command=self._edit_selected_edge).pack(side="left")
        ttk.Button(btns, text="Delete", command=self.delete_selected).pack(side="left", padx=4)
        ttk.Label(side, text="Probabilistic: low | high @ P(high)", foreground="#666",
                  wraplength=260).pack(anchor="w", pady=(6, 0))

        self.status = ttk.Label(self, relief="sunken", anchor="w", padding=(6, 2))
        self.status.pack(side="bottom", fill="x")

        c = self.canvas
        c.bind("<Button-1>", self.on_click)
        c.bind("<B1-Motion>", self.on_drag)
        c.bind("<ButtonRelease-1>", self.on_release)
        c.bind("<Double-1>", self.on_double)
        c.bind("<Button-3>", self.on_right_click)
        c.bind("<Configure>", lambda e: self.redraw())
        # Zoom: mouse wheel (Windows/macOS) and buttons 4/5 (Linux)
        c.bind("<MouseWheel>", lambda e: self.zoom_by(1.15 if e.delta > 0 else 1 / 1.15, e.x, e.y))
        c.bind("<Button-4>", lambda e: self.zoom_by(1.15, e.x, e.y))
        c.bind("<Button-5>", lambda e: self.zoom_by(1 / 1.15, e.x, e.y))
        # Pan: middle-button drag in any mode
        c.bind("<Button-2>", lambda e: self._start_pan(e))
        c.bind("<B2-Motion>", self._do_pan)
        c.bind("<ButtonRelease-2>", lambda e: self._end_pan())

    def _bind_keys(self):
        self.bind("<Control-n>", lambda e: self.on_new())
        self.bind("<Control-o>", lambda e: self.on_open())
        self.bind("<Control-s>", lambda e: self.on_save())
        self.bind("<Control-S>", lambda e: self.on_save_as())
        self.bind("<Delete>", lambda e: self.delete_selected())
        self.bind("<Escape>", lambda e: self._cancel())
        for seq in ("<Control-equal>", "<Control-plus>", "<Control-KP_Add>"):
            self.bind(seq, lambda e: self.zoom_by(1.25))
        for seq in ("<Control-minus>", "<Control-KP_Subtract>"):
            self.bind(seq, lambda e: self.zoom_by(0.8))
        self.bind("<Control-0>", lambda e: self.reset_view())
        self.bind("<Control-f>", lambda e: self.fit_view())
        for key, mode in (("s", "select"), ("n", "node"), ("e", "edge"), ("w", "draw"), ("d", "delete")):
            self.bind(f"<KeyPress-{key}>", lambda e, m=mode: self._set_mode(m))

    # ------------------------------------------------------------ helpers
    def _set_mode(self, mode):
        if isinstance(self.focus_get(), (tk.Entry, ttk.Entry)):
            return
        self.mode.set(mode)
        self._mode_changed()

    def _mode_changed(self):
        self.pending_src = None
        self._set_cursor()
        self.redraw()

    def _set_cursor(self):
        cursors = {"select": "arrow", "node": "crosshair", "edge": "hand2", "draw": "pencil",
                   "delete": "X_cursor"}
        self.canvas.config(cursor=cursors[self.mode.get()])

    def _cancel(self):
        self.pending_src = None
        self.selected = None
        self.redraw()

    # ---------------------------------------------------------- zoom / pan
    def w2s(self, x, y):
        """World (saved) coordinates -> screen (canvas) coordinates."""
        return x * self.zoom + self.off_x, y * self.zoom + self.off_y

    def s2w(self, x, y):
        """Screen (canvas) coordinates -> world (saved) coordinates."""
        return (x - self.off_x) / self.zoom, (y - self.off_y) / self.zoom

    def zoom_by(self, factor, cx=None, cy=None):
        """Zoom by `factor`, keeping the screen point (cx, cy) fixed (default: canvas center)."""
        if cx is None:
            cx, cy = self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2
        new = min(max(self.zoom * factor, 0.05), 20.0)
        if new == self.zoom:
            return
        wx, wy = self.s2w(cx, cy)
        self.zoom = new
        self.off_x, self.off_y = cx - wx * new, cy - wy * new
        self.redraw()

    def reset_view(self):
        self.zoom, self.off_x, self.off_y = 1.0, 0.0, 0.0
        self.redraw()

    def fit_view(self):
        """Zoom and pan so every node (and the background image) is visible."""
        xs = [n.x for n in self.map.nodes.values()]
        ys = [n.y for n in self.map.nodes.values()]
        if self.bg_image is not None:
            xs += [0, self.bg_image.width * self.map.bg_scale]
            ys += [0, self.bg_image.height * self.map.bg_scale]
        if not xs:
            return self.reset_view()
        pad = NODE_R + 30
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
        z = min((cw - 2 * pad) / max(x1 - x0, 1), (ch - 2 * pad) / max(y1 - y0, 1))
        self.zoom = min(max(z, 0.05), 20.0)
        self.off_x = cw / 2 - (x0 + x1) / 2 * self.zoom
        self.off_y = ch / 2 - (y0 + y1) / 2 * self.zoom
        self.redraw()

    def _start_pan(self, event):
        self.pan_start = (event.x, event.y, self.off_x, self.off_y)
        self.canvas.config(cursor="fleur")

    def _end_pan(self):
        self.pan_start = None
        self._set_cursor()

    def _do_pan(self, event):
        if self.pan_start is None:
            return
        sx, sy, ox, oy = self.pan_start
        self.off_x, self.off_y = ox + event.x - sx, oy + event.y - sy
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

    def _mark_dirty(self):
        self.dirty = True
        self.redraw()

    def _update_title(self):
        name = os.path.basename(self.path) if self.path else "Untitled"
        self.title(f"{'*' if self.dirty else ''}{name} - Weighted Map Editor")

    def item_at(self, x, y):
        """Return ('node', id), ('edge', id) or None for the canvas point."""
        node = edge = None
        for item in reversed(self.canvas.find_overlapping(x - 3, y - 3, x + 3, y + 3)):
            for tag in self.canvas.gettags(item):
                if tag.startswith("node:") and node is None:
                    node = int(tag[5:])
                elif tag.startswith("edge:") and edge is None:
                    edge = int(tag[5:])
        if node is not None:
            return ("node", node)
        if edge is not None:
            return ("edge", edge)
        return None

    # ------------------------------------------------------------ drawing
    def _edge_geometry(self, e: Edge):
        """Screen polyline [x0, y0, x1, y1, ...] for the edge, and where to put its label."""
        ax, ay = self.w2s(self.map.nodes[e.src].x, self.map.nodes[e.src].y)
        bx, by = self.w2s(self.map.nodes[e.dst].x, self.map.nodes[e.dst].y)
        if e.points:
            pts = [(ax, ay)] + [self.w2s(x, y) for x, y in e.points] + [(bx, by)]
        else:
            # Straight edge; offset sideways if a reverse edge exists (directed maps only).
            dist = math.hypot(bx - ax, by - ay) or 1
            ux, uy = (bx - ax) / dist, (by - ay) / dist
            off = 0
            if self.map.directed and any(o.src == e.dst and o.dst == e.src and not o.points
                                         for o in self.map.edges.values()):
                off = 7
            ax, ay, bx, by = ax - uy * off, ay + ux * off, bx - uy * off, by + ux * off
            pts = [(ax, ay), (bx, by)]
        # Trim both ends so the line starts/ends at the node circles.
        pts[0] = _move_toward(pts[0], pts[1], NODE_R)
        pts[-1] = _move_toward(pts[-1], pts[-2], NODE_R)

        # Label goes at the halfway point along the path, nudged off the line.
        segments = list(itertools.pairwise(pts))
        lengths = [math.hypot(x2 - x1, y2 - y1) for (x1, y1), (x2, y2) in segments]
        half = sum(lengths) / 2
        for i, (((x1, y1), (x2, y2)), s) in enumerate(zip(segments, lengths)):
            if half <= s or i == len(segments) - 1:
                t = min(half / s, 1.0) if s else 0.0
                nx, ny = (-(y2 - y1) / s, (x2 - x1) / s) if s else (0.0, -1.0)
                label = (x1 + (x2 - x1) * t + nx * 12, y1 + (y2 - y1) * t + ny * 12)
                break
            half -= s
        return [c for p in pts for c in p], label

    def redraw(self):
        c = self.canvas
        c.delete("all")
        bg = self._background_photo()
        if bg:
            photo, bx, by = bg
            c.create_image(bx, by, anchor="nw", image=photo, tags=("bg",))
        if not self.map.nodes and self.bg_image is None:
            c.create_text(c.winfo_width() / 2, c.winfo_height() / 2, fill="#999",
                          text="Press N (Add Node) and click to place nodes.\n"
                               "Press E (Add Edge), click two nodes to connect them.",
                          justify="center", font=("Segoe UI", 11))

        for e in self.map.edges.values():
            tag = f"edge:{e.id}"
            sel = self.selected == ("edge", e.id)
            color = COLORS["edge_sel"] if sel else (COLORS["edge_prob"] if e.is_probabilistic else COLORS["edge"])
            coords, (mx, my) = self._edge_geometry(e)
            smooth = bool(e.points)
            c.create_line(*coords, fill=color, width=4 if sel else 2, smooth=smooth, splinesteps=16,
                          dash=(6, 3) if e.is_probabilistic else (), capstyle="round", joinstyle="round",
                          arrow="last" if self.map.directed else "none", arrowshape=(12, 14, 5),
                          tags=(tag,))
            # Wide invisible line makes edges easier to click.
            c.create_line(*coords, width=10, fill="", smooth=smooth, splinesteps=16, tags=(tag,))
            txt = c.create_text(mx, my, text=e.label(), fill=color, font=("Segoe UI", 9, "bold"), tags=(tag,))
            bx = c.bbox(txt)
            bg = c.create_rectangle(bx[0] - 3, bx[1] - 1, bx[2] + 3, bx[3] + 1,
                                    fill=COLORS["label_bg"], outline=color, tags=(tag,))
            c.tag_lower(bg, txt)

        for n in self.map.nodes.values():
            if self.pending_src == n.id:
                fill = COLORS["node_pending"]
            elif self.selected == ("node", n.id):
                fill = COLORS["node_sel"]
            else:
                fill = COLORS["node"]
            tag = f"node:{n.id}"
            x, y = self.w2s(n.x, n.y)
            c.create_oval(x - NODE_R, y - NODE_R, x + NODE_R, y + NODE_R,
                          fill=fill, outline=COLORS["node_outline"], width=2, tags=(tag,))
            c.create_text(x, y, text=n.name, fill="white", font=("Segoe UI", 10, "bold"), tags=(tag,))

        self._refresh_tree()
        self._update_status()
        self._update_title()

    def _refresh_tree(self):
        self.tree.delete(*self.tree.get_children())
        arrow = "->" if self.map.directed else "--"
        for e in sorted(self.map.edges.values(), key=lambda e: e.id):
            weight = (f"{fmt(e.low)} | {fmt(e.high)} @ {fmt(e.p_high)}" if e.is_probabilistic
                      else fmt(e.weight))
            self.tree.insert("", "end", iid=str(e.id), values=(
                self.map.nodes[e.src].name, f"{arrow} {self.map.nodes[e.dst].name}",
                "prob" if e.is_probabilistic else "fixed", weight, f"{e.expected():.3g}"))
        if self.selected and self.selected[0] == "edge":
            iid = str(self.selected[1])
            if self.tree.exists(iid):
                self.tree.selection_set(iid)
                self.tree.see(iid)

    def _update_status(self):
        hints = {
            "select": "Drag nodes to move, drag empty space to pan. Double-click a node to rename "
                      "or an edge to change its weight/type.",
            "node": "Click on empty space to add a node.",
            "edge": ("Click a second node to connect (Esc to cancel)." if self.pending_src is not None
                     else "Click the first node of the new edge."),
            "draw": "Press on a node, draw the path, release on another node. "
                    "Drawing over an existing edge reshapes it.",
            "delete": "Click a node or edge to delete it.",
        }
        n_prob = sum(e.is_probabilistic for e in self.map.edges.values())
        self.status.config(text=f"{len(self.map.nodes)} nodes, {len(self.map.edges)} edges "
                                f"({n_prob} probabilistic)   |   Zoom {self.zoom:.0%}   |   "
                                f"{hints[self.mode.get()]}")

    # ------------------------------------------------------- canvas events
    def on_click(self, event):
        self.canvas.focus_set()
        hit = self.item_at(event.x, event.y)
        mode = self.mode.get()

        if mode == "node":
            if hit is None:
                self.map.add_node(*self.s2w(event.x, event.y))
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
            menu.add_command(label="Start edge from here",
                             command=lambda: (self.mode.set("edge"), self._mode_changed(),
                                              setattr(self, "pending_src", hit[1]), self.redraw()))
        else:
            menu.add_command(label="Edit weight / type...", command=lambda: self._edit_edge(hit[1]))
            if self.map.edges[hit[1]].points:
                menu.add_command(label="Make straight", command=lambda: self._straighten(hit[1]))
            menu.add_command(label="Redraw shape...",
                             command=lambda: (self.mode.set("draw"), self._mode_changed()))
        menu.add_separator()
        menu.add_command(label="Delete", command=lambda: self._delete(hit))
        menu.tk_popup(event.x_root, event.y_root)

    # ---------------------------------------------------------- operations
    def _new_edge_attrs(self, src, dst) -> dict | None:
        """Weight settings for a new edge: toolbar default, or ask if 'Ask each time' is on."""
        if self.ask_weight.get():
            a, b = self.map.nodes[src].name, self.map.nodes[dst].name
            dlg = EdgeDialog(self, f"New edge {a} {'->' if self.map.directed else '--'} {b}")
            return dlg.result
        # Default: a fixed edge with the toolbar's weight. Double-click it later to change.
        try:
            return {"kind": FIXED, "weight": float(self.default_weight.get())}
        except ValueError:
            messagebox.showerror("Invalid weight",
                                 f"'New edge weight' must be a number (got {self.default_weight.get()!r}).")
            return None

    def _create_edge(self, src, dst, points=None):
        self.pending_src = None
        if self.map.find_edge(src, dst):
            messagebox.showinfo("Edge exists", "These nodes are already connected in that direction.")
            self.redraw()
            return
        attrs = self._new_edge_attrs(src, dst)
        if not attrs:
            self.redraw()
            return
        edge = self.map.add_edge(src, dst, points=points or [], **attrs)
        self.selected = ("edge", edge.id)
        self._mark_dirty()

    def _finish_drawn_edge(self, src, dst, screen_pts):
        """Turn a freehand stroke into an edge shape (new edge, or reshape an existing one)."""
        # Drop the parts of the stroke inside the two node circles, then simplify.
        a = self.w2s(self.map.nodes[src].x, self.map.nodes[src].y)
        b = self.w2s(self.map.nodes[dst].x, self.map.nodes[dst].y)
        inner = [p for p in screen_pts
                 if math.hypot(p[0] - a[0], p[1] - a[1]) > NODE_R
                 and math.hypot(p[0] - b[0], p[1] - b[1]) > NODE_R]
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

    def _delete(self, hit):
        kind, ident = hit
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

    def on_sample(self):
        if not self.map.edges:
            messagebox.showinfo("Sample", "The map has no edges yet.")
            return
        sample = self.map.sample_weights()
        arrow = "->" if self.map.directed else "--"
        lines = []
        for eid, w in sorted(sample.items()):
            e = self.map.edges[eid]
            tag = "  (prob)" if e.is_probabilistic else ""
            lines.append(f"{self.map.nodes[e.src].name} {arrow} {self.map.nodes[e.dst].name}: {fmt(w)}{tag}")
        lines.append(f"\nTotal sampled weight: {fmt(sum(sample.values()))}")
        messagebox.showinfo("Sampled edge weights", "\n".join(lines))

    # ----------------------------------------------------------- background
    def _background_photo(self):
        """(Tk image, screen x, screen y) for the visible part of the background, or None.

        Only the on-screen part of the image is cropped and resized, so zooming far in
        on a large image stays fast. Result is cached until the view changes.
        """
        if self.bg_image is None:
            return None
        cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
        key = (self.map.bg_opacity, self.map.bg_scale, self.zoom, self.off_x, self.off_y, cw, ch)
        if key == self._bg_key:
            return self.bg_photo
        self._bg_key = key
        self.bg_photo = None

        img = self.bg_image
        k = self.map.bg_scale * self.zoom             # source pixels -> screen pixels
        # Visible canvas rectangle in source-image pixel coordinates.
        sx0 = max(0, math.floor(-self.off_x / k))
        sy0 = max(0, math.floor(-self.off_y / k))
        sx1 = min(img.width, math.ceil((cw - self.off_x) / k))
        sy1 = min(img.height, math.ceil((ch - self.off_y) / k))
        if sx1 <= sx0 or sy1 <= sy0:
            return None                               # image is entirely off-screen
        crop = img.crop((sx0, sy0, sx1, sy1))
        size = (max(1, round((sx1 - sx0) * k)), max(1, round((sy1 - sy0) * k)))
        if size != crop.size:
            crop = crop.resize(size, Image.BILINEAR)
        # Scale the alpha channel; keeps any transparency the image already has.
        crop.putalpha(crop.getchannel("A").point(lambda a: round(a * self.map.bg_opacity)))
        self.bg_photo = (ImageTk.PhotoImage(crop), sx0 * k + self.off_x, sy0 * k + self.off_y)
        return self.bg_photo

    def _load_background_image(self) -> bool:
        """Load self.map.background into memory. Returns False (and clears it) on failure."""
        self.bg_image, self.bg_photo, self._bg_key = None, None, None
        path = self.map.background
        if not path:
            return True
        if Image is None:
            messagebox.showerror("Pillow needed", "Background images need Pillow.\nRun: pip install pillow")
            self.map.background = None
            return False
        try:
            with Image.open(path) as im:
                self.bg_image = im.convert("RGBA")
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("Background image", f"Could not load background image:\n{path}\n\n{exc}")
            self.map.background = None
            return False
        return True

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
                                   bg_opacity=old.bg_opacity, bg_scale=old.bg_scale)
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
