"""graphml.py: yEd GraphML export (labels, groups, regions, type fills, properties)."""

from __future__ import annotations

import xml.etree.ElementTree as ET

from io_flow.cli import main
from io_flow.graphml import GRAPHML_NS, TYPE_FILLS, Y_NS, build_graphml
from io_flow.parser import parse_file

G = f"{{{GRAPHML_NS}}}"
Y = f"{{{Y_NS}}}"

SRC = """\
nodes:
  $cfg: {type: file, label: config.yaml, body: read at start-up}
  $pipeline:
    type: group
    $load: {type: step, args: {path: $cfg}}
    $fit: {type: step}
  ~outer:
    label: Outer region
    $a: {type: step}
    ~inner:
      label: Inner region
      $b: {type: step}
  $alone: {type: step}
edges:
  - {from: $load, to: $fit, type: next, label: then}
  - {from: $b, to: $alone}
"""


def _export(tmp_path, src=SRC):
    path = tmp_path / "d.yaml"
    path.write_text(src, encoding="utf-8")
    return build_graphml(parse_file(path)).getroot()


def _by_id(root):
    """io-flow id -> GraphML <node> element."""
    return {n.find(f"{G}data[@key='d3']").text: n for n in root.iter(f"{G}node")}


def _children(node):
    sub = node.find(f"{G}graph")
    return [] if sub is None else [n.find(f"{G}data[@key='d3']").text for n in sub.findall(f"{G}node")]


def test_labels_are_yed_node_labels(tmp_path):
    nodes = _by_id(_export(tmp_path))
    label = nodes["cfg"].find(f".//{Y}ShapeNode/{Y}NodeLabel")
    assert label.text == "config.yaml"


def test_parent_becomes_group_holding_children(tmp_path):
    nodes = _by_id(_export(tmp_path))
    pipeline = nodes["pipeline"]
    assert pipeline.get("yfiles.foldertype") == "group"
    assert pipeline.find(f".//{Y}ProxyAutoBoundsNode") is not None
    assert _children(pipeline) == ["load", "fit"]


def test_regions_nest_as_dashed_groups(tmp_path):
    root = _export(tmp_path)
    nodes = _by_id(root)
    top = [n.find(f"{G}data[@key='d3']").text for n in root.find(f"{G}graph").findall(f"{G}node")]
    assert "~outer" in top and "~inner" not in top and "alone" in top
    assert _children(nodes["~outer"]) == ["a", "~inner"]
    assert _children(nodes["~inner"]) == ["b"]
    border = nodes["~outer"].find(f".//{Y}GroupNode/{Y}BorderStyle")
    assert border.get("type") == "dashed"



def test_region_inside_a_node_is_a_group_inside_that_node(tmp_path):
    src = """\
nodes:
  $gate:
    type: group
    $lint: {}
    ~spec:
      label: spec review
      $task: {}
      $notes: {}
"""
    root = _export(tmp_path, src)
    nodes = _by_id(root)
    top = [n.find(f"{G}data[@key='d3']").text for n in root.find(f"{G}graph").findall(f"{G}node")]
    assert top == ["gate"]
    assert _children(nodes["gate"]) == ["lint", "~spec"]
    assert _children(nodes["~spec"]) == ["task", "notes"]


def test_group_box_encloses_its_children(tmp_path):
    nodes = _by_id(_export(tmp_path))

    def box(n):
        g = n.find(f".//{Y}Geometry")
        x, y, w, h = (float(g.get(k)) for k in ("x", "y", "width", "height"))
        return x, y, x + w, y + h

    for group, child in (("pipeline", "load"), ("pipeline", "fit"), ("~outer", "~inner"), ("~inner", "b")):
        gx0, gy0, gx1, gy1 = box(nodes[group])
        cx0, cy0, cx1, cy1 = box(nodes[child])
        assert gx0 < cx0 and gy0 < cy0 and cx1 < gx1 and cy1 < gy1, (group, child)


def test_one_fill_per_type(tmp_path):
    nodes = _by_id(_export(tmp_path))

    def fill(i):
        return nodes[i].find(f".//{Y}ShapeNode/{Y}Fill").get("color")

    assert fill("load") == fill("fit") == fill("alone")
    assert fill("cfg") != fill("load")
    assert {fill("cfg"), fill("load")} <= set(TYPE_FILLS)


def test_properties_carry_id_type_and_body(tmp_path):
    nodes = _by_id(_export(tmp_path))
    cfg = nodes["cfg"]
    assert cfg.find(f"{G}data[@key='d4']").text == "file"
    assert cfg.find(f"{G}data[@key='d2']").text == "read at start-up"


def test_edges_resolve_with_labels_and_arrows(tmp_path):
    root = _export(tmp_path)
    gid = {n.get("id"): n.find(f"{G}data[@key='d3']").text for n in root.iter(f"{G}node")}
    edges = {(gid[e.get("source")], gid[e.get("target")]): e for e in root.iter(f"{G}edge")}
    assert set(edges) == {("cfg", "load"), ("load", "fit"), ("b", "alone")}
    then = edges[("load", "fit")]
    assert then.find(f"{G}data[@key='d5']").text == "next"
    assert then.find(f".//{Y}EdgeLabel").text == "then"
    assert then.find(f".//{Y}Arrows").get("target") == "standard"
    assert edges[("b", "alone")].find(f".//{Y}EdgeLabel") is None


def test_cli_writes_graphml(tmp_path, capsys):
    src = tmp_path / "d.yaml"
    src.write_text(SRC, encoding="utf-8")
    assert main(["graphml", str(src)]) == 0
    out = tmp_path / "d.graphml"
    assert ET.parse(out).getroot().tag == f"{G}graphml"
    printed = capsys.readouterr().out
    assert "7 nodes" in printed and "3 groups" in printed and "3 edges" in printed
