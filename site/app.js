/* مؤشر الإضاءة الليلية — سوريا | غير منشور بعد
   كل الأرقام تُقرأ من data/latest.json عند فتح الصفحة؛ لا قيم مولّدة ولا بديلة.
   القيمة المحجوبة (null) تُعرض محجوبة بسببها، لا صفرًا ولا فراغًا.
   شعلة الغاز غير محجوبة ما لم يقل ملف البيانات غير ذلك، والتحذير يرافق كل رقم. */
"use strict";

/* مواقع المربعات التخطيطية فقط (ليست حدودًا)، مفتاحها رمز المحافظة في ملف البيانات.
   col: ١ = أقصى الشرق (يمين الشاشة في RTL) … ٧ = أقصى الغرب (الساحل)، row: ١ = الشمال … ٧ = الجنوب. */
const TILE_POS = {
  SY01: { col: 4, row: 6 }, SY02: { col: 6, row: 1 }, SY03: { col: 5, row: 5 },
  SY04: { col: 5, row: 4 }, SY05: { col: 6, row: 3 }, SY06: { col: 7, row: 3 },
  SY07: { col: 7, row: 2 }, SY08: { col: 1, row: 1 }, SY09: { col: 2, row: 3 },
  SY10: { col: 7, row: 4 }, SY11: { col: 3, row: 2 }, SY12: { col: 6, row: 7 },
  SY13: { col: 5, row: 7 }, SY14: { col: 7, row: 6 }
};

const STATUS = {
  ok:               { label: "صالحة للعرض", symbol: "●",
                      verdict: "بياناتها صالحة للعرض في هذه الفترة" },
  low_quality:      { label: "جودة منخفضة — تُقرأ بحذر", symbol: "◐",
                      verdict: "بياناتها منخفضة الجودة في هذه الفترة، فرقمها يُقرأ بحذر" },
  missing_coverage: { label: "محجوبة لنقص التغطية", symbol: "▦",
                      verdict: "قيمتها محجوبة لنقص التغطية في هذه الفترة — والحجب ليس صفرًا ولا ظلامًا" }
};
const statusOf = (s) => STATUS[s] || { label: "حالة غير معروفة في ملف البيانات", symbol: "؟",
                                       verdict: "حالتها غير معروفة في ملف البيانات" };

const state = { data: null, govIndex: 0, query: "" };
const $ = (id) => document.getElementById(id);
const els = {
  select: $("gov-select"), search: $("gov-search"), tileMap: $("tile-map"),
  list: $("gov-list"), listEmpty: $("list-empty"), listTag: $("list-tag"),
  detailTitle: $("detail-title"), detailTag: $("detail-tag"),
  detailVerdict: $("detail-verdict"), detailText: $("detail-text"),
  factStatus: $("fact-status"), factCoverage: $("fact-coverage"),
  factTotal: $("fact-index-total"), factMean: $("fact-index-mean"),
  factFlare: $("fact-flare"), factPeriod: $("fact-period"),
  tableBody: $("data-table-body"), tableCaption: $("table-caption"),
  live: $("live-region"), toggleLabels: $("toggle-labels"), loadError: $("load-error")
};

const pct = (v) => (typeof v === "number" && isFinite(v)) ? (v * 100).toFixed(1) + "%" : "غير متاحة في ملف البيانات";
const num = (v, digits) => (typeof v === "number" && isFinite(v))
  ? v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits })
  : null;
const withheld = (status) => status === "missing_coverage"
  ? "محجوب لنقص التغطية — ليس صفرًا" : "محجوب في ملف البيانات — ليس صفرًا";
const flareText = (masked) => masked === true
  ? "محجوبة في هذا الإصدار"
  : "غير محجوبة بعد — قد تتضمن الأرقام إضاءة حقول النفط والغاز";

function renderNational() {
  const d = state.data, n = d.national || {};
  const govs = d.governorates || [];
  const counts = { ok: 0, low_quality: 0, missing_coverage: 0 };
  govs.forEach((g) => { if (g.status in counts) counts[g.status] += 1; });

  $("badge-period").textContent = "الفترة: " + (d.period || "غير مذكورة في ملف البيانات");
  $("badge-coverage").textContent = "التغطية الوطنية: " + pct(n.coverage_share);
  $("badge-flare").textContent = "شعلة الغاز: " + (d.flare_masked === true ? "محجوبة" : "غير محجوبة بعد");
  $("badge-generated").textContent = "توليد البيانات: " + (d.generated_at || "غير مذكور");
  $("strip-text").textContent =
    "الأرقام أدناه مجمّعات شهرية حقيقية للفترة " + (d.period || "غير المذكورة") +
    " تُقرأ من ملف البيانات، لكن " +
    (d.flare_masked === true ? "شعلة الغاز محجوبة في هذا الإصدار" : "شعلة الغاز غير محجوبة بعد") +
    "، والقيم ناقصة التغطية محجوبة وليست صفرًا. لا تُستشهد بها كإصدار نهائي.";

  const nationalTotal = num(n.index_total, 0);
  $("national-index").textContent = nationalTotal !== null
    ? nationalTotal + " (مؤشر مرجّح بالمساحة)"
    : withheld(n.status) + "؛ الحالة في ملف البيانات: " + statusOf(n.status).label;
  $("national-coverage").textContent = pct(n.coverage_share) + " من المساحة رُصدت ببكسلات صالحة";
  $("national-flare").textContent = flareText(d.flare_masked);
  $("national-counts").textContent =
    counts.ok + " صالحة · " + counts.low_quality + " جودة منخفضة · " +
    counts.missing_coverage + " محجوبة لنقص التغطية (من " + govs.length + ")";
  $("national-product").textContent = [d.product, d.layer].filter(Boolean).join(" / ") || "غير مذكور";
  $("national-note").textContent =
    "الفترة " + (d.period || "غير مذكورة") + " · التغطية الوطنية " + pct(n.coverage_share) +
    (nationalTotal !== null ? "." : "، لذلك الرقم الوطني محجوب — ليس صفرًا.");
  els.listTag.textContent = "الفترة " + (d.period || "غير مذكورة");
  els.tableCaption.textContent =
    "مجمّعات الفترة " + (d.period || "غير المذكورة") + " كما وردت في ملف البيانات؛ المحجوب ليس صفرًا، و" +
    (d.flare_masked === true ? "شعلة الغاز محجوبة." : "شعلة الغاز غير محجوبة بعد.");
}

function buildSelect() {
  els.select.textContent = "";
  state.data.governorates.forEach((g, i) => {
    const opt = document.createElement("option");
    opt.value = String(i);
    opt.textContent = g.name_ar || g.adm1_pcode || "محافظة";
    els.select.appendChild(opt);
  });
}

function buildTiles() {
  els.tileMap.textContent = "";
  state.data.governorates.forEach((g, i) => {
    const st = statusOf(g.status);
    const pos = TILE_POS[g.adm1_pcode] || { col: 4, row: 4 };
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "tile tile--" + g.status + (i === state.govIndex ? " is-selected" : "");
    btn.style.gridColumn = String(pos.col);
    btn.style.gridRow = String(pos.row);
    btn.setAttribute("aria-pressed", String(i === state.govIndex));
    btn.setAttribute("aria-label",
      g.name_ar + " — " + st.label + "، التغطية " + pct(g.coverage_share) +
      "، شعلة الغاز " + (g.flare_masked === true ? "محجوبة" : "غير محجوبة بعد"));
    const name = document.createElement("span");
    name.className = "tile__name";
    name.textContent = g.name_ar;
    const catEl = document.createElement("span");
    catEl.className = "tile__cat";
    const sym = document.createElement("span");
    sym.textContent = st.symbol;
    const word = document.createElement("span");
    word.className = "tile__cat-word";
    word.textContent = " " + st.label + " · " + pct(g.coverage_share);
    catEl.append(sym, word);
    btn.append(name, catEl);
    btn.addEventListener("click", () => selectGov(i, true));
    els.tileMap.appendChild(btn);
  });
}

function buildList() {
  els.list.textContent = "";
  const q = state.query.trim();
  let visible = 0;
  state.data.governorates.forEach((g, i) => {
    if (q && !(g.name_ar || "").includes(q)) return;
    visible += 1;
    const st = statusOf(g.status);
    const li = document.createElement("li");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "gov-item" + (i === state.govIndex ? " is-selected" : "");
    btn.setAttribute("aria-pressed", String(i === state.govIndex));
    const name = document.createElement("span");
    name.className = "gov-item__name";
    const dot = document.createElement("span");
    dot.className = "gov-item__dot dot--" + g.status;
    dot.setAttribute("aria-hidden", "true");
    name.append(dot, document.createTextNode(g.name_ar));
    const catEl = document.createElement("span");
    catEl.className = "gov-item__cat";
    catEl.textContent = st.label + " · تغطية " + pct(g.coverage_share);
    btn.append(name, catEl);
    btn.addEventListener("click", () => selectGov(i, true));
    li.appendChild(btn);
    els.list.appendChild(li);
  });
  els.listEmpty.hidden = visible !== 0;
}

function buildTable() {
  els.tableBody.textContent = "";
  state.data.governorates.forEach((g) => {
    const tr = document.createElement("tr");
    const cells = [
      g.name_ar,
      statusOf(g.status).label,
      pct(g.coverage_share),
      num(g.index_total, 0) ?? withheld(g.status),
      num(g.index_mean, 3) ?? withheld(g.status)
    ];
    cells.forEach((text, j) => {
      const td = document.createElement(j === 0 ? "th" : "td");
      if (j === 0) td.scope = "row";
      td.textContent = text;
      tr.appendChild(td);
    });
    els.tableBody.appendChild(tr);
  });
}

function render(announce) {
  const g = state.data.governorates[state.govIndex];
  const st = statusOf(g.status);
  els.select.value = String(state.govIndex);
  els.detailTitle.textContent = g.name_ar;
  els.detailTag.textContent = st.label;
  els.detailVerdict.textContent = "";
  const span = document.createElement("span");
  span.className = "v-" + g.status;
  span.textContent = "«" + g.name_ar + "»: " + st.verdict + ".";
  els.detailVerdict.appendChild(span);
  els.detailText.textContent =
    "تغطيتها " + pct(g.coverage_share) + " في فترة " + (state.data.period || "غير مذكورة") +
    "، وشعلة الغاز " + (g.flare_masked === true ? "محجوبة في هذا الإصدار." :
      "غير محجوبة بعد، فقد يتضمن رقمها إضاءة حقول النفط والغاز.") +
    " فترة واحدة لا تصنع اتجاه ازدياد أو خفوت.";
  els.factStatus.textContent = st.symbol + " " + st.label;
  els.factCoverage.textContent = pct(g.coverage_share);
  els.factTotal.textContent = num(g.index_total, 0) ?? withheld(g.status);
  els.factMean.textContent = num(g.index_mean, 3) ?? withheld(g.status);
  els.factFlare.textContent = flareText(g.flare_masked);
  els.factPeriod.textContent = state.data.period || "غير مذكورة في ملف البيانات";
  buildTiles();
  buildList();
  if (announce) {
    els.live.textContent = "اخترت محافظة " + g.name_ar + ". " + st.label +
      "، التغطية " + pct(g.coverage_share) + ".";
  }
}

function selectGov(index, announce) {
  const n = state.data.governorates.length;
  state.govIndex = ((index % n) + n) % n;
  render(announce);
}

els.select.addEventListener("change", () => { if (state.data) selectGov(Number(els.select.value), true); });
els.search.addEventListener("input", () => { state.query = els.search.value; if (state.data) buildList(); });
els.toggleLabels.addEventListener("change", () => {
  els.tileMap.classList.toggle("hide-labels", !els.toggleLabels.checked);
});
$("btn-prev").addEventListener("click", () => { if (state.data) selectGov(state.govIndex - 1, true); });
$("btn-next").addEventListener("click", () => { if (state.data) selectGov(state.govIndex + 1, true); });

/* تبويبات المنهجية: نقر + أسهم لوحة مفاتيح */
const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
function activateTab(tab, focus) {
  tabs.forEach((t) => {
    const active = t === tab;
    t.classList.toggle("is-active", active);
    t.setAttribute("aria-selected", String(active));
    t.tabIndex = active ? 0 : -1;
    $(t.getAttribute("aria-controls")).hidden = !active;
  });
  if (focus) tab.focus();
}
tabs.forEach((tab, i) => {
  tab.addEventListener("click", () => activateTab(tab, false));
  tab.addEventListener("keydown", (e) => {
    let next = null;
    if (e.key === "ArrowLeft") next = tabs[(i + 1) % tabs.length];
    else if (e.key === "ArrowRight") next = tabs[(i - 1 + tabs.length) % tabs.length];
    else if (e.key === "Home") next = tabs[0];
    else if (e.key === "End") next = tabs[tabs.length - 1];
    if (next) { e.preventDefault(); activateTab(next, true); }
  });
});

fetch("data/latest.json", { cache: "no-cache" })
  .then((res) => { if (!res.ok) throw new Error("HTTP " + res.status); return res.json(); })
  .then((data) => {
    if (!data || !Array.isArray(data.governorates) || !data.governorates.length) {
      throw new Error("ملف البيانات بلا محافظات");
    }
    state.data = data;
    renderNational();
    buildSelect();
    buildTable();
    render(false);
  })
  .catch(() => {
    els.loadError.hidden = false;
    $("national-note").textContent = "تعذّر تحميل البيانات — لا أرقام معروضة.";
    els.detailTitle.textContent = "لا بيانات معروضة";
    els.detailTag.textContent = "تعذّر التحميل";
  });
