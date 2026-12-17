"""Route finder: open a saved map and find the fastest route between two nodes with BFS.

Run:  python route_finder.py [map.json]

Click a node to set the start, click another to set the goal: the route is found
right away. Clicking again starts over from the clicked node. Right-click a node to
make it the goal. You can also pick Start/Goal from the lists on the right.

Buildings can be the start or the goal. A route may pass through a building only if the
walk through it has some length: going in and coming out both on 0 m edges (door stubs)
would be a free jump between doors, so that is not allowed.

Search: breadth-first search with relaxation. Nodes are explored level by level from
a FIFO queue; whenever a cheaper way to reach a node is found, the node is queued again
so the improvement spreads. The result is the cheapest (fastest) route, not just the
one with the fewest stops.

Costs are walking times: each edge's distance (m) divided by the walking speed (m/s).
Street crossings add their expected wait for the walk signal.
"""

from __future__ import annotations

import math
import os
import sys
import time
import tkinter as tk
from collections import deque
from dataclasses import dataclass, field
from tkinter import filedialog, messagebox, ttk

from map_view import COLORS, FILETYPES, MapViewMixin, node_fill
from weighted_map import Edge, WeightedMap, fmt, fmt_time

# ---------------------------------------------------------------- search

DEFAULT_SPEED = 1.6   # m/s, a brisk walking pace (~5.8 km/h)


@dataclass
class SearchResult:
    path: list[int] | None          # node ids from start to goal, or None if unreachable
    edges: list[int]                # edge ids along the path
    cost: float                     # total cost (inf if unreachable)
    weights: dict[int, float]       # weight used for every edge during this search
    complete: bool = True           # False if the search was stopped early
    stats: dict[str, int] = field(default_factory=dict)
    note: str = ""                  # explanation when no route could be computed


def bfs_shortest_path(m: WeightedMap, start: int, goal: int, weights: dict[int, float],
                      trace: list | None = None) -> SearchResult:
    """Cheapest path from `start` to `goal` using breadth-first search with relaxation.

    Nodes are explored in FIFO (breadth-first) order. Plain BFS would stop at the route
    with the fewest edges; to find the *cheapest* route, whenever a node is reached by a
    cheaper path than before, its cost and parent are updated and it is queued again so
    its neighbours get the improvement too. When the queue empties, every cost is final.

    Buildings: a route may start or end at one, and may pass through one, but not on a
    0 m pass: entering on a 0 m edge (a door stub) and leaving on another 0 m edge would
    jump between the building's doors for free. So the search state is (node, came in
    through a 0 m door): a building reached that way can only be left on an edge with
    some length. Ordinary nodes are always (node, False).

    `weights` maps edge id -> cost. Negative weights are allowed, but a cycle with a
    negative total (any negative edge in an undirected map is one: go back and forth)
    makes "cheapest" meaningless; that is detected and reported instead of looping.

    If `trace` is a list, every step is appended to it so the search can be replayed:
      ("visit", u, cost)                                        u taken from the front of the queue
      ("check", u, v, edge_id, new_cost, improved, queued, old) edge u->v examined
    """
    stats = {"nodes_visited": 0, "edges_checked": 0, "improvements": 0, "requeued": 0}

    # Adjacency list: node -> [(neighbour, edge)].
    adj: dict[int, list[tuple[int, Edge]]] = {nid: [] for nid in m.nodes}
    for e in m.edges.values():
        adj[e.src].append((e.dst, e))
        if not m.directed:
            adj[e.dst].append((e.src, e))

    State = tuple[int, bool]
    s0: State = (start, False)
    cost: dict[State, float] = {s0: 0.0}             # best known cost to each state
    parent: dict[State, tuple[State, int]] = {}      # state -> (previous state, edge id)
    queue = deque([s0])
    in_queue = {s0}
    times_queued = {s0: 1}
    limit = 2 * len(m.nodes)  # without a negative cycle a state never needs queueing more often

    while queue:
        su = queue.popleft()
        u, at_door = su
        in_queue.discard(su)
        stats["nodes_visited"] += 1
        if trace is not None:
            trace.append(("visit", u, cost[su]))
        for v, e in adj[u]:
            if at_door and e.weight == 0:            # 0 m in and 0 m out: no free jump through
                continue
            sv: State = (v, m.nodes[v].building and e.weight == 0)
            stats["edges_checked"] += 1
            new_cost = cost[su] + weights[e.id]
            old = cost.get(sv, math.inf)
            improved = new_cost < old
            queued = False
            if improved:
                if sv == s0:                         # cheaper way back to start: negative cycle
                    return SearchResult(None, [], math.inf, weights, True, stats,
                                        note="Negative-weight cycle: no cheapest route exists.")
                if sv in cost:
                    stats["improvements"] += 1
                cost[sv] = new_cost
                parent[sv] = (su, e.id)
                if sv not in in_queue:
                    times_queued[sv] = times_queued.get(sv, 0) + 1
                    if times_queued[sv] > limit:
                        return SearchResult(None, [], math.inf, weights, True, stats,
                                            note="Negative-weight cycle: no cheapest route exists.")
                    if times_queued[sv] > 1:
                        stats["requeued"] += 1
                    queue.append(sv)
                    in_queue.add(sv)
                    queued = True
            if trace is not None:
                trace.append(("check", u, v, e.id, new_cost, improved, queued, old))

    ends = [s for s in ((goal, False), (goal, True)) if s in cost]
    if not ends:
        return SearchResult(None, [], math.inf, weights, True, stats)
    end = min(ends, key=cost.__getitem__)
    # Walk the parent links back from the goal to rebuild the route.
    states, edges = [end], []
    while states[-1] != s0:
        prev, eid = parent[states[-1]]
        states.append(prev)
        edges.append(eid)
    states.reverse()
    edges.reverse()
    return SearchResult([n for n, _ in states], edges, cost[end], weights, True, stats)


# -------------------------------------------------------------------- GUI

ROUTE = {
    "start": "#27ae60",
    "goal": "#c0392b",
    "path": "#8e44ad",
    "faded_edge": "#c4c4c4",
    "faded_label": "#9a9a9a",
    "faded_node": "#9db8d6",
    # search animation
    "current": "#e67e22",       # node being visited
    "queued": "#d4ac0d",        # waiting in the queue
    "done": "#2e86c1",          # visited (taken off the queue)
    "tree": "#bb8fce",          # best known way to reach each node so far
    "check_better": "#27ae60",  # edge being checked: found a cheaper cost
    "check_worse": "#e67e22",   # edge being checked: not cheaper
}


class SearchAnimation:
    """Replays a BFS trace one step at a time, tracking what the search knows."""

    def __init__(self, trace: list, start: int, result: SearchResult):
        self.trace = trace
        self.result = result
        self.i = 0
        self.cost: dict[int, float] = {start: 0.0}
        self.parent_edge: dict[int, int] = {}       # node -> edge id of its best-known parent link
        self.queue: deque[int] = deque([start])
        self.visited: set[int] = set()
        self.current: int | None = None
        self.edge: tuple[int, bool] | None = None   # (edge id, improved) being checked
        self.message = "Start node goes into the queue with cost 0."

    @property
    def done(self) -> bool:
        return self.i >= len(self.trace)

    def step(self, names) -> None:
        ev = self.trace[self.i]
        self.i += 1
        if ev[0] == "visit":
            _, u, cost_u = ev
            self.queue.popleft()
            self.visited.add(u)
            self.current, self.edge = u, None
            self.message = (f"Take {names[u].name} off the front of the queue "
                            f"(time {fmt_time(cost_u)}) and check its neighbours.")
        else:
            _, u, v, eid, new_cost, improved, queued, old = ev
            self.current, self.edge = u, (eid, improved)
            calc = f"{names[u].name} → {names[v].name}: {fmt_time(new_cost)}"
            old_txt = "∞ (not reached yet)" if old == math.inf else fmt_time(old)
            if improved:
                # A building can have two costs (came in by a door or not); show the lower.
                self.cost[v] = min(self.cost.get(v, math.inf), new_cost)
                self.parent_edge[v] = eid
                if queued:
                    self.queue.append(v)
                self.message = (f"{calc} is faster than {old_txt}. Update {names[v].name}"
                                + (" and add it to the queue." if queued else " (already queued)."))
            else:
                self.message = f"{calc} is not faster than {old_txt}. Ignore."


class RouteFinder(MapViewMixin, tk.Tk):
    def __init__(self, path: str | None = None):
        super().__init__()
        self.geometry("1150x720")
        self.minsize(760, 480)
        self.title("Route Finder")

        self.map = WeightedMap()
        self.path: str | None = None
        self._init_view()
        self.start: int | None = None
        self.goal: int | None = None
        self.result: SearchResult | None = None
        self._elapsed = 0.0
        self.walk_speed = tk.StringVar(value=fmt(DEFAULT_SPEED))   # m/s
        self.start_var = tk.StringVar()
        self.goal_var = tk.StringVar()
        self._label_to_id: dict[str, int] = {}
        # Search animation
        self.animate = tk.BooleanVar(value=True)
        self.speed = tk.DoubleVar(value=4)           # steps per second
        self.play_text = tk.StringVar(value="Pause")
        self.anim: SearchAnimation | None = None
        self.anim_playing = False
        self._after_id = None

        self._build_menu()
        self._build_body()
        self._bind_keys()

        if path:
            self._load_path(path)
        else:
            self.after(150, self.on_open)
        self.redraw()

    # ------------------------------------------------------------------ UI
    def _build_menu(self):
        menubar = tk.Menu(self)
        filem = tk.Menu(menubar, tearoff=False)
        filem.add_command(label="Open Map...", accelerator="Ctrl+O", command=self.on_open)
        filem.add_command(label="Reload Map", accelerator="F5", command=self.on_reload)
        filem.add_separator()
        filem.add_command(label="Exit", command=self.destroy)
        menubar.add_cascade(label="File", menu=filem)

        viewm = tk.Menu(menubar, tearoff=False)
        viewm.add_command(label="Zoom In", accelerator="Ctrl+=", command=lambda: self.zoom_by(1.25))
        viewm.add_command(label="Zoom Out", accelerator="Ctrl+-", command=lambda: self.zoom_by(0.8))
        viewm.add_command(label="Actual Size (100%)", accelerator="Ctrl+0", command=self.reset_view)
        viewm.add_command(label="Fit Everything", accelerator="Ctrl+F", command=self.fit_view)
        menubar.add_cascade(label="View", menu=viewm)
        self.config(menu=menubar)

    def _build_body(self):
        paned = ttk.PanedWindow(self, orient="horizontal")
        paned.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(paned, bg=COLORS["bg"], highlightthickness=0)
        paned.add(self.canvas, weight=4)

        side = ttk.Frame(paned, padding=8)
        paned.add(side, weight=1)
        side.columnconfigure(1, weight=1)
        bold = ("Segoe UI", 10, "bold")

        ttk.Label(side, text="Route", font=bold).grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(side, text="Start:").grid(row=1, column=0, sticky="e", padx=(0, 4), pady=2)
        self.start_box = ttk.Combobox(side, textvariable=self.start_var, state="readonly", width=16)
        self.start_box.grid(row=1, column=1, sticky="ew", pady=2)
        ttk.Label(side, text="Goal:").grid(row=2, column=0, sticky="e", padx=(0, 4), pady=2)
        self.goal_box = ttk.Combobox(side, textvariable=self.goal_var, state="readonly", width=16)
        self.goal_box.grid(row=2, column=1, sticky="ew", pady=2)
        self.start_box.bind("<<ComboboxSelected>>", lambda e: self._picked_from_box("start"))
        self.goal_box.bind("<<ComboboxSelected>>", lambda e: self._picked_from_box("goal"))

        opts = ttk.Frame(side)
        opts.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(8, 2))
        opts.columnconfigure(1, weight=1)
        ttk.Label(opts, text="Walking speed:").grid(row=0, column=0, sticky="e", padx=(0, 4), pady=2)
        sp = ttk.Frame(opts)
        sp.grid(row=0, column=1, sticky="w")
        speed_box = ttk.Spinbox(sp, from_=0.3, to=5, increment=0.1, width=5, textvariable=self.walk_speed,
                                command=self._speed_changed)
        speed_box.pack(side="left")
        speed_box.bind("<Return>", lambda e: (self._speed_changed(), "break")[1])
        speed_box.bind("<FocusOut>", lambda e: self._speed_changed())
        self.speed_note = ttk.Label(sp, foreground="#666")
        self.speed_note.pack(side="left", padx=(4, 0))
        self._speed = DEFAULT_SPEED
        self._update_speed_note()

        btns = ttk.Frame(side)
        btns.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(8, 4))
        ttk.Button(btns, text="Find Route (BFS)", command=self.find_route).pack(side="left")
        ttk.Button(btns, text="Swap", command=self.swap).pack(side="left", padx=4)
        ttk.Button(btns, text="Clear", command=self.clear).pack(side="left")

        anim = ttk.LabelFrame(side, text="Search animation", padding=6)
        anim.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        ttk.Checkbutton(anim, text="Show the search step by step", variable=self.animate).grid(
            row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(anim, text="Speed:").grid(row=1, column=0, sticky="w")
        ttk.Scale(anim, from_=1, to=30, variable=self.speed, length=150).grid(row=1, column=1, columnspan=2,
                                                                             sticky="ew", pady=2)
        ttk.Button(anim, textvariable=self.play_text, width=7, command=self.toggle_play).grid(row=2, column=0)
        ttk.Button(anim, text="Step", width=7, command=self.step_once).grid(row=2, column=1, padx=4)
        ttk.Button(anim, text="Skip", width=7, command=self.skip_animation).grid(row=2, column=2)

        ttk.Separator(side).grid(row=6, column=0, columnspan=2, sticky="ew", pady=6)
        self.summary = ttk.Label(side, text="", wraplength=280, justify="left")
        self.summary.grid(row=7, column=0, columnspan=2, sticky="w")

        cols = ("step", "edge", "dist", "time")
        self.steps = ttk.Treeview(side, columns=cols, show="headings", height=8)
        for c, heading, w in zip(cols, ("#", "Edge", "Distance", "Time"), (30, 120, 65, 110)):
            self.steps.heading(c, text=heading)
            self.steps.column(c, width=w, anchor="center", stretch=(c == "edge"))
        self.steps.grid(row=8, column=0, columnspan=2, sticky="nsew", pady=(6, 0))
        side.rowconfigure(8, weight=1)

        self.stats = ttk.Label(side, text="", foreground="#666", wraplength=280, justify="left")
        self.stats.grid(row=9, column=0, columnspan=2, sticky="w", pady=(6, 0))

        self.status = ttk.Label(self, relief="sunken", anchor="w", padding=(6, 2))
        self.status.pack(side="bottom", fill="x")

        c = self.canvas
        c.bind("<Button-1>", self.on_click)
        c.bind("<B1-Motion>", self._do_pan)
        c.bind("<ButtonRelease-1>", lambda e: self._end_pan())
        c.bind("<Button-3>", self.on_right_click)
        self._bind_view_events()

    def _bind_keys(self):
        self.bind("<Control-o>", lambda e: self.on_open())
        self.bind("<F5>", lambda e: self.on_reload())
        self.bind("<Escape>", lambda e: self.clear())
        self.bind("<Return>", lambda e: self.find_route())
        # Space on a focused button already presses that button; don't also toggle.
        self.bind("<space>", lambda e: None if isinstance(self.focus_get(), (ttk.Button, ttk.Checkbutton))
                  else self.toggle_play())
        self.bind("<Right>", lambda e: self.step_once())
        for seq in ("<Control-equal>", "<Control-plus>", "<Control-KP_Add>"):
            self.bind(seq, lambda e: self.zoom_by(1.25))
        for seq in ("<Control-minus>", "<Control-KP_Subtract>"):
            self.bind(seq, lambda e: self.zoom_by(0.8))
        self.bind("<Control-0>", lambda e: self.reset_view())
        self.bind("<Control-f>", lambda e: self.fit_view())

    # --------------------------------------------------------- map loading
    def on_open(self):
        path = filedialog.askopenfilename(title="Open map", filetypes=FILETYPES)
        if path:
            self._load_path(path)

    def on_reload(self):
        if self.path:
            start, goal = self.start, self.goal
            self._load_path(self.path, keep_view=True)
            # Keep the chosen endpoints if they still exist.
            self.start = start if start in self.map.nodes else None
            self.goal = goal if goal in self.map.nodes else None
            self._sync_boxes()
            self.find_route(quiet=True)

    def _load_path(self, path, keep_view=False):
        try:
            new_map = WeightedMap.load(path)
        except Exception as exc:  # noqa: BLE001 - show any load problem to the user
            messagebox.showerror("Open failed", f"Could not open {path}:\n{exc}")
            return
        self._stop_animation()
        self.map, self.path = new_map, path
        self.start = self.goal = None
        self.result = None
        self._load_background_image()
        self.title(f"{os.path.basename(path)} - Route Finder")
        self._refresh_boxes()
        self._show_result()
        self.update_idletasks()
        if keep_view:
            self.redraw()
        else:
            self.fit_view()

    def _node_label(self, nid):
        n = self.map.nodes[nid]
        dupes = sum(o.name == n.name for o in self.map.nodes.values()) > 1
        return f"{n.name} (#{nid})" if dupes else n.name

    def _refresh_boxes(self):
        ids = sorted(self.map.nodes, key=lambda i: (self.map.nodes[i].name, i))
        self._label_to_id = {self._node_label(i): i for i in ids}
        labels = list(self._label_to_id)
        self.start_box.config(values=labels)
        self.goal_box.config(values=labels)
        self._sync_boxes()

    def _sync_boxes(self):
        self.start_var.set(self._node_label(self.start) if self.start is not None else "")
        self.goal_var.set(self._node_label(self.goal) if self.goal is not None else "")

    # -------------------------------------------------------------- events
    def _picked_from_box(self, which):
        var = self.start_var if which == "start" else self.goal_var
        setattr(self, which, self._label_to_id.get(var.get()))
        self.find_route(quiet=True)

    def on_click(self, event):
        hit = self.item_at(event.x, event.y)
        if not hit or hit[0] != "node":
            self._start_pan(event)
            return
        nid = hit[1]
        if self.start is None or (self.goal is not None):
            # First pick, or a route is already chosen: start over from here.
            self.start, self.goal, self.result = nid, None, None
        elif nid != self.start:
            self.goal = nid
        self._sync_boxes()
        self.find_route(quiet=True)

    def on_right_click(self, event):
        hit = self.item_at(event.x, event.y)
        if hit and hit[0] == "node":
            self.goal = hit[1]
            self._sync_boxes()
            self.find_route(quiet=True)

    def swap(self):
        self.start, self.goal = self.goal, self.start
        self._sync_boxes()
        self.find_route(quiet=True)

    def clear(self):
        self._stop_animation()
        self.start = self.goal = None
        self.result = None
        self._sync_boxes()
        self._show_result()
        self.redraw()

    # -------------------------------------------------------------- search
    def _update_speed_note(self):
        self.speed_note.config(text=f"m/s  (≈ {self._speed * 3.6:.1f} km/h, {self._speed * 2.23694:.1f} mph)")

    def _speed_changed(self):
        try:
            v = float(self.walk_speed.get())
            if not 0.1 <= v <= 10:
                raise ValueError
        except ValueError:
            self.walk_speed.set(fmt(self._speed))
            return
        if v != self._speed:
            self._speed = v
            self._update_speed_note()
            self.find_route(quiet=True)

    def find_route(self, quiet=False):
        self._stop_animation()
        if self.start is None or self.goal is None:
            self.result = None
            if not quiet:
                messagebox.showinfo("Route", "Pick a start and a goal node first.")
            self._show_result()
            self.redraw()
            return
        # Edge cost = seconds: walking time plus the expected wait at crossings.
        weights = {eid: e.expected_time(self._speed) for eid, e in self.map.edges.items()}
        t0 = time.perf_counter()
        result = bfs_shortest_path(self.map, self.start, self.goal, weights)
        self._elapsed = time.perf_counter() - t0
        if self.animate.get():
            # Run again recording every step (kept out of the timing above), then replay it.
            trace: list = []
            bfs_shortest_path(self.map, self.start, self.goal, weights, trace)
            self.result = None
            self.anim = SearchAnimation(trace, self.start, result)
            self.anim_playing = True
            self.play_text.set("Pause")
            self._show_animation()
            self.redraw()
            self._schedule()
        else:
            self.result = result
            self._show_result()
            self.redraw()

    # ----------------------------------------------------------- animation
    def _schedule(self):
        delay = max(15, int(1000 / max(self.speed.get(), 0.1)))
        self._after_id = self.after(delay, self._tick)

    def _cancel_timer(self):
        if self._after_id is not None:
            self.after_cancel(self._after_id)
            self._after_id = None

    def _tick(self):
        self._after_id = None
        if self.anim and self.anim_playing:
            self.step_once(pause=False)
            if self.anim and self.anim_playing:
                self._schedule()

    def step_once(self, pause=True):
        """Advance the animation one step (the Step button also pauses it)."""
        if not self.anim:
            return
        if pause and self.anim_playing:
            self.anim_playing = False
            self.play_text.set("Play")
            self._cancel_timer()
        if self.anim.done:
            self._finish_animation()
            return
        self.anim.step(self.map.nodes)
        self._show_animation()
        self.redraw()

    def toggle_play(self):
        if not self.anim:
            return
        self.anim_playing = not self.anim_playing
        self.play_text.set("Pause" if self.anim_playing else "Play")
        if self.anim_playing:
            self._schedule()
        else:
            self._cancel_timer()

    def skip_animation(self):
        if self.anim:
            self._finish_animation()

    def _finish_animation(self):
        result = self.anim.result
        self._stop_animation()
        self.result = result
        self._show_result()
        self.redraw()

    def _stop_animation(self):
        self._cancel_timer()
        self.anim = None
        self.anim_playing = False

    def _show_animation(self):
        a = self.anim
        names = self.map.nodes
        self.summary.config(text=a.message, foreground="")
        self.steps.delete(*self.steps.get_children())
        q = ", ".join(names[n].name for n in a.queue) or "(empty)"
        self.stats.config(
            text=f"Step {a.i} of {len(a.trace)}\nQueue (front first): {q}\n\n"
                 "Orange = visiting now, gold = in queue, blue = visited.\n"
                 "Purple lines = cheapest way found so far to each node.\n"
                 "Times above nodes = fastest time found so far.")

    def _show_result(self):
        self.steps.delete(*self.steps.get_children())
        r = self.result
        if r is None:
            self.summary.config(text="Click a node to set the start, then another for the goal.",
                                foreground="")
            self.stats.config(text="")
            return
        names = self.map.nodes
        if r.path is None:
            msg = r.note or (f"No route from {names[self.start].name} to {names[self.goal].name}"
                             " (routes can't jump between a building's doors for free).")
            self.summary.config(text=msg, foreground=ROUTE["goal"])
        else:
            route = " → ".join(names[n].name for n in r.path)
            dist = sum(self.map.edges[eid].weight for eid in r.edges)
            waits = sum(r.weights[eid] - self.map.edges[eid].walk_time(self._speed) for eid in r.edges)
            n_cross = sum(self.map.edges[eid].is_crossing for eid in r.edges)
            extra = (f"\n{n_cross} street crossing{'s' * (n_cross != 1)}, "
                     f"~{fmt_time(waits)} expected waiting" if n_cross else "")
            self.summary.config(text=f"Fastest route at {fmt(self._speed)} m/s:\n{route}\n"
                                     f"Total time: {fmt_time(r.cost)}   ·   Distance: {dist:.0f} m{extra}",
                                foreground="")
            arrow = "→" if self.map.directed else "—"
            for i, (eid, a, b) in enumerate(zip(r.edges, r.path, r.path[1:]), start=1):
                e = self.map.edges[eid]
                t = fmt_time(r.weights[eid])
                if e.is_crossing:
                    t += f" (+{fmt_time(e.wait)} wait)"
                self.steps.insert("", "end", values=(i, f"{names[a].name} {arrow} {names[b].name}",
                                                     f"{e.weight:.0f} m", t))
        s = r.stats
        self.stats.config(text=f"BFS: {s['nodes_visited']} node visits, {s['edges_checked']} edges checked, "
                               f"{s['improvements']} cheaper costs found later, {s['requeued']} nodes re-queued "
                               f"in {self._elapsed * 1000:.1f} ms.")

    # ------------------------------------------------------------- drawing
    def redraw(self):
        c = self.canvas
        c.delete("all")
        self.draw_background()
        if not self.map.nodes:
            c.create_text(c.winfo_width() / 2, c.winfo_height() / 2, fill="#999", justify="center",
                          font=("Segoe UI", 11), text="Open a map with File > Open Map... (Ctrl+O)")
        if self.anim:
            self._draw_animation()
            self._update_status()
            return

        r = self.result
        on_route = set(r.edges) if r and r.path else set()
        route_nodes = set(r.path) if r and r.path else set()
        has_route = bool(on_route) or bool(r and r.path)

        # Non-route edges first (faded if a route is shown), route edges on top.
        for e in self.map.edges.values():
            if e.id in on_route:
                continue
            if has_route:
                self.draw_edge(e, ROUTE["faded_edge"], label_color=ROUTE["faded_label"])
            else:
                self.draw_edge(e, COLORS["edge_prob"] if e.is_crossing else COLORS["edge"])
        for eid in (r.edges if r and r.path else []):
            e = self.map.edges[eid]
            self.draw_edge(e, ROUTE["path"], width=5, label=fmt_time(r.weights[eid]))

        for n in self.map.nodes.values():
            if n.id == self.start:
                self.draw_node(n, ROUTE["start"], outline="#145a32", width=3)
            elif n.id == self.goal:
                self.draw_node(n, ROUTE["goal"], outline="#641e16", width=3)
            elif n.id in route_nodes:
                self.draw_node(n, ROUTE["path"], outline="#4a235a")
            elif has_route:
                self.draw_node(n, ROUTE["faded_node"], outline="#7f9cbf")
            else:
                self.draw_node(n, node_fill(n))
        self._update_status()

    def _draw_animation(self):
        a = self.anim
        tree = set(a.parent_edge.values())
        cur_eid = a.edge[0] if a.edge else None
        for e in self.map.edges.values():
            if e.id == cur_eid or e.id in tree:
                continue
            self.draw_edge(e, ROUTE["faded_edge"], label_color=ROUTE["faded_label"])
        for eid in tree - {cur_eid}:
            self.draw_edge(self.map.edges[eid], ROUTE["tree"], width=4,
                           label_color=ROUTE["path"])
        if a.edge:
            eid, improved = a.edge
            self.draw_edge(self.map.edges[eid], ROUTE["check_better"] if improved else ROUTE["check_worse"],
                           width=6)

        in_queue = set(a.queue)
        c = self.canvas
        for n in self.map.nodes.values():
            if n.id == a.current:
                fill = ROUTE["current"]
            elif n.id in in_queue:
                fill = ROUTE["queued"]
            elif n.id in a.visited:
                fill = ROUTE["done"]
            else:
                fill = ROUTE["faded_node"]
            if n.id == self.start:
                self.draw_node(n, fill, outline=ROUTE["start"], width=5)
            elif n.id == self.goal:
                self.draw_node(n, fill, outline=ROUTE["goal"], width=5)
            else:
                self.draw_node(n, fill)
            if n.id in a.cost:   # cost badge above the node
                x, y = self.w2s(n.x, n.y)
                t = c.create_text(x, y - self.node_radius(n) - 10, text=fmt_time(a.cost[n.id]),
                                  font=("Segoe UI", 9, "bold"), fill="#222")
                bx = c.bbox(t)
                box = c.create_rectangle(bx[0] - 3, bx[1] - 1, bx[2] + 3, bx[3] + 1,
                                         fill="#fff8dc", outline="#d4ac0d")
                c.tag_lower(box, t)

    def _update_status(self):
        if self.anim:
            self.status.config(text=f"Zoom {self.zoom:.0%}   |   Searching... Space = play/pause, "
                                    f"Right arrow = step, Skip = jump to the answer.")
            return
        if self.start is None:
            hint = "Click a node to set the START."
        elif self.goal is None:
            hint = "Click another node to set the GOAL (right-click also sets the goal)."
        else:
            hint = "Click a node to start a new route. Esc clears."
        self.status.config(text=f"{len(self.map.nodes)} nodes, {len(self.map.edges)} edges   |   "
                                f"Zoom {self.zoom:.0%}   |   {hint}   Drag empty space to pan, "
                                f"wheel to zoom.")


if __name__ == "__main__":
    RouteFinder(sys.argv[1] if len(sys.argv) > 1 else None).mainloop()
