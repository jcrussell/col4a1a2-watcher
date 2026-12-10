  // The funnel's steps: one panel at a time, chosen by pointing at or tapping a
  // label or a segment of the bar. A tap pins it; pointing elsewhere shows another
  // until the pointer leaves. The bar fades what lies outside the chosen step.
  // Every panel keeps its place (hidden by visibility, not display), so the
  // panels' box holds the height of the tallest and nothing below it moves.
  // With scripts off every panel stays visible.
  (function () {
    var fig = document.querySelector("#funnel .funnel-fig");
    if (!fig) return;
    var panels = document.querySelectorAll("#funnel .stage"), hint = document.querySelector("#funnel .step-hint");
    // Open on the last step, so the page shows what a panel is before anyone asks.
    var btns = fig.querySelectorAll(".step-btn"), segs = fig.querySelectorAll(".funnel-stack span");
    var pinnedStep = D.default, rank = {};
    btns.forEach(function (b) { rank[b.dataset.step] = +b.dataset.rank; });
    document.getElementById("funnel").classList.add("js");
    hint.hidden = false;
    function showStep(step) {
      panels.forEach(function (p) {
        var off = p.dataset.step !== step;
        p.classList.toggle("off", off);
        p.setAttribute("aria-hidden", String(off));
      });
      btns.forEach(function (b) {
        b.setAttribute("aria-expanded", String(b.dataset.step === step));
        b.classList.toggle("on", b.dataset.step === step);
        b.classList.toggle("pinned", b.dataset.step === pinnedStep);
      });
      segs.forEach(function (x) { x.classList.toggle("dim", +x.dataset.rank < rank[step]); });
    }
    function stepAt(e) { var t = e.target.closest && e.target.closest("[data-step]"); return t ? t.dataset.step : null; }
    fig.addEventListener("mouseover", function (e) { var s = stepAt(e); if (s) showStep(s); });
    fig.addEventListener("mouseleave", function () { showStep(pinnedStep); });
    fig.addEventListener("focusin", function (e) { var s = stepAt(e); if (s) showStep(s); });
    fig.addEventListener("click", function (e) {
      var s = stepAt(e); if (!s) return;
      pinnedStep = s;
      showStep(s);
    });
    showStep(pinnedStep);
  })();
