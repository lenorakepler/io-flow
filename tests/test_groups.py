"""Edge groups as toggleable, colored series (engine/groups.js).

The parser already carries an edge's `group:` and a legend group entry's extra keys; these tests pin that a group's `color:` and `diagram: groupFade:` reach the viewer, that groups.js ships in the artifact, and (when a headless Chrome is on the machine) that the viewer colors grouped edges, adds the All / None row and fades nodes whose groups are all hidden.
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from io_flow import emit
from io_flow.parser import parse

DOC = {
    "diagram": {"groupFade": True, "hiddenEdgeGroups": ["b"]},
    "nodes": {"$start": {}, "$left": {}, "$right": {}, "$end": {}},
    "edges": [
        {"from": "$start", "to": "$left", "type": "a", "group": "a"},
        {"from": "$left", "to": "$end", "type": "a", "group": "a"},
        {"from": "$start", "to": "$right", "type": "b", "group": "b"},
        {"from": "$right", "to": "$end", "type": "b", "group": "b"},
    ],
    "legend": {
        "groups": [
            {"group": "a", "label": "Run a", "color": "#2a78d6"},
            {"group": "b", "label": "Run b", "color": "#eb6834"},
        ]
    },
}


def test_group_color_and_fade_reach_the_graph():
    g = parse(DOC)
    assert g["legend"]["groups"] == [
        {"group": "a", "label": "Run a", "color": "#2a78d6"},
        {"group": "b", "label": "Run b", "color": "#eb6834"},
    ]
    assert g["diagram"]["groupFade"] is True
    # Same endpoints, different groups: the distinct types keep both edges.
    groups = sorted((e["source"], e["target"], e["group"]) for e in g["edges"])
    assert ("start", "left", "a") in groups and ("start", "right", "b") in groups
    assert len(g["edges"]) == 4


def test_groups_module_ships_after_the_legend():
    manifest = emit.SCRIPT_MANIFEST
    assert manifest.index("engine/ui.js") < manifest.index("engine/groups.js") < manifest.index("engine/viewer.js")
    html = emit.build_html(parse(DOC))
    assert "IOF.groups = { init, paint, refresh }" in html
    assert ".node--group-off" in html


def _chrome():
    env = os.environ.get("IOFLOW_CHROME")
    if env and Path(env).exists():
        return env
    for name in ("chrome-headless-shell", "chromium", "chromium-browser", "google-chrome"):
        hit = shutil.which(name)
        if hit:
            return hit
    hits = sorted(glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell")))
    return hits[-1] if hits else None


@pytest.mark.skipif(_chrome() is None, reason="no headless Chrome found (set IOFLOW_CHROME)")
def test_viewer_colors_edges_adds_all_none_and_fades(tmp_path):
    page = tmp_path / "groups.html"
    page.write_text(emit.build_html(parse(DOC)), encoding="utf-8")
    out = subprocess.run(
        [_chrome(), "--headless", "--no-sandbox", "--disable-gpu", "--virtual-time-budget=10000", "--dump-dom", page.as_uri()],
        capture_output=True, text=True, timeout=120,
    ).stdout
    assert 'class="legend__row legend__row--groups-all"' in out
    assert ">All</button>" in out and ">None</button>" in out

    # Two edges of group a and its legend sample carry its color, and group b's color is set even though b starts hidden.
    assert out.count("--edge: #2a78d6") >= 3
    assert "--edge: #eb6834" in out

    # Node `right` touches only group b's edges, so it fades, and `left` does not.
    assert _has_class(out, "right", "node--group-off")
    assert not _has_class(out, "left", "node--group-off")


def _has_class(dom: str, node_id: str, cls: str) -> bool:
    """Whether the node div for node_id carries cls in its class attribute."""
    marker = f'data-node-id="{node_id}"'
    at = dom.find(marker)
    while at != -1:
        start = dom.rfind("<div", 0, at)
        tag = dom[start:dom.find(">", at) + 1]
        if 'class="' in tag:
            classes = tag.split('class="', 1)[1].split('"', 1)[0].split()
            if "node" in classes:
                return cls in classes
        at = dom.find(marker, at + 1)
    return False
