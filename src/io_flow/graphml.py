"""Export the parsed graph to GraphML in yEd's format, to open in yEd or yEd Live.

yEd draws a label only from its own ``y:`` elements: a plain GraphML data key loads as a custom property and the box shows no text. So every node carries a ``y:ShapeNode`` (or a ``y:ProxyAutoBoundsNode`` for a group) and every edge a ``y:PolyLineEdge``, each with its label.

* A node with children (``parent``) becomes a yEd group node holding them.
* A ``~region`` becomes a group node too, with a dashed border. A region sits at one level (top, or inside the node in ``region["parent"]``) and a node joins every region open at its level where it is declared, so a node's regions always nest; the node goes in its innermost one (``node["region"]``), each region inside the one that encloses it, and the outermost inside its parent node.
* Each node type gets its own fill colour, in order of first appearance.
* The io-flow id, the type, the edge weight and a node's ``body:`` (or ``description:``) go in as yEd custom properties.

Saved positions are not exported: the nodes start on a grid, packed inside their groups, for yEd's layouts to rearrange.
"""

from __future__ import annotations

import math
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

GRAPHML_NS = "http://graphml.graphdrawing.org/xmlns"
Y_NS = "http://www.yworks.com/xml/graphml"

# Light fills that keep black text readable, one per node type in order of first appearance; cycles past the end.
TYPE_FILLS = (
    "#DCEBFA", "#FDE7C8", "#D8F0DC", "#F9D9DC", "#E7DDF6",
    "#FFF4C2", "#D6F1F2", "#EFE3D6", "#E4E4E4",
)
GROUP_FILL = "#F7F7F7"
REGION_FILL = "#FBFBFB"
REGION_HEADER = "#E8E8E8"
BORDER = "#5A5A5A"
EDGE_COLOR = "#555555"

# Box sizes come from the label text, since yEd keeps the stored geometry.
CHAR_W = 7.0  # px per character at 12pt Dialog, near enough for sizing
LINE_H = 16.0
LEAF_WRAP = 30  # characters per line on a leaf box
GROUP_WRAP = 48  # characters per line on a group header
INSET = 15.0
GAP = 30.0
ROOT_GAP = 60.0
CLOSED_W, CLOSED_H = 120.0, 50.0  # a folded group's box

# GraphML key ids. The graphics keys are what yEd draws; the rest show in its Properties panel.
KEYS = (
    {"id": "d0", "for": "node", "yfiles.type": "nodegraphics"},
    {"id": "d1", "for": "edge", "yfiles.type": "edgegraphics"},
    {"id": "d2", "for": "node", "attr.name": "description", "attr.type": "string"},
    {"id": "d3", "for": "node", "attr.name": "id", "attr.type": "string"},
    {"id": "d4", "for": "node", "attr.name": "type", "attr.type": "string"},
    {"id": "d5", "for": "edge", "attr.name": "type", "attr.type": "string"},
    {"id": "d6", "for": "edge", "attr.name": "weight", "attr.type": "double"},
)


def _q(tag: str, ns: str = GRAPHML_NS) -> str:
    return f"{{{ns}}}{tag}"


def _wrap(text: str, width: int) -> list[str]:
    lines: list[str] = []
    for part in str(text).splitlines() or [""]:
        lines.extend(textwrap.wrap(part, width, break_long_words=False) or [""])
    return lines


def _text_size(lines: list[str]) -> tuple[float, float]:
    return max(len(s) for s in lines) * CHAR_W, len(lines) * LINE_H


class _Item:
    """One box in the export: a node (leaf or group) or a region."""

    def __init__(self, key: str, label: str, order: int, *, region: bool = False,
                 node: dict[str, Any] | None = None) -> None:
        self.key = key
        self.label = label
        self.order = order
        self.region = region
        self.node = node
        self.children: list[_Item] = []
        self.gid = ""
        self.lines: list[str] = []
        self.x = self.y = self.w = self.h = 0.0

    @property
    def is_group(self) -> bool:
        return self.region or bool(self.children)


def _tree(graph: dict[str, Any]) -> list[_Item]:
    """The top-level items, each holding its children in declaration order."""
    nodes = graph["nodes"]
    items = {f"n:{n['id']}": _Item(f"n:{n['id']}", n.get("label") or n["id"], i, node=n)
             for i, n in enumerate(nodes)}
    index = {n["id"]: i for i, n in enumerate(nodes)}

    # A region sits where its first member was declared; empty ones are dropped.
    regions = [r for r in graph.get("regions") or [] if r.get("members")]
    for r in regions:
        first = min((index[m] for m in r["members"] if m in index), default=len(nodes))
        items[f"r:{r['id']}"] = _Item(f"r:{r['id']}", r.get("label") or r["id"],
                                      first, region=True)

    # A region's enclosing region is the last one before it, at the same level, whose members include all of its own: members join every open region at their level, so that is the one it was declared inside.
    region_parent: dict[str, str | None] = {}
    for i, r in enumerate(regions):
        mine = set(r["members"])
        region_parent[r["id"]] = next(
            (s["id"] for s in reversed(regions[:i])
             if s.get("parent") == r.get("parent") and mine <= set(s["members"])), None
        )

    roots: list[_Item] = []

    def attach(item: _Item, parent_key: str | None) -> None:
        (items[parent_key].children if parent_key else roots).append(item)

    for r in regions:
        rp = region_parent[r["id"]]
        if rp:
            attach(items[f"r:{r['id']}"], f"r:{rp}")
        else:
            attach(items[f"r:{r['id']}"], f"n:{r['parent']}" if f"n:{r.get('parent')}" in items else None)
    for n in nodes:
        # A node's region is at its own level, so it goes in the region, which sits in the parent.
        if n.get("region") is not None and f"r:{n['region']}" in items:
            parent_key: str | None = f"r:{n['region']}"
        elif n.get("parent") is not None and f"n:{n['parent']}" in items:
            parent_key = f"n:{n['parent']}"
        else:
            parent_key = None
        attach(items[f"n:{n['id']}"], parent_key)

    for item in items.values():
        item.children.sort(key=lambda c: (c.order, not c.region))
    roots.sort(key=lambda c: (c.order, not c.region))
    return roots


def _pack(items: list[_Item], gap: float) -> tuple[float, float]:
    """Size each item (groups recursively) and place them in rows, relative to the containing box's content origin. Returns the content's width and height."""
    for item in items:
        if item.is_group:
            item.lines = _wrap(item.label, GROUP_WRAP)
            tw, th = _text_size(item.lines)
            header = th + 8
            cw, ch = _pack(item.children, GAP)
            item.w = max(cw + 2 * INSET, tw + 24)
            item.h = header + INSET + ch + INSET
            for c in item.children:
                c.x += INSET
                c.y += header + INSET
        else:
            item.lines = _wrap(item.label, LEAF_WRAP)
            tw, th = _text_size(item.lines)
            item.w = max(tw + 24, 80.0)
            item.h = max(th + 16, 40.0)

    if not items:
        return 0.0, 0.0
    cols = math.ceil(math.sqrt(len(items)))
    x = y = row_h = width = 0.0
    for i, item in enumerate(items):
        if i and i % cols == 0:
            x, y, row_h = 0.0, y + row_h + gap, 0.0
        item.x, item.y = x, y
        x += item.w + gap
        row_h = max(row_h, item.h)
        width = max(width, x - gap)
    return width, y + row_h


def _absolute(items: list[_Item], ox: float, oy: float) -> None:
    for item in items:
        item.x += ox
        item.y += oy
        _absolute(item.children, item.x, item.y)


def _geometry(parent: ET.Element, x: float, y: float, w: float, h: float) -> None:
    ET.SubElement(parent, _q("Geometry", Y_NS), {
        "x": f"{x:.1f}", "y": f"{y:.1f}", "width": f"{w:.1f}", "height": f"{h:.1f}",
    })


def _group_realizer(parent: ET.Element, item: _Item, header: str, closed: bool) -> None:
    g = ET.SubElement(parent, _q("GroupNode", Y_NS))
    if closed:
        _geometry(g, item.x, item.y, CLOSED_W, CLOSED_H)
    else:
        _geometry(g, item.x, item.y, item.w, item.h)
    ET.SubElement(g, _q("Fill", Y_NS), {
        "color": REGION_FILL if item.region else GROUP_FILL, "transparent": "false",
    })
    ET.SubElement(g, _q("BorderStyle", Y_NS), {
        "color": BORDER, "type": "dashed" if item.region else "line", "width": "1.0",
    })
    label = ET.SubElement(g, _q("NodeLabel", Y_NS), {
        "alignment": "left", "autoSizePolicy": "node_width",
        "backgroundColor": header, "borderDistance": "0.0",
        "fontFamily": "Dialog", "fontSize": "12", "fontStyle": "bold",
        "hasLineColor": "false", "modelName": "internal", "modelPosition": "t",
        "textColor": "#000000", "visible": "true",
    })
    label.text = "\n".join(item.lines)
    ET.SubElement(g, _q("Shape", Y_NS), {"type": "roundrectangle"})
    ET.SubElement(g, _q("State", Y_NS), {
        "closed": "true" if closed else "false", "innerGraphDisplayEnabled": "false",
    })
    ET.SubElement(g, _q("Insets", Y_NS), {
        side: f"{INSET:g}" for side in ("bottom", "left", "right", "top")
    })


def _data(parent: ET.Element, key: str, value: Any) -> ET.Element:
    d = ET.SubElement(parent, _q("data"), {"key": key})
    if value is not None:
        d.text = str(value)
    return d


def _emit_items(graph_el: ET.Element, items: list[_Item], fills: dict[str, str]) -> None:
    for item in items:
        el = ET.SubElement(graph_el, _q("node"), {"id": item.gid})
        node = item.node
        if node is not None:
            data = node.get("data") or {}
            desc = data.get("body", data.get("description"))
            if isinstance(desc, str) and desc.strip():
                _data(el, "d2", desc.strip())
            _data(el, "d3", node["id"])
            _data(el, "d4", node.get("type"))
        else:
            _data(el, "d3", f"~{item.key[2:]}")
            _data(el, "d4", "region")
        gfx = _data(el, "d0", None)
        fill = fills.get(node.get("type")) if node is not None else None

        if item.is_group:
            el.set("yfiles.foldertype", "group")
            proxy = ET.SubElement(gfx, _q("ProxyAutoBoundsNode", Y_NS))
            realizers = ET.SubElement(proxy, _q("Realizers", Y_NS), {"active": "0"})
            header = REGION_HEADER if item.region else (fill or REGION_HEADER)
            _group_realizer(realizers, item, header, closed=False)
            _group_realizer(realizers, item, header, closed=True)
            sub = ET.SubElement(el, _q("graph"), {"edgedefault": "directed", "id": f"{item.gid}:"})
            _emit_items(sub, item.children, fills)
        else:
            shape = ET.SubElement(gfx, _q("ShapeNode", Y_NS))
            _geometry(shape, item.x, item.y, item.w, item.h)
            ET.SubElement(shape, _q("Fill", Y_NS), {"color": fill or TYPE_FILLS[-1], "transparent": "false"})
            ET.SubElement(shape, _q("BorderStyle", Y_NS), {"color": BORDER, "type": "line", "width": "1.0"})
            label = ET.SubElement(shape, _q("NodeLabel", Y_NS), {
                "alignment": "center", "autoSizePolicy": "content",
                "fontFamily": "Dialog", "fontSize": "12", "fontStyle": "plain",
                "hasBackgroundColor": "false", "hasLineColor": "false",
                "modelName": "internal", "modelPosition": "c",
                "textColor": "#000000", "visible": "true",
            })
            label.text = "\n".join(item.lines)
            ET.SubElement(shape, _q("Shape", Y_NS), {"type": "roundrectangle"})


def build_graphml(graph: dict[str, Any]) -> ET.ElementTree:
    """The yEd GraphML document for a parsed graph."""
    ET.register_namespace("", GRAPHML_NS)
    ET.register_namespace("y", Y_NS)

    fills: dict[str, str] = {}
    for n in graph["nodes"]:
        t = n.get("type")
        if t not in fills:
            fills[t] = TYPE_FILLS[len(fills) % len(TYPE_FILLS)]

    roots = _tree(graph)
    _pack(roots, ROOT_GAP)
    _absolute(roots, 0.0, 0.0)

    gids: dict[str, str] = {}

    def number(items: list[_Item], prefix: str) -> None:
        for i, item in enumerate(items):
            item.gid = f"{prefix}n{i}"
            gids[item.key] = item.gid
            number(item.children, f"{item.gid}::")

    number(roots, "")

    root = ET.Element(_q("graphml"))
    for key in KEYS:
        ET.SubElement(root, _q("key"), key)
    top = ET.SubElement(root, _q("graph"), {"edgedefault": "directed", "id": "G"})
    _emit_items(top, roots, fills)

    # Every edge sits in the top graph, which encloses both ends wherever they are.
    n_edges = 0
    for edge in graph["edges"]:
        src, dst = gids.get(f"n:{edge['source']}"), gids.get(f"n:{edge['target']}")
        if src is None or dst is None:
            continue
        el = ET.SubElement(top, _q("edge"), {"id": f"e{n_edges}", "source": src, "target": dst})
        n_edges += 1
        if edge.get("type") is not None:
            _data(el, "d5", edge["type"])
        if edge.get("weight") is not None:
            _data(el, "d6", edge["weight"])
        line = ET.SubElement(_data(el, "d1", None), _q("PolyLineEdge", Y_NS))
        ET.SubElement(line, _q("Path", Y_NS), {"sx": "0.0", "sy": "0.0", "tx": "0.0", "ty": "0.0"})
        ET.SubElement(line, _q("LineStyle", Y_NS), {"color": EDGE_COLOR, "type": "line", "width": "1.0"})
        ET.SubElement(line, _q("Arrows", Y_NS), {"source": "none", "target": "standard"})
        if edge.get("label"):
            label = ET.SubElement(line, _q("EdgeLabel", Y_NS), {
                "alignment": "center", "backgroundColor": "#FFFFFF",
                "fontFamily": "Dialog", "fontSize": "11", "fontStyle": "plain",
                "hasBackgroundColor": "true", "hasLineColor": "false",
                "modelName": "centered", "modelPosition": "center",
                "preferredPlacement": "anywhere", "ratio": "0.5",
                "textColor": "#000000", "visible": "true",
            })
            label.text = "\n".join(_wrap(edge["label"], LEAF_WRAP))
        ET.SubElement(line, _q("BendStyle", Y_NS), {"smoothed": "false"})

    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    return tree


def write_graphml(graph: dict[str, Any], out: str | Path) -> dict[str, int]:
    """Write the GraphML file; returns counts for the CLI's summary line."""
    tree = build_graphml(graph)
    tree.write(out, encoding="UTF-8", xml_declaration=True)
    root = tree.getroot()
    return {
        "nodes": len(graph["nodes"]),
        "groups": len(root.findall(f".//{_q('node')}[@yfiles.foldertype='group']")),
        "edges": len(root.findall(f".//{_q('edge')}")),
    }
