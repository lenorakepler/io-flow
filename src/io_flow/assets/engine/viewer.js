/* engine/viewer.js — bootstrap orchestrator. INFRASTRUCTURE: rarely touched.
 *
 * Loads the inlined graph JSON, mounts node divs (nesting children under their
 * compound parents), waits for fonts, runs layout, applies positions, draws
 * edges, then hands the shared `state` to the optional interaction modules
 * (dim / drag / pan / save) if they are present.
 */
window.IOFlow = window.IOFlow || {};
(function (IOF) {
  "use strict";

  async function boot() {
    const graph = JSON.parse(document.getElementById("graph-data").textContent);
    const canvas = document.getElementById("canvas");

    const state = {
      graph,
      canvas,
      viewport: document.getElementById("viewport"),
      svg: document.getElementById("edges"),
      nodeEls: {}, // id -> node div
      childMount: {}, // id -> element to append children into
      parentOf: {}, // id -> parent id | null
      pos: {}, // id -> {x, y, w, h} parent-relative (live; drag mutates this)
      edgeEls: [],
      // Edge types hidden from the start (`diagram: hiddenEdges:`). They still
      // exist in the graph, so click-to-dim still lights their endpoints --
      // an invisible relation that only powers focus. Toggle in the legend.
      hiddenEdgeTypes: new Set((graph.diagram || {}).hiddenEdges || []),
      hiddenEdgeGroups: new Set((graph.diagram || {}).hiddenEdgeGroups || []),
    };
    graph.nodes.forEach((n) => {
      state.parentOf[n.id] = n.parent == null ? null : n.parent;
    });

    // 1. Build node elements (create all, then attach to parent/canvas).
    // Compound-ness is a state, not a type: any node may have children, so if
    // a parent's template provides no `.node__children` mount, create one.
    const parentIds = new Set(
      graph.nodes.map((n) => n.parent).filter((p) => p != null)
    );
    // Sankey mode (diagram: sankey:): a node's population is data, and its
    // height is that data rendered exactly (population * unit px). Set
    // inline before measurement so both sizing paths -- ELK and restore --
    // pick it up; edges.js draws bands on the same unit, so incoming bands
    // tile the height when the data conserves.
    const sankeyUnit = IOF.edges.sankeyUnit ? IOF.edges.sankeyUnit(graph) : null;
    graph.nodes.forEach((n) => {
      // The template owns the wrapper element, classes and all (see
      // assets/templates/node.html.j2), so parse rather than build.
      const holder = document.createElement("div");
      holder.innerHTML = IOF.renderNode(n).trim();
      const el = holder.firstElementChild || document.createElement("div");
      // Defensive: the engine styles, dims and finds nodes through these two,
      // so a template that drops them still works.
      el.classList.add("node");
      el.setAttribute("data-node-id", n.id);
      if (sankeyUnit != null) {
        const population = n.data && n.data.population;
        if (typeof population === "number" && population > 0) {
          el.style.height = population * sankeyUnit + "px";
        } else if (!parentIds.has(n.id)) {
          console.warn(
            `[io-flow] sankey mode: node "${n.id}" has no numeric population; using its measured height`
          );
        }
      }
      state.nodeEls[n.id] = el;
      let mount = el.querySelector(".node__children");
      if (!mount && parentIds.has(n.id)) {
        mount = document.createElement("div");
        mount.className = "node__children";
        el.appendChild(mount);
      }
      if (mount) state.childMount[n.id] = mount;
    });
    graph.nodes.forEach((n) => {
      const parentMount = n.parent != null && state.childMount[n.parent];
      (parentMount || canvas).appendChild(state.nodeEls[n.id]);
    });
    // A compound with no members has nothing in normal flow (its header is an
    // absolute overlay), so it would measure 0x0. Mark it so the header can
    // join the flow and the node sizes to its text like a leaf (viewer.css).
    graph.nodes.forEach((n) => {
      const mount = state.childMount[n.id];
      if (mount && !mount.childElementCount) state.nodeEls[n.id].classList.add("node--empty");
    });

    // 2. Fonts must settle before measuring text-sized leaves.
    if (document.fonts && document.fonts.ready) {
      try {
        await document.fonts.ready;
      } catch (e) {
        /* ignore */
      }
    }

    // Class-layout mode (diagram: classLayout:): stack class members as
    // uniform-width rows (layout.js planStacks). Runs before layout in both
    // paths -- the inline sizes it sets are read back by measurement,
    // exactly like the sankey heights above. Null when the mode is off.
    const stacks = IOF.layout.planStacks ? IOF.layout.planStacks(graph, state.nodeEls) : null;
    state.stacks = stacks; // collapse.js re-runs layout with these

    // 3. Layout (restore saved positions or run ELK), then apply.
    const info = graph._layout || { mode: "elk", positions: {}, notice: null };
    state.layoutInfo = info; // collapse.js: reflow via ELK only when mode !== "restore"
    if (info.notice) showNotice(info.notice);
    let laid;
    if (info.mode === "restore") {
      laid = restoreFromPositions(state, info.positions || {});
    } else {
      laid = await IOF.layout.run(graph, state.nodeEls, info.positions || {}, stacks);
    }
    applyPositions(state, laid);
    // Engine edge routes (`diagram: edgeRouting:`); none on a restored layout,
    // so those edges draw as face-to-face curves.
    state.routes = laid._routes || null;
    // A restored layout may carry the engine's routes (io-flow layout, or a Save): drawn as written.
    if (info.mode === "restore" && info.routes && Object.keys(info.routes).length && IOF.edges.routesFromSaved) {
      state.routes = IOF.edges.routesFromSaved(graph, info.routes);
    }

    // 4. Edges. Saved in-browser anchor overrides (layout: block `_anchors:`)
    // merge into edge.anchor first, layering over any YAML-declared anchors.
    if (IOF.anchors) IOF.anchors.apply(graph);
    IOF.edges.renderAll(state);

    // 5. Optional interaction modules.
    IOF.state = state;
    [IOF.pan, IOF.dim, IOF.drag, IOF.resize, IOF.save, IOF.connect, IOF.live, IOF.collapse, IOF.ui, IOF.groups, IOF.a11y, IOF.anchors].forEach((mod) => {
      if (mod && typeof mod.init === "function") mod.init(state);
    });

    // collapse.js puts a toggle in every compound header, so a header needs
    // more room now than it did at layout time. Re-floor (applyPositions
    // measures it again) and re-anchor the edges to the widths that produces.
    applyPositions(state, laid);
    IOF.edges.renderAll(state);

    document.body.classList.add("ready");
  }

  function applyPositions(state, laid) {
    state.graph.nodes.forEach((n) => {
      const p = laid[n.id];
      const el = state.nodeEls[n.id];
      if (!p) return;
      // Floor every compound at its header width. ELK is asked for the same
      // minimum (layout.js toElk), but the restore path has no layout engine
      // to ask, and a saved width predates whatever the title says now.
      if (IOF.headerWidth) p.w = Math.max(p.w, IOF.headerWidth(el));
      state.pos[n.id] = { x: p.x, y: p.y, w: p.w, h: p.h };
      el.style.left = p.x + "px";
      el.style.top = p.y + "px";
      // An explicit size wins over the type's max-width, or a box laid out by
      // D2 (wider than io-flow measured it) would be clamped and its routed
      // edges would start short of it.
      el.style.maxWidth = "none";
      el.style.width = p.w + "px";
      el.style.height = p.h + "px";
    });
    // `diagram: fillWidth: [type, ...]` stretches nodes of those types to their
    // parent's inner width. A post-pass, because the parent's width is only
    // final once every child (including this one, at its measured width) is
    // placed -- a child can't drive the parent width and match it at once.
    const fill = new Set((state.graph.diagram || {}).fillWidth || []);
    if (fill.size) {
      state.graph.nodes.forEach((n) => {
        if (!fill.has(n.type) || n.parent == null) return;
        const p = state.pos[n.id];
        const pp = state.pos[n.parent];
        const el = state.nodeEls[n.id];
        if (!p || !pp || !el) return;
        // Flush to the parent's edges: full width, no inset.
        p.x = 0;
        p.w = pp.w;
        el.style.left = "0px";
        el.style.width = p.w + "px";
      });
    }
  }

  IOF.applyPositions = applyPositions;

  // Restore saved positions without ELK. Sizes: leaves measured from the DOM,
  // compound nodes derived from their (already-sized) children, bottom-up.
  function restoreFromPositions(state, positions) {
    const depthOf = (id) => {
      let d = 0;
      let c = state.parentOf[id];
      while (c != null) {
        d += 1;
        c = state.parentOf[c];
      }
      return d;
    };
    const childrenOf = {};
    state.graph.nodes.forEach((n) => {
      if (n.parent != null) (childrenOf[n.parent] = childrenOf[n.parent] || []).push(n.id);
    });

    const laid = {};
    state.graph.nodes
      .slice()
      .sort((a, b) => depthOf(b.id) - depthOf(a.id)) // deepest first
      .forEach((n) => {
        const p = positions[n.id] || [0, 0];
        const kids = childrenOf[n.id];
        let w;
        let h;
        if (kids && kids.length) {
          let maxX = 0;
          let maxY = 0;
          kids.forEach((cid) => {
            const c = laid[cid];
            maxX = Math.max(maxX, c.x + c.w);
            maxY = Math.max(maxY, c.y + c.h);
          });
          // A manually resized compound saves [x, y, w, h]; honor the saved
          // size but never clip children out of it.
          w = Math.max(maxX + 16, p[2] || 0);
          h = Math.max(maxY + 16, p[3] || 0);
        } else {
          const r = state.nodeEls[n.id].getBoundingClientRect();
          // An empty compound may carry a manual size ([x, y, w, h]); never
          // shrink below the measured text.
          w = Math.max(Math.ceil(r.width), p[2] || 0);
          h = Math.max(Math.ceil(r.height), p[3] || 0);
        }
        laid[n.id] = { x: p[0], y: p[1], w, h };
      });
    return laid;
  }

  function showNotice(text) {
    const el = document.getElementById("notice");
    if (!el) return;
    el.textContent = text;
    el.hidden = false;
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})(window.IOFlow);
