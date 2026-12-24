  var C = D.columns, G = D.glossary;
  var ev = D.evidence, lit = D.literature, va = D.variants;

  // Phenotype filters, per table: clicking a system adds it, and a row must have every one.
  var PHENO = {variants: [], evidence: []};
  function hasAll(r, table) {
    var mine = systems(r.phenotype_systems);
    return PHENO[table].every(function (p) { return mine.indexOf(p) >= 0; });
  }
  function pick(table) {
    return function (p) {
      if (PHENO[table].indexOf(p) < 0) PHENO[table].push(p);
      refilter(table);
    };
  }
  function refilter(table) {
    var bar = document.getElementById(table === "variants" ? "va-filters" : "ev-filters");
    bar.replaceChildren();
    bar.hidden = !PHENO[table].length;
    if (PHENO[table].length) {
      bar.appendChild(el("span", {class: "count", text: "Only rows with"}));
      PHENO[table].forEach(function (p) {
        var x = el("button", {type: "button", class: "chip on", title: "Remove this filter", "aria-label": "Remove " + words(p)},
                   [words(p), el("span", {class: "x", text: "×", "aria-hidden": "true"})]);
        x.addEventListener("click", function () { PHENO[table].splice(PHENO[table].indexOf(p), 1); refilter(table); });
        bar.appendChild(x);
      });
      var clear = el("button", {type: "button", class: "linkish", text: "Clear"});
      clear.addEventListener("click", function () { PHENO[table] = []; refilter(table); });
      bar.appendChild(clear);
    }
    (table === "variants" ? drawVa : drawEv)();
    if (TABS) remember();  // undefined until the tabs are wired, during the first draw
  }

  // ---------------------------------------------------------------- tables
  // A column names the schema fields it shows, so its hint is the published
  // column description, the same text datapackage.json carries.
  function helpFor(table, col) {
    return col.help || (col.fields || []).map(function (f) { return C[table][f] || ""; }).filter(Boolean).join(" ");
  }
  // `name` is the table's key in D.columns; `id` prefixes its elements (va-table, va-pager, va-help).
  function makeTable(name, id, cols, getRows, renderRow, noun) {
    var table = document.getElementById(id + "-table");
    var sortKey = null, sortDir = 1, page = 0, size = 25;
    var thead = table.tHead, tbody = table.tBodies[0];
    var tr = el("tr");
    cols.forEach(function (c) {
      var help = helpFor(name, c);
      var th = el("th", {scope: "col", class: c.cls || "", title: help ? help + " (click to sort)" : "Click to sort"},
                  [el("span", {class: help ? "hint" : "", text: c.label})]);
      th.addEventListener("click", function () {
        sortDir = sortKey === c.key ? -sortDir : 1; sortKey = c.key; page = 0;
        Array.prototype.forEach.call(tr.children, function (h) { h.removeAttribute("aria-sort"); });
        th.setAttribute("aria-sort", sortDir > 0 ? "ascending" : "descending");
        draw();
      });
      tr.appendChild(th);
    });
    thead.appendChild(tr);
    var helpList = document.getElementById(id + "-help");
    cols.forEach(function (c) {
      var help = helpFor(name, c);
      if (help) { helpList.appendChild(el("dt", {text: c.label})); helpList.appendChild(el("dd", {text: help})); }
    });

    var pager = document.getElementById(id + "-pager");
    var count = el("span", {class: "count", "aria-live": "polite"});
    var prev = el("button", {type: "button", class: "btn", text: "‹ Previous"});
    var info = el("span", {class: "page-of"});
    var next = el("button", {type: "button", class: "btn", text: "Next ›"});
    var per = el("select", {"aria-label": "Rows per page"});
    [25, 50, 100, 250].forEach(function (n) { per.appendChild(el("option", {value: String(n), text: n + " per page"})); });
    per.value = String(size);
    // Previous, the page number and Next stay together as one unit.
    var pagesBox = el("span", {class: "pages"}, [prev, info, next]);
    pager.append(count, pagesBox, per);
    prev.addEventListener("click", function () { page--; draw(); table.scrollIntoView({block: "nearest"}); });
    next.addEventListener("click", function () { page++; draw(); table.scrollIntoView({block: "nearest"}); });
    per.addEventListener("change", function () { size = +per.value; page = 0; draw(); });

    function draw() {
      var rows = getRows();
      if (sortKey) {
        var col = cols.filter(function (c) { return c.key === sortKey; })[0];
        rows = rows.slice().sort(function (a, b) {
          // An empty count sorts below every number, as if smallest.
          var x = col.value(a), y = col.value(b);
          if (x == null && typeof y === "number") return -sortDir;
          if (y == null && typeof x === "number") return sortDir;
          if (typeof x === "number" && typeof y === "number") return (x - y) * sortDir;
          return String(x).localeCompare(String(y)) * sortDir;
        });
      }
      var pages = Math.max(1, Math.ceil(rows.length / size));
      page = Math.min(Math.max(page, 0), pages - 1);
      var frag = document.createDocumentFragment();
      rows.slice(page * size, page * size + size).forEach(function (r) { renderRow(r, frag); });
      tbody.replaceChildren(frag);
      if (!rows.length) tbody.appendChild(el("tr", null, [el("td", {colspan: String(cols.length), class: "count", text: "Nothing matches."})]));
      count.textContent = rows.length ? (page * size + 1) + "–" + Math.min(rows.length, page * size + size) + " of " + rows.length + " " + noun : "0 " + noun;
      info.textContent = "Page " + (page + 1) + " of " + pages;
      // On the first page there is no Previous and on the last no Next; hidden, not
      // removed, so the page number does not shift as you page.
      prev.style.visibility = page === 0 ? "hidden" : ""; next.style.visibility = page >= pages - 1 ? "hidden" : "";
      // Paging controls only when there is more than the smallest page to page through.
      [pagesBox, per].forEach(function (n) { n.hidden = rows.length <= 25; });
    }
    return function () { page = 0; draw(); };
  }
  function expandable(tr, cols, buildDetail, frag) {
    tr.setAttribute("tabindex", "0"); tr.setAttribute("aria-expanded", "false");
    tr.setAttribute("title", "Click for details");
    function toggle() {
      var next = tr.nextSibling;
      if (next && next.classList && next.classList.contains("detail")) { next.remove(); tr.setAttribute("aria-expanded", "false"); return; }
      tr.after(el("tr", {class: "detail"}, [el("td", {colspan: String(cols.length)}, [el("div", {class: "detail-inner"}, buildDetail())])]));
      tr.setAttribute("aria-expanded", "true");
    }
    tr.addEventListener("click", function (e) { if (e.target.tagName !== "A") toggle(); });
    tr.addEventListener("keydown", function (e) { if (e.target === tr && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); toggle(); } });
    frag.appendChild(tr);
  }
  function details() {
    var dl = el("dl");
    return {dl: dl, item: function (label, value, title) {
      if (value === "" || value == null) return;
      dl.appendChild(el("dt", {text: label, title: title}));
      dl.appendChild(el("dd", null, [typeof value === "string" ? value : value]));
    }};
  }

  // A pill beside a variant that is not complete: what the review could not settle.
  var PILL = {partial: "partial", variant_only: "variant only"};
  function pill(grade, title) {
    return PILL[grade] ? el("span", {class: "pill pill-" + grade, text: PILL[grade], title: title}) : null;
  }
  // A count the review left unsettled is null: shown as a dash, never as 0.
  function count(n, title) {
    return n == null ? el("td", {class: "num hide-sm unsettled", text: "—", title: "Not settled by the review"})
                     : el("td", {class: "num hide-sm", text: String(n), title: title});
  }
  // An empty count column, saying why, as rows.count_gap reads it; null when the column holds a count.
  function gapCell(r, col, cls) {
    if ((r.not_stated || "").split(", ").indexOf(col) >= 0) return el("td", {class: cls + " unsettled", text: "—", title: "Not stated in the paper"});
    return r[col] == null ? el("td", {class: cls + " unsettled", text: "—", title: "Not settled by the review"}) : null;
  }

  // ---------------------------------------------------------------- variants
  document.getElementById("va-note").textContent = D.variants_note;
  var vaQ = document.getElementById("va-q"), vaGene = document.getElementById("va-gene"), vaComplete = document.getElementById("va-complete");
  var vaClass = document.getElementById("va-class"), vaClinvar = document.getElementById("va-clinvar");
  Object.keys(G.variant_class).forEach(function (c) {
    var n = va.filter(function (r) { return r.variant_class === c; }).length;
    if (n) vaClass.appendChild(el("option", {value: c, title: G.variant_class[c], text: words(c).replace(/nc1/, "NC1") + " (" + n + ")"}));
  });
  // ClinVar's own words sorted into the filter's groups. Uncertain wins where a row matches several variations.
  function clinvarGroup(r) {
    var c = r.clinvar && r.clinvar.classification;
    return !c ? "none" : /uncertain|conflicting/i.test(c) ? "uncertain" : /pathogenic/i.test(c) ? "pathogenic" : /benign/i.test(c) ? "benign" : "other";
  }
  var vaCols = [
    {key: "gene", label: "Gene", fields: ["gene"], value: function (r) { return r.gene; }},
    {key: "variant", label: "Variant", fields: ["variant_id"], value: function (r) { return r.protein_position == null ? 1e9 : r.protein_position; }},
    {key: "complete", label: "", cls: "hide-sm", fields: ["completeness"], value: function (r) { return r.completeness; }},
    {key: "papers", label: "Papers", cls: "num", fields: ["n_papers"], value: function (r) { return r.n_papers; }},
    {key: "probands", label: "Probands", cls: "num", fields: ["probands_min", "probands_max"], value: function (r) { return r.probands_max; }},
    {key: "families", label: "Families", cls: "num hide-sm", help: "Kindreds, as a range like probands: fewest if every report re-describes the same families, most if the papers are independent.", value: function (r) { return r.families_max; }},
    {key: "screened", label: "Screened", cls: "num hide-sm", fields: ["screened_carriers"], value: function (r) { return r.screened_carriers; }},
    {key: "denovo", label: "De novo", cls: "num hide-sm", help: "Papers reporting at least one de novo case: confirmed with both parents tested, or assumed without parental testing described (shown in brackets). Counted in papers, not people, so overlap between papers cannot inflate it.", value: function (r) { return r.papers_de_novo_confirmed + r.papers_de_novo_assumed; }},
    {key: "inherited", label: "Inherited", cls: "num hide-sm", fields: ["papers_inherited"], value: function (r) { return r.papers_inherited; }},
    {key: "pheno", label: "Phenotypes", cls: "hide-sm", fields: ["phenotype_systems"], value: function (r) { return r.phenotype_systems; }},
    {key: "years", label: "Reported", cls: "hide-sm", help: "Years of the earliest and latest report.", value: function (r) { return r.first_year; }},
    {key: "clinvar", label: "ClinVar", cls: "hide-sm", help: "ClinVar's own classification of the matched variation, as ClinVar words it, with its review stars. It is ClinVar's, shown beside the literature; nothing here derives a classification. A dagger (†): the paper gives only the protein change, and ClinVar's classification is of a nucleotide change with that protein change, which may not be the paper's. A dash: we found no ClinVar record of this variant.", value: function (r) { return r.clinvar ? r.clinvar.classification : ""; }}
  ];
  // ClinVar's words, shortened for the cell; the full wording is its title.
  var CV_SHORT = {"Pathogenic": "P", "Likely pathogenic": "LP", "Pathogenic/Likely pathogenic": "P/LP",
                  "Uncertain significance": "VUS", "Likely benign": "LB", "Benign": "B", "Benign/Likely benign": "B/LB",
                  "Conflicting classifications of pathogenicity": "Conflicting"};
  function clinvarCell(r) {
    var cv = r.clinvar;
    if (!cv) return el("td", {class: "hide-sm unsettled", text: "—", title: "We found no ClinVar record of this variant"});
    var short = cv.classification.split("; ").map(function (c) { return CV_SHORT[c] || c; }).join("; ");
    var stars = " " + "★".repeat(cv.stars) + "☆".repeat(4 - cv.stars);
    var protein = cv.match === "protein";
    var how = protein ? " (matched on the protein change only: the classification is of a nucleotide change with this protein change, which may not be the paper's)" : "";
    return el("td", {class: "hide-sm clinvar", text: (protein ? "† " : "") + short + stars,
                     title: "ClinVar: " + cv.classification + how + "; " + plural(cv.variation_ids.length, "variation", "variations")});
  }
  // A row's details, one flow on both tables: which variant, what each paper reports of it, and what ClinVar
  // and its submitters say. On a wide screen the last two are side by side.
  function flow(ident, papers, clinvar) {
    return [el("div", {class: "detail-id"}, ident), el("div", {class: "detail-main"}, papers), el("div", {class: "detail-aside"}, clinvar)];
  }
  // Which variant: its names on one line, each labelled; empty ones left out.
  function identity(items) {
    return [el("dl", {class: "ident"}, items.filter(function (x) { return x[1]; }).map(function (x) {
      return el("div", null, [el("dt", {text: x[0], title: x[2]}), el("dd", null, [x[1]])]);
    }))];
  }
  // The counts in words, and why any is missing: the paper does not state it, or the review could not settle it.
  function people(r) {
    var parts = [], gone = [], absent = (r.not_stated || "").split(", ");
    // `quiet`: a count few papers give, so its absence is not worth a word unless the review emptied it.
    function add(col, text, name, quiet) {
      if (absent.indexOf(col) >= 0) { if (!quiet) gone.push(name + " not stated"); }
      else if (r[col] == null) gone.push(name + " not settled by the review");
      else parts.push(text(r[col]));
    }
    add("n_probands", function (n) { return plural(n, "proband", "probands"); }, "probands");
    add("n_families", function (n) { return plural(n, "family", "families"); }, "families");
    add("n_carriers", function (n) { return plural(n, "carrier", "carriers") + " in all"; }, "total carriers");
    add("n_carriers_unaffected", function (n) { return n + " of them unaffected"; }, "unaffected carriers", true);
    add("n_tested", function (n) { return n.toLocaleString("en-US") + " tested"; }, "number tested");
    return [parts.join(", "), gone.join(", ")].filter(Boolean).join("; ");
  }
  // One paper's account of the variant, from who carried it to how the record was made. `open` shows its quotes.
  // `cv` is the variant row's ClinVar match, absent on an evidence row, whose ClinVar side says it all.
  function paperCard(r, open, cv) {
    var E = C.evidence, d = details();
    d.item("Carriers", people(r), E.n_probands);
    d.item("Inheritance", inheritance(r), "How the probands' variants arose");
    d.item("Zygosity", words(r.variant_zygosity), E.variant_zygosity);
    d.item("Phenotype", el("span", null, chips(systems(r.phenotype_systems), G.phenotype_systems).concat(r.phenotype_details ? " " + r.phenotype_details : null)), E.phenotype_details);
    d.item("Authors' classification", r.reported_classification, E.reported_classification);
    d.item("Functional work", r.reported_function ? r.reported_function + " (summary, not a quote)" : "", E.reported_function);
    d.item("Family reported before", r.reported_family_before, E.reported_family_before);
    d.item("Notes", r.evidence_notes ? r.evidence_notes + " (machine-written)" : "", E.evidence_notes);
    d.item("Not settled", r.unsettled ? words(r.unsettled) : "", E.unsettled);
    if (D.include_all) d.item("Review", r.reviewer_verdict + (r.completeness === "held_back" ? "; held back" + (r.review_flags ? " (" + r.review_flags + ")" : "") : ""), E.reviewer_verdict);
    if (cv) d.item("In ClinVar", !r.clinvar ? "Not matched: ClinVar's record is of another nucleotide change" : r.clinvar.knows_paper == null ? "" : r.clinvar.knows_paper ? "ClinVar cites this paper" : "ClinVar does not cite this paper", E.clinvar_knows_paper);
    d.item("Reviewer's problem", r.reviewer_problem, E.reviewer_problem);
    var quotes = el("details", open ? {open: "open"} : null, [el("summary", {text: "In the paper's words", title: E.evidence_quotes})]
      .concat((r.evidence_quotes || []).map(function (q) { return el("blockquote", {text: q}); })));
    var kind = [words(r.paper_type) + (r.paper_type === "review" ? ", not counted" : "")];
    if (r.abstract_only) kind.push("read from the abstract alone");
    if (r.article_license) kind.push("article under " + r.article_license.toUpperCase());
    if (r.figure_sourced) kind.push("read from a figure");
    return el("article", {class: "paper"}, [
      el("p", {class: "paper-head"}, [pubmed(r.pmid, r.citation || r.pmid)]),
      el("p", {class: "count", title: E.paper_type, text: kind.join("; ") + (open ? "" : "; written there as " + r.variant_as_written)}),
      d.dl, quotes,
      el("p", {class: "count", title: E.extracted_by, text: "Extracted by " + r.extracted_by + ", prompt " + r.prompt_version + ", " + r.extracted_at.slice(0, 10)})
    ]);
  }
  // ClinVar's side: `cv` is the row's own match, and `recs` the evidence records behind it (one for an evidence
  // row), whose papers ClinVar may or may not know. Its verdict first, then each submission, newest first.
  function clinvarSection(cv, recs) {
    var E = C.evidence, out = [el("h3", {text: "What ClinVar says"})];
    // Never "ClinVar has none": a variant with no key was never looked up, and one with a key can still be missed.
    if (!cv) return out.concat(el("p", {class: "count", title: E.clinvar_match, text: recs.some(function (r) { return inDoubt(r).length; })
      ? "Not looked up: the review could not settle which variant this is, or that a person carries it."
      : recs.some(function (r) { return r.variant_key; }) ? "We found no ClinVar record of this variant." : "Not looked up: we could not normalize this variant, so ClinVar may still have it."}));
    var line = el("p", null, [el("strong", {text: cv.classification, title: E.clinvar_classification}),
                              " " + "★".repeat(cv.stars) + "☆".repeat(4 - cv.stars) + (cv.variation_ids.length === 1 ? ", variation " : ", variations ")]);
    cv.variation_ids.forEach(function (id, i) {
      if (i) line.appendChild(document.createTextNode(", "));
      line.appendChild(el("a", {href: "https://www.ncbi.nlm.nih.gov/clinvar/variation/" + encodeURIComponent(id) + "/", rel: "noopener", text: id}));
    });
    out.push(line);
    if (cv.match === "protein") out.push(el("p", {class: "count", text: "† Matched on the protein change only: ClinVar's nucleotide change may not be the paper's."}));
    // Each paper once: a paper can hold two records of one variant. Records of another nucleotide change with the
    // same protein change did not match, and are said to be left out.
    var other = {};
    recs.forEach(function (r) { if (!r.clinvar) other[r.pmid] = true; });
    var apart = Object.keys(other).length;
    var seen = {}, papers = recs.filter(function (r) { return r.clinvar && r.clinvar.knows_paper != null && !seen[r.pmid] && (seen[r.pmid] = true); });
    var cited = papers.filter(function (r) { return r.clinvar.knows_paper; }).length;
    if (papers.length) out.push(el("p", {title: E.clinvar_knows_paper, text: papers.length === 1
      ? (cited ? "Cites this paper." : "Does not cite this paper.")
      : "Cites " + (cited === papers.length ? "all " + cited : cited ? cited + " of the " + papers.length : "none of the " + papers.length) + " papers " + (apart ? "on this nucleotide change." : "here.")}));
    if (cited < papers.length) out.push(el("p", {class: "count", text: "A missing citation is not evidence about the variant."}));
    if (apart) out.push(el("p", {text: plural(apart, "paper here reports", "papers here report") + " another nucleotide change, which this ClinVar record is not about."}));
    // What our reading made of the papers ClinVar does cite; one line per ClinVar match, and there is usually one.
    var reads = {};
    papers.forEach(function (r) {
      var n = r.clinvar.reporting_papers, more = r.clinvar.unchecked_papers;
      reads[n ? "Of all the papers it cites, " + n + (n === 1 ? " reports" : " report") + " this variant by our reading" + (more ? "; " + more + " could not be settled." : ".")
        : "We found no report of this variant among the papers it cites" + (more ? "; " + more + " could not be settled." : ".")] = true;
    });
    Object.keys(reads).forEach(function (t) { out.push(el("p", {class: "count", title: E.clinvar_reporting_papers, text: t})); });
    // The submissions of every record's match, once each, with what a submission's sentence means for these papers.
    var subs = {}, said = {}, scoped = false;
    recs.forEach(function (r) {
      if (!r.clinvar) return;
      r.clinvar.submissions.forEach(function (s) { subs[s.scv] = s; });
      r.clinvar.unreported.forEach(function (s) {
        ((said[s.scv] = said[s.scv] || {sentence: s.sentence, was: {}}).was)[r.pmid] = s.paper_was_out;
        if (s.scope !== "literature") scoped = true;
      });
    });
    var list = Object.keys(subs).map(function (k) { return subs[k]; })
      .sort(function (a, b) { return b.evaluated.localeCompare(a.evaluated) || a.submitter.localeCompare(b.submitter); });
    if (!list.length) return out;
    out.push(el("h4", {text: plural(list.length, "submission", "submissions"), title: E.clinvar_submissions}));
    out.push(el("ul", {class: "subs"}, list.map(function (s) {
      var x = said[s.scv], note = null;
      if (x) {
        var was = Object.keys(x.was).map(function (p) { return x.was[p]; });
        var n = was.filter(function (o) { return o === true; }).length, dated = was.every(function (o) { return o != null; });
        var when = !dated ? "" : was.length === 1 ? (n ? "This paper was out by then." : "This paper was not out yet.")
          : !n ? "None of the papers here was out yet." : n === was.length ? "Every paper here was out by then."
          : n + " of the " + was.length + " papers here " + (n === 1 ? "was" : "were") + " out by then.";
        note = el("blockquote", {title: E.clinvar_unreported}, [x.sentence, when ? el("cite", {text: when}) : null]);
      }
      return el("li", null, [
        el("div", null, [el("strong", {text: s.classification}), " ", el("span", {class: "count nowrap", text: s.evaluated || "undated"})]),
        el("div", {text: s.submitter + (cv.variation_ids.length > 1 ? " (variation " + s.variation_id + ")" : "")}), note]);
    })));
    if (scoped) out.push(el("p", {class: "count", text: "Read what each sentence says: a report in someone without a related condition, or one that calls the variant uncertain, can leave it true."}));
    return out;
  }
  function vaRow(r, frag) {
    var dn = r.papers_de_novo_confirmed + r.papers_de_novo_assumed;
    // Papers with no count are left out of a range: "at least". Each range says why, per cause:
    // the review could not settle the count, or the paper does not state it.
    function left(unsettled, absent, many) {
      var why = [];
      if (unsettled) why.push(plural(unsettled, "paper's count", "papers' counts") + " could not be settled");
      if (absent) why.push(plural(absent, "paper does", "papers do") + " not state " + many);
      return why.length ? "; left out: " + why.join("; ") : "";
    }
    // A range with no count at all is null: a dash, never 0, with the reason.
    function rangeCell(lo, hi, unsettled, absent, one, many, cls) {
      if (lo == null) return el("td", {class: cls + " unsettled", text: "—",
        title: !unsettled && !absent ? "No clinical paper reports this variant" : !unsettled ? "No paper states " + many
          : absent ? "No paper's count could be settled or is stated" : "No paper's count could be settled"});
      return el("td", {class: cls, text: (unsettled || absent ? "≥ " : "") + span(lo, hi), title: rangeHint(lo, hi, one, many) + left(unsettled, absent, many)});
    }
    // A paper whose inheritance could not be settled is in neither count: "at least".
    var atLeast = r.n_papers_unsettled_inheritance ? "≥ " : "";
    var inhLeft = r.n_papers_unsettled_inheritance ? "; left out: " + plural(r.n_papers_unsettled_inheritance, "paper's inheritance", "papers' inheritance") + " could not be settled" : "";
    var screenLeft = r.n_screens_uncounted ? "; " + plural(r.n_screens_uncounted, "screen's count", "screens' counts") + " could not be settled and " + (r.n_screens_uncounted === 1 ? "is" : "are") + " left out" : "";
    var tr = el("tr", {class: "rec"}, [
      el("td", {class: "gene", text: r.gene}),
      el("td", {class: "variant", text: short(r.variant_id),
                title: r.variant_id + (r.grouped_by === "protein" && r.coding_keys.length ? "\nfrom " + r.coding_keys.join(", ") : "")}),
      el("td", {class: "hide-sm"}, [pill(r.completeness, r.completeness === "partial"
        ? "Some of this variant's records are partial: the review could not settle a count or the inheritance"
        : "Reported, but no paper's proband count could be settled")].filter(Boolean)),
      el("td", {class: "num", text: String(r.n_papers),
                title: plural(r.n_papers, "paper", "papers") + (r.pointer_pmids.length ? ", " + plural(r.pointer_pmids.length, "review", "reviews") + " not counted" : "")}),
      rangeCell(r.probands_min, r.probands_max, r.n_papers_unsettled, r.n_papers_not_stated, "proband", "probands", "num"),
      rangeCell(r.families_min, r.families_max, r.n_papers_unsettled_families, r.n_papers_not_stated_families, "family", "families", "num hide-sm"),
      r.screened_carriers == null
        ? el("td", {class: "num hide-sm unsettled", text: "—", title: "Screens report this variant, but no screen's count could be settled"})
        : el("td", {class: "num hide-sm", text: (r.screened_carriers && r.n_screens_uncounted ? "≥ " : "") + (r.screened_carriers ? String(r.screened_carriers) : "—"),
                    title: r.screened_carriers ? C.variants.screened_carriers + screenLeft : "None from population screens"}),
      el("td", {class: "num hide-sm", text: atLeast + String(dn) + (r.papers_de_novo_assumed ? " (" + r.papers_de_novo_assumed + ")" : ""),
                title: plural(r.papers_de_novo_confirmed, "paper", "papers") + " confirmed de novo, " + r.papers_de_novo_assumed + " assumed" + inhLeft}),
      el("td", {class: "num hide-sm", text: atLeast + String(r.papers_inherited), title: plural(r.papers_inherited, "paper reports", "papers report") + " an inherited case" + inhLeft}),
      el("td", {class: "hide-sm"}, chips(systems(r.phenotype_systems), G.phenotype_systems, pick("variants"))),
      el("td", {class: "hide-sm", text: r.first_year === r.last_year ? r.first_year : r.first_year + "–" + r.last_year}),
      clinvarCell(r)
    ]);
    expandable(tr, vaCols, function () {
      var V = C.variants;
      var go = el("button", {type: "button", class: "btn", text: "Show the " + plural(r.n_records, "record", "records") + " behind this row"});
      go.addEventListener("click", function () {
        evQ.value = r.variant_id; evGene.value = ""; evVerdict.value = ""; evComplete.value = ""; show("evidence"); drawEv();
        document.getElementById("tabs").scrollIntoView();
      });
      var recs = ev.filter(function (e) { return e.gene === r.gene && e.variant_id === r.variant_id; });
      var ident = identity([["Variant", r.variant_id, V.variant_id], ["Coding changes", r.coding_keys.join(", "), V.coding_keys],
        ["GRCh38", r.grch38.join(", "), V.grch38], ["Class", G.variant_class[r.variant_class], V.variant_class], ["Type", el("span", null, chips(r.variant_types, G.variant_types)), V.variant_types],
        ["Normalization flags", r.normalization_flags, V.normalization_flags]]);
      return flow(ident, [el("h3", {text: "What " + plural(r.n_papers, "paper reports", "papers report")})]
                    .concat(recs.map(function (e) { return paperCard(e, false, r.clinvar); }), [go]), clinvarSection(r.clinvar, recs));
    }, frag);
  }
  var drawVa = makeTable("variants", "va", vaCols, function () {
    var q = norm(vaQ.value), g = vaGene.value, c = vaComplete.value, k = vaClass.value, cv = vaClinvar.value;
    return va.filter(function (r) {
      if (g && r.gene !== g) return false;
      if (c && r.completeness !== c) return false;
      if (k && r.variant_class !== k) return false;
      if (cv && clinvarGroup(r) !== cv) return false;
      if (!hasAll(r, "variants")) return false;
      if (!q) return true;
      return norm([r.variant_id, r.coding_keys.join(" "), r.grch38.join(" "), r.pmids.join(" "), r.phenotype_systems, words(r.variant_class), r.variant_types.join(" "), r.clinvar && r.clinvar.classification].join(" ")).indexOf(q) >= 0;
    });
  }, vaRow, "variants");
  [vaQ, vaGene, vaComplete, vaClass, vaClinvar].forEach(function (n) { n.addEventListener("input", drawVa); });

  // ---------------------------------------------------------------- evidence
  var evQ = document.getElementById("ev-q"), evGene = document.getElementById("ev-gene"), evVerdict = document.getElementById("ev-verdict"), evComplete = document.getElementById("ev-complete");
  if (D.include_all) {
    evVerdict.hidden = false;
    Object.keys(D.verdicts).sort().forEach(function (v) { evVerdict.appendChild(el("option", {value: v, text: v + " (" + D.verdicts[v] + ")"})); });
  }
  // "Florquin M, et al. 2026": the author part of the prepared citation and the year;
  // the full citation is on hover and in the details.
  function shortCite(r) {
    var author = (r.citation || "").split(". ")[0];
    return author ? author.replace(/et al$/, "et al.") + " " + (r.year || "") : r.pmid;
  }
  // The normalized form shown in the table: the protein change, else the coding change.
  function evVariant(r) { return r.variant_key ? short(r.protein_key || r.variant_key) : r.variant_as_written; }
  // Three routes, stated or not stated together; the probands left over are ones whose route the paper does not give.
  function inheritance(r) {
    var c = r.n_probands_de_novo_confirmed, a = r.n_probands_de_novo_assumed, i = r.n_probands_inherited;
    if (r.unsettled.split(", ").indexOf("inheritance") >= 0) return "not settled";
    if (c == null && a == null && i == null) return "not stated";
    var parts = [];
    if (c) parts.push(c + " de novo");
    if (a) parts.push(a + " de novo (assumed)");
    if (i) parts.push(i + " inherited");
    var rest = r.n_probands == null ? 0 : r.n_probands - c - a - i;
    if (rest > 0) parts.push(rest + " not stated");
    return parts.join(", ") || "not stated";
  }
  // The review could not settle which variant this is, or that a person carries it (`rows.identity_unsettled`).
  function inDoubt(r) {
    return r.unsettled.split(", ").filter(function (f) { return ["gene", "variant_as_written", "evidence_quotes"].indexOf(f) >= 0; });
  }
  var DOUBT = {variant_as_written: ["variant not settled", "variant, which the paper may never name"],
               gene: ["gene not settled", "gene"],
               evidence_quotes: ["carrier not settled", "quoted evidence that a person carries it"]};
  function doubtChip(r) {
    var mine = Object.keys(DOUBT).filter(function (f) { return inDoubt(r).indexOf(f) >= 0; });
    return mine.length ? el("span", {class: "chip", text: DOUBT[mine[0]][0], title: "The review could not settle the "
      + mine.map(function (f) { return DOUBT[f][1]; }).join(", or the ") + ". Not in the Variants table."}) : null;
  }
  var evCols = [
    {key: "gene", label: "Gene", fields: ["gene"], value: function (r) { return r.gene; }},
    {key: "variant", label: "Variant", help: "The variant normalized by Ensembl VEP on the reference sequence, as the Variants tab groups it. The paper's own wording is in the row's details; a record that could not be normalized shows it here in italics.", value: evVariant},
    {key: "type", label: "Type", cls: "hide-sm", fields: ["variant_type"], value: function (r) { return r.variant_type; }},
    {key: "probands", label: "Probands", cls: "num", fields: ["n_probands"], value: function (r) { return r.n_probands; }},
    {key: "families", label: "Families", cls: "num hide-sm", fields: ["n_families"], value: function (r) { return r.n_families; }},
    {key: "tested", label: "Tested", cls: "num hide-sm", fields: ["n_tested"], value: function (r) { return r.n_tested; }},
    {key: "inh", label: "Inheritance", cls: "hide-sm", help: "How the probands' variants arose: de novo with both parents tested, de novo assumed without parental testing described, inherited from a parent, or not reported.", value: inheritance},
    {key: "pheno", label: "Phenotypes", cls: "hide-sm", fields: ["phenotype_systems"], value: function (r) { return r.phenotype_systems; }},
    {key: "paper", label: "Paper", fields: ["citation"], value: function (r) { return r.citation; }}
  ];
  if (D.include_all) evCols.push({key: "verdict", label: "Review", fields: ["reviewer_verdict"], value: function (r) { return r.reviewer_verdict; }});
  function evRow(r, frag) {
    var cells = [
      el("td", {class: "gene", text: r.gene}),
      r.variant_key
        ? el("td", {class: "variant", text: evVariant(r), title: "As written in the paper: " + r.variant_as_written})
        : el("td", {class: "variant none", text: r.variant_as_written.length > 40 ? r.variant_as_written.slice(0, 38).trim() + "…" : r.variant_as_written,
                    title: "Not normalized" + (r.normalization_flags ? " (" + r.normalization_flags + ")" : "") + "; as written in the paper: " + r.variant_as_written}),
      el("td", {class: "hide-sm"}, chips(r.variant_type ? [r.variant_type] : [], G.variant_types).concat(
        [pill(r.completeness, r.unsettled && "Not settled by the review: " + words(r.unsettled)),
         doubtChip(r)].filter(Boolean))),
      gapCell(r, "n_probands", "num") || el("td", {class: "num", text: String(r.n_probands), title: "Unrelated index cases in this paper"}),
      gapCell(r, "n_families", "num hide-sm") || count(r.n_families, "Kindreds with the variant in this paper"),
      gapCell(r, "n_tested", "num hide-sm") || count(r.n_tested, "People screened or sequenced in the study"),
      el("td", {class: "hide-sm" + (/^not /.test(inheritance(r)) ? " unsettled" : ""), text: inheritance(r)}),
      el("td", {class: "hide-sm"}, chips(systems(r.phenotype_systems), G.phenotype_systems, pick("evidence"))),
      el("td", {class: "nowrap", title: r.citation}, [pubmed(r.pmid, shortCite(r))])
    ];
    if (D.include_all) {
      var cls = r.reviewer_verdict === "upheld" ? "v-upheld" : r.reviewer_verdict === "disputed" ? "v-disputed" : "v-other";
      cells.push(el("td", {class: cls, text: r.reviewer_verdict + (r.review_flags ? "; " + r.review_flags : ""), title: C.evidence.review_flags}));
    }
    expandable(el("tr", {class: "rec"}, cells), evCols, function () {
      var E = C.evidence;
      // The variant as the paper wrote it beside what normalization made of it; the paper's HGVS where the wording
      // does not already contain it.
      var paper = [r.variant_hgvs_c, r.variant_hgvs_p].filter(function (x) {
        return x && r.variant_as_written.indexOf(x.replace(/^p\.\((.*)\)$/, "p.$1")) < 0 && r.variant_as_written.indexOf(x) < 0;
      });
      var ident = identity([["As written", r.variant_as_written + (paper.length ? " (" + paper.join(", ") + ")" : "") +
          (r.variant_transcript ? " on " + r.variant_transcript : ""), E.variant_as_written],
        ["Normalized", r.variant_key ? [r.protein_key, r.key_level === "coding" && r.variant_key !== r.protein_key ? r.variant_key : ""].filter(Boolean).join(", ")
                                     : "Not normalized", E.variant_key],
        ["GRCh38", r.grch38, E.grch38], ["Normalization flags", r.normalization_flags, E.normalization_flags]]);
      return flow(ident, [el("h3", {text: "What the paper reports"}), paperCard(r, true)], clinvarSection(r.clinvar, [r]));
    }, frag);
  }
  // A variants-table row's own id finds the records behind that row and no others: a record in doubt can carry the
  // same normalized key and is not one of them.
  var rowIds = {};
  va.forEach(function (r) { rowIds[norm(r.variant_id)] = true; });
  function evMatches(r, q) {
    if (rowIds[q] === true) return norm(r.variant_id) === q;
    return norm([r.variant_as_written, r.variant_hgvs_c, r.variant_hgvs_p, r.variant_key, r.protein_key, r.citation, r.pmid, r.phenotype_systems, r.phenotype_details, r.variant_type].join(" ")).indexOf(q) >= 0;
  }
  var drawEv = makeTable("evidence", "ev", evCols, function () {
    var q = norm(evQ.value), g = evGene.value, v = evVerdict.value, c = evComplete.value;
    return ev.filter(function (r) {
      if (g && r.gene !== g) return false;
      if (c && r.completeness !== c) return false;
      if (!hasAll(r, "evidence")) return false;
      if (v && r.reviewer_verdict !== v) return false;
      return !q || evMatches(r, q);
    });
  }, evRow, "records");
  [evQ, evGene, evVerdict, evComplete].forEach(function (n) { n.addEventListener("input", drawEv); });

  // ---------------------------------------------------------------- literature
  var litQ = document.getElementById("lit-q"), litStatus = document.getElementById("lit-status");
  var litCols = [
    {key: "date", label: "Published", fields: ["first_pub_date"], value: function (r) { return r.first_pub_date; }},
    {key: "title", label: "Title", fields: ["title"], help: C.literature.title + ", with the triage gate's one-line reason beneath (machine-written).", value: function (r) { return r.title; }},
    {key: "journal", label: "Journal", cls: "hide-sm", fields: ["journal"], value: function (r) { return r.journal; }},
    {key: "status", label: "Status", help: "What became of the paper; hover a status for its meaning.", value: function (r) { return r.status; }},
    {key: "records", label: "Records", cls: "num hide-sm", fields: ["n_records"], value: function (r) { return r.n_records; }}
  ];
  var STATUS = {extracted: "read", kept_not_read: "waiting (abstract)", kept_pending: "waiting", not_relevant: "not relevant", not_triaged: "not assessed"};
  function litRow(r, frag) {
    frag.appendChild(el("tr", null, [
      el("td", {class: "nowrap", text: r.first_pub_date}),
      el("td", null, [pubmed(r.pmid, r.title || r.pmid), r.gate_reason ? el("div", {class: "count", text: r.gate_reason}) : null]),
      el("td", {class: "hide-sm", text: r.journal}),
      el("td", {text: (STATUS[r.status] || r.status.replace("dropped:", "dropped: ").replace(/_/g, " ")) + (r.withdrawn ? "; " + r.withdrawn.replace(/_/g, " ") : ""),
                title: D.statuses[r.status] + (r.withdrawn ? " " + C.literature.withdrawn : "")}),
      el("td", {class: "num hide-sm", text: String(r.n_records), title: "Records from this paper in this release"})
    ]));
  }
  var drawLit = makeTable("literature", "lit", litCols, function () {
    var q = norm(litQ.value), s = litStatus.value;
    return lit.filter(function (r) {
      if (s === "kept" && ["extracted", "kept_not_read", "kept_pending"].indexOf(r.status) < 0) return false;
      if (s === "waiting" && ["kept_not_read", "kept_pending"].indexOf(r.status) < 0) return false;
      if (s && s !== "kept" && s !== "waiting" && r.status !== s) return false;
      if (!q) return true;
      return norm([r.title, r.journal, r.pmid, r.gate_reason].join(" ")).indexOf(q) >= 0;
    });
  }, litRow, "papers");
  [litQ, litStatus].forEach(function (n) { n.addEventListener("input", drawLit); });
  Object.keys(D.statuses).forEach(function (s) {
    var h = document.getElementById("lit-help");
    h.appendChild(el("dt", {text: STATUS[s] || s.replace("dropped:", "dropped: ").replace(/_/g, " ")}));
    h.appendChild(el("dd", {text: D.statuses[s]}));
  });

  // ---------------------------------------------------------------- tabs and the URL
  var TABS = {variants: [vaQ, null, drawVa], evidence: [evQ, null, drawEv],
              literature: [litQ, litStatus, drawLit]};
  // Each tab's other filters, by their name in the URL, so a filtered view can be linked to.
  var FILTERS = {variants: {gene: vaGene, complete: vaComplete, "class": vaClass, clinvar: vaClinvar},
                 evidence: {gene: evGene, complete: evComplete, verdict: evVerdict}, literature: {}};
  var current = "variants";
  function remember() {
    var p = {tab: current}, t = TABS[current];
    if (t[0].value) p.q = t[0].value;
    if (t[1] && t[1].value !== "kept") p.status = t[1].value;
    Object.keys(FILTERS[current]).forEach(function (k) { var v = FILTERS[current][k].value; if (v) p[k] = v; });
    if (PHENO[current] && PHENO[current].length) p.pheno = PHENO[current].join(",");
    history.replaceState(null, "", "#" + new URLSearchParams(p).toString());
  }
  function show(which) {
    current = which;
    Object.keys(TABS).forEach(function (k) {
      document.getElementById("pane-" + k).hidden = k !== which;
      document.getElementById("tab-" + k).setAttribute("aria-selected", String(k === which));
    });
    remember();
  }
  function fromHash() {
    var p = hashParams(), tab = TABS[p.get("tab")] ? p.get("tab") : "variants", t = TABS[tab];
    t[0].value = p.get("q") || "";
    // Set or cleared together: a link to one variant must not land behind a filter left from before.
    Object.keys(FILTERS[tab]).forEach(function (k) {
      var n = FILTERS[tab][k], v = p.get(k) || "";
      n.value = [].some.call(n.options, function (o) { return o.value === v; }) ? v : "";
    });
    if (t[1]) {
      // A link made before the filter changed can name a status no option has; send it to the nearest one.
      var st = {kept_not_read: "waiting", kept_pending: "waiting"}[p.get("status")] || p.get("status") || "kept";
      t[1].value = [].some.call(t[1].options, function (o) { return o.value === st; }) ? st : "kept";
    }
    if (PHENO[tab]) { PHENO[tab] = p.get("pheno") ? p.get("pheno").split(",") : []; show(tab); refilter(tab); return; }
    show(tab); t[2]();
  }
  Object.keys(TABS).forEach(function (k) {
    document.getElementById("tab-" + k).addEventListener("click", function () { show(k); });
    TABS[k].filter(function (n) { return n && n.tagName; }).forEach(function (n) { n.addEventListener("input", remember); });
  });
  Object.keys(FILTERS).forEach(function (t) {
    Object.keys(FILTERS[t]).forEach(function (k) { FILTERS[t][k].addEventListener("input", remember); });
  });
  window.addEventListener("hashchange", fromHash);

  drawVa(); drawEv(); drawLit();
  fromHash();
