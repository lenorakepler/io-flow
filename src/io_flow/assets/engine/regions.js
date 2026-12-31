/* engine/regions.js — visual regions (grouping WITHOUT containment).
 *
 * A `~region` in the YAML lists members that keep their parent (none at the top
 * level, the enclosing node for a region written inside one), so the layout
 * engine places them by their real connectivity — no bounding box confining
 * them. This module draws each region *afterwards* as a translucent backdrop
 * around wherever its members landed, in canvas coordinates (IOF.absPos), so a
 * region inside a node is drawn inside that node's box.
 *
 * Purely presentational: it adds nothing to the layout and holds no state. It is
 * re-run on every edge refresh (edges.js renderAll / updateFor) so backdrops
 * track drags. MVP shape is a padded rounded rectangle; a convex hull would read
 * as less box-like and is the obvious upgrade.
 *
 * Caveat: members are laid out freely, so a stray member stretches the backdrop
 * and it may overlap a neighbouring region. Soft cohesion (pulling a region's
 * members loosely together in the layout) is the planned follow-up — see
 * LAYOUT.md.
 */
window.IOFlow = window.IOFlow || {};
(function (IOF) {
  "use strict";

  const SVGNS = "http://www.w3.org/2000/svg";
  const PAD = 18; // breathing room around the member bounding box
  const LABEL_H = 18; // strip above the box for the region label

  function mk(tag, attrs) {
    const el = document.createElementNS(SVGNS, tag);
    for (const k in attrs) el.setAttribute(k, String(attrs[k]));
    return el;
  }

  // Width a region needs for its one-line label: the text at the label's font (viewer.css .region__label) plus the 14px inset on each side. The label is SVG text and does not wrap, so the backdrop, and the room layout.js reserves, are at least this wide.
  let ctx = null;
  function labelWidth(text) {
    ctx = ctx || document.createElement("canvas").getContext("2d");
    ctx.font = `600 12px ${getComputedStyle(document.body).fontFamily}`;
    const t = String(text == null ? "" : text);
    return Math.ceil(ctx.measureText(t).width + 0.24 * t.length) + 28; // + the 0.02em letter-spacing
  }

  // True when a collapsed ancestor hides the node: its region has nothing to wrap.
  function hidden(state, id) {
    for (let cur = state.parentOf[id]; cur != null; cur = state.parentOf[cur]) {
      if (state.collapsed && state.collapsed.has(cur)) return true;
    }
    return false;
  }

  // Bounding box of a region's visible members in canvas coordinates; state.pos is parent-relative, IOF.absPos adds the ancestors' offsets.
  function memberBox(state, members) {
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    let any = false;
    (members || []).forEach((id) => {
      if (!state.pos[id] || hidden(state, id)) return;
      const p = IOF.absPos(state, id);
      any = true;
      minX = Math.min(minX, p.x);
      minY = Math.min(minY, p.y);
      maxX = Math.max(maxX, p.x + p.w);
      maxY = Math.max(maxY, p.y + p.h);
    });
    return any ? { minX, minY, maxX, maxY } : null;
  }

  // The region each region was written inside: the last earlier one at the same level holding all of its members (two sibling regions never share a member). layout.js nests its boxes the same way.
  function enclosingOf(regions) {
    const out = {};
    regions.forEach((r, i) => {
      const level = r.parent == null ? "" : r.parent;
      const outer = regions
        .slice(0, i)
        .reverse()
        .find((o) => (o.parent == null ? "" : o.parent) === level && (r.members || []).every((m) => (o.members || []).includes(m)));
      out[r.id] = outer ? outer.id : null;
    });
    return out;
  }

  function renderAll(state) {
    const regions = (state.graph && state.graph.regions) || [];
    // One <g class="regions"> kept as the first child of the edge <svg>, so
    // backdrops sit behind both edges and (HTML) nodes. edges.renderAll only
    // clears path.edge, so this group survives its passes.
    let layer = state.svg.querySelector("g.regions");
    if (!layer) {
      layer = mk("g", { class: "regions" });
      state.svg.insertBefore(layer, state.svg.firstChild);
    }
    if (!regions.length) {
      layer.textContent = "";
      return;
    }
    layer.textContent = "";
    // Innermost first, so an outer backdrop encloses the inner backdrops (their label strips and padding) and not only the members.
    const enclosing = enclosingOf(regions);
    const depth = (id) => (enclosing[id] ? 1 + depth(enclosing[id]) : 0);
    const rects = {};
    regions
      .map((r) => r)
      .sort((a, b) => depth(b.id) - depth(a.id))
      .forEach((r) => {
        const box = memberBox(state, r.members);
        if (!box) return;
        regions.forEach((inner) => {
          const ir = enclosing[inner.id] === r.id && rects[inner.id];
          if (!ir) return;
          box.minX = Math.min(box.minX, ir.x);
          box.minY = Math.min(box.minY, ir.y);
          box.maxX = Math.max(box.maxX, ir.x + ir.w);
          box.maxY = Math.max(box.maxY, ir.y + ir.h);
        });
        rects[r.id] = {
          x: box.minX - PAD,
          y: box.minY - PAD - LABEL_H,
          w: Math.max(box.maxX - box.minX + 2 * PAD, labelWidth(r.label || r.id)),
          h: box.maxY - box.minY + 2 * PAD + LABEL_H,
        };
      });
    // Drawn in written order, outer before inner, so an inner backdrop lands on top.
    regions.forEach((r) => {
      const rect = rects[r.id];
      if (!rect) return;
      const { x, y, w, h } = rect;
      const g = mk("g", {
        class: "region" + (r.class ? " region--" + IOF.esc(r.class) : ""),
        "data-region": r.id,
      });
      g.appendChild(mk("rect", { class: "region__box", x, y, width: w, height: h, rx: 14, ry: 14 }));
      const label = mk("text", { class: "region__label", x: x + 14, y: y + LABEL_H - 3 });
      label.textContent = r.label || r.id;
      g.appendChild(label);
      layer.appendChild(g);
    });
  }

  // PAD and LABEL_H are also the padding layout.js gives a `together` region's box, so the backdrop fills the room the layout left for it.
  IOF.regions = { renderAll, PAD, LABEL_H, labelWidth };
})(window.IOFlow);
