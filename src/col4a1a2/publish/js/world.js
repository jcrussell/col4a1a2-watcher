  // The map and its table follow the chosen set of papers. The server drew the
  // default set, so this only redraws on a choice, and the page reads without it.
  var sets = {}; D.sets.forEach(function (s) { sets[s.set] = s; });
  var svg = document.querySelector("#geo svg"), tip = document.getElementById("geo-tip");

  function binOf(n, bounds) { var k = 0; bounds.forEach(function (b) { if (n >= b) k++; }); return n ? k : 0; }
  function labels(bounds) {
    return bounds.map(function (b, i) {
      var hi = i + 1 < bounds.length ? bounds[i + 1] - 1 : null;
      return hi === null ? b.toLocaleString("en-US") + "+" : hi === b ? String(b) : b + "–" + hi;
    });
  }
  function tally(s) {
    var parts = [s.n_resolved.toLocaleString("en-US") + " placed"];
    [["n_unresolved", "not placed"], ["n_no_affiliation", "with no affiliation"], ["n_not_looked_up", "not looked up"]]
      .forEach(function (k) { if (s[k[0]]) parts.push(s[k[0]].toLocaleString("en-US") + " " + k[1]); });
    return s.label + ": " + s.n_papers.toLocaleString("en-US") + (s.n_papers === 1 ? " paper, " : " papers, ") +
      parts.join(", ") + ".";
  }
  function show(key) {
    var s = sets[key]; if (!s) return;
    current = key;
    svg.querySelectorAll("path[data-iso]").forEach(function (p) {
      var n = s.counts[p.dataset.iso] || 0;
      // Keep the pinned country's "on", or every country would match the fade.
      p.setAttribute("class", "b" + binOf(n, s.bins) + (p.classList.contains("on") ? " on" : ""));
    });
    document.getElementById("geo-tally").textContent = tally(s);
    var legend = document.getElementById("geo-legend");
    legend.textContent = "";
    legend.appendChild(el("span", {class: "k"}, [el("i", {class: "b0"}), "none"]));
    labels(s.bins).forEach(function (lab, i) { legend.appendChild(el("span", {class: "k"}, [el("i", {class: "b" + (i + 1)}), lab])); });
    document.querySelectorAll("#geo .seg-btn").forEach(function (b) { b.setAttribute("aria-pressed", String(b.dataset.set === key)); });
  }
  document.querySelectorAll("#geo .seg-btn").forEach(function (b) {
    b.addEventListener("click", function () { show(b.dataset.set); });
  });
  // A country's whole funnel beside the pointer, or where it was tapped; the
  // <title> holds the same words for screen readers. A tap pins it until the
  // next tap; hovering elsewhere moves it.
  var pinned = false, current = D.default;
  // The box: the country's name, then one row per set with its count and its share of found.
  function tipBody(p) {
    var iso = p.dataset.iso, base = (sets.candidates && sets.candidates.counts[iso]) || 0;
    var head = el("p", {class: "tip-name", text: p.dataset.name || ""});
    if (!iso) return [el("p", {class: "tip-name", text: p.querySelector("title").textContent})];
    // Little to big, as the bar and the buttons run.
    var rows = D.sets.slice().reverse().map(function (s) {
      var n = s.counts[iso] || 0;
      return el("tr", {class: s.set === current ? "on" : ""}, [
        el("td", null, [el("i", {class: D.swatch[s.set] || ""}), D.tip_labels[s.set] || s.label]),
        el("td", {class: "num", text: n.toLocaleString("en-US")})]);
    });
    if (!base && !rows.some(function (r) { return r.children[1].textContent !== "0"; }))
      return [head, el("p", {class: "tip-none", text: "No papers placed here."})];
    return [head, el("table", null, [el("tbody", null, rows)])];
  }
  function point(e) {
    var p = e.target.closest ? e.target.closest("path") : null;
    svg.querySelectorAll("path.on").forEach(function (x) { x.classList.remove("on"); });
    svg.classList.toggle("has-on", !!p);
    if (!p) { tip.hidden = true; return; }
    tip.textContent = "";
    tipBody(p).forEach(function (n) { tip.appendChild(n); });
    tip.hidden = false;
    var box = document.getElementById("geo").getBoundingClientRect();
    tip.style.left = Math.max(4, Math.min(e.clientX - box.left + 12, box.width - tip.offsetWidth - 4)) + "px";
    tip.style.top = (e.clientY - box.top + 12) + "px";
    p.classList.add("on");
  }
  svg.addEventListener("mousemove", function (e) { if (!pinned) point(e); });
  svg.addEventListener("click", function (e) { pinned = !!(e.target.closest && e.target.closest("path")); point(e); });
  svg.addEventListener("mouseleave", function () {
    if (pinned) return;
    tip.hidden = true;
    svg.classList.remove("has-on");
    svg.querySelectorAll("path.on").forEach(function (x) { x.classList.remove("on"); });
  });
