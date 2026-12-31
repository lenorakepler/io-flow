"""YAML -> normalized recursive graph model.

Grammar: **$name means node, everywhere.** A key starting with ``$`` declares a
node; a ``$``-marked key or string value inside a relation block references
one. Everything else in a node's mapping is a free-form property shown in the
sidebar (and available to templates). One rule covers declaration, nesting,
and reference::

    defaults:
      class: method            # untyped children of a class are methods
    nodes:
      $configfile: {type: file, cli: --config}
      $Config:
        type: class
        loc: src/config.py     # <- not reserved, not $-marked: free data
        $from_yaml:            # <- child node; id "from_yaml"
          args: {path: $configfile}

The output model is a flat list of nodes (each carrying a ``parent`` pointer so
the structure is recursive) plus a flat list of edges::

    {
      "nodes": [{"id", "type", "parent", "label", "data"}, ...],
      "edges": [{"source", "target", "type"?, "label"?}, ...],
    }

Rules:

* **Ids are names.** A node's id is its ``$``-stripped name, and names are
  globally unique -- one flat namespace regardless of nesting. Identity is
  decoupled from location: regrouping a node never changes its id, so
  references (and saved layouts) survive reorganization. When two things
  naturally share a name, pick unique names yourself -- dots carry no
  structural meaning, so ``$Config.run`` and ``$Runner.run`` are just two
  names -- and use ``label:`` for the display name. Labels default to the
  name.
* **Types are free-form.** ``type:`` maps straight to a viewer template +
  ``.node--<type>`` CSS class; no registration anywhere. Untyped nodes get a
  type from the ``defaults:`` block (parent type -> child type, ``_root`` for
  top-level nodes), falling back to what the node structurally is: ``"group"``
  when it holds children, ``"node"`` when it doesn't.
* **References are self-marking.** Inside a relation block, whichever side of
  an entry wears the ``$`` is the reference; the parser never guesses from
  position. Unmarked strings are always literals -- free text can never spawn
  a phantom edge. An unmarked string that *exactly matches* a node id draws an
  ``UnmarkedReferenceWarning`` (a forgotten ``$`` silently drops an edge
  otherwise). Both sides ``$``-marked is an error.
* **The unmarked side of a key-side ref annotates the edge by type.** A
  string is label text (``calls: {$plot: "make figures"}``), a number is a
  flow weight (``calls: {$plot: 42}``) that the viewer renders as stroke
  width (see the ``diagram: edgeWidth:`` block). Explicit ``edges:`` entries
  take an optional numeric ``weight:`` alongside ``type``/``label``.
* **A mapping value is an inline declaration.** ``yes: {$ship: {label: ...}}``
  declares ``$ship`` right there (an ordinary node spec) and draws the edge.
  The new node is the *owner's sibling*, not its child -- containment is
  spelled by a ``$child:`` directly in the node; a ``$child:`` inside a
  relation block means "connected by this relation". Inline specs may carry
  relation blocks of their own, so a tree-shaped flowchart is written as a
  tree. A relation may declare a default ``label:`` for its edges and a
  default ``type:`` for the nodes declared inline in its blocks.
* **``yes: $next`` and ``yes: [$a, $b]`` are shorthands** for a mapping of
  bare references (``{$next: }``), since a ``$``-marked string is always a
  reference. Labels, weights and inline declarations need the mapping form.
* **A relation may render as a box.** ``relations: {yes: {as: answer}}`` puts
  one synthetic node per (owner, relation) -- id ``<owner>.<relation>``, typed
  ``answer``, labeled with the relation's label -- between the owner and
  everything in the block, so several options branch from one "yes" rather
  than each arrow saying it. An unmarked ``as:`` inside a block overrides the
  relation for that owner (``as: edge`` is the default arrow form).
* **Explicit ``edges:`` lists may live at top level or inside any node.**
  Inside a node, an omitted ``from``/``to`` defaults to the declaring node.
  Placement is organization only and never changes meaning: references are
  always global names. (``edges`` is therefore a reserved key in node
  mappings.)
* **``steps:`` is a list of children whose position is their identity.** The
  id is the parent's plus the index (``$stages2``) and the index rides along
  as ``number`` in the node's data, so an ordered pipeline needs no name per
  stage. Items are ordinary node specs (a bare string is its label); untyped
  ones default to ``step``. Reordering renumbers -- that is the trade.
  ``autoedges:`` beside the list chains each step to the next (``true`` types
  them ``next``; a string names the type).
* **``~region`` groups without containing.** It may sit at the top of
  ``nodes:`` or inside any node; its ``$``-members keep the parent they would
  have had without it (None at the top, else that node), and the viewer draws
  a backdrop around wherever they land. Every node *declared under* the
  region at its level joins it -- members and nodes declared inline in their
  relation blocks alike -- so the backdrop encloses the whole branch written
  there. A region's ``type:`` is the default type for those same nodes, so a
  region of questions says ``type: question`` once; members' children follow
  the parent-type rules. A region inside a node carries ``parent``.
  Regions nest (a node joins every enclosing one), and a ``~region`` may sit
  inside a relation block: its members are declared inline there, each
  connected by that relation -- "the yes branch, as a region". A relation
  may declare that for every block at once: ``relations: {yes: {region:
  true}}`` wraps whatever each ``yes:`` block declares in an automatic
  region ``<owner>.<relation>``.
* **Two-pass.** Every node id is collected first, then references are
  resolved, so forward references work regardless of document order.
* Unresolved ``$refs`` emit a loud ``UnresolvedReferenceWarning`` listing
  close candidates -- a plausible-but-wrong diagram is worse than a noisy one.

Extending the vocabulary (none of it touches this module):

* New **node types** are free-form ``type:`` values (+ optional template/CSS).
* New **containers** are just nodes with ``$``-children; compound-ness is a
  state, not a type.
* New **edge semantics** are one entry in the document's ``relations:`` block
  (or, for built-ins, ``EDGE_KEYS`` below). Because references self-mark,
  a relation declares only its ``direction``.

The ``children:``-fence grammar this replaced is documented in
GRAMMAR_ALTERNATIVES.md, including a revert recipe.
"""

from __future__ import annotations

import difflib
import warnings
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

from .emit import SKIN_SUFFIXES, is_inline_css

SIGIL = "$"
# A region groups nodes *visually* without containing them: its `$`-members
# keep their parent (free to lay out by connectivity) and the region is drawn
# afterwards as a backdrop around wherever they land. `#` can't
# be a YAML key (it starts a comment), so regions use `~` -- read as a soft,
# approximate grouping, the opposite of a hard bounding box.
REGION_SIGIL = "~"
DEFAULT_TYPE = "node"


class DuplicateNodeError(ValueError):
    """Raised when two nodes would share the same name (names are global)."""


class UnresolvedReferenceWarning(UserWarning):
    """A ``$``-marked reference did not match any known node id."""


class UnmarkedReferenceWarning(UserWarning):
    """An unmarked literal in a relation block exactly matches a node id."""


class UnusedDefaultWarning(UserWarning):
    """A ``defaults:`` key matched no parent type (usually a node name)."""


# Built-in relation kinds: name -> direction.
#
# "in":  data flows from the referenced node INTO the owner
#        (edge source = referenced id, target = owner).
# "out": the owner points AT the referenced node
#        (edge source = owner, target = referenced id).
#
# Because references are $-marked, a relation needs no "key or value?" axis:
# whichever side of an entry wears the $ is the reference; the unmarked side
# is a literal (arg name, label text, or default value).
#
# The relation name doubles as the edge's ``type`` tag, which the viewer
# exposes as an ``edge--<type>`` CSS class.
EDGE_KEYS: dict[str, str] = {
    "args": "in",
    "calls": "out",
    "returns": "out",
}

# Box faces an edge endpoint may be pinned to (``anchor:`` blocks).
ANCHOR_SIDES = ("left", "right", "top", "bottom")


def _anchor_spec(value: Any, where: str) -> dict[str, str]:
    """Validate ``anchor: {from: side, to: side}`` (both ends optional).

    ``from``/``to`` name the *rendered edge's* source and target endpoint,
    matching the keys of explicit edges; sides are box faces. An undeclared
    end keeps the viewer's automatic (dominant-axis) choice.
    """
    if not isinstance(value, dict):
        raise ValueError(
            f"{where}: anchor must be a mapping like {{from: bottom, to: top}}"
        )
    unknown = set(value) - {"from", "to"}
    if unknown:
        raise ValueError(
            f"{where}: unknown anchor key(s) {', '.join(sorted(map(str, unknown)))}; "
            f"expected 'from' and/or 'to'"
        )
    out: dict[str, str] = {}
    for end in ("from", "to"):
        side = value.get(end)
        if side is None:
            continue
        side = str(side)
        if side not in ANCHOR_SIDES:
            raise ValueError(
                f"{where}: anchor {end} must be one of {', '.join(ANCHOR_SIDES)}, "
                f"got {side!r}"
            )
        out[end] = side
    if not out:
        raise ValueError(f"{where}: anchor declares neither 'from' nor 'to'")
    return out


def _edge_look(spec: dict[str, Any], where: str) -> dict[str, Any]:
    """The look an edge spec writes in YAML: ``color`` (any CSS colour), ``dash`` (true for the default dashes, false for a solid line, or a dash pattern such as ``"5 4"``) and ``width`` (a stroke width in px). The viewer sets them on the path, so they win over CSS rules for the edge type."""
    out: dict[str, Any] = {}
    if spec.get("color") is not None:
        out["color"] = str(spec["color"])
    dash = spec.get("dash")
    if dash is True:
        out["dash"] = "6 4"
    elif dash is False:
        out["dash"] = "none"
    elif isinstance(dash, (str, int, float)):
        out["dash"] = str(dash)
    elif dash is not None:
        raise ValueError(f"{where}: 'dash' must be true, false or a dash pattern such as \"5 4\", got {dash!r}")
    width = spec.get("width")
    if width is not None:
        if isinstance(width, bool) or not isinstance(width, (int, float)) or width <= 0:
            raise ValueError(f"{where}: 'width' must be a positive number of px, got {width!r}")
        out["width"] = width
    return out


# What a type declaration may say about layout, beyond its look. Each is a default for every node of the type (a node's own `tier:`, `elk:` or `anchors:` wins); `layout: stack` and `direction:` exist only on types.
TYPE_LAYOUT_KEYS = ("layout", "tier", "elk", "anchors", "direction")
TYPE_RELATION_KEYS = ("label", "anchor", "color", "dash", "width")
DIRECTIONS = ("RIGHT", "DOWN", "LEFT", "UP")


class Relations:
    """What the document's ``relations:`` block (plus the built-ins) declares.

    ``direction``: name -> ``"in"``/``"out"`` (membership here is what makes a
    key a relation block). ``anchor``/``label``: per-relation defaults stamped
    onto every edge the relation derives, where the edge says nothing itself.
    ``type``: the default node type for nodes *declared inline* in that
    relation's block (see ``record_edges``). ``as_node``: relations rendered
    as a box rather than an arrow -- name -> the box's node type.
    """

    def __init__(self) -> None:
        self.direction: dict[str, str] = dict(EDGE_KEYS)
        self.anchor: dict[str, dict[str, str]] = {}
        self.label: dict[str, str] = {}
        self.type: dict[str, str] = {}
        self.as_node: dict[str, str] = {}
        self.region: dict[str, dict[str, Any]] = {}
        self.look: dict[str, dict[str, Any]] = {}


def _region_opt(value: Any, where: str) -> dict[str, Any] | None:
    """Normalize a ``region:`` option: ``true`` -> ``{}`` (defaults), a mapping
    of region fields (label/class/type) -> itself, ``false``/``None`` -> None."""
    if value is None or value is False:
        return None
    if value is True:
        return {}
    if isinstance(value, dict):
        bad = [k for k in value if str(k) not in ("label", "class", "type", "together")]
        if bad:
            raise ValueError(
                f"{where}: 'region' takes label/class/type/together only, got {bad[0]!r}"
            )
        return {str(k): v for k, v in value.items()}
    raise ValueError(
        f"{where}: 'region' must be true, false, or a mapping of label/class/type/together, "
        f"got {value!r}"
    )


def _together(value: Any, parent_id: str | None, where: str) -> bool:
    """A region's ``together:``: true has the layout keep its members in one block with room for the backdrop, false lets them land where their edges take them. Unset, a region inside a node keeps them together (siblings there sit too close for a backdrop drawn afterwards) and a top-level one does not."""
    if value is None:
        return parent_id is not None
    if not isinstance(value, bool):
        raise ValueError(f"{where}: 'together' must be true or false, got {value!r}")
    return value


def _as_type(value: Any, where: str) -> str | None:
    """Normalize an ``as:`` option: ``edge`` (the default) -> None, else a type."""
    if value is None:
        return None
    if not isinstance(value, str) or not value or value.startswith(SIGIL):
        raise ValueError(
            f"{where}: 'as' must be 'edge' or a node type name, got {value!r}"
        )
    return None if value == "edge" else value


def _edge_keys_for(data: dict[str, Any]) -> Relations:
    """Built-in EDGE_KEYS plus any registered in the document's ``relations:``.

    A diagram can declare new relationship kinds without touching this module::

        relations:
          emits:    {direction: out}
          reads:    {direction: in}
          inherits: {direction: out, anchor: {from: top, to: bottom}}
          yes:      {direction: out, label: yes, type: outcome}
          no:       {as: answer, region: true}

    Each registered name becomes usable on any node exactly like ``calls:``,
    tags its edges with ``type: <name>`` (so ``edge--<name>`` is stylable from
    CSS), and follows the same resolve/warn rules. An ``anchor:`` or ``label:``
    on the relation is stamped onto every edge it derives that doesn't set its
    own (re-registering a built-in name works, so ``calls`` can carry a default
    anchor too). ``type:`` is the default type of nodes declared inline in the
    relation's block -- a ``defaults:`` entry for the parent type still wins,
    as it does over the ``step`` fallback. ``as:`` is ``edge`` (default) or a
    node type: the relation then renders as a *box* of that type between the
    owner and its targets (see ``record_edges``). ``region:`` (``true`` or a
    mapping of label/class/type) wraps everything declared in each of the
    relation's blocks in an automatic region, ``<owner>.<relation>``.
    """
    rel = Relations()
    for name, spec in (data.get("relations", {}) or {}).items():
        spec = spec or {}
        if "ref" in spec:
            raise ValueError(
                f"relations.{name}: 'ref' is obsolete -- references are "
                f"$-marked, so either side of an entry may hold the reference"
            )
        direction = str(spec.get("direction", "out"))
        if direction not in ("in", "out"):
            raise ValueError(
                f"relations.{name}: direction must be 'in' or 'out', got {direction!r}"
            )
        rel.direction[str(name)] = direction
        if spec.get("anchor") is not None:
            rel.anchor[str(name)] = _anchor_spec(spec["anchor"], f"relations.{name}")
        if spec.get("label") is not None:
            rel.label[str(name)] = str(spec["label"])
        if spec.get("type") is not None:
            rel.type[str(name)] = str(spec["type"])
        as_type = _as_type(spec.get("as"), f"relations.{name}")
        if as_type is not None:
            rel.as_node[str(name)] = as_type
        region = _region_opt(spec.get("region"), f"relations.{name}")
        if region is not None:
            rel.region[str(name)] = region
        look = _edge_look(spec, f"relations.{name}")
        if look:
            rel.look[str(name)] = look
    return rel


def _load_types_value(value: Any, base_dir: Path) -> dict[str, Any]:
    """Resolve a ``types:`` value into a single merged mapping.

    Accepts the inline mapping (unchanged), a **file path** to a YAML file of
    ``{type: declaration}``, or a **list** mixing paths and inline mappings --
    merged in order, later entries winning (same rule as everywhere else).
    Paths resolve relative to the YAML's directory; ``~`` expands; absolute
    paths pass through.
    """
    yaml = YAML(typ="safe")
    merged: dict[str, Any] = {}

    def merge_one(item: Any) -> None:
        if isinstance(item, str):
            p = Path(item).expanduser()
            p = p if p.is_absolute() else base_dir / p
            if not p.exists():
                raise ValueError(f"types: file not found: {p}")
            loaded = yaml.load(p.read_text(encoding="utf-8")) or {}
            if not isinstance(loaded, dict):
                raise ValueError(f"{p}: must be a mapping of type name -> declaration")
            merged.update({str(k): v for k, v in loaded.items()})
        elif isinstance(item, dict):
            merged.update({str(k): v for k, v in item.items()})
        else:
            raise ValueError(
                "types: entries must be a mapping or a file path, got "
                f"{type(item).__name__}"
            )

    if isinstance(value, list):
        for item in value:
            merge_one(item)
    else:
        merge_one(value)
    return merged


def parse_file(path: str | Path) -> dict[str, Any]:
    """Parse a YAML file at ``path`` into the graph model."""
    path = Path(path)
    yaml = YAML(typ="safe")
    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.load(fh)
    # `types:` may be an inline mapping (as always) or a path / list of paths to
    # external YAML files, resolved relative to this file. Fold it to a mapping
    # before parse() so the rest of the pipeline is unchanged.
    if isinstance(data, dict) and data.get("types") is not None and not isinstance(
        data["types"], dict
    ):
        data["types"] = _load_types_value(data["types"], path.parent)
    graph = parse(data or {}, base_dir=path.parent)
    # Default the HTML title to the source filename; an explicit YAML
    # ``title:`` (set in parse()) takes precedence.
    graph.setdefault("title", f"io-flow: {path.stem}")
    # Resolve style: paths relative to the YAML's directory (not the CWD), so
    # `io-flow edit` run from anywhere finds them. `~` expands; absolute paths
    # pass through. A skin entry without a .css/.js suffix is a bundled name,
    # not a path, and is left alone; so is one holding raw CSS (contains `{`).
    style = graph.get("style")
    if style:
        def _resolve(val: str) -> str:
            p = Path(val).expanduser()
            return str(p if p.is_absolute() else path.parent / p)

        for key in ("css", "templates"):
            if style.get(key):
                style[key] = _resolve(style[key])
        if style.get("skin"):
            style["skin"] = [
                _resolve(s)
                if not is_inline_css(s) and Path(s).suffix in SKIN_SUFFIXES
                else s
                for s in style["skin"]
            ]
    # `layoutFile:` (top level) sends saved positions to a sidecar YAML instead
    # of this source file, so editing the source doesn't clobber a hand-tuned
    # layout. Resolved relative to the source; consumers read/write there.
    lf = (data or {}).get("layoutFile")
    if isinstance(lf, str) and lf.strip():
        p = Path(lf).expanduser()
        graph["_layout_path"] = str(p if p.is_absolute() else path.parent / p)
    return graph


def _strip(ref: str) -> str:
    return ref[len(SIGIL) :]


def _legend_entries(block: Any, where: str, key: str = "type") -> list[dict[str, Any]]:
    """A legend's ``nodes:``/``edges:``/``groups:`` as [{<key>, label, ...}, ...].
    ``key`` is ``type`` for nodes/edges and ``group`` for groups.

    Three spellings, because a legend is written in passing: a bare list of
    type names, a ``{type: caption}`` mapping, or full specs when an entry
    needs data of its own (a ``file`` whose ``cli:`` shows in its meta line).
    The caption becomes the entry's label, so the sample reads like the thing
    it stands for rather than needing a second column.
    """
    if isinstance(block, dict):
        items: list[Any] = [{key: k, "label": v} for k, v in block.items()]
    elif isinstance(block, list):
        items = list(block)
    else:
        raise ValueError(f"legend.{where}: must be a list or a mapping, got {block!r}")
    out = []
    for item in items:
        if isinstance(item, str):
            item = {key: item}
        # A one-key `{<key>: caption}` mapping inside the list -- the same
        # spelling the mapping form uses, which is what you write when only
        # some entries need a caption.
        elif isinstance(item, dict) and len(item) == 1:
            (k, value), = item.items()
            if str(k) not in (key, "label") and isinstance(value, str):
                item = {key: k, "label": value}
        if not isinstance(item, dict) or item.get(key) is None:
            raise ValueError(
                f"legend.{where}: each entry needs a {key} -- a name, a "
                f"{{{key}: caption}} pair, or a mapping with `{key}:` "
                f"(got {item!r})"
            )
        entry = {str(k): v for k, v in _plain(item).items()}
        entry[key] = str(entry[key])
        entry["label"] = str(entry.get("label") or entry[key])
        out.append(entry)
    return out


def _legend(block: Any) -> dict[str, Any]:
    """The ``legend:`` block: samples rendered by the real templates.

    Declaring one replaces the viewer's automatic type legend, which lists
    every type present as a bare chip -- this one says which types are worth
    explaining, and what to call them.
    """
    if not isinstance(block, dict):
        raise ValueError("legend: must be a mapping of title/nodes/edges")
    unknown = set(map(str, block)) - {"title", "nodes", "edges", "edgeKey", "groups"}
    if unknown:
        raise ValueError(
            f"legend: unknown key(s) {', '.join(sorted(unknown))}; "
            f"expected title, nodes, edges, edgeKey, groups"
        )
    out: dict[str, Any] = {}
    title = block.get("title")
    if isinstance(title, str) and title.strip():
        out["title"] = title.strip()
    for where in ("nodes", "edges", "edgeKey"):
        if block.get(where) is not None:
            out[where] = _legend_entries(block[where], where)
    if block.get("groups") is not None:
        out["groups"] = _legend_entries(block["groups"], "groups", key="group")
    return out


_SRC_LANG = {
    "py": "python", "yaml": "yaml", "yml": "yaml", "json": "json",
    "md": "markdown", "markdown": "markdown", "txt": "text",
}
_SRC_MAX_BYTES = 256 * 1024  # cap embedded file size so the HTML stays sane


def parse(data: dict[str, Any], base_dir: Path | None = None) -> dict[str, Any]:
    """Parse an already-loaded YAML mapping into the graph model.

    ``base_dir`` (set by ``parse_file``) is where a node's ``src:`` file path
    resolves from; its text is embedded in ``graph['fileContents']`` so a viewer
    panel can show it with no filesystem at runtime. Without a ``base_dir``,
    ``src:`` is left as plain data (no embedding)."""
    nodes: list[dict[str, Any]] = []
    seen: set[str] = set()
    # node id -> {name, lang, text, truncated}; embedded file bodies for src:.
    file_contents: dict[str, dict[str, Any]] = {}

    relations = _edge_keys_for(data)
    edge_keys = relations.direction
    relation_anchors = relations.anchor

    defaults = data.get("defaults", {}) or {}
    if not isinstance(defaults, dict):
        raise ValueError(f"defaults: must be a mapping of parent type -> child type")

    # `descriptors:` registers data fields that render as their own child box
    # rather than sidebar text: a `{field: child-type}` mapping. A node carrying
    # such a field gets a synthetic first child of that type, holding the value
    # as `text`. These children take layout space but never need an id of their
    # own and are never edge endpoints -- like `steps`, position is identity.
    descriptors = data.get("descriptors", {}) or {}
    if not isinstance(descriptors, dict):
        raise ValueError(
            "descriptors: must be a mapping of field name -> child node type"
        )
    descriptors = {str(k): str(v) for k, v in descriptors.items()}

    # `rows:` registers keys whose mapping lists a node's rows by name: `rows: {values: value}` makes `values: {PASS: pass, FAIL: {type: fail}}` on any node two children, `<node>.PASS` and `<node>.FAIL`, labeled by their keys. A string entry is the row's type, a mapping is a node spec, and an empty entry takes the registered default type. The ids are scoped to the node, so every check can have its own PASS without inventing a unique name.
    rows = data.get("rows", {}) or {}
    if not isinstance(rows, dict):
        raise ValueError("rows: must be a mapping of key -> default row type")
    rows = {str(k): (str(v) if v is not None else DEFAULT_TYPE) for k, v in rows.items()}
    for key in rows:
        if key.startswith((SIGIL, REGION_SIGIL)) or key in edge_keys or key in (
            "edges", "steps", "autoedges", "type", "label", "class"
        ):
            raise ValueError(
                f"rows: {key!r} is already a node, region, relation or reserved key"
            )

    # A type may say what its untyped children are: `childtype:` in the
    # declaration, which beats the structural fallback and loses to an explicit
    # `defaults:` entry (that is the diagram overriding a shared declaration).
    # Read from the packaged types plus this document's own `types:` block --
    # a project templates/ dir is loaded later, at render time, so a
    # `childtype:` declared there is reported below rather than ignored.
    from . import jinja_templates  # local: jinja_templates imports this module

    declarations = jinja_templates.load_types(None, data.get("types"))

    # Layout and edge settings a type carries for its nodes, resolved along its `extends:` chain (nearest declaration wins; a type's `relations:` merge relation by relation, key by key). Returns (layout, relations): layout holds stack/tier/elk/anchors/direction, relations maps a relation name to its label/anchor/look defaults for edges written on nodes of the type. Read from the packaged types and this document's `types:` block, like `childtype:`.
    type_cache: dict[str, tuple[dict[str, Any], dict[str, dict[str, Any]]]] = {}

    def type_settings(type_name: str | None) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        if type_name is None or type_name not in declarations:
            return {}, {}
        if type_name in type_cache:
            return type_cache[type_name]
        where = f"types.{type_name}"
        fields, _classes = jinja_templates.resolve_type(type_name, declarations)
        raw: dict[str, Any] = {}
        rels_raw: dict[str, dict[str, Any]] = {}
        for step in reversed(fields["chain"]):  # farthest ancestor first, so nearest wins
            decl = declarations[step] or {}
            raw.update({k: decl[k] for k in TYPE_LAYOUT_KEYS if decl.get(k) is not None})
            step_rels = decl.get("relations")
            if step_rels is None:
                continue
            if not isinstance(step_rels, dict):
                raise ValueError(f"types.{step}.relations: must be a mapping of relation name -> defaults")
            for rname, rspec in step_rels.items():
                if not isinstance(rspec, dict):
                    raise ValueError(f"types.{step}.relations.{rname}: must be a mapping of {'/'.join(TYPE_RELATION_KEYS)}")
                rels_raw.setdefault(str(rname), {}).update(rspec)
        layout: dict[str, Any] = {}
        if "layout" in raw:
            if raw["layout"] != "stack":
                raise ValueError(f"{where}: 'layout' must be 'stack' (a stacked list of the children), got {raw['layout']!r}")
            layout["stack"] = True
        if "tier" in raw:
            if isinstance(raw["tier"], bool) or not isinstance(raw["tier"], (int, float)):
                raise ValueError(f"{where}: 'tier' must be a number, got {raw['tier']!r}")
            layout["tier"] = raw["tier"]
        if "elk" in raw:
            if not isinstance(raw["elk"], dict):
                raise ValueError(f"{where}: 'elk' must be a mapping of ELK options")
            layout["elk"] = {str(k): str(v) for k, v in raw["elk"].items()}
        if "anchors" in raw:
            a = raw["anchors"]
            if not isinstance(a, dict) or set(map(str, a)) - {"in", "out"} or any(str(v) not in ANCHOR_SIDES for v in a.values()):
                raise ValueError(f"{where}: 'anchors' must map in/out to one of {', '.join(ANCHOR_SIDES)}, got {a!r}")
            layout["anchors"] = {str(k): str(v) for k, v in a.items()}
        if "direction" in raw:
            d = str(raw["direction"]).upper()
            if d not in DIRECTIONS:
                raise ValueError(f"{where}: 'direction' must be one of {', '.join(DIRECTIONS)}, got {raw['direction']!r}")
            layout["direction"] = d
        rels: dict[str, dict[str, Any]] = {}
        for rname, rspec in rels_raw.items():
            rwhere = f"{where}.relations.{rname}"
            if rname not in edge_keys:
                raise ValueError(f"{rwhere}: {rname!r} is not a relation (built-in or in relations:)")
            bad = sorted(set(map(str, rspec)) - set(TYPE_RELATION_KEYS))
            if bad:
                raise ValueError(f"{rwhere}: unknown key(s) {', '.join(bad)}; expected {', '.join(TYPE_RELATION_KEYS)}")
            out: dict[str, Any] = {}
            if rspec.get("label") is not None:
                out["label"] = str(rspec["label"])
            if rspec.get("anchor") is not None:
                out["anchor"] = _anchor_spec(rspec["anchor"], rwhere)
            look = _edge_look(rspec, rwhere)
            if look:
                out["look"] = look
            rels[rname] = out
        type_cache[type_name] = (layout, rels)
        return type_cache[type_name]

    # Check every type this document declares, used or not, so a typo in a setting fails here rather than doing nothing.
    for declared in (data.get("types") or {}):
        type_settings(str(declared))

    def child_type(parent_type: str | None) -> str | None:
        if parent_type is None or parent_type not in declarations:
            return None
        fields, _classes = jinja_templates.resolve_type(parent_type, declarations)
        value = fields.get("childtype")
        return str(value) if value is not None else None

    # Regions open around their member walk (a stack: a region may be declared inside a relation block of a node that is itself in a region, or inside a node that a region holds). A region sits at one level, the parent of the node or block it is written in (None at the top of nodes:). Every node declared at that level while the region is open -- a member, or a node declared inline in a member's relation block -- joins it, so the backdrop encloses the whole branch written under it; a member's own children are inside the member's box already and join nothing. A region's `type:` is the default type for those same nodes (innermost wins); members' children follow the usual parent-type rules.
    regions: list[dict[str, Any]] = []
    region_ids: set[str] = set()
    open_regions: list[dict[str, Any]] = []

    def default_type(
        parent_type: str | None, fallback: str = DEFAULT_TYPE, parent_id: str | None = None
    ) -> str:
        for region in reversed(open_regions):
            if region.get("parent") == parent_id and region.get("type") is not None:
                return str(region["type"])
        key = parent_type if parent_type is not None else "_root"
        if key in defaults:
            return str(defaults[key])
        return child_type(parent_type) or fallback

    # Reference sites recorded during the walk and resolved in pass 2.
    # Each entry: (owner_node_id, edge_type, ref, annotation, context_key)
    # where `annotation` is the unmarked side of a key-side ref (str = label,
    # number = weight) and `context_key` only serves warning messages for
    # value-side refs.
    sites: list[tuple[str, str, str, Any, str | None]] = []
    # Unmarked strings in relation blocks, checked in pass 2 against node ids
    # (a forgotten $ silently drops an edge; make that loud).
    literals: list[tuple[str, str, str]] = []  # (owner, edge_type, text)
    # Boxes made by `as:` relations; edges leaving one skip the relation's
    # default label (the box already says it).
    junctions: set[str] = set()
    # Explicit `edges:` entries, top-level (owner None) or declared inside a
    # node (owner = that node's id, filling an omitted from/to endpoint).
    explicit: list[tuple[str | None, Any]] = []

    def record_explicit(owner: str | None, block: Any) -> None:
        where = f"on {SIGIL}{owner}" if owner else "at top level"
        if not isinstance(block, list):
            raise ValueError(f"edges: {where} must be a list of edge mappings")
        for espec in block:
            explicit.append((owner, espec))

    def record_edges(
        node_id: str,
        spec: dict[str, Any],
        parent_id: str | None,
        parent_type: str | None,
    ) -> None:
        """Queue every relation-block entry on ``spec`` for pass 2.

        ``parent_id``/``parent_type`` are the *owner's* parent: a node declared
        inline in a relation block becomes the owner's sibling, not its child.
        """
        for edge_type in edge_keys:
            block = spec.get(edge_type, {}) or {}
            # Shorthands for plain references: `yes: $next` and `yes: [$a, $b]`
            # mean `yes: {$next: }` / `yes: {$a: , $b: }`. A $-marked string is
            # always a reference, so no new rule is involved -- only a shape.
            if isinstance(block, str):
                block = [block]
            if isinstance(block, list):
                bad = [x for x in block if not (isinstance(x, str) and x.startswith(SIGIL))]
                if bad:
                    raise ValueError(
                        f"{SIGIL}{node_id}.{edge_type}: a list form holds $-references "
                        f"only (got {bad[0]!r}); use a mapping for labels, weights, or "
                        f"inline declarations"
                    )
                block = {ref: None for ref in block}
            if not isinstance(block, dict):
                raise ValueError(
                    f"{SIGIL}{node_id}.{edge_type}: must be a mapping, a $-reference, "
                    f"or a list of $-references, got {block!r}"
                )
            # An unmarked `group:` inside a relation block tags every edge that
            # block derives (overriding the node's own `group:`), so a node can
            # split its relations across groups -- e.g. `reads: {group: s2, ...}`.
            block_group = None
            if isinstance(block, dict):
                g = block.get("group")
                if isinstance(g, (list, tuple)):
                    block_group = [str(x) for x in g]  # an edge may be in many groups
                elif g is not None and not str(g).startswith(SIGIL):
                    block_group = str(g)
            # A relation may render *as a box*: `relations: {yes: {as: answer}}`
            # puts one synthetic node per (owner, relation) between the owner
            # and everything in the block -- the answer the options branch
            # from. The box is fully determined by the owner and the relation,
            # so it needs no id of its own: `<owner>.<relation>` (addressable
            # like any node), typed `as`, labeled with the relation's label,
            # carrying the relation name as a CSS class and as `relation` data.
            # An unmarked `as:` inside the block overrides the relation's
            # setting for this one owner (`as: edge` goes back to arrows).
            as_type = relations.as_node.get(edge_type)
            if isinstance(block, dict) and "as" in block and not str(block["as"]).startswith(SIGIL):
                as_type = _as_type(block["as"], f"{SIGIL}{node_id}.{edge_type}")
            edge_owner = node_id
            has_entries = any(
                str(k).startswith((SIGIL, REGION_SIGIL))
                or (isinstance(v, str) and v.startswith(SIGIL))
                for k, v in block.items()
                if str(k) not in ("group", "as", "region")
            )
            if as_type is not None and has_entries:
                junction = f"{node_id}.{edge_type}"
                add_node(
                    junction,
                    {
                        "type": as_type,
                        "label": relations.label.get(edge_type, edge_type),
                        "class": edge_type,
                        "relation": edge_type,
                    },
                    parent_id,
                    parent_type,
                    as_type,
                )
                # owner -> box, unlabeled ("" = explicitly none: the box IS the
                # label). Direction flips for `in` relations as for any site.
                sites.append((node_id, edge_type, junction, "", None, block_group))
                edge_owner = junction
                junctions.add(junction)
            # `relations: {yes: {region: true}}` wraps everything *declared*
            # in each `yes:` block in an automatic region `<owner>.<relation>`
            # (labeled like the box would be, classed `<relation>`), the
            # declared form of `yes: {~r: {...}}`. References declared
            # elsewhere are not written here, so they stay outside; a block
            # that declares nothing makes no region. The region sits at the
            # owner's level, beside it like the nodes the block declares. An
            # unmarked `region:` inside the block overrides the relation's setting.
            auto_region = relations.region.get(edge_type)
            if isinstance(block, dict) and "region" in block and not str(block["region"]).startswith(SIGIL):
                auto_region = _region_opt(block["region"], f"{SIGIL}{node_id}.{edge_type}")
            declares = any(
                (str(k).startswith(SIGIL) and isinstance(v, dict)) or str(k).startswith(REGION_SIGIL)
                for k, v in block.items()
            )
            opened: dict[str, Any] | None = None
            if auto_region is not None and declares:
                rid = f"{node_id}.{edge_type}"
                if rid in region_ids:
                    raise ValueError(f"duplicate region {REGION_SIGIL}{rid}")
                opened = {
                    "id": rid,
                    "label": str(auto_region.get("label", relations.label.get(edge_type, edge_type))),
                    "members": [],
                    "class": str(auto_region.get("class", edge_type)),
                }
                if auto_region.get("type") is not None:
                    opened["type"] = str(auto_region["type"])
                if parent_id is not None:
                    opened["parent"] = parent_id
                if _together(auto_region.get("together"), parent_id, f"{SIGIL}{node_id}.{edge_type}"):
                    opened["together"] = True
                regions.append(opened)
                region_ids.add(rid)
                open_regions.append(opened)
            try:
                _record_entries(node_id, edge_type, block, block_group, edge_owner, parent_id, parent_type)
            finally:
                if opened is not None:
                    open_regions.pop()

    def _record_entries(
        node_id: str,
        edge_type: str,
        block: dict[str, Any],
        block_group: Any,
        edge_owner: str,
        parent_id: str | None,
        parent_type: str | None,
    ) -> None:
        """The entries of one relation block (see ``record_edges``)."""
        for key, value in block.items():
            key = str(key)
            if key == "group" and block_group is not None:
                continue  # the block-level group tag, not an edge
            if key in ("as", "region") and not str(value).startswith(SIGIL):
                continue  # block-level options, not edges
            if key.startswith(REGION_SIGIL):
                # A region inside the block: its members are declared
                # inline here (each connected by this relation) and the
                # region's backdrop wraps them plus everything declared
                # under them -- "the yes branch, as a region". Its members
                # are the owner's siblings, so it sits at the owner's level.
                add_region(
                    key[len(REGION_SIGIL):],
                    value,
                    on_member=lambda nid: sites.append(
                        (edge_owner, edge_type, nid, None, None, block_group)
                    ),
                    parent_id=parent_id,
                    parent_type=parent_type,
                )
                continue
            key_ref = key.startswith(SIGIL)
            value_ref = isinstance(value, str) and value.startswith(SIGIL)
            if key_ref and value_ref:
                raise ValueError(
                    f"{edge_type} entry {key}: {value} on {SIGIL}{node_id}: both "
                    f"sides are $-marked; exactly one side may be the reference"
                )
            if key_ref and isinstance(value, dict):
                # A mapping value is an *inline declaration*: the node is
                # declared right here (an ordinary node spec -- type, data,
                # $children, relation blocks of its own) and the edge is
                # drawn as for any reference. The new node is the owner's
                # sibling: containment already has a spelling (a $child
                # directly in the node), so this one means "connected by
                # this relation". Nesting relation blocks inside inline
                # specs is how a tree-shaped flowchart reads as a tree.
                add_node(
                    _strip(key),
                    value,
                    parent_id,
                    parent_type,
                    relations.type.get(edge_type, DEFAULT_TYPE),
                )
                sites.append((edge_owner, edge_type, _strip(key), None, None, block_group))
            elif key_ref:
                # Unmarked value annotates the edge: a string is label
                # text ("" = none), a number is a flow weight.
                sites.append((edge_owner, edge_type, _strip(key), value, None, block_group))
            elif value_ref:
                # Unmarked key is a name for the connection (arg name).
                sites.append((edge_owner, edge_type, _strip(value), None, key, block_group))
            else:
                # Pure literal entry (e.g. a default value); no edge. Pass 2
                # warns if either side exactly matches a node id.
                literals.append((node_id, edge_type, key))
                if isinstance(value, str):
                    literals.append((node_id, edge_type, value))

    def add_node(
        name: str,
        spec: Any,
        parent_id: str | None,
        parent_type: str | None,
        fallback_type: str = DEFAULT_TYPE,
    ) -> None:
        if not name:
            raise ValueError(
                f"invalid node name {SIGIL!r}"
                + (" under " + parent_id if parent_id else "")
                + ": names must be non-empty"
            )
        spec = spec or {}
        if not isinstance(spec, dict):
            raise ValueError(f"node {SIGIL}{name}: spec must be a mapping, got {spec!r}")
        # The name IS the id: one flat, global namespace. Nesting sets the
        # `parent` pointer only, so regrouping never changes identity.
        node_id = name
        if node_id in seen:
            raise DuplicateNodeError(
                f"duplicate node name {SIGIL}{node_id}: names are global, even "
                f"inside different parents. Rename one (dots are fine, e.g. "
                f"{SIGIL}Config.{node_id}) and set 'label: {node_id}' to keep "
                f"the display name."
            )
        seen.add(node_id)

        label = spec.get("label")
        # `$children` and `~regions` of children, in the order written. A region here holds children of this node: they get it as their parent and the backdrop is drawn around them inside this node's box.
        children = {k: v for k, v in spec.items() if str(k).startswith((SIGIL, REGION_SIGIL))}
        # An untyped node falls back to what it structurally *is*: `group` when
        # it holds children, `node` when it doesn't. It renders through
        # group.html either way -- compound-ness is a state -- but carrying the
        # type means `.node--group` styling applies too. A `defaults:` entry
        # still wins, as does the `step` fallback inside a `steps:` list.
        if fallback_type == DEFAULT_TYPE and (
            children or spec.get("steps") or any(spec.get(k) for k in rows)
        ):
            fallback_type = "group"
        node_type = (
            str(spec["type"]) if spec.get("type") is not None
            else default_type(parent_type, fallback_type, parent_id)
        )
        # `edges` is reserved inside a node: a locally-declared explicit-edge
        # list (an omitted from/to defaults to this node), not sidebar data.
        if "edges" in spec:
            record_explicit(node_id, spec["edges"])
        node_data = {
            str(k): v
            for k, v in spec.items()
            if not str(k).startswith((SIGIL, REGION_SIGIL))
            and k not in ("edges", "steps", "autoedges")
            and str(k) not in rows
        }
        node: dict[str, Any] = {
            "id": node_id,
            "type": node_type,
            "parent": parent_id,
            # label defaults to the name; the name stays the unique,
            # addressable key.
            "label": label if label is not None else name,
            "data": _plain(node_data),
        }
        here = [r for r in open_regions if r.get("parent") == parent_id]
        if here:
            # Written under a region at this node's level: a member of every such open one (backdrops nest), tagged with the innermost.
            for region in here:
                region["members"].append(node_id)
            node["region"] = here[-1]["id"]
        nodes.append(node)
        # `src:` names a file whose text is embedded for a viewer panel to show.
        src = node_data.get("src")
        if base_dir is not None and isinstance(src, str):
            p = Path(src).expanduser()
            p = p if p.is_absolute() else base_dir / p
            if not p.exists():
                raise ValueError(f"{SIGIL}{node_id}.src: file not found: {p}")
            raw = p.read_bytes()
            truncated = len(raw) > _SRC_MAX_BYTES
            text = raw[:_SRC_MAX_BYTES].decode("utf-8", errors="replace")
            file_contents[node_id] = {
                "name": p.name,
                "lang": _SRC_LANG.get(p.suffix.lstrip(".").lower(), p.suffix.lstrip(".").lower() or "text"),
                "text": text,
                "truncated": truncated,
            }
        record_edges(node_id, spec, parent_id, parent_type)
        # Descriptor fields (registered in `descriptors:`) expand into synthetic
        # child boxes, emitted before real children so they sit first. The value
        # rides along as `text` for the child type's template. A collision on the
        # generated id (`<parent>.<field>`) raises like any duplicate name.
        for field, ctype in descriptors.items():
            if field in node_data:
                add_node(
                    f"{node_id}.{field}",
                    {"type": ctype, "text": node_data[field]},
                    node_id,
                    node_type,
                    ctype,
                )
        # Rows (keys registered in `rows:`) are children named by their key, in the order written, ahead of any `$children`.
        for key, row_type in rows.items():
            block = spec.get(key)
            if block is None:
                continue
            if not isinstance(block, dict):
                raise ValueError(
                    f"{SIGIL}{node_id}.{key}: must be a mapping of row name -> "
                    f"type or node spec, got {block!r}"
                )
            for row_key, row_spec in block.items():
                row_key = str(row_key)
                if row_key.startswith((SIGIL, REGION_SIGIL)):
                    raise ValueError(
                        f"{SIGIL}{node_id}.{key}: row {row_key!r} is named by its "
                        f"key alone, without {SIGIL} or {REGION_SIGIL}"
                    )
                if isinstance(row_spec, str):
                    row_spec = {"type": row_spec}
                elif row_spec is None:
                    row_spec = {}
                elif not isinstance(row_spec, dict):
                    raise ValueError(
                        f"{SIGIL}{node_id}.{key}.{row_key}: must be a type name or "
                        f"a node spec, got {row_spec!r}"
                    )
                add_node(
                    f"{node_id}.{row_key}",
                    {"label": row_key, **row_spec},
                    node_id,
                    node_type,
                    row_type,
                )
        # `steps:` is a list of children whose position is their identity: the
        # id is the parent's plus the index, so `$stages2` addresses the third
        # one, and `number` carries that index into templates. An item is an
        # ordinary node spec otherwise -- it can carry $children, edges, its own
        # type, or override `number` for display without moving its id.
        steps = spec.get("steps")
        auto = spec.get("autoedges")
        if steps is not None:
            if not isinstance(steps, list):
                raise ValueError(
                    f"{SIGIL}{node_id}.steps: must be a list of step mappings, got {steps!r}"
                )
            for i, step in enumerate(steps):
                if isinstance(step, str):  # bare string: the step's label
                    step = {"label": step}
                add_node(f"{node_id}{i}", {"number": i, **(step or {})}, node_id, node_type, "step")
            # `autoedges:` draws the chain the order already implies: each step
            # to the next one. A string names the edge type (`.edge--<type>`);
            # `true` uses `next`. Steps stay free to declare edges of their own.
            if auto:
                record_explicit(node_id, [
                    {
                        "from": f"{SIGIL}{node_id}{i}",
                        "to": f"{SIGIL}{node_id}{i + 1}",
                        "type": auto if isinstance(auto, str) else "next",
                    }
                    for i in range(len(steps) - 1)
                ])
        elif auto:
            raise ValueError(
                f"{SIGIL}{node_id}.autoedges: only means something beside a `steps:` "
                f"list -- there is no order to chain without one"
            )
        for child_key, child_spec in children.items():
            child_key = str(child_key)
            if child_key.startswith(REGION_SIGIL):
                add_region(child_key[len(REGION_SIGIL):], child_spec, None, node_id, node_type)
            else:
                add_node(_strip(child_key), child_spec, node_id, node_type)

    def add_region(
        rid: str,
        spec: Any,
        on_member: Any = None,
        parent_id: str | None = None,
        parent_type: str | None = None,
    ) -> None:
        """A `~id` block: declare its `$`-members as ordinary nodes at the region's level (`parent_id`: None at the top of nodes:, else the node the region is written in or beside) and record the region so the viewer can draw a backdrop around them. The region contains nothing: members keep that parent and lay out as its other children do. Non-`$` keys are region data (label, class, ...); `type:` is the default type for every untyped node declared under the region at its level. A `~` key inside is a nested region (its members belong to both). `on_member` is called with each direct member's id -- how a region inside a relation block connects its members to the owner."""
        if not rid:
            raise ValueError(f"invalid region name {REGION_SIGIL!r}: must be non-empty")
        if not isinstance(spec, dict):
            raise ValueError(f"region {REGION_SIGIL}{rid}: spec must be a mapping, got {spec!r}")
        if rid in region_ids:
            raise ValueError(f"duplicate region {REGION_SIGIL}{rid}")
        member_items = [
            (k, v) for k, v in spec.items() if str(k).startswith((SIGIL, REGION_SIGIL))
        ]
        if not member_items:
            raise ValueError(
                f"region {REGION_SIGIL}{rid}: has no members "
                f"(nest {SIGIL}node declarations under it)"
            )
        region_type = str(spec["type"]) if spec.get("type") is not None else None
        region_data = {
            str(k): v
            for k, v in spec.items()
            if not str(k).startswith((SIGIL, REGION_SIGIL))
            and str(k) not in ("label", "class", "type", "together")
        }
        region: dict[str, Any] = {
            "id": rid,
            "label": str(spec.get("label") if spec.get("label") is not None else rid),
            "members": [],
        }
        if spec.get("class") is not None:
            region["class"] = str(spec["class"])
        if region_type is not None:
            region["type"] = region_type
        if parent_id is not None:
            region["parent"] = parent_id
        if _together(spec.get("together"), parent_id, f"region {REGION_SIGIL}{rid}"):
            region["together"] = True
        if region_data:
            region["data"] = _plain(region_data)
        # Record before walking members so an outer backdrop is drawn first
        # (and so nested regions land on top of it).
        regions.append(region)
        region_ids.add(rid)
        open_regions.append(region)
        try:
            for mkey, mspec in member_items:
                mkey = str(mkey)
                if mkey.startswith(REGION_SIGIL):
                    add_region(mkey[len(REGION_SIGIL):], mspec, on_member, parent_id, parent_type)
                    continue
                add_node(_strip(mkey), mspec, parent_id, parent_type)  # the region's level: no containment
                if on_member is not None:
                    on_member(_strip(mkey))
        finally:
            open_regions.pop()

    for key, spec in (data.get("nodes", {}) or {}).items():
        key = str(key)
        if key.startswith(REGION_SIGIL):
            add_region(key[len(REGION_SIGIL):], spec)
        elif key.startswith(SIGIL):
            add_node(_strip(key), spec, None, None)
        else:
            raise ValueError(
                f"nodes.{key}: top-level entries under nodes: must be node "
                f"declarations ({SIGIL}{key}) or regions ({REGION_SIGIL}{key}); "
                f"there is no node to attach data to"
            )

    # `defaults:` keys are parent *types*; writing a node name there (the
    # tempting reading of `projects: dir`) is a silent no-op otherwise.
    in_play = {n["type"] for n in nodes} | {"_root"}
    for key in defaults:
        if str(key) not in in_play:
            hint = (
                f" -- {SIGIL}{key} is a node name; use its type"
                if str(key) in seen
                else ""
            )
            warnings.warn(
                f"defaults: {key!r} is not the type of any node in this document, "
                f"so it never applies. Keys are the *parent's type* (or '_root' "
                f"for top-level nodes){hint}.",
                UnusedDefaultWarning,
                stacklevel=2,
            )

    # --- Pass 2: resolve reference sites into edges ---------------------------
    node_ids = set(seen)
    edges: list[dict[str, str]] = []

    def _warn_unresolved(ref: str, detail: str) -> None:
        candidates = difflib.get_close_matches(ref, node_ids, n=5, cutoff=0.4)
        hint = f" Did you mean: {', '.join(SIGIL + c for c in candidates)}?" if candidates else ""
        warnings.warn(
            f"unresolved reference {SIGIL}{ref} {detail} (no node with that id).{hint}",
            UnresolvedReferenceWarning,
            stacklevel=3,
        )

    # A node may carry a `group:` -- its relation-block edges (and in-node
    # explicit edges) inherit it, so you can declare an edge where the node is
    # and still have it grouped (e.g. a stage-specific step tagging all its
    # edges with that stage).
    node_group = {n["id"]: (n.get("data") or {}).get("group") for n in nodes}
    type_of = {n["id"]: n["type"] for n in nodes}

    def relation_defaults(node_id: str | None, edge_type: str | None) -> dict[str, Any]:
        """The defaults a relation takes on a node of this type: the type's `relations:` entry, else nothing."""
        return type_settings(type_of.get(node_id))[1].get(edge_type, {}) if edge_type else {}

    def merged_look(trel: dict[str, Any], edge_type: str | None, own: dict[str, Any] | None = None) -> dict[str, Any]:
        """Relation look, then the owner type's, then the edge's own, key by key."""
        return {**relations.look.get(edge_type or "", {}), **trel.get("look", {}), **(own or {})}

    for owner, edge_type, ref, annotation, context_key, block_group in sites:
        if ref not in node_ids:
            where = f"for {owner}.{context_key}" if context_key else f"({edge_type}) from {owner}"
            _warn_unresolved(ref, where)
            continue
        direction = edge_keys[edge_type]
        source, target = (ref, owner) if direction == "in" else (owner, ref)
        edge: dict[str, Any] = {"source": source, "target": target, "type": edge_type}
        if isinstance(annotation, bool):
            pass  # a bool is a literal default value, not a label or weight
        elif isinstance(annotation, (int, float)):
            edge["weight"] = annotation
        elif isinstance(annotation, str) and annotation:
            edge["label"] = annotation
        # A relation written on a node takes that node type's defaults for it (the type's `relations:`) before the diagram's.
        trel = relation_defaults(owner, edge_type)
        default_label = trel.get("label", relations.label.get(edge_type))
        if (
            "label" not in edge
            and not isinstance(annotation, str)
            and default_label is not None
            and owner not in junctions
        ):
            # The entry said nothing about the label (an inline declaration,
            # a bare reference, or a weight): the relation's default applies.
            # An empty string is an explicit "no label" and keeps it off.
            if default_label:
                edge["label"] = default_label
        # A block-level `group:` wins over the node's own `group:`. May be a
        # list (edge belongs to several groups).
        grp = block_group if block_group is not None else node_group.get(owner)
        if isinstance(grp, (list, tuple)):
            edge["group"] = [str(x) for x in grp]
        elif grp is not None:
            edge["group"] = str(grp)
        if "anchor" in trel:
            edge["anchor"] = trel["anchor"]
        elif edge_type in relation_anchors:
            edge["anchor"] = relation_anchors[edge_type]
        look = merged_look(trel, edge_type)
        if look:
            edge["look"] = look
        edges.append(edge)

    for owner, edge_type, text in literals:
        if text in node_ids:
            warnings.warn(
                f"literal {text!r} in {edge_type} of {owner} exactly matches node "
                f"{SIGIL}{text} but is unmarked, so no edge was made. Write "
                f"{SIGIL}{text} if you meant a reference (ignore this if it is "
                f"just a name or literal value).",
                UnmarkedReferenceWarning,
                stacklevel=2,
            )

    # --- Pass 2b: explicit edges ----------------------------------------------
    # A direct alternative to deriving edges from relation blocks:
    #   edges:
    #     - {from: $a, to: $b, type: calls, label: "..."}
    # `from`/`to` are $-marked node refs (direction as written); `type` is a
    # free tag (conventionally a relation name); `label` is optional. The list
    # may live at top level or inside a node, where an omitted from/to
    # defaults to the declaring node. Placement never changes meaning: refs
    # are always global names.
    if data.get("edges") is not None:
        record_explicit(None, data["edges"])
    for owner, spec in explicit:
        spec = _plain(spec) or {}
        source = spec.get("from")
        dest = spec.get("to")
        if owner is None and (not source or not dest):
            raise ValueError(
                f"explicit edge {spec!r} must have both 'from' and 'to' node "
                f"references (only edges declared inside a node may omit one)"
            )
        if not source and not dest:
            raise ValueError(
                f"edge {spec!r} on {SIGIL}{owner}: at least one of 'from'/'to' "
                f"is required (the omitted side defaults to the declaring node)"
            )
        unmarked = [str(r) for r in (source, dest) if r is not None and not str(r).startswith(SIGIL)]
        if unmarked:
            raise ValueError(
                f"explicit edge {spec!r}: from/to are node references "
                f"and must be $-marked ({', '.join(SIGIL + u for u in unmarked)})"
            )
        source = _strip(str(source)) if source is not None else owner
        dest = _strip(str(dest)) if dest is not None else owner
        missing = [nid for nid in (source, dest) if nid not in node_ids]
        if missing:
            for nid in missing:
                _warn_unresolved(nid, f"in {SIGIL}{source} -> {SIGIL}{dest}")
            continue
        edge = {"source": source, "target": dest}
        if spec.get("type") is not None:
            edge["type"] = str(spec["type"])
        label = spec.get("label")
        if isinstance(label, str) and label:
            edge["label"] = label
        weight = spec.get("weight")
        if weight is not None:
            if isinstance(weight, bool) or not isinstance(weight, (int, float)):
                raise ValueError(
                    f"explicit edge {spec!r}: weight must be a number, got {weight!r}"
                )
            edge["weight"] = weight
        # `group:` is a free tag for toggling a whole set of edges together
        # (e.g. by stage), independent of `type:`. An explicit group wins;
        # otherwise an edge declared *inside* a node inherits that node's own
        # `group:` field, so grouping falls out of where you write the edge.
        group = spec.get("group")
        if group is None and owner is not None:
            group = node_group.get(owner)
        if isinstance(group, (list, tuple)):
            edge["group"] = [str(x) for x in group]
        elif group is not None:
            edge["group"] = str(group)
        # Endpoint pinning: an explicit anchor wins; otherwise a typed edge
        # inherits its relation's default anchor, so explicit `inherits`
        # entries render like derived ones.
        # The type defaults come from the node the edge is declared in, or its source at top level.
        trel = relation_defaults(owner if owner is not None else source, edge.get("type"))
        if spec.get("anchor") is not None:
            edge["anchor"] = _anchor_spec(spec["anchor"], f"explicit edge {spec!r}")
        elif "anchor" in trel:
            edge["anchor"] = trel["anchor"]
        elif edge.get("type") in relation_anchors:
            edge["anchor"] = relation_anchors[edge["type"]]
        if "label" not in edge:
            default_label = trel.get("label", relations.label.get(edge.get("type") or ""))
            if default_label:
                edge["label"] = default_label
        look = merged_look(trel, edge.get("type"), _edge_look(spec, f"explicit edge {spec!r}"))
        if look:
            edge["look"] = look
        edges.append(edge)

    # --- Pass 2c: dedupe --------------------------------------------------------
    # An explicit edge repeating a derived one would render as two stacked
    # paths. Same (source, target) with *different* types is meaningful (a
    # calls b AND returns to b) and is kept.
    unique: list[dict[str, str]] = []
    seen_edges: set[tuple] = set()
    for edge in edges:
        # `group` is a view tag, not identity: a node-level edge and an
        # identical top-level one still dedupe (the first, keeping its group).
        key = (
            edge["source"],
            edge["target"],
            edge.get("type"),
            edge.get("label"),
            edge.get("weight"),
        )
        if key in seen_edges:
            continue
        seen_edges.add(key)
        unique.append(edge)

    graph: dict[str, Any] = {"nodes": nodes, "edges": unique}
    if regions:
        graph["regions"] = regions
    if file_contents:
        graph["fileContents"] = file_contents
    # Which node keys were relation blocks rather than free data -- built-ins
    # plus anything `relations:` registered. Templates use it (as `fields`) to
    # list a node's own data without the wiring; build-time only.
    graph["relation_keys"] = sorted(edge_keys)
    title = data.get("title")
    if isinstance(title, str) and title.strip():
        graph["title"] = title.strip()
    # Optional per-diagram layout config, passed through verbatim for the
    # viewer's layout engine (direction / algorithm / spacing / raw elk map).
    diagram = data.get("diagram")
    if isinstance(diagram, dict):
        graph["diagram"] = _plain(diagram)
    # Optional per-diagram styling: `skin` entries layered on top and/or
    # project-local `css`/`templates` files replacing the packaged assets. Same
    # knobs as the CLI's --skin/--css/--templates, so a diagram can carry its
    # own look; a CLI flag still overrides. Paths are resolved relative to the
    # YAML file in parse_file (parse() alone has no file to resolve against).
    # Not passed to the viewer -- consumed by emit at build time.
    # Optional per-diagram node type declarations, same shape as a project's
    # templates/types.yaml (see jinja_templates): {type: {extends/title/badge/
    # meta/template/sidebar}}. Merged over the packaged and project ones at
    # build time, so a diagram can describe a type it alone uses without a
    # template file anywhere. Declaring is never *required* -- an undeclared
    # type still renders. Build-time only; not passed to the viewer.
    types = data.get("types")
    if types is not None:
        if not isinstance(types, dict):
            raise ValueError("types: must be a mapping of type name -> declaration")
        bad = [k for k, v in types.items() if not isinstance(v, dict)]
        if bad:
            raise ValueError(
                f"types.{bad[0]}: must be a mapping "
                f"(extends/title/badge/meta/template/sidebar)"
            )
        graph["types"] = {str(k): _plain(v) for k, v in types.items()}

    legend = data.get("legend")
    if legend is not None:
        graph["legend"] = _legend(legend)
        # An edge sample takes the look its edges have: the relation's, then, with `of: <type>`, that type's for the relation.
        for where in ("edges", "edgeKey"):
            for entry in graph["legend"].get(where, []):
                trel = type_settings(str(entry["of"]))[1].get(entry["type"], {}) if entry.get("of") else {}
                look = {**relations.look.get(entry["type"], {}), **trel.get("look", {})}
                if look:
                    entry["look"] = look

    # Layout settings per node type in play (resolved through `extends:`), for the viewer's layout engine: stack, tier, elk, anchors, direction.
    type_layout = {t: type_settings(t)[0] for t in sorted({n["type"] for n in nodes})}
    type_layout = {t: v for t, v in type_layout.items() if v}
    if type_layout:
        graph["typeLayout"] = type_layout
    # The diagram-wide look of each relation that has one, for the legend's automatic edge rows.
    if relations.look:
        graph["edgeLooks"] = dict(relations.look)

    style = data.get("style")
    if style is not None:
        if not isinstance(style, dict):
            raise ValueError("style: must be a mapping of css/templates/skin")
        unknown = set(map(str, style)) - {"css", "templates", "skin"}
        if unknown:
            raise ValueError(
                f"style: unknown key(s) {', '.join(sorted(unknown))}; "
                f"expected css, templates, skin"
            )
        style_out = {k: str(style[k]) for k in ("css", "templates") if style.get(k) is not None}
        # skin: one entry or a list, layered in order. A bare name is a bundled
        # skin; an entry ending .css/.js is a project-local file; an entry
        # containing `{` is raw CSS (see emit.skin_assets).
        skin = style.get("skin")
        if skin is not None:
            if isinstance(skin, str):
                skin = [skin]
            if not isinstance(skin, list) or not all(isinstance(x, str) for x in skin):
                raise ValueError(
                    "style.skin: must be a skin name/file or a list of them"
                )
            if skin:
                style_out["skin"] = list(skin)
        if style_out:
            graph["style"] = style_out
    return graph


def _plain(value: Any) -> Any:
    """Recursively convert ruamel containers into plain dict/list/scalars."""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value
