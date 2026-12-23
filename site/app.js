/* مؤشر الإضاءة الليلية — سوريا | نموذج داخلي تجريبي
   بيانات تجريبية للتصميم فقط — ليست قياسات.
   كل الفئات والمنحنيات هنا مولّدة توضيحيًا لاختبار الواجهة،
   ولا تصف أي محافظة ولا ترتّبها ولا تقابل فترات زمنية حقيقية.
   تبديل «النمط التوضيحي» يعيد توزيع الفئات عمدًا تأكيدًا أنها تعيين تصميمي. */
"use strict";

/* col: ١ = أقصى الشرق (يمين الشاشة في RTL) … ٧ = أقصى الغرب (الساحل)
   row: ١ = الشمال … ٧ = الجنوب. مواقع تقريبية لخريطة تخطيطية فقط، ليست حدودًا. */
const GOVERNORATES = [
  { id: "damascus",   name: "دمشق",      region: "الجنوب — العاصمة",        col: 4, row: 6 },
  { id: "rif",        name: "ريف دمشق",  region: "الجنوب",                  col: 5, row: 5 },
  { id: "aleppo",     name: "حلب",       region: "الشمال",                  col: 6, row: 1 },
  { id: "homs",       name: "حمص",       region: "الوسط",                   col: 5, row: 4 },
  { id: "hama",       name: "حماة",      region: "الوسط",                   col: 6, row: 3 },
  { id: "latakia",    name: "اللاذقية",  region: "الساحل",                  col: 7, row: 3 },
  { id: "tartus",     name: "طرطوس",     region: "الساحل",                  col: 7, row: 4 },
  { id: "idlib",      name: "إدلب",      region: "الشمال الغربي",           col: 7, row: 2 },
  { id: "daraa",      name: "درعا",      region: "الجنوب",                  col: 6, row: 7 },
  { id: "sweida",     name: "السويداء",  region: "الجنوب",                  col: 5, row: 7 },
  { id: "quneitra",   name: "القنيطرة",  region: "الجنوب الغربي",           col: 7, row: 6 },
  { id: "deir",       name: "دير الزور", region: "الشرق",                   col: 2, row: 3 },
  { id: "raqqa",      name: "الرقة",     region: "الشمال الشرقي",           col: 3, row: 2 },
  { id: "hasakah",    name: "الحسكة",    region: "الشمال الشرقي",           col: 1, row: 1 }
];

const PATTERNS = { a: "نمط أ", b: "نمط ب", c: "نمط ج" };
/* دلالة لون ثنائية الاتجاه بروح NASA: ذهبي ازدياد، بنفسجي خفوت، منقوش غياب رصد */
const CATEGORIES = {
  up:      { label: "ازدياد توضيحي",            symbol: "▲", verdict: "تظهر ضمن فئة الازدياد التوضيحي (ذهبي)" },
  stable:  { label: "بلا تغيّر واضح توضيحي",    symbol: "●", verdict: "تظهر ضمن فئة «بلا تغيّر واضح» التوضيحية" },
  down:    { label: "خفوت توضيحي",              symbol: "▼", verdict: "تظهر ضمن فئة الخفوت التوضيحي (بنفسجي)" },
  missing: { label: "غياب رصد توضيحي",          symbol: "▦", verdict: "تظهر ضمن فئة غياب الرصد التوضيحي (منقوش) — وغياب الرصد ليس ظلامًا" }
};
const POINT_LABELS = ["ت١","ت٢","ت٣","ت٤","ت٥","ت٦","ت٧","ت٨","ت٩","ت١٠","ت١١","ت١٢"];
const DEMO = "بيانات تجريبية للتصميم فقط — ليست قياسات";
const BASELINE = 0.5; /* خط مرجعي لرسم الشكل فقط، بلا قيمة */

const state = { govIndex: 0, pattern: "a", query: "" };

const $ = (id) => document.getElementById(id);
const els = {
  select: $("gov-select"), search: $("gov-search"), tileMap: $("tile-map"),
  list: $("gov-list"), listEmpty: $("list-empty"),
  detailTitle: $("detail-title"), detailRegion: $("detail-region"),
  detailVerdict: $("detail-verdict"), detailText: $("detail-text"),
  factCategory: $("fact-category"), factTrend: $("fact-trend"),
  chart: $("chart"), chartTitle: $("chart-title"), chartPattern: $("chart-pattern"),
  tooltip: $("chart-tooltip"), tableBody: $("chart-table-body"),
  live: $("live-region"), toggleLabels: $("toggle-labels")
};

/* مولّد حتمي بسيط: نفس المدخلات تعطي نفس الشكل التوضيحي دائمًا.
   القيم داخلية لرسم الشكل فقط ولا تُعرض رقميًا أبدًا. */
function seeded(govIndex, pattern, salt) {
  let seed = (govIndex + 1) * 7919 + pattern.charCodeAt(0) * 104729 + salt * 1299709;
  return () => {
    seed = (seed * 1103515245 + 12345) % 2147483648;
    return seed / 2147483648;
  };
}

function pseudoSeries(govIndex, pattern) {
  const next = seeded(govIndex, pattern, 1);
  const drift = (next() - 0.5) * 0.62;
  let v = 0.3 + next() * 0.4;
  return POINT_LABELS.map(() => {
    v += drift / POINT_LABELS.length + (next() - 0.5) * 0.3;
    v = Math.min(0.92, Math.max(0.08, v));
    return Math.min(0.94, Math.max(0.06, BASELINE + (v - BASELINE) * 1.55));
  });
}

/* فجوة توضيحية واحدة في المنحنى: تُعرض فجوة ولا تُوصَل ولا تُملأ */
function gapIndex(govIndex, pattern) {
  const next = seeded(govIndex, pattern, 2);
  return 3 + Math.floor(next() * 6); /* بين ت٤ وت٩ */
}

/* فئة المحافظة التوضيحية: تعيين تصميمي يتغيّر بتغيّر النمط،
   فلا يصف المحافظة ولا يرتّبها مقابل غيرها. */
function govCategory(govIndex, pattern) {
  const next = seeded(govIndex, pattern, 3);
  const r = next();
  if (r < 0.16) return "missing";
  if (r < 0.46) return "down";
  if (r < 0.64) return "stable";
  return "up";
}

function levelLabel(value) {
  if (value >= BASELINE + 0.16) return "مرتفع توضيحي";
  if (value <= BASELINE - 0.16) return "منخفض توضيحي";
  return "قرب الخط المرجعي توضيحي";
}

function trendOf(series, gap) {
  const valid = series.filter((_, i) => i !== gap);
  const head = valid.slice(0, 4).reduce((a, b) => a + b, 0) / 4;
  const tail = valid.slice(-4).reduce((a, b) => a + b, 0) / 4;
  if (tail - head > 0.09) return "صاعد توضيحي ↗";
  if (head - tail > 0.09) return "هابط توضيحي ↘";
  return "مستقر نسبيًا توضيحي ←";
}

function buildSelect() {
  GOVERNORATES.forEach((g, i) => {
    const opt = document.createElement("option");
    opt.value = String(i);
    opt.textContent = g.name;
    els.select.appendChild(opt);
  });
}

function buildTiles() {
  els.tileMap.textContent = "";
  GOVERNORATES.forEach((g, i) => {
    const cat = CATEGORIES[govCategory(i, state.pattern)];
    const key = govCategory(i, state.pattern);
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "tile tile--" + key + (i === state.govIndex ? " is-selected" : "");
    btn.style.gridColumn = String(g.col);
    btn.style.gridRow = String(g.row);
    btn.setAttribute("aria-pressed", String(i === state.govIndex));
    btn.setAttribute("aria-label", g.name + " — " + cat.label + " (" + DEMO + ")");
    const name = document.createElement("span");
    name.className = "tile__name";
    name.textContent = g.name;
    const catEl = document.createElement("span");
    catEl.className = "tile__cat";
    const sym = document.createElement("span");
    sym.textContent = cat.symbol;
    const word = document.createElement("span");
    word.className = "tile__cat-word";
    word.textContent = " " + cat.label.replace(" توضيحي", "");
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
  GOVERNORATES.forEach((g, i) => {
    if (q && !g.name.includes(q)) return;
    visible += 1;
    const key = govCategory(i, state.pattern);
    const cat = CATEGORIES[key];
    const li = document.createElement("li");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "gov-item" + (i === state.govIndex ? " is-selected" : "");
    btn.setAttribute("aria-pressed", String(i === state.govIndex));
    const name = document.createElement("span");
    name.className = "gov-item__name";
    const dot = document.createElement("span");
    dot.className = "gov-item__dot dot--" + key;
    dot.setAttribute("aria-hidden", "true");
    name.append(dot, document.createTextNode(g.name));
    const catEl = document.createElement("span");
    catEl.className = "gov-item__cat";
    catEl.textContent = cat.label + " · تجريبي";
    btn.append(name, catEl);
    btn.addEventListener("click", () => selectGov(i, true));
    li.appendChild(btn);
    els.list.appendChild(li);
  });
  els.listEmpty.hidden = visible !== 0;
}

function drawChart(gov, series, gap) {
  const W = 720, H = 320, padR = 118, padL = 28, padT = 30, padB = 42;
  const iw = W - padR - padL, ih = H - padT - padB;
  /* اتجاه القراءة العربية: النقطة الأولى يمينًا، والتقدم نحو اليسار */
  const x = (i) => padR + iw - (i / (series.length - 1)) * iw;
  const y = (v) => padT + (1 - v) * ih;
  const NS = "http://www.w3.org/2000/svg";
  const mk = (tag, attrs, text) => {
    const el = document.createElementNS(NS, tag);
    for (const [k, val] of Object.entries(attrs)) el.setAttribute(k, val);
    if (text) el.textContent = text;
    return el;
  };

  els.chart.textContent = "";
  els.chart.setAttribute("role", "group");
  els.chart.setAttribute("aria-label",
    "منحنى توضيحي لمحافظة " + gov.name + " بلا قيم رقمية، وفيه فجوة توضيحية غير موصولة. " + DEMO + ".");

  /* شبكة ومسميات وصفية بلا أرقام */
  [[0.83, "مرتفع توضيحي"], [0.17, "منخفض توضيحي"]].forEach(([v, label]) => {
    els.chart.appendChild(mk("line", { x1: padR, x2: W - padL, y1: y(v), y2: y(v), "class": "chart-grid" }));
    els.chart.appendChild(mk("text", {
      x: padR / 2, y: y(v) + 5, "text-anchor": "middle", "class": "chart-axis-label"
    }, label));
  });
  /* الخط المرجعي التوضيحي */
  els.chart.appendChild(mk("line", {
    x1: padR, x2: W - padL, y1: y(BASELINE), y2: y(BASELINE), "class": "chart-baseline"
  }));
  els.chart.appendChild(mk("text", {
    x: padR / 2, y: y(BASELINE) + 5, "text-anchor": "middle", "class": "chart-axis-label"
  }, "خط مرجعي توضيحي"));

  /* علامة مائية تجريبية داخل الرسم نفسه */
  els.chart.appendChild(mk("text", {
    x: padR + iw / 2, y: padT + ih / 2 + 40, "text-anchor": "middle",
    "class": "chart-watermark", transform: `rotate(-8 ${padR + iw / 2} ${padT + ih / 2 + 40})`
  }, "تجريبي — ليست قياسات"));

  /* الخط مقطوعًا عند الفجوة: لا وصلة عبرها */
  const segments = [];
  let current = [];
  series.forEach((v, i) => {
    if (i === gap) {
      if (current.length) segments.push(current);
      current = [];
    } else {
      current.push([x(i), y(v)]);
    }
  });
  if (current.length) segments.push(current);
  segments.forEach((pts) => {
    if (pts.length < 2) return;
    const d = pts.map((p, i) => (i === 0 ? "M" : "L") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join(" ");
    els.chart.appendChild(mk("path", { d, "class": "chart-line" }));
  });

  const bindTip = (el, desc, cx, cy) => {
    const show = () => {
      els.tooltip.textContent = desc;
      els.tooltip.hidden = false;
      els.tooltip.style.left = (cx / W * 100) + "%";
      els.tooltip.style.top = (cy / H * 100) + "%";
    };
    const hide = () => { els.tooltip.hidden = true; };
    el.addEventListener("mouseenter", show);
    el.addEventListener("mouseleave", hide);
    el.addEventListener("focus", show);
    el.addEventListener("blur", hide);
    el.addEventListener("click", show);
  };

  series.forEach((v, i) => {
    const cx = x(i);
    if (i === gap) {
      const desc = "نقطة " + POINT_LABELS[i] + ": فجوة توضيحية — لا قيمة ولا وصلة عبرها. " + DEMO;
      const rect = mk("rect", {
        x: (cx - 11).toFixed(1), y: (y(BASELINE) - 11).toFixed(1), width: 22, height: 22, rx: 4,
        "class": "chart-gap-marker", tabindex: "0", role: "button", "aria-label": desc
      });
      bindTip(rect, desc, cx, y(BASELINE));
      els.chart.appendChild(rect);
      els.chart.appendChild(mk("text", {
        x: cx, y: y(BASELINE) - 20, "text-anchor": "middle", "class": "chart-gap-label"
      }, "فجوة"));
    } else {
      const desc = "نقطة " + POINT_LABELS[i] + ": " + levelLabel(v) + " — " + DEMO;
      const c = mk("circle", {
        cx: cx.toFixed(1), cy: y(v).toFixed(1), r: 8,
        "class": "chart-point chart-point--" + (v >= BASELINE ? "up" : "down"),
        tabindex: "0", role: "button", "aria-label": desc
      });
      bindTip(c, desc, cx, y(v));
      els.chart.appendChild(c);
    }
    els.chart.appendChild(mk("text", {
      x: cx, y: H - 14, "text-anchor": "middle", "class": "chart-axis-label"
    }, POINT_LABELS[i]));
  });

  /* بديل نصي مقروء */
  els.tableBody.textContent = "";
  series.forEach((v, i) => {
    const tr = document.createElement("tr");
    const td1 = document.createElement("td");
    td1.textContent = POINT_LABELS[i] + " (موضع تصميم، ليس شهرًا)";
    const td2 = document.createElement("td");
    td2.textContent = i === gap
      ? "فجوة توضيحية — لا قيمة"
      : levelLabel(v) + " — تجريبي";
    tr.append(td1, td2);
    els.tableBody.appendChild(tr);
  });
}

function render(announce) {
  const gov = GOVERNORATES[state.govIndex];
  const series = pseudoSeries(state.govIndex, state.pattern);
  const gap = gapIndex(state.govIndex, state.pattern);
  const key = govCategory(state.govIndex, state.pattern);
  const cat = CATEGORIES[key];
  const trend = trendOf(series, gap);

  els.select.value = String(state.govIndex);
  els.detailTitle.textContent = gov.name;
  els.detailRegion.textContent = "المنطقة: " + gov.region;
  els.detailVerdict.textContent = "";
  const verdictSpan = document.createElement("span");
  verdictSpan.className = "v-" + key;
  verdictSpan.textContent = "«" + gov.name + "» " + cat.verdict + " في " + PATTERNS[state.pattern] + ".";
  els.detailVerdict.appendChild(verdictSpan);
  els.detailText.textContent =
    "هذا تعيين تصميمي لاختبار الواجهة: بدّل النمط التوضيحي وستتغيّر الفئة، " +
    "فلا يصف المحافظة ولا يرتّبها مقابل غيرها ولا يعني شيئًا عن كهربائها أو سكانها. " + DEMO + ".";
  els.factCategory.textContent = cat.symbol + " " + cat.label;
  els.factTrend.textContent = trend;
  els.chartTitle.textContent = "منحنى توضيحي — " + gov.name;
  els.chartPattern.textContent = PATTERNS[state.pattern] + " — تجريبي، ليست قياسات";
  els.tooltip.hidden = true;

  buildTiles();
  buildList();
  drawChart(gov, series, gap);

  if (announce) {
    els.live.textContent =
      "اخترت محافظة " + gov.name + ". الفئة المعروضة " + cat.label + ". " + DEMO + ".";
  }
}

function selectGov(index, announce) {
  state.govIndex = (index + GOVERNORATES.length) % GOVERNORATES.length;
  render(announce);
}

/* أدوات التحكم */
els.select.addEventListener("change", () => selectGov(Number(els.select.value), true));
els.search.addEventListener("input", () => { state.query = els.search.value; buildList(); });
els.toggleLabels.addEventListener("change", () => {
  els.tileMap.classList.toggle("hide-labels", !els.toggleLabels.checked);
});
$("btn-prev").addEventListener("click", () => selectGov(state.govIndex - 1, true));
$("btn-next").addEventListener("click", () => selectGov(state.govIndex + 1, true));

document.querySelectorAll(".seg-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    state.pattern = btn.dataset.pattern;
    document.querySelectorAll(".seg-btn").forEach((b) => {
      const active = b === btn;
      b.classList.toggle("is-active", active);
      b.setAttribute("aria-pressed", String(active));
    });
    render(true);
  });
});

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
    /* في RTL: السهم الأيسر يتقدم للتبويب التالي بصريًا */
    if (e.key === "ArrowLeft") next = tabs[(i + 1) % tabs.length];
    else if (e.key === "ArrowRight") next = tabs[(i - 1 + tabs.length) % tabs.length];
    else if (e.key === "Home") next = tabs[0];
    else if (e.key === "End") next = tabs[tabs.length - 1];
    if (next) { e.preventDefault(); activateTab(next, true); }
  });
});

buildSelect();
render(false);
