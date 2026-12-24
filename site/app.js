/* مؤشر الإضاءة الليلية — سوريا | غير منشور بعد
   كل الأرقام والنصوص الوصفية (حجب الشعلة، حالة الرقم الوطني، أهلية العنوان
   الرئيسي، إسناد NASA) تُقرأ من data/latest.json عند فتح الصفحة؛ لا قيم
   مولّدة ولا بديلة، ولا نص ثابت يدّعي حالة قد تتغير بين إصدار وآخر.
   القيمة المحجوبة (null) تُعرض محجوبة بسببها، لا صفرًا ولا فراغًا.
   حالة "ok" تعني اجتياز بوابة التغطية فقط، لا أهلية العنوان الرئيسي أو النشر. */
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
  ok:               { label: "تغطية كافية", symbol: "●",
                      verdict: "اجتازت بوابة التغطية في هذه الفترة — وهذا وحده لا يعني أهلية العنوان الرئيسي أو النشر" },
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
  factFlare: $("fact-flare"), factFlareShares: $("fact-flare-shares"), factPeriod: $("fact-period"), factHeadline: $("fact-headline"),
  tableBody: $("data-table-body"), tableCaption: $("table-caption"),
  live: $("live-region"), toggleLabels: $("toggle-labels"), loadError: $("load-error")
};

/* عزل bidi: كل مقطع لاتيني/رقمي داخل نص عربي يُغلَّف بعازل اتجاه
   (LRI/PDI) حتى لا تنقلب النسبة المئوية أو التاريخ أو الوحدة أو رمز المنتج. */
const iso = (s) => "\u2066" + s + "\u2069";
const UNIT_TOTAL = "nW·cm⁻²·sr⁻¹·km²";
const UNIT_MEAN = "nW·cm⁻²·sr⁻¹";
/* تقريب التغطية: خانات إضافية قرب الطرفين حتى لا تُعرض تغطية ناقصة 100%
   ولا تغطية موجبة صغيرة 0.0%. */
const pct = (v) => {
  if (typeof v !== "number" || !isFinite(v)) return "غير متاحة في ملف البيانات";
  const x = v * 100;
  let digits = 1;
  if ((x >= 99.95 && x < 100) || (x > 0 && x <= 0.05)) digits = 3;
  else if ((x >= 99.5 && x < 100) || (x > 0 && x < 0.5)) digits = 2;
  return iso(x.toFixed(digits) + "%");
};
const num = (v, digits) => (typeof v === "number" && isFinite(v))
  ? iso(v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits }))
  : null;
const withUnit = (formatted, unit) => formatted === null ? null : formatted + " " + iso(unit);
const MONTHS_AR = ["كانون الثاني","شباط","آذار","نيسان","أيار","حزيران",
  "تموز","آب","أيلول","تشرين الأول","تشرين الثاني","كانون الأول"];
const periodText = (d) => {
  const m = /^(\d{4})-(\d{2})$/.exec(d.period || "");
  if (!m) return d.period ? iso(d.period) : "غير مذكورة في ملف البيانات";
  return MONTHS_AR[Number(m[2]) - 1] + " " + iso(m[1]) + " (" + iso(d.period) + ")";
};
const generatedText = (d) => {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(d.generated_at || "");
  if (!m) return d.generated_at ? iso(d.generated_at) : "غير مذكور";
  return iso(String(Number(m[3]))) + " " + MONTHS_AR[Number(m[2]) - 1] + " " + iso(m[1]);
};
const withheld = (status) => status === "missing_coverage"
  ? "محجوب لنقص التغطية — ليس صفرًا" : "محجوب في ملف البيانات — ليس صفرًا";
const radiusText = (r) => (typeof r === "number" && isFinite(r))
  ? " (نصف قطر الحجب " + iso(String(r)) + " كم حول مواقع الشعلة، والبكسلات المحجوبة مستبعدة من البسط والمقام لا مصفّرة)" : "";
const flareText = (masked, radius) => masked === true
  ? "محجوبة في هذا الإصدار" + radiusText(radius)
  : "غير محجوبة بعد — قد تتضمن الأرقام إضاءة حقول النفط والغاز";

/* أهلية العنوان الرئيسي بوابة مستقلة عن حالة التغطية (ok)، وتُقرأ من rows. */
const BLOCKER_LABELS = {
  reference_lit_coverage_not_evaluated: "تغطية المرجع المضيء غير مقيّمة بعد",
  flare_mask_not_applied: "حجب شعلة الغاز غير مطبّق"
};
const rowOf = (level, gov) => (state.data.rows || []).find((r) =>
  r.level === level && (level === "national" ||
    (gov && (r.iso3166_2 === gov.iso3166_2 || r.name_ar === gov.name_ar)))) || null;
const headlineText = (row) => {
  if (!row || typeof row.headline_eligible !== "boolean")
    return "غير مذكورة في ملف البيانات";
  if (row.headline_eligible) return "مؤهّل للعنوان الرئيسي في ملف البيانات";
  const blockers = (row.headline_blockers || []).map((b) => BLOCKER_LABELS[b] || iso(b));
  return "مجمّع مؤقت غير عنواني: غير مؤهّل بعد للعنوان الرئيسي" +
    (blockers.length ? " — السبب: " + blockers.join("؛ ") : " — بلا سبب مذكور في الملف");
};

/* تسمية الرقم نفسه: ما دام headline_eligible=false فهو «مجمّع مؤقت غير
   عنواني» في عنوان الرقم، لا في سطر جانبي فقط، والسبب بجانبه. */
const provisionalSuffix = (row) => (!row || typeof row.headline_eligible !== "boolean")
  ? " (أهلية العنوان غير مذكورة في الملف)"
  : row.headline_eligible ? "" : " — مجمّع مؤقت غير عنواني";
const maskedSharesText = (o) => {
  if (!o || typeof o.flare_masked_area_share !== "number") return "غير مذكور في ملف البيانات";
  return pct(o.flare_masked_area_share) + " من المساحة الإجمالية و" +
    pct(o.flare_masked_sol_share) + " من مجموع الإضاءة المرصودة قبل الحجب " +
    "استُبعدت كشعلة غاز (من البسط والمقام معًا، لا مصفّرة)";
};

/* إسناد NASA: من حقل attribution في ملف البيانات إن وُجد، وإلا اقتباس
   المنتج المعروف فعلًا؛ منتج مجهول لا يُخترع له DOI. */
const NASA_CITATIONS = {
  VJ146A3: { doi: "10.5067/VIIRS/VJ146A3.002",
    citation: "NASA VIIRS Land Science Investigator-led Processing System. (2025). " +
      "VIIRS/JPSS1 Lunar BRDF-Adjusted Nighttime Lights Monthly L3 Global 15 arc second " +
      "Linear Lat Lon Grid [Dataset]. NASA Level 1 and Atmosphere Archive and Distribution " +
      "System Distributed Active Archive Center. https://doi.org/10.5067/VIIRS/VJ146A3.002" },
  VNP46A3: { doi: "10.5067/VIIRS/VNP46A3.002",
    citation: "NASA VIIRS Land Science Investigator-led Processing System. (2025). " +
      "VIIRS/NPP Lunar BRDF-Adjusted Nighttime Lights Monthly L3 Global 15 arc second " +
      "Linear Lat Lon Grid [Dataset]. NASA Level 1 and Atmosphere Archive and Distribution " +
      "System Distributed Active Archive Center. https://doi.org/10.5067/VIIRS/VNP46A3.002" }
};
function renderAttribution() {
  const d = state.data;
  const attr = (d.attribution && typeof d.attribution === "object") ? d.attribution : null;
  const known = NASA_CITATIONS[d.product] || null;
  const citation = (attr && attr.citation) || (known && known.citation) || null;
  $("nasa-attribution-ar").textContent =
    "إسناد NASA: يعتمد هذا المؤشر على بيانات إضاءة ليلية شهرية من منتج " +
    iso("NASA Black Marble " + (d.product || "")) + " الإصدار " + iso((attr && attr.version) || "2.0") +
    "، حُصل عليها من " + iso("NASA Level 1 and Atmosphere Archive and Distribution System " +
    "Distributed Active Archive Center (LAADS DAAC)") + " عبر " + iso("NASA Earthdata") +
    ". تُستخدم بيانات " + iso("LAADS DAAC") + " وفق شروط " + iso("NASA/LAADS") +
    " مع الإقرار والاقتباس. التجميع على مستوى المحافظة " +
    "والحسابات والتفسيرات هنا من عمل المشروع وليست منتجًا من NASA، ولا تعني نسبة " +
    "المصدر أن NASA تؤيد هذا المؤشر أو نتائجه." +
    (citation ? "" : " اقتباس هذا المنتج غير مذكور في ملف البيانات، فلا يُخترع له معرّف.");
  const citeEl = $("nasa-citation");
  citeEl.textContent = citation || "";
  citeEl.hidden = !citation;
  const ogim = d.flare_masked === true && d.flare_mask && d.flare_mask.reference &&
    d.flare_mask.reference.source && d.flare_mask.reference.source.attribution;
  $("other-attribution").textContent =
    "حدود المحافظات المستخدمة في التجميع: " + iso("OCHA COD-AB") + " عبر " + iso("HDX") +
    " (" + iso("CC BY-IGO") + ")." +
    (ogim ? " مرجع مواقع شعلة الغاز: " + iso(ogim) : "");
}

function renderNational() {
  const d = state.data, n = d.national || {};
  const govs = d.governorates || [];
  const counts = { ok: 0, low_quality: 0, missing_coverage: 0 };
  govs.forEach((g) => { if (g.status in counts) counts[g.status] += 1; });
  const masked = d.flare_masked === true;
  const radius = d.flare_mask && d.flare_mask.radius_km;
  const nationalRow = rowOf("national", null);
  const headline = headlineText(nationalRow);
  const nationalTotal = num(n.index_total, 0);

  $("badge-period").textContent = "الفترة: " + periodText(d);
  $("badge-coverage").textContent = "التغطية الوطنية: " + pct(n.coverage_share) +
    (masked ? " (من المساحة المتبقية بعد استبعاد قناع الشعلة، لا من مساحة سوريا كاملة؛ " +
      "المستبعد كشعلة " + pct(n.flare_masked_sol_share) + " من مجموع الإضاءة المرصودة قبل الحجب)" : "");
  $("badge-flare").textContent = "شعلة الغاز: " + (masked ? "محجوبة" : "غير محجوبة بعد");
  $("badge-flare").classList.toggle("badge--demo", !masked);
  $("badge-generated").textContent = "توليد البيانات: " + generatedText(d);
  $("strip-text").textContent =
    "الأرقام أدناه مجمّعات شهرية حقيقية للفترة " + periodText(d) +
    " تُقرأ من ملف البيانات؛ شعلة الغاز " + (masked ? "محجوبة في هذا الإصدار" : "غير محجوبة بعد") +
    "، والتغطية الوطنية " + pct(n.coverage_share) +
    (masked ? " من المساحة المتبقية بعد استبعاد قناع الشعلة (المقام بعد الحجب)" : "") +
    "، والرقم الوطني " + headline + ". لا تُستشهد بها كإصدار نهائي.";
  $("lede-text").textContent =
    "مجمّعات شهرية للإضاءة الليلية المرصودة من القمر الصناعي على مستوى المحافظة " +
    "للفترة " + periodText(d) + "، تُقرأ مباشرة من ملف البيانات. حيث لا تكفي التغطية " +
    "تُحجب القيمة ولا تُعرض صفرًا، وشعلة الغاز " +
    (masked ? "محجوبة في هذا الإصدار" + radiusText(radius) : "غير محجوبة في هذا الإصدار") +
    " — والحالتان ترافقان كل رقم.";

  $("national-index-label").innerHTML =
    "المؤشر الكلي الوطني" + provisionalSuffix(nationalRow) +
    ' <bdi class="unit" dir="ltr">' + UNIT_TOTAL + "</bdi>";
  $("national-index").textContent = nationalTotal !== null
    ? (nationalRow && nationalRow.headline_eligible === false
        ? "مؤقت (غير عنواني): " : "") + withUnit(nationalTotal, UNIT_TOTAL)
    : withheld(n.status) + "؛ الحالة في ملف البيانات: " + statusOf(n.status).label;
  const nationalRowData = nationalRow || {};
  $("national-mean").textContent = num(n.index_mean, 3) !== null
    ? withUnit(num(n.index_mean, 3), UNIT_MEAN) +
      " — مقامه المساحة الصالحة بعد حجب الشعلة" +
      (typeof nationalRowData.valid_area_km2 === "number"
        ? " (" + Math.round(nationalRowData.valid_area_km2).toLocaleString("en-US") + " كم² من " +
          Math.round(nationalRowData.total_area_post_mask_km2 || 0).toLocaleString("en-US") +
          " كم² بعد الحجب، لا مساحة سوريا كاملة)" : "")
    : withheld(n.status);
  const sens = (d.flare_mask && d.flare_mask.sensitivity) || [];
  const sensSols = sens.map((s) => s.national && s.national.sol)
    .filter((v) => typeof v === "number");
  $("national-sensitivity").textContent = sensSols.length
    ? "المؤشر الكلي الوطني بين " +
      Math.round(Math.min(...sensSols)).toLocaleString("en-US") + " و" +
      Math.round(Math.max(...sensSols)).toLocaleString("en-US") +
      " بحسب نصف قطر حجب الشعلة (" +
      sens.map((s) => s.radius_km + " كم: " +
        Math.round(s.national.sol).toLocaleString("en-US")).join("، ") +
      ") — هذا مدى عدم يقين الحجب، والرقم المعروض عند " +
      (radius != null ? radius + " كم" : "نصف القطر الأساسي")
    : "غير مذكور في ملف البيانات";
  $("national-coverage").textContent = pct(n.coverage_share) + (masked
    ? " من المساحة المتبقية بعد استبعاد حجب الشعلة رُصدت ببكسلات صالحة (المقام بعد الحجب، لا مساحة سوريا كاملة)"
    : " من المساحة رُصدت ببكسلات صالحة");
  $("national-masked-shares").textContent = masked ? maskedSharesText(n)
    : "لا استبعاد — شعلة الغاز غير محجوبة في هذا الإصدار";
  $("national-flare").textContent = flareText(d.flare_masked, radius);
  $("national-counts").textContent =
    iso(String(counts.ok)) + " تغطية كافية · " + iso(String(counts.low_quality)) +
    " جودة منخفضة · " + iso(String(counts.missing_coverage)) +
    " محجوبة لنقص التغطية (من " + iso(String(govs.length)) + ")";
  $("national-headline").textContent = headline;
  $("national-product").textContent = [d.product, d.layer].filter(Boolean).join(" / ") || "غير مذكور";
  $("national-note").textContent =
    "الفترة " + periodText(d) + " · التغطية الوطنية " + pct(n.coverage_share) +
    (masked ? " (المقام بعد استبعاد قناع الشعلة)" : "") +
    (nationalTotal !== null
      ? " · الرقم الوطني معروض بمؤشره الكلي، وهو " + headline + "."
      : "، لذلك الرقم الوطني محجوب — ليس صفرًا.");
  els.listTag.textContent = "الفترة " + periodText(d);
  $("table-note").textContent =
    "القيمة المحجوبة تظهر محجوبة بسببها، لا فراغًا ولا صفرًا. شعلة الغاز " +
    (masked ? "محجوبة في كل الصفوف في هذا الإصدار" + radiusText(radius) + "."
            : "غير محجوبة في كل الصفوف في هذا الإصدار.");
  els.tableCaption.textContent =
    "مجمّعات الفترة " + periodText(d) + " كما وردت في ملف البيانات؛ المحجوب ليس صفرًا، و" +
    (masked ? "شعلة الغاز محجوبة." : "شعلة الغاز غير محجوبة بعد.") +
    " الوحدات في عناوين الأعمدة." +
    (nationalRow && nationalRow.headline_eligible === false
      ? " الأرقام مجمّعات مؤقتة غير عنوانية: " + headline + "." : "");

  /* نصوص وصفية ديناميكية: لا ادعاء ثابت عن حالة قد تتغير بين إصدار وآخر */
  $("step-coverage").textContent =
    "قبل أي رقم: كم من المساحة رُصد فعلًا؟ التغطية الوطنية في الفترة " + periodText(d) +
    " هي " + pct(n.coverage_share) + "، والرقم الوطني " +
    (nationalTotal !== null ? "معروض لكنه " + headline + "."
                            : "محجوب لنقص التغطية، وحجبه ليس صفرًا.");
  $("step-flare").textContent = masked
    ? "شعلة الغاز محجوبة في هذا الإصدار" + radiusText(radius) +
      "؛ مع ذلك تبقى مصادر ضوء أخرى (حرائق مثلًا) قادرة على رفع السطوع دون تحسّن في كهرباء الناس."
    : "شعلة الغاز غير محجوبة بعد، فقد ترفع أرقام محافظات النفط والغاز دون أي تحسّن في كهرباء الناس.";
  $("method-source").textContent =
    "المصدر المستخدم فعلًا: مركّب شهري للإضاءة الليلية من " + iso("NASA Black Marble") +
    " بحساس التصوير الليلي؛ المنتج " + iso(d.product || "غير مذكور") + " والطبقة " +
    iso(d.layer || "غير مذكورة") + " وتاريخ التوليد " +
    generatedText(d) + " كما وردت في ملف البيانات.";
  $("method-flare").textContent = masked
    ? "شعلة الغاز محجوبة في هذا الإصدار" + radiusText(radius) +
      "؛ الحجب وحالته معروضان بجانب كل رقم لا هنا فقط، ولا يعني الحجب أن كل ضوء متبقٍّ كهرباء منزلية."
    : "شعلة الغاز غير محجوبة بعد: في هذا الإصدار لم يُطبَّق حجب الشعلة، ولذلك قد تتضمن " +
      "الأرقام إضاءة حقول النفط والغاز؛ التحذير معروض بجانب كل رقم لا هنا فقط.";
  $("limits-flare").textContent =
    "مصادر ضوء مضلّلة: شعلة الغاز — " +
    (masked ? "المحجوبة في هذا الإصدار" + radiusText(radius) : "غير المحجوبة في هذا الإصدار") +
    " — والحرائق قد ترفع السطوع دون أي تحسّن في إمداد الناس بالكهرباء.";
  $("gate-flare").textContent = masked
    ? "حجب شعلة الغاز مطبّق في بيانات الفترة المعروضة" + radiusText(radius) +
      "؛ يبقى فصلها مؤشرًا مستقلًا ومراجعة حساسية النتائج لنصف قطر الحجب قبل النشر."
    : "حجب شعلة الغاز وفصلها مؤشرًا مستقلًا، أو إبقاء تحذير «غير محجوبة» بجانب كل رقم منشور.";
  $("gate-coverage").textContent =
    "التغطية الوطنية في الفترة المعروضة " + pct(n.coverage_share) +
    "؛ الرقم الوطني يبقى محجوبًا ما دامت التغطية دون البوابة، وأهلية العنوان الرئيسي " +
    "بوابة مستقلة عن حالة التغطية — وهو حاليًا " + headline + ".";
  $("footer-status").textContent =
    "غير منشور — بانتظار قرار صاحب المشروع. مؤشر الإضاءة الليلية في سوريا؛ أرقام الفترة " +
    periodText(d) + " مجمّعات شهرية حقيقية من ملف البيانات، وشعلة الغاز " +
    (masked ? "محجوبة في هذا الإصدار" : "غير محجوبة بعد") +
    "، والقيم ناقصة التغطية محجوبة وليست صفرًا، والرقم الوطني " + headline + ".";
  renderAttribution();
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
    const row = rowOf("governorate", g) || {};
    const cells = [
      g.name_ar,
      statusOf(g.status).label,
      pct(g.coverage_share),
      (g.headline_eligible === false ? "مؤقت: " : "") +
        (withUnit(num(g.index_total, 0), UNIT_TOTAL) ?? withheld(g.status)),
      withUnit(num(g.index_mean, 3), UNIT_MEAN) ?? withheld(g.status),
      typeof g.share_of_national_sol === "number"
        ? pct(g.share_of_national_sol) : "غير مذكورة",
      typeof row.median_radiance_valid === "number"
        ? withUnit(num(row.median_radiance_valid, 3), UNIT_MEAN) : "غير مذكور",
      typeof row.p95_radiance_valid === "number"
        ? withUnit(num(row.p95_radiance_valid, 3), UNIT_MEAN) : "غير مذكور"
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
    "تغطيتها " + pct(g.coverage_share) + " في فترة " + periodText(state.data) +
    "، وشعلة الغاز " + (g.flare_masked === true
      ? "محجوبة في هذا الإصدار" + radiusText(g.flare_mask_radius_km) + "."
      : "غير محجوبة بعد، فقد يتضمن رقمها إضاءة حقول النفط والغاز.") +
    " رقمها " + headlineText(rowOf("governorate", g)) +
    ". فترة واحدة لا تصنع اتجاه ازدياد أو خفوت.";
  els.factStatus.textContent = st.symbol + " " + st.label;
  els.factCoverage.textContent = pct(g.coverage_share) +
    (g.flare_masked === true ? " (من المساحة المتبقية بعد استبعاد قناع الشعلة)" : "");
  els.factTotal.textContent = (g.headline_eligible === false ? "مؤقت (غير عنواني): " : "") +
    (withUnit(num(g.index_total, 0), UNIT_TOTAL) ?? withheld(g.status));
  els.factMean.textContent = (withUnit(num(g.index_mean, 3), UNIT_MEAN) ?? withheld(g.status)) +
    " — مقامه المساحة الصالحة بعد حجب الشعلة، لا مساحة المحافظة كاملة";
  const grow = rowOf("governorate", g) || {};
  $("fact-share-median-p95").textContent =
    (typeof g.share_of_national_sol === "number" ? pct(g.share_of_national_sol) + " من الوطني" : "الحصة غير مذكورة") +
    " · الوسيط " + (typeof grow.median_radiance_valid === "number" ? num(grow.median_radiance_valid, 3) : "غير مذكور") +
    " · المئوي 95 " + (typeof grow.p95_radiance_valid === "number" ? num(grow.p95_radiance_valid, 3) : "غير مذكور") +
    " (بوحدة متوسط الإشعاع؛ المتوسط وحده يخفي التباين)";
  $("fact-index-total-label").innerHTML =
    "مؤشر الإضاءة الكلي" + provisionalSuffix(rowOf("governorate", g)) +
    ' <bdi class="unit" dir="ltr">' + UNIT_TOTAL + "</bdi>";
  els.factFlare.textContent = flareText(g.flare_masked, g.flare_mask_radius_km);
  els.factFlareShares.textContent = g.flare_masked === true ? maskedSharesText(g)
    : "لا استبعاد — شعلة الغاز غير محجوبة في هذا الإصدار";
  els.factHeadline.textContent = headlineText(rowOf("governorate", g));
  els.factPeriod.textContent = periodText(state.data);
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
