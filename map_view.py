"""Shared map rendering for the editor (map.py) and the route finder (route_finder.py).

`MapViewMixin` adds zoom/pan, the semi-transparent background image, hit testing,
and node/edge drawing to a Tk class that has `self.canvas`, `self.map` and `redraw()`.
"""

from __future__ import annotations

import itertools
import math
from tkinter import messagebox

from weighted_map import Edge, Node

try:
    from PIL import Image, ImageTk
except ImportError:  # background images need Pillow: pip install pillow
    Image = ImageTk = None

NODE_R = 18
BUILDING_R = 28
COLORS = {
    "bg": "#fafafa",
    "node": "#4a90d9",
    "node_sel": "#f5a623",
    "node_pending": "#7ed321",
    "node_outline": "#1f4e79",
    "building": "#8e44ad",
    "building_outline": "#4a235a",
    "edge": "#555555",
    "edge_prob": "#c0392b",
    "edge_sel": "#f5a623",
    "edge_pick": "#16a085",
    "label_bg": "#ffffff",
}
FILETYPES = [("Map files", "*.json"), ("All files", "*.*")]
MIN_ZOOM, MAX_ZOOM = 0.05, 20.0


def node_fill(n: Node) -> str:
    """Default (unselected) fill color for a node."""
    return COLORS["building"] if n.building else COLORS["node"]


def _move_toward(p, q, dist):
    """Point `dist` from p in the direction of q (or p itself if q is closer than that)."""
    d = math.hypot(q[0] - p[0], q[1] - p[1])
    if d <= dist:
        return p
    return p[0] + (q[0] - p[0]) / d * dist, p[1] + (q[1] - p[1]) / d * dist


class MapViewMixin:
    """Zoom/pan, background image and drawing. Call `_init_view()` before using it."""

    # ------------------------------------------------------------- setup
    def _init_view(self):
        self.bg_image = None      # original PIL image (RGBA)
        self.bg_photo = None      # (Tk image, x, y) for the visible part at current view
        self._bg_key = None
        # View transform: screen = world * zoom + offset
        self.zoom = 1.0
        self.off_x = 0.0
        self.off_y = 0.0
        self.pan_start: tuple[float, float, float, float] | None = None
        self._fit_pending = False

    def _bind_view_events(self):
        """Resize handling, mouse wheel zoom and middle-button pan on self.canvas."""
        c = self.canvas
        c.bind("<Configure>", lambda e: self.fit_view() if self._fit_pending else self.redraw())
        c.bind("<MouseWheel>", lambda e: self.zoom_by(1.15 if e.delta > 0 else 1 / 1.15, e.x, e.y))
        c.bind("<Button-4>", lambda e: self.zoom_by(1.15, e.x, e.y))      # Linux
        c.bind("<Button-5>", lambda e: self.zoom_by(1 / 1.15, e.x, e.y))  # Linux
        c.bind("<Button-2>", lambda e: self._start_pan(e))
        c.bind("<B2-Motion>", self._do_pan)
        c.bind("<ButtonRelease-2>", lambda e: self._end_pan())

    def _set_cursor(self):
        self.canvas.config(cursor="arrow")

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
        new = min(max(self.zoom * factor, MIN_ZOOM), MAX_ZOOM)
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
        pad = BUILDING_R * self.map.dot_scale + 30
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
        if cw <= 2 * pad or ch <= 2 * pad:
            # Window not laid out yet (canvas reports ~1x1): fit once it gets its real size.
            self._fit_pending = True
            self.redraw()
            return
        self._fit_pending = False
        z = min((cw - 2 * pad) / max(x1 - x0, 1), (ch - 2 * pad) / max(y1 - y0, 1))
        self.zoom = min(max(z, MIN_ZOOM), MAX_ZOOM)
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

    # --------------------------------------------------------- hit testing
    def node_radius(self, n: Node) -> float:
        """On-screen radius of a node, after the map's dot-size setting."""
        return (BUILDING_R if n.building else NODE_R) * self.map.dot_scale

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
        na, nb = self.map.nodes[e.src], self.map.nodes[e.dst]
        ax, ay = self.w2s(na.x, na.y)
        bx, by = self.w2s(nb.x, nb.y)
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
        pts[0] = _move_toward(pts[0], pts[1], self.node_radius(na))
        pts[-1] = _move_toward(pts[-1], pts[-2], self.node_radius(nb))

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

    def draw_background(self):
        bg = self._background_photo()
        if bg:
            photo, bx, by = bg
            self.canvas.create_image(bx, by, anchor="nw", image=photo, tags=("bg",))

    def draw_edge(self, e: Edge, color: str, width: float = 2, label: str | None = None,
                  label_color: str | None = None):
        """Draw one edge (dashed if probabilistic) with a boxed label."""
        c = self.canvas
        tag = f"edge:{e.id}"
        coords, (mx, my) = self._edge_geometry(e)
        smooth = bool(e.points)
        c.create_line(*coords, fill=color, width=width, smooth=smooth, splinesteps=16,
                      dash=(6, 3) if e.is_probabilistic else (), capstyle="round", joinstyle="round",
                      arrow="last" if self.map.directed else "none", arrowshape=(12, 14, 5),
                      tags=(tag,))
        # Wide invisible line makes edges easier to click.
        c.create_line(*coords, width=10, fill="", smooth=smooth, splinesteps=16, tags=(tag,))
        label_color = label_color or color
        txt = c.create_text(mx, my, text=e.label() if label is None else label, fill=label_color,
                            font=("Segoe UI", 9, "bold"), tags=(tag,))
        bx = c.bbox(txt)
        box = c.create_rectangle(bx[0] - 3, bx[1] - 1, bx[2] + 3, bx[3] + 1,
                                 fill=COLORS["label_bg"], outline=label_color, tags=(tag,))
        c.tag_lower(box, txt)

    def draw_node(self, n: Node, fill: str, outline: str | None = None, width: float = 2):
        tag = f"node:{n.id}"
        x, y = self.w2s(n.x, n.y)
        c = self.canvas
        s = self.map.dot_scale
        r = self.node_radius(n)
        width = max(1, width * min(s, 1))
        if outline is None:
            outline = COLORS["building_outline"] if n.building else COLORS["node_outline"]
        if not n.building:
            c.create_oval(x - r, y - r, x + r, y + r, fill=fill, outline=outline, width=width, tags=(tag,))
            if r >= 9:   # too small to fit the name otherwise
                c.create_text(x, y, text=n.name, fill="white",
                              font=("Segoe UI", max(6, round(10 * s)), "bold"), tags=(tag,))
            return
        # Building: larger circle with a building glyph, full name in a box underneath.
        c.create_oval(x - r, y - r, x + r, y + r, fill=fill, outline=outline, width=width + 1, tags=(tag,))
        if r >= 10:
            c.create_text(x, y, text="🏛", fill="white",
                          font=("Segoe UI Emoji", max(6, round(14 * s))), tags=(tag,))
        txt = c.create_text(x, y + r + 10, text=n.name, fill=outline,
                            font=("Segoe UI", 10, "bold"), tags=(tag,))
        bx = c.bbox(txt)
        box = c.create_rectangle(bx[0] - 4, bx[1] - 1, bx[2] + 4, bx[3] + 1,
                                 fill=COLORS["label_bg"], outline=outline, tags=(tag,))
        c.tag_lower(box, txt)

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
