/* engine/layout.js — ELK layout. INFRASTRUCTURE: rarely touched.
 *
 * Converts the graph model (flat nodes + parent pointers) into ELK's nested
 * form, measures leaf nodes from the live DOM, runs ELK with INCLUDE_CHILDREN
 * so edges may cross the class/child hierarchy, and returns a flat map
 * { id: {x, y, w, h} } of *parent-relative* coordinates.
 *
 * Per-diagram configuration comes from the YAML `diagram:` block (passed
 * through as graph.diagram) and merges over the defaults:
 *
 *   diagram:
 *     direction: DOWN        # RIGHT (default) | DOWN | LEFT | UP
 *     algorithm: layered     # any elkjs algorithm name (mrtree, force, ...)
 *     spacing: 40            # node-node spacing
 *     layerSpacing: 70       # spacing between layers
 *     elk:                   # raw ELK options, highest precedence
 *       elk.layered.considerModelOrder.strategy: NODES_AND_EDGES
 */
window.IOFlow = window.IOFlow || {};
(function (IOF) {
  "use strict";

  const ROOT_OPTIONS = {
    "elk.algorithm": "layered",
    "elk.direction": "RIGHT",
    "elk.hierarchyHandling": "INCLUDE_CHILDREN",
    "elk.layered.spacing.nodeNodeBetweenLayers": "70",
    "elk.spacing.nodeNode": "40",
    "elk.spacing.edgeNode": "24",
    "elk.padding": "[top=20,left=20,bottom=20,right=20]",
  };

  function rootOptionsFor(graph) {
    const o = Object.assign({}, ROOT_OPTIONS);
    const cfg = graph.diagram || {};
    if (cfg.direction) o["elk.direction"] = String(cfg.direction).toUpperCase();
    if (cfg.algorithm) o["elk.algorithm"] = String(cfg.algorithm);
    if (cfg.spacing != null) o["elk.spacing.nodeNode"] = String(cfg.spacing);
    if (cfg.layerSpacing != null)
      o["elk.layered.spacing.nodeNodeBetweenLayers"] = String(cfg.layerSpacing);
    // Nodes may declare a `tier:` (integer column, YAML data): every node
    // sharing a tier renders in the same layer -- an invisible grouping
    // tier, e.g. all sankey sources in one column. Activation is global.
    const tl = graph.typeLayout || {};
    if (graph.nodes.some((n) => typeof (n.data || {}).tier === "number" || typeof (tl[n.type] || {}).tier === "number")) {
      o["elk.partitioning.activate"] = "true";
    }
    // `wrap:` folds a long layered flow into rows (ELK layered wrapping) so
    // the whole chart approaches an aspect ratio instead of one thin strip:
    // `wrap: true` (ratio 1.6), `wrap: 2.2` (that ratio), or
    // `wrap: {aspectRatio: 2, strategy: SINGLE_EDGE}`.
    if (cfg.wrap) {
      const w = typeof cfg.wrap === "object" ? cfg.wrap : {};
      const ratio = w.aspectRatio != null ? w.aspectRatio : typeof cfg.wrap === "number" ? cfg.wrap : 1.6;
      o["elk.layered.wrapping.strategy"] = String(w.strategy || "MULTI_EDGE").toUpperCase();
      o["elk.aspectRatio"] = String(ratio);
    }
    // `edgeRouting:` asks ELK to route the edges too (orthogonal, polyline
    // or splines); edges.js then draws ELK's route until a node is dragged.
    const routing = elkRouting(cfg);
    if (routing) {
      o["elk.edgeRouting"] = routing;
      // ELK places the edge labels too (elkEdges hands it their sizes); inline
      // puts each label on its edge, where the text halo covers the line.
      o["elk.edgeLabels.inline"] = "true";
      o["elk.spacing.edgeLabel"] = "6";
    }
    Object.assign(o, cfg.elk || {});
    return o;
  }

  // Estimated box of an edge label for the layout engine (11px text; the
  // SVG text is measured by nobody before layout, so this is a guess that
  // errs wide).
  function labelBox(text) {
    return { width: Math.ceil(String(text).length * 6.2 + 8), height: 14 };
  }

  const ROUTING = { orthogonal: "ORTHOGONAL", polyline: "POLYLINE", splines: "SPLINES" };
  function elkRouting(cfg) {
    return ROUTING[String((cfg || {}).edgeRouting || "").toLowerCase()] || null;
  }

  // ELK's routes, as absolute canvas points keyed by the edge id elkEdges
  // gave (`edge_<index into graph.edges>`). ELK lists an edge on a node and
  // gives its points relative to that node (or to `container` when it moved
  // the edge up the hierarchy), so every point is shifted by that node's
  // absolute origin. One section per edge; a hyperedge's sections are
  // concatenated in order.
  function collectRoutes(laid) {
    const abs = { root: { x: 0, y: 0 } };
    (function walk(nodes, ox, oy) {
      (nodes || []).forEach((n) => {
        const x = ox + (n.x || 0);
        const y = oy + (n.y || 0);
        abs[n.id] = { x, y };
        walk(n.children, x, y);
      });
    })(laid.children, 0, 0);
    const routes = {};
    (function walkEdges(node) {
      (node.edges || []).forEach((e) => {
        const o = abs[e.container] || abs[node.id] || abs.root;
        const pts = [];
        (e.sections || []).forEach((s) => {
          pts.push(s.startPoint);
          (s.bendPoints || []).forEach((p) => pts.push(p));
          pts.push(s.endPoint);
        });
        if (pts.length < 2) return;
        const route = pts.map((p) => ({ x: p.x + o.x, y: p.y + o.y }));
        // The placed label, as its center, when ELK was given one.
        const l = e.labels && e.labels[0];
        if (l && l.x != null) {
          route.label = { x: l.x + o.x + (l.width || 0) / 2, y: l.y + o.y + (l.height || 0) / 2 };
        }
        routes[e.id] = route;
      });
      (node.children || []).forEach(walkEdges);
    })(laid);
    return routes;
  }

  // Routes ride along with the positions map as a non-enumerable property,
  // so applyPositions (which walks graph.nodes) and save.js never see them.
  function withRoutes(pos, routes) {
    if (routes && Object.keys(routes).length) {
      Object.defineProperty(pos, "_routes", { value: routes, enumerable: false });
    }
    return pos;
  }

  // Room for the compound header (height owned by --header-h in viewer.css,
  // plus this compound's measured body band, if its type has a `body:`)
  // + inner padding around nested children.
  function compoundOptions(el) {
    return { "elk.padding": `[top=${IOF.headerH(el) + 8},left=16,bottom=16,right=16]` };
  }

  // What a compound's header bar needs to show its title. A compound is sized
  // by its children -- ELK from their extent + padding, restore from the same
  // -- and neither knows the header text, so a long title spills out of the
  // bar. The header is an absolute overlay stretched to the node's width, so
  // its scrollWidth is the content it would need. 0 for leaves, whose measured
  // box already includes the header in normal flow.
  function headerWidth(el) {
    const head = el && el.querySelector(":scope > .node__header");
    // Only the overlay kind: a header in normal flow (leaf, or an empty
    // compound sized like one) is already inside the measured box.
    if (!head || getComputedStyle(head).position !== "absolute") return 0;
    // The body band (a type's `body:`) also wants its width; it is sized
    // independently of the compound (see viewer.css), so read it directly.
    const body = el.querySelector(":scope > .node__body");
    const bodyW = body && getComputedStyle(body).position === "absolute"
      ? Math.ceil(body.getBoundingClientRect().width) : 0;
    return Math.max(Math.ceil(head.scrollWidth) + 12, bodyW); // + the bar's own side padding
  }
  IOF.headerWidth = headerWidth;

  function buildForest(graph) {
    const byId = {};
    graph.nodes.forEach((n) => {
      byId[n.id] = { node: n, children: [] };
    });
    const roots = [];
    graph.nodes.forEach((n) => {
      const entry = byId[n.id];
      if (n.parent != null && byId[n.parent]) byId[n.parent].children.push(entry);
      else roots.push(entry);
    });
    return roots;
  }

  // Class-layout mode (diagram: classLayout:): compounds of the configured
  // types lay their members out as a UML-style stacked list (declaration
  // order, uniform width) and face ELK as fixed-size leaves. Strict no-op
  // when the key is absent. A bare `classLayout:` means {types: [class]};
  // `classLayout: {types: [...]}` widens it; `classLayout: false` opts out.
  // A type declared `layout: stack` (graph.typeLayout, resolved through `extends:`) stacks its children as well, with or without the diagram-level key.
  function classLayoutTypes(graph) {
    const d = graph.diagram || {};
    const tl = graph.typeLayout || {};
    const typed = Object.keys(tl).filter((t) => tl[t].stack);
    const on = "classLayout" in d && d.classLayout !== false;
    if (!on && !typed.length) return null;
    const cfg = on ? d.classLayout : null;
    const types = on ? (cfg && Array.isArray(cfg.types) ? cfg.types : ["class"]) : [];
    return new Set(types.map(String).concat(typed));
  }

  // Plan the member stacks. viewer.js calls this once, after fonts and
  // before layout, in BOTH sizing paths (sankey precedent: the inline sizes
  // set here are simply read back by leaf measurement, in toElk and in
  // restore). Geometry constants mirror compoundOptions() and
  // restoreFromPositions' +16 so a saved, untouched stack restores
  // pixel-identically. Returns null when the mode is off, else:
  //   pos:   {memberId: {x, y, w, h}} parent-relative stacked positions,
  //          merged into the laid map on the ELK path only (saved layouts win)
  //   roots: Set of topmost stacked compound ids (ELK leaves in toElk)
  function planStacks(graph, domIndex) {
    const types = classLayoutTypes(graph);
    if (!types) return null;
    const PAD = 16; // side/bottom inset; matches compoundOptions + restore's +16
    const GAP = 8; // row gap
    const childrenOf = {};
    const parentOf = {};
    graph.nodes.forEach((n) => {
      parentOf[n.id] = n.parent == null ? null : n.parent;
      if (n.parent != null) (childrenOf[n.parent] = childrenOf[n.parent] || []).push(n.id);
    });
    const wants = {};
    graph.nodes.forEach((n) => {
      wants[n.id] = types.has(n.type) && !!childrenOf[n.id];
    });
    // A stacked class may contain leaves and nested stacked classes only;
    // any other compound inside (a group, a method with children) makes the
    // whole class fall back to a normal ELK compound, loudly. Recursion
    // still reaches a stackable class nested inside the fallen-back one.
    const ok = {};
    const stackOk = (id) => {
      if (ok[id] == null) {
        ok[id] = (childrenOf[id] || []).every(
          (c) => !childrenOf[c] || (wants[c] && stackOk(c))
        );
      }
      return ok[id];
    };
    const cand = (id) => wants[id] && stackOk(id);
    graph.nodes.forEach((n) => {
      if (wants[n.id] && !stackOk(n.id)) {
        console.warn(
          `[io-flow] classLayout: "${n.id}" contains a non-stackable compound; falling back to ELK layout for it`
        );
      }
    });
    const roots = new Set();
    graph.nodes.forEach((n) => {
      if (!cand(n.id)) return;
      let p = parentOf[n.id];
      while (p != null && !cand(p)) p = parentOf[p];
      if (p == null) roots.add(n.id); // no stacked ancestor: topmost
    });

    const pos = {};
    function stackOne(id) {
      const kids = childrenOf[id];
      // Nested stacked classes size themselves before the parent measures them.
      kids.forEach((c) => {
        if (childrenOf[c]) stackOne(c);
      });
      // CSS hook goes on before measuring so row styling is reflected in
      // measured sizes (measure-then-freeze).
      domIndex[id].classList.add("node--stacked");
      let width = 0;
      const sizes = kids.map((c) => {
        const r = domIndex[c].getBoundingClientRect();
        const s = { w: Math.ceil(r.width), h: Math.ceil(r.height) };
        if (s.w > width) width = s.w;
        return s;
      });
      // A header longer than every row would spill over the first row; the
      // rows widen to hold it instead.
      width = Math.max(width, headerWidth(domIndex[id]) - 2 * PAD);
      let y = IOF.headerH(domIndex[id]) + 8; // below the header (+ body); matches compoundOptions
      kids.forEach((c, i) => {
        domIndex[c].style.width = width + "px"; // uniform rows
        pos[c] = { x: PAD, y, w: width, h: sizes[i].h };
        y += sizes[i].h + GAP;
      });
      // The compound gets an explicit inline size so toElk's leaf
      // measurement (absolutely-positioned members contribute nothing to a
      // getBoundingClientRect otherwise) returns exactly this.
      domIndex[id].style.width = width + 2 * PAD + "px";
      domIndex[id].style.height = y - GAP + PAD + "px";
    }
    roots.forEach(stackOne);
    return { pos, roots };
  }

  // Regions marked `together` (the default for a region inside a node) face ELK as an extra compound around their members, drawn by nothing, padded by the backdrop's own margins (regions.js PAD and LABEL_H), so the members stay in one block and the backdrop has room. The box exists only in the ELK graph: run() drops it again and adds its offset to its members, so positions stay relative to the real parent. Ids carry a prefix no node id can have.
  const REGION_BOX = "~region:";

  function regionPlan(graph) {
    const at = {}; // level ("" = top) -> together regions there, in written order
    const enclosing = {}; // region id -> the region at its level it was written inside, or null
    const regions = (graph.regions || []).filter((r) => r.together && (r.members || []).length);
    regions.forEach((r, i) => {
      const level = r.parent == null ? "" : r.parent;
      (at[level] = at[level] || []).push(r);
      // An earlier region at the same level holding all of this one's members is the one it was written inside: two sibling regions never share a member.
      const outer = regions
        .slice(0, i)
        .reverse()
        .find((o) => (o.parent == null ? "" : o.parent) === level && r.members.every((m) => o.members.includes(m)));
      enclosing[r.id] = outer ? outer.id : null;
    });
    return { at, enclosing };
  }

  // The ELK children of one level: each child goes in the box of its innermost together region (node.region), each box in the box of the region it was written inside, and every box takes the place of its first member so written order holds.
  function withRegionBoxes(level, entries, mk, plan) {
    const here = (plan && plan.at[level == null ? "" : level]) || [];
    if (!here.length) return entries.map(mk);
    const pad = IOF.regions ? IOF.regions.PAD : 18;
    const labelH = IOF.regions ? IOF.regions.LABEL_H : 18;
    const boxes = {};
    here.forEach((r) => {
      const opts = { "elk.padding": `[top=${pad + labelH},left=${pad},bottom=${pad},right=${pad}]` };
      if (IOF.regions) {
        opts["elk.nodeSize.constraints"] = "MINIMUM_SIZE";
        opts["elk.nodeSize.minimum"] = `(${IOF.regions.labelWidth(r.label || r.id)},0)`;
      }
      boxes[r.id] = { id: REGION_BOX + r.id, layoutOptions: opts, children: [] };
    });
    const top = [];
    const placed = new Set();
    function place(rid) {
      if (placed.has(rid)) return;
      placed.add(rid);
      const outer = plan.enclosing[rid];
      if (outer && boxes[outer]) {
        place(outer);
        boxes[outer].children.push(boxes[rid]);
      } else top.push(boxes[rid]);
    }
    entries.forEach((e) => {
      const el = mk(e);
      const rid = e.node.region;
      if (rid && boxes[rid]) {
        place(rid);
        boxes[rid].children.push(el);
      } else top.push(el);
    });
    return top;
  }

  function toElk(entry, domIndex, hints, stackRoots, collapsed, plan) {
    const { node, children } = entry;
    const out = { id: node.id };
    // A collapsed compound faces ELK as a header-only leaf, so its siblings
    // reflow into the freed space instead of leaving a gap (collapse.js).
    const isCollapsed = collapsed && collapsed.has(node.id);
    if (children.length && !isCollapsed && !(stackRoots && stackRoots.has(node.id))) {
      out.layoutOptions = compoundOptions(domIndex[node.id]);
      // Lay out around a header-wide parent rather than widening it after the
      // fact, so siblings keep their spacing instead of being overlapped.
      const hw = headerWidth(domIndex[node.id]);
      if (hw) {
        out.layoutOptions["elk.nodeSize.constraints"] = "MINIMUM_SIZE";
        out.layoutOptions["elk.nodeSize.minimum"] = `(${hw},0)`;
      }
      out.children = withRegionBoxes(node.id, children, (c) => toElk(c, domIndex, hints, stackRoots, collapsed, plan), plan);
    } else if (isCollapsed) {
      // Header-only box: keep the measured width so the title still fits.
      const el = domIndex[node.id];
      out.width = Math.max(Math.ceil(el.getBoundingClientRect().width), headerWidth(el));
      out.height = IOF.headerH();
    } else {
      // Leaves -- and stacked compounds, whose inline size planStacks set.
      const el = domIndex[node.id];
      const r = el.getBoundingClientRect();
      // Round up to avoid sub-pixel clipping of measured content.
      out.width = Math.ceil(r.width);
      out.height = Math.ceil(r.height);
    }
    // tier: pins the node into that ELK partition (activated in
    // rootOptionsFor when any node declares one). A type's `tier:` and
    // `elk:` are the defaults for its nodes; the node's own win.
    const tl = (plan && plan.typeLayout && plan.typeLayout[node.type]) || {};
    const ownTier = (node.data || {}).tier;
    const tier = typeof ownTier === "number" ? ownTier : tl.tier;
    if (typeof tier === "number") {
      out.layoutOptions = Object.assign(out.layoutOptions || {}, {
        "elk.partitioning.partition": String(Math.round(tier)),
      });
    }
    // `elk:` on a node: raw ELK options for that node alone, for example
    // `elk: {elk.layered.layering.layerConstraint: FIRST}` to pin a node to
    // the first layer. A partition (tier) only orders layers; this pins one.
    const ownElk = (node.data || {}).elk;
    const own = Object.assign({}, tl.elk || {}, ownElk && typeof ownElk === "object" ? ownElk : {});
    if (Object.keys(own).length) {
      out.layoutOptions = Object.assign(out.layoutOptions || {}, own);
    }
    // Feed a saved position as a placement hint (used with interactive mode on
    // a topology change; ignored gracefully otherwise).
    const h = hints && hints[node.id];
    if (h) {
      out.x = h[0];
      out.y = h[1];
    }
    return out;
  }

  // Stacked-compound members don't exist in the elk graph (their compound
  // is a leaf), and elkjs throws on unknown edge endpoints ("Referenced
  // shape does not exist"), so remap member endpoints to the topmost
  // stacked ancestor. This only shapes ELK's draft; rendered edge geometry
  // always comes from state.pos (edges.js). An edge entirely inside one
  // stack drops out of the elk graph but still renders.
  function elkEdges(graph, stackRoots) {
    // Opt-in (`diagram: layoutSkipsHiddenEdges: true`): drop default-hidden
    // edges from the layout so edges you can't see don't spread the nodes
    // apart. Off by default -- hidden edges still shape the layout, which keeps
    // structure when few edges are visible.
    const cfg = graph.diagram || {};
    const skipHidden = cfg.layoutSkipsHiddenEdges === true;
    const offT = new Set(skipHidden ? cfg.hiddenEdges || [] : []);
    const offG = new Set(skipHidden ? cfg.hiddenEdgeGroups || [] : []);
    // Opt-in (`diagram: layoutExcludeEdgeTypes: [...]`): keep these edge types
    // out of the layout entirely (they still render when visible). Use it to
    // stop noisy I/O edges from spreading nodes while the backbone shapes it.
    // Sidebar-only relations never route or lay out either.
    const exT = new Set([
      ...(cfg.layoutExcludeEdgeTypes || []),
      ...(cfg.sidebarOnlyEdgeTypes || []),
    ]);
    const parentOf = {};
    graph.nodes.forEach((n) => {
      parentOf[n.id] = n.parent == null ? null : n.parent;
    });
    const rep = (id) => {
      if (!stackRoots) return id;
      let r = id;
      for (let cur = id; cur != null; cur = parentOf[cur]) {
        if (stackRoots.has(cur)) r = cur; // topmost stacked ancestor wins
      }
      return r;
    };
    const out = [];
    graph.edges.forEach((e, i) => {
      if (offT.has(e.type) || offG.has(e.group) || exT.has(e.type)) return;
      const s = rep(e.source);
      const t = rep(e.target);
      // Drop self-loops created by stack-remapping (but keep genuine ones).
      if (stackRoots && s === t && e.source !== e.target) return;
      const spec = { id: "edge_" + i, sources: [s], targets: [t] };
      // With engine routing, ELK places the labels as well.
      if (e.label && elkRouting(cfg)) spec.labels = [Object.assign({ text: String(e.label) }, labelBox(e.label))];
      out.push(spec);
    });
    return out;
  }

  // Push a set of sibling boxes apart until none overlap (with a gap), then
  // clamp them into their parent's content area. Used to make force/stress
  // layouts usable: those don't enforce non-overlap for sized compound boxes.
  function separate(kids, topPad, gap) {
    for (let iter = 0; iter < 200; iter++) {
      let moved = false;
      for (let i = 0; i < kids.length; i++) {
        for (let j = i + 1; j < kids.length; j++) {
          const a = kids[i];
          const b = kids[j];
          const ox = Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x);
          const oy = Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y);
          if (ox <= 0 || oy <= 0) continue; // no real overlap
          moved = true;
          const acx = a.x + a.width / 2;
          const bcx = b.x + b.width / 2;
          const acy = a.y + a.height / 2;
          const bcy = b.y + b.height / 2;
          if (ox < oy) {
            const push = (ox + gap) / 2;
            const dir = acx <= bcx ? 1 : -1;
            a.x -= dir * push;
            b.x += dir * push;
          } else {
            const push = (oy + gap) / 2;
            const dir = acy <= bcy ? 1 : -1;
            a.y -= dir * push;
            b.y += dir * push;
          }
        }
      }
      if (!moved) break;
    }
    let minX = Infinity;
    let minY = Infinity;
    kids.forEach((k) => {
      minX = Math.min(minX, k.x);
      minY = Math.min(minY, k.y);
    });
    const dx = minX < gap ? gap - minX : 0;
    const dy = minY < topPad ? topPad - minY : 0;
    if (dx || dy) kids.forEach((k) => { k.x += dx; k.y += dy; });
  }

  // Grow a compound to contain its (possibly moved) children.
  function fit(node, gap) {
    const kids = node.children || [];
    if (!kids.length) return;
    let maxX = 0;
    let maxY = 0;
    kids.forEach((k) => {
      maxX = Math.max(maxX, k.x + k.width);
      maxY = Math.max(maxY, k.y + k.height);
    });
    node.width = Math.max(node.width || 0, maxX + gap);
    node.height = Math.max(node.height || 0, maxY + gap);
  }

  // Bottom-up: de-overlap each compound's children (deepest first, so a parent
  // separates already-final child boxes), then grow the parent to fit.
  function declump(node, topPad, gap, domIndex) {
    const kids = node.children || [];
    kids.forEach((k) => declump(k, IOF.headerH(domIndex && domIndex[k.id]) + 8, gap, domIndex));
    if (kids.length > 1) separate(kids, topPad, gap);
    fit(node, gap);
  }

  // Alternative backend (`diagram: engine: dagre`). Dagre is a pure-JS layered
  // DAG layout whose contract is exactly io-flow's: it returns node positions
  // and we draw our own edges. It's ~5x smaller than elkjs and often ranks a
  // plain DAG more tightly. Prototype-level: compound header room is reserved by
  // hand (dagre has no per-cluster header pad) and nested-compound growth isn't
  // re-fit bottom-up, so deep nesting can slightly overflow. Flat and
  // single-level-group diagrams (the common case) lay out cleanly.
  function runDagre(graph, domIndex, stacks, collapsed) {
    const stackRoots = stacks ? stacks.roots : null;
    const cfg = graph.diagram || {};
    const DIR = { DOWN: "TB", UP: "BT", RIGHT: "LR", LEFT: "RL" };
    const rankdir = DIR[String(cfg.direction || "RIGHT").toUpperCase()] || "LR";
    const headerPad = (id) => IOF.headerH(domIndex[id]) + 8; // header bar + body band

    const parentOf = {};
    graph.nodes.forEach((n) => { parentOf[n.id] = n.parent == null ? null : n.parent; });
    const hidden = (id) => {
      for (let c = parentOf[id]; c != null; c = parentOf[c]) {
        if (collapsed && collapsed.has(c)) return true;
      }
      return false;
    };
    // A node is a compound only if it has a *visible* child (a collapsed node's
    // children are hidden, so it lays out as a header-only leaf).
    const isCompound = {};
    graph.nodes.forEach((n) => {
      if (n.parent != null && !hidden(n.id)) isCompound[n.parent] = true;
    });

    const g = new dagre.graphlib.Graph({ compound: true, multigraph: true });
    // Shared knobs map to dagre's; `diagram: dagre: {...}` is a raw passthrough
    // (highest precedence) for dagre-only options -- ranker, align, edgesep,
    // acyclicer, ... -- mirroring the `elk:` block on the ELK path.
    g.setGraph(Object.assign({
      rankdir,
      nodesep: Number(cfg.spacing) || 40,
      ranksep: Number(cfg.layerSpacing) || 70,
      marginx: 16,
      marginy: 16,
    }, cfg.dagre || {}));
    g.setDefaultEdgeLabel(() => ({}));

    graph.nodes.forEach((n) => {
      if (hidden(n.id)) return;
      if (isCompound[n.id]) {
        g.setNode(n.id, {}); // dagre sizes it from its children
      } else {
        const el = domIndex[n.id];
        const r = el.getBoundingClientRect();
        const h = collapsed && collapsed.has(n.id) ? IOF.headerH() : Math.ceil(r.height);
        g.setNode(n.id, { width: Math.ceil(r.width), height: h });
      }
    });
    graph.nodes.forEach((n) => {
      if (!hidden(n.id) && n.parent != null && g.hasNode(n.parent)) g.setParent(n.id, n.parent);
    });
    elkEdges(graph, stackRoots).forEach((e) => {
      const s = e.sources[0];
      const t = e.targets[0];
      // Label sizes let dagre place the labels too (read back as ed.x/ed.y).
      const l = e.labels && e.labels[0];
      if (g.hasNode(s) && g.hasNode(t)) g.setEdge(s, t, l ? { width: l.width, height: l.height, labelpos: "c" } : {}, e.id);
    });

    dagre.layout(g);

    // dagre gives absolute *center* coords; io-flow wants parent-relative
    // top-left (edges.js sums the parent chain). Convert, and normalise roots.
    const absTL = {};
    g.nodes().forEach((id) => {
      const nd = g.node(id);
      if (nd) absTL[id] = { x: nd.x - nd.width / 2, y: nd.y - nd.height / 2, w: nd.width, h: nd.height };
    });
    let minX = Infinity;
    let minY = Infinity;
    graph.nodes.forEach((n) => {
      if (parentOf[n.id] == null && absTL[n.id]) {
        minX = Math.min(minX, absTL[n.id].x);
        minY = Math.min(minY, absTL[n.id].y);
      }
    });
    const shiftX = isFinite(minX) ? 16 - minX : 0;
    const shiftY = isFinite(minY) ? 16 - minY : 0;

    const pos = {};
    graph.nodes.forEach((n) => {
      const a = absTL[n.id];
      if (!a) return;
      const p = parentOf[n.id];
      let x;
      let y;
      let h = a.h;
      if (p == null || !absTL[p]) {
        x = a.x + shiftX;
        y = a.y + shiftY;
      } else {
        x = a.x - absTL[p].x;
        y = a.y - absTL[p].y + headerPad(p); // clear the compound header overlay
      }
      if (isCompound[n.id]) h += headerPad(n.id); // grow the box to hold the shifted children
      pos[n.id] = { x, y, w: a.w, h };
    });
    if (stacks) Object.assign(pos, stacks.pos);
    // Dagre routes every edge (absolute points through its rank gaps); hand
    // them on when the chart asked for engine routing, shifted like the nodes.
    let routes = null;
    if (elkRouting(cfg)) {
      routes = {};
      g.edges().forEach((e) => {
        const ed = g.edge(e);
        if (ed && ed.points && ed.points.length >= 2) {
          const route = ed.points.map((p) => ({ x: p.x + shiftX, y: p.y + shiftY }));
          if (ed.x != null && ed.width) route.label = { x: ed.x + shiftX, y: ed.y + shiftY };
          routes[e.name] = route;
        }
      });
    }
    return withRoutes(pos, routes);
  }

  // Laid ELK children into a positions map relative to each real parent: a region box is not a node, so its members take its offset (withRegionBoxes).
  function flatten(nodes, pos) {
    (function walk(list, ox, oy) {
      (list || []).forEach((n) => {
        if (String(n.id).startsWith(REGION_BOX)) {
          walk(n.children, ox + (n.x || 0), oy + (n.y || 0));
          return;
        }
        pos[n.id] = { x: ox + (n.x || 0), y: oy + (n.y || 0), w: n.width || 0, h: n.height || 0 };
        walk(n.children, 0, 0);
      });
    })(nodes, 0, 0);
    return pos;
  }

  // A box whose type sets `direction:` (graph.typeLayout) lays its children out in that direction. ELK's whole-graph mode ignores a direction set on one box (ELK_LAYOUT_NOTES.md), so each such box is laid out on its own first, deepest first, with only the edges inside it, and then faces the main layout as a fixed-size leaf, as a stacked list does: run() remaps edges into it to the box. Returns null when no box asks, else {roots: the boxes, pos: their descendants' positions}.
  async function planDirected(graph, domIndex, stackRoots, collapsed, plan, rootOptions) {
    const tl = graph.typeLayout || {};
    const parentOf = {};
    graph.nodes.forEach((n) => {
      parentOf[n.id] = n.parent == null ? null : n.parent;
    });
    const entryOf = {};
    (function index(list) {
      list.forEach((e) => {
        entryOf[e.node.id] = e;
        index(e.children);
      });
    })(buildForest(graph));
    const hiddenBy = (id) => {
      for (let cur = parentOf[id]; cur != null; cur = parentOf[cur]) {
        if ((stackRoots && stackRoots.has(cur)) || (collapsed && collapsed.has(cur))) return true;
      }
      return false;
    };
    const depth = (id) => {
      let d = 0;
      for (let cur = parentOf[id]; cur != null; cur = parentOf[cur]) d++;
      return d;
    };
    const wanted = graph.nodes
      .filter((n) => (tl[n.type] || {}).direction && entryOf[n.id].children.length)
      .filter((n) => !(stackRoots && stackRoots.has(n.id)) && !(collapsed && collapsed.has(n.id)) && !hiddenBy(n.id))
      .sort((a, b) => depth(b.id) - depth(a.id));
    if (!wanted.length) return null;
    const cfg = graph.diagram || {};
    const skip = new Set([...(cfg.layoutExcludeEdgeTypes || []), ...(cfg.sidebarOnlyEdgeTypes || [])]);
    const roots = new Set();
    const pos = {};
    const elk = new ELK();
    for (const n of wanted) {
      const leaves = new Set([...(stackRoots || []), ...roots]);
      const el = domIndex[n.id];
      const under = (id) => {
        for (let cur = parentOf[id]; cur != null; cur = parentOf[cur]) if (cur === n.id) return true;
        return false;
      };
      // Each end goes to its topmost leaf box below this one (a stacked list or an inner direction box).
      const rep = (id) => {
        let r = id;
        for (let cur = id; cur != null && cur !== n.id; cur = parentOf[cur]) if (leaves.has(cur)) r = cur;
        return r;
      };
      const edges = [];
      graph.edges.forEach((e, i) => {
        if (skip.has(e.type) || !under(e.source) || !under(e.target)) return;
        const a = rep(e.source);
        const b = rep(e.target);
        if (a !== b) edges.push({ id: "edge_" + i, sources: [a], targets: [b] });
      });
      const opts = Object.assign({}, rootOptions, compoundOptions(el), { "elk.direction": tl[n.type].direction });
      delete opts["elk.interactive"];
      const children = withRegionBoxes(n.id, entryOf[n.id].children, (c) => toElk(c, domIndex, null, leaves, collapsed, plan), plan);
      const laid = await elk.layout({ id: n.id, layoutOptions: opts, children, edges });
      flatten(laid.children, pos);
      // The box's size for the main layout, read back by toElk's leaf measurement as a stacked list's is.
      el.style.width = Math.max(Math.ceil(laid.width || 0), headerWidth(el)) + "px";
      el.style.height = Math.ceil(laid.height || 0) + "px";
      roots.add(n.id);
    }
    return { roots, pos };
  }

  async function run(graph, domIndex, hints, stacks, collapsed) {
    if ((graph.diagram || {}).engine === "dagre") {
      return runDagre(graph, domIndex, stacks, collapsed);
    }
    const stackRoots = stacks ? stacks.roots : null;
    const roots = buildForest(graph);
    const rootOptions = rootOptionsFor(graph);
    if (hints && Object.keys(hints).length) {
      rootOptions["elk.interactive"] = "true";
    }
    const plan = regionPlan(graph);
    plan.typeLayout = graph.typeLayout || {};
    // Direction boxes are laid out first and join the stacked lists as leaves of the main layout.
    const directed = await planDirected(graph, domIndex, stackRoots, collapsed, plan, rootOptions);
    const leafRoots = directed ? new Set([...(stackRoots || []), ...directed.roots]) : stackRoots;
    const elkGraph = {
      id: "root",
      layoutOptions: rootOptions,
      children: withRegionBoxes(null, roots, (r) => toElk(r, domIndex, hints, leafRoots, collapsed, plan), plan),
      edges: elkEdges(graph, leafRoots),
    };

    // Compounds default to ELK's `layered`; propagate the root algorithm so
    // nested nodes lay out the same way (e.g. a rectpacking diagram packs
    // *inside* each compound too, instead of falling back to a layered row).
    const rootAlgo = rootOptions["elk.algorithm"];
    if (rootAlgo && rootAlgo !== "layered") {
      const carry = { "elk.algorithm": rootAlgo };
      if (rootOptions["elk.aspectRatio"]) carry["elk.aspectRatio"] = rootOptions["elk.aspectRatio"];
      (function propagate(node) {
        (node.children || []).forEach((c) => {
          if (c.children && c.children.length) {
            c.layoutOptions = Object.assign({}, c.layoutOptions, carry);
            propagate(c);
          }
        });
      })(elkGraph);
    }

    const elk = new ELK();
    const laid = await elk.layout(elkGraph);

    // `diagram: deoverlap: true` — separate any overlapping boxes after layout.
    // Makes force/stress usable (they don't keep compound boxes apart). It
    // moves nodes after ELK routed the edges, so no route survives it.
    const deoverlap = !!(graph.diagram || {}).deoverlap;
    if (deoverlap) {
      const gap = Number((graph.diagram || {}).spacing) || 16;
      declump(laid, 16, gap, domIndex);
    }

    const pos = flatten(laid.children, {});
    // Stacked members never went through ELK; their planned positions join
    // the laid map here so state.pos (edges, drag, save) covers them too.
    // So do the children of direction boxes, from their own runs.
    if (stacks) Object.assign(pos, stacks.pos);
    if (directed) Object.assign(pos, directed.pos);
    let routes = elkRouting(graph.diagram) && !deoverlap ? collectRoutes(laid) : null;
    // An edge with an end inside a direction box was routed to the box, not to that end; edges.js draws its own path for it.
    if (routes && directed) {
      const parentOf = {};
      graph.nodes.forEach((n) => {
        parentOf[n.id] = n.parent == null ? null : n.parent;
      });
      const inBox = (id) => {
        for (let cur = parentOf[id]; cur != null; cur = parentOf[cur]) if (directed.roots.has(cur)) return true;
        return false;
      };
      graph.edges.forEach((e, i) => {
        if (inBox(e.source) || inBox(e.target)) delete routes["edge_" + i];
      });
    }
    return withRoutes(pos, routes);
  }

  IOF.layout = { run, planStacks };
})(window.IOFlow);
