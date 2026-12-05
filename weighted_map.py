"""Data model for a weighted map (graph) with fixed and probabilistic edges.

A probabilistic edge has a `low` and a `high` weight; each time it is sampled
it takes the `high` value with probability `p_high`, otherwise `low`.
"""

from __future__ import annotations

import json
import math
import os
import random
from dataclasses import asdict, dataclass, field

FIXED = "fixed"
PROBABILISTIC = "probabilistic"
FILE_VERSION = 1


@dataclass
class Node:
    id: int
    name: str
    x: float
    y: float
    building: bool = False   # buildings: drawn larger, in their own color, with a name label


@dataclass
class Edge:
    id: int
    src: int
    dst: int
    kind: str = FIXED
    weight: float = 1.0      # used when kind == FIXED
    low: float = 0.0         # used when kind == PROBABILISTIC
    high: float = 0.0
    p_high: float = 0.0
    # Optional drawn shape: intermediate (x, y) waypoints from src to dst, in world coords.
    # Empty means a straight line.
    points: list[tuple[float, float]] = field(default_factory=list)

    @property
    def is_probabilistic(self) -> bool:
        return self.kind == PROBABILISTIC

    def expected(self) -> float:
        """Expected weight of the edge."""
        if self.is_probabilistic:
            return self.p_high * self.high + (1 - self.p_high) * self.low
        return self.weight

    def sample(self, rng: random.Random | None = None) -> float:
        """Draw one realization of the edge weight."""
        if not self.is_probabilistic:
            return self.weight
        r = (rng or random).random()
        return self.high if r < self.p_high else self.low

    def label(self) -> str:
        if self.is_probabilistic:
            return f"{fmt(self.low)} | {fmt(self.high)} @ {fmt(self.p_high)}"
        return fmt(self.weight)


def fmt(value: float) -> str:
    """Format a number without a trailing '.0'."""
    return f"{value:g}"


@dataclass
class WeightedMap:
    directed: bool = False
    background: str | None = None   # absolute path to a background image
    bg_opacity: float = 0.35        # 0 = invisible, 1 = fully opaque
    bg_scale: float = 1.0           # image zoom factor
    dot_scale: float = 1.0          # size multiplier for drawn nodes/buildings
    length_ratio: float | None = None  # weight per unit of drawn length, for new edges
    nodes: dict[int, Node] = field(default_factory=dict)
    edges: dict[int, Edge] = field(default_factory=dict)
    _next_node_id: int = 0
    _next_edge_id: int = 0

    # ----- nodes -----
    def add_node(self, x: float, y: float, name: str | None = None, building: bool = False) -> Node:
        nid = self._next_node_id
        self._next_node_id += 1
        node = Node(nid, name or self._default_name(), x, y, building)
        self.nodes[nid] = node
        return node

    def _default_name(self) -> str:
        used = {n.name for n in self.nodes.values()}
        i = 0
        while True:
            # A, B, ..., Z, AA, AB, ...
            name, k = "", i
            while True:
                name = chr(ord("A") + k % 26) + name
                k = k // 26 - 1
                if k < 0:
                    break
            if name not in used:
                return name
            i += 1

    def remove_node(self, nid: int) -> None:
        self.nodes.pop(nid, None)
        for eid in [e.id for e in self.edges.values() if nid in (e.src, e.dst)]:
            del self.edges[eid]

    # ----- edges -----
    def find_edge(self, src: int, dst: int) -> Edge | None:
        for e in self.edges.values():
            if (e.src, e.dst) == (src, dst):
                return e
            if not self.directed and (e.src, e.dst) == (dst, src):
                return e
        return None

    def add_edge(self, src: int, dst: int, **attrs) -> Edge:
        if src == dst:
            raise ValueError("An edge must connect two different nodes.")
        if src not in self.nodes or dst not in self.nodes:
            raise ValueError("Both endpoints must exist.")
        if self.find_edge(src, dst):
            raise ValueError("An edge between these nodes already exists.")
        eid = self._next_edge_id
        self._next_edge_id += 1
        edge = Edge(eid, src, dst, **attrs)
        validate_edge(edge)
        self.edges[eid] = edge
        return edge

    def path_length(self, src: int, dst: int, points=()) -> float:
        """Length of the line src -> waypoints -> dst, in map (world) units."""
        a, b = self.nodes[src], self.nodes[dst]
        pts = [(a.x, a.y), *points, (b.x, b.y)]
        return sum(math.dist(p, q) for p, q in zip(pts, pts[1:]))

    def edge_length(self, e: Edge) -> float:
        return self.path_length(e.src, e.dst, e.points)

    def remove_edge(self, eid: int) -> None:
        self.edges.pop(eid, None)

    def sample_weights(self, rng: random.Random | None = None) -> dict[int, float]:
        """One realization of every edge weight, keyed by edge id."""
        return {eid: e.sample(rng) for eid, e in self.edges.items()}

    # ----- persistence -----
    def to_dict(self, base_dir: str | None = None) -> dict:
        """Serialize. The background path is stored relative to `base_dir` when possible."""
        bg = self.background
        if bg and base_dir:
            try:
                bg = os.path.relpath(bg, base_dir)
            except ValueError:  # different drive on Windows
                pass
        return {
            "version": FILE_VERSION,
            "directed": self.directed,
            "background": {"path": bg, "opacity": self.bg_opacity, "scale": self.bg_scale} if bg else None,
            "dot_scale": self.dot_scale,
            "length_ratio": self.length_ratio,
            "nodes": [asdict(n) for n in self.nodes.values()],
            "edges": [asdict(e) for e in self.edges.values()],
        }

    @classmethod
    def from_dict(cls, data: dict, base_dir: str | None = None) -> "WeightedMap":
        m = cls(directed=bool(data.get("directed", False)))
        m.dot_scale = min(max(float(data.get("dot_scale", 1.0)), 0.1), 3.0)
        if data.get("length_ratio") is not None:
            m.length_ratio = float(data["length_ratio"])
        bg = data.get("background")
        if bg and bg.get("path"):
            path = bg["path"]
            if base_dir and not os.path.isabs(path):
                path = os.path.normpath(os.path.join(base_dir, path))
            m.background = path
            m.bg_opacity = min(max(float(bg.get("opacity", 0.35)), 0.0), 1.0)
            m.bg_scale = max(float(bg.get("scale", 1.0)), 0.01)
        for nd in data.get("nodes", []):
            node = Node(int(nd["id"]), str(nd["name"]), float(nd["x"]), float(nd["y"]),
                        bool(nd.get("building", False)))
            m.nodes[node.id] = node
        for ed in data.get("edges", []):
            edge = Edge(
                id=int(ed["id"]),
                src=int(ed["src"]),
                dst=int(ed["dst"]),
                kind=ed.get("kind", FIXED),
                weight=float(ed.get("weight", 1.0)),
                low=float(ed.get("low", 0.0)),
                high=float(ed.get("high", 0.0)),
                p_high=float(ed.get("p_high", 0.0)),
                points=[(float(x), float(y)) for x, y in ed.get("points", [])],
            )
            if edge.src not in m.nodes or edge.dst not in m.nodes:
                raise ValueError(f"Edge {edge.id} references a missing node.")
            validate_edge(edge)
            m.edges[edge.id] = edge
        m._next_node_id = max(m.nodes, default=-1) + 1
        m._next_edge_id = max(m.edges, default=-1) + 1
        return m

    def save(self, path: str) -> None:
        base = os.path.dirname(os.path.abspath(path))
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(base), f, indent=2)

    @classmethod
    def load(cls, path: str) -> "WeightedMap":
        with open(path, encoding="utf-8") as f:
            return cls.from_dict(json.load(f), os.path.dirname(os.path.abspath(path)))


def simplify_path(points: list[tuple[float, float]], eps: float) -> list[tuple[float, float]]:
    """Ramer-Douglas-Peucker: drop points closer than `eps` to the simplified line."""
    n = len(points)
    if n < 3:
        return list(points)
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        (x0, y0), (x1, y1) = points[a], points[b]
        dx, dy = x1 - x0, y1 - y0
        length = (dx * dx + dy * dy) ** 0.5
        best_i, best_d = -1, eps
        for i in range(a + 1, b):
            px, py = points[i]
            if length == 0:
                d = ((px - x0) ** 2 + (py - y0) ** 2) ** 0.5
            else:
                d = abs(dy * (px - x0) - dx * (py - y0)) / length
            if d > best_d:
                best_i, best_d = i, d
        if best_i != -1:
            keep[best_i] = True
            stack += [(a, best_i), (best_i, b)]
    return [p for p, k in zip(points, keep) if k]


def validate_edge(edge: Edge) -> None:
    if edge.kind not in (FIXED, PROBABILISTIC):
        raise ValueError(f"Unknown edge kind: {edge.kind!r}")
    if edge.is_probabilistic:
        if edge.low > edge.high:
            raise ValueError("Low weight must not exceed high weight.")
        if not 0.0 <= edge.p_high <= 1.0:
            raise ValueError("Probability of high must be between 0 and 1.")
