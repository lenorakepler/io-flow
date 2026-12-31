/* engine/groups.js — edge groups as toggleable, colored series.
 *
 * An edge's `group:` (a string or a list) already makes it toggleable from a
 * declared `legend: groups:` row (ui.js, edges.js). This module adds three
 * things on top, all opt-in by what the YAML declares:
 *
 * - A legend group entry may carry `color:` (any CSS color). Every edge in
 *   that group is drawn in it, unless the edge sets its own color, and the
 *   row's sample stroke shows it. An edge in several groups takes the color
 *   of the first one that has a color.
 * - With two or more group rows, an "All / None" row above them shows or
 *   hides every group at once.
 * - `diagram: groupFade: true` fades each node whose grouped edges are all
 *   hidden, so showing one group leaves only that group's path at full
 *   strength. Nodes with no grouped edges never fade.
 *
 * edges.js calls paint() after every renderAll and refresh() after every
 * group toggle; viewer.js calls init() after ui.js has built the legend.
 */
window.IOFlow = window.IOFlow || {};
(function (IOF) {
  "use strict";

  function declared(state) {
    return ((state.graph.legend || {}).groups || []).filter((g) => g && g.group != null);
  }

  function colorMap(state) {
    const out = {};
    declared(state).forEach((g) => {
      if (g.color) out[String(g.group)] = String(g.color);
    });
    return out;
  }

  function colorOf(map, group) {
    if (group == null) return null;
    const list = Array.isArray(group) ? group : [group];
    for (const g of list) if (map[g]) return map[g];
    return null;
  }

  function isGrouped(edge) {
    const g = edge.group;
    return g != null && !(Array.isArray(g) && !g.length);
  }

  // Color each edge by its group, then fade as the current toggles say.
  function paint(state) {
    const map = colorMap(state);
    if (Object.keys(map).length) {
      (state.edgeEls || []).forEach(({ el, edge }) => {
        if (edge.look && edge.look.color) return; // the edge's own color wins
        const c = colorOf(map, edge.group);
        if (c) el.style.setProperty("--edge", c);
      });
    }
    refresh(state);
  }

  // `diagram: groupFade: true`: a node fades when it has grouped edges and
  // every one of them is toggled off.
  function refresh(state) {
    if (!(state.graph.diagram || {}).groupFade) return;
    const off = state.hiddenEdgeGroups || new Set();
    const grouped = new Set();
    const shown = new Set();
    (state.graph.edges || []).forEach((e) => {
      if (!isGrouped(e)) return;
      const visible = !IOF.groupHidden(off, e.group);
      [e.source, e.target].forEach((id) => {
        grouped.add(id);
        if (visible) shown.add(id);
      });
    });
    state.graph.nodes.forEach((n) => {
      const el = state.nodeEls[n.id];
      if (el) el.classList.toggle("node--group-off", grouped.has(n.id) && !shown.has(n.id));
    });
  }

  function setAll(state, rows, hide) {
    rows.forEach((row) => {
      row.setAttribute("aria-pressed", hide ? "true" : "false");
      row.classList.toggle("legend__row--off", hide);
      IOF.edges.setEdgeGroupHidden(state, row.getAttribute("data-edge-group"), hide);
    });
  }

  function init(state) {
    const legend = document.getElementById("legend");
    if (!legend) return;
    const rows = Array.from(legend.querySelectorAll(".legend__row[data-edge-group]"));
    const map = colorMap(state);
    rows.forEach((row) => {
      const c = map[row.getAttribute("data-edge-group")];
      const sample = row.querySelector(".legend__edge .edge");
      if (c && sample) sample.style.setProperty("--edge", c);
    });
    if (rows.length < 2) return;
    const bar = document.createElement("div");
    bar.className = "legend__row legend__row--groups-all";
    bar.setAttribute("role", "listitem");
    [
      ["All", false, "Show the edges of every group"],
      ["None", true, "Hide the edges of every group"],
    ].forEach(([text, hide, title]) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "legend__all";
      b.textContent = text;
      b.title = title;
      b.addEventListener("click", () => setAll(state, rows, hide));
      bar.appendChild(b);
    });
    rows[0].parentNode.insertBefore(bar, rows[0]);
  }

  IOF.groups = { init, paint, refresh };
})(window.IOFlow);
