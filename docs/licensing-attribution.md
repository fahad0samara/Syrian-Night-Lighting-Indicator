# الترخيص والنسبة — مؤشر الإضاءة الليلية في سوريا

> **الحالة:** وثيقة عمل داخلية لاختيار التراخيص ونصوص النسبة قبل أي نشر.
> **تاريخ التحقق من المصادر:** 2026-12-23.
> **تنبيه:** هذه ليست استشارة قانونية. عند التنزيل الفعلي يجب حفظ نسخة/لقطة من صفحة الترخيص وبيانات الملف المستخدم، لأن الإصدار والملف المحدد هما المرجع، لا اسم المصدر وحده.

## 1) القرار المقترح باختصار

| العنصر | الاختيار المقترح | الترخيص/الوضع | الالتزام الأساسي |
|---|---|---|---|
| الإضاءة الليلية الأساسية | NASA Black Marble **VNP46A3** و/أو **VJ146A3**، الإصدار 2.0 | بيانات NASA Earthdata/LAADS DAAC: مشاركة مفتوحة «without restriction»؛ منتجات LAADS «not copyrighted» وبلا قيود على الاستخدام اللاحق أو إعادة التوزيع | النسبة والاقتباس مطلوبان عمليًا/مهنيًا: LAADS تطلب acknowledgment + citation عند نشر البيانات أو نتائج مشتقة |
| تحقق/مقارنة اختيارية | EOG **VIIRS Nighttime Lights (VNL)** | **CC BY 4.0** للمنتجات المشمولة في وثيقة EOG، ومنها VNL | نسبة صريحة بصيغة EOG، بيان التعديلات، واقتباس ورقة مناسبة؛ شعار EOG للرسوم كبيرة الحجم |
| حدود المحافظات | **OCHA COD-AB عبر HDX**: ‏*Syrian Arab Republic - Subnational Administrative Boundaries* | **CC BY 3.0 IGO** بحسب سجل مجموعة البيانات المتداول/المفهرس؛ يجب تأكيد الحقل على صفحة HDX والملف المنزّل | نسبة OCHA FISS/HDX، رابط الترخيص، بيان التبسيط/التعديل، وعدم الإيحاء بتأييد الأمم المتحدة |
| بديل حدود | geoBoundaries لملف سوريا المحدد | ترخيص كل ملف/بلد على حدة؛ ملفات سوريا الإنسانية منسوبة عادة إلى UNCS/UNOCHA وبترخيص **CC BY 3.0 IGO**، بينما تصف geoBoundaries قاعدة بياناتها عمومًا بأنها CC BY 4.0 | لا تعتمد الوصف العام وحده؛ انسخ `boundaryLicense` و`boundarySource` من سجل الملف، وانسب geoBoundaries وRunfola et al. (2020) والمصدر الأصلي |
| مواقع شعلة الغاز (مستخدم فعلاً لحجب الشعلة) | **OGIM** (EDF/MethaneSAT) — مستخلص سوريا المجمّد في `data/reference/flares_syria.geojson` | **CC BY 4.0** | نسبة EDF/MethaneSAT في كل مخرج يمسّه الحجب، مع بيان أن القناع اتحاد ثابت مشتق من المواقع |
| حرق الغاز، إن أُضيف لاحقًا | World Bank/GGFR **Global Gas Flaring Database** | قاعدة البيانات في كتالوج البنك الدولي: **CC BY 4.0** | نسبة GGFR/World Bank وNOAA وColorado School of Mines بحسب الصياغة أدناه، وبيان التعديلات. لا تخلط ترخيص قاعدة البيانات مع حقوق نصوص/تقارير GGFR |
| كود المشروع | كودنا الأصلي فقط | **MIT** مقترح | إبقاء إشعار حقوق النشر والترخيص في النسخ |
| مجمّعاتنا ووثائقنا وخرائطنا الأصلية | جداول محافظات/شهر، مؤشرات، رسوم، نصوص منهجية من إنشائنا | **CC BY 4.0** بقرار صاحب المشروع، **لمساهمتنا فقط** (انظر `LICENSE-DATA.md`) | نسبة المشروع + نسبة كل مصدر أصلي ما تزال واجبة؛ لا ندّعي ملكية البيانات الخام أو الحدود الأصلية |

### قاعدة المشروع الذهبية

> **نرخّص ما صنعناه، ولا نعيد ترخيص ما لم نصنعه.**  
> الكود MIT، والمجمّعات/الوثائق المشتقة CC BY 4.0 في حدود حقوقنا فيها، أما NASA وEOG وOCHA/geoBoundaries وGGFR فتبقى كلٌّ منها تحت شروط مصدرها، ويجب أن تسافر نسبتها مع أي إعادة نشر.

بهذا نتجنب خطأين شائعين:

1. وضع شعار `CC BY 4.0` على المستودع كله وكأن ملفات NASA/OCHA/EOG الخام أصبحت ملكنا.
2. حذف نسبة المصدر بحجة أن بيانات NASA «بلا قيود»؛ غياب القيد القانوني لا يلغي واجب النسبة العلمية الذي تطلبه LAADS.

---

## 2) NASA Black Marble: ‏VNP46A3 وVJ146A3

### 2.1 ما الذي تقوله المصادر الرسمية؟

- صفحة NASA Earthdata لمنتج **VNP46A3 v2** تقول إن مجموعة البيانات «openly shared, without restriction, in accordance with the EOSDIS Data Use and Citation Guidance»، وتعطي اقتباسًا جاهزًا مع DOI: ‏`10.5067/VIIRS/VNP46A3.002`.
- منتج **VJ146A3 v2** هو النظير الشهري من NOAA-20/JPSS1، يبدأ من 2018-01-01، وDOI الخاص به: ‏`10.5067/VIIRS/VJ146A3.002`.
- وثيقة **LAADS DAAC Data Use Guidelines and Copyright** تقول إن جميع منتجات LAADS:
  - تُقدَّم دون مقابل مالي؛
  - «have no restrictions on subsequent use or redistribution»؛
  - «are not copyrighted»؛
  - ومع ذلك تطلب LAADS عند نشر بيانات NASA أو نتائج مشتقة منها إدراج **acknowledgment and citation**.

**استنتاج عملي:** يجوز استخدام المنتجين، واشتقاق مجمّعات وخرائط، وإعادة توزيع الخام أو المشتق، بما في ذلك على موقع عام أو GitHub، مع النسبة والاقتباس وبيان أن الحسابات والتفسيرات لنا وليست منتج NASA. لا نسمّي البيانات في واجهتنا «CC0» ما لم تظهر هذه التسمية صراحة في سجل الملف/المجموعة التي نستخدمها؛ الصياغة الرسمية الآمنة هي: **NASA Earthdata/LAADS DAAC — openly shared without restriction; citation requested**.

> حساب NASA Earthdata Login شرط وصول تقني لبعض التنزيلات، وليس ترخيصًا إضافيًا ولا إذن نشر خاصًا. لا تُنشر بيانات اعتماد الحساب ولا تُضمَّن في المستودع.

### 2.2 الاقتباسات الرسمية

استخدم اقتباس المنتج الذي دخل الحساب فعلًا. إن دخل المنتجان معًا — مثلًا VNP46A3 للسلسلة الطويلة وVJ146A3 للتحقق بعد 2018 — اذكر الاثنين، ولا تكتفِ بعبارة «NASA Black Marble».

#### VNP46A3 v2

> NASA VIIRS Land Science Investigator-led Processing System. (2025). *VIIRS/NPP Lunar BRDF-Adjusted Nighttime Lights Monthly L3 Global 15 arc second Linear Lat Lon Grid* [Dataset]. NASA Level 1 and Atmosphere Archive and Distribution System Distributed Active Archive Center. https://doi.org/10.5067/VIIRS/VNP46A3.002. Date Accessed: YYYY-MM-DD.

#### VJ146A3 v2

> NASA VIIRS Land Science Investigator-led Processing System. (2025). *VIIRS/JPSS1 Lunar BRDF-Adjusted Nighttime Lights Monthly L3 Global 15 arc second Linear Lat Lon Grid* [Dataset]. NASA Level 1 and Atmosphere Archive and Distribution System Distributed Active Archive Center. https://doi.org/10.5067/VIIRS/VJ146A3.002. Date Accessed: YYYY-MM-DD.

> **تحقق 2026-12-23:** DOI وصياغة اقتباس VJ146A3 v2 أعلاه مؤكدان من صفحة المنتج الأولية لدى LAADS DAAC (https://ladsweb.modaps.eosdis.nasa.gov/missions-and-measurements/products/VJ146A3 — حقلا DOI وCitation فيها). إذا استُخدم الإصدار 1.0 فDOI والاقتباس مختلفان ولا يجوز استعمال DOI الإصدار 2.0.

#### مراجع منهجية يُستحسن اقتباسها في صفحة المنهجية/الورقة

- Román, M. O., et al. (2018). NASA's Black Marble nighttime lights product suite. *Remote Sensing of Environment*, 210, 113–143. https://doi.org/10.1016/j.rse.2018.03.017
- Wang, Z., Shrestha, R. M., Román, M. O., & Kalb, V. L. (2022). NASA’s Black Marble Multiangle Nighttime Lights Temporal Composites. *IEEE Geoscience and Remote Sensing Letters*, 19. https://doi.org/10.1109/LGRS.2022.3176616

### 2.3 حدود لا يغطيها إذن البيانات

- لا تستخدم شعار NASA أو Black Marble بما يوحي بشراكة أو تأييد أو اعتماد رسمي للمؤشر.
- صور/صور فوتوغرافية من موقع LAADS قد تكون لها حقوق واعتمادات مختلفة عن منتجات البيانات؛ وثيقة LAADS نفسها تنبّه إلى مراجعة حقوق كل صورة. لا نأخذ صورًا توضيحية من الموقع دون فحص اعتمادها الخاص.
- «بلا قيود» لا تعني أن NASA تتحمل مسؤولية دقة تجميعنا على مستوى المحافظة أو تفسيرنا الاقتصادي/الاجتماعي؛ يجب فصل مسؤولية المصدر عن مسؤولية المشروع في النص.

---

## 3) ‏EOG VIIRS Nighttime Lights ‏(VNL)

### 3.1 الترخيص والشروط

وثيقة EOG الرسمية **EOG Products - Data Access and Licensing** تقول إن Earth Observation Group في Payne Institute for Public Policy, Colorado School of Mines تتيح كثيرًا من مجموعاتها تحت **Creative Commons Attribution 4.0 International (CC BY 4.0)**، وتذكر صراحة **VIIRS nighttime lights (VNL)** ضمن المشمولة. وتسمح الوثيقة بالنسخ والتعديل والتوزيع بأي صيغة ولأي غرض، بما فيه التجاري، بشرط النسبة المناسبة وبيان التغييرات.

لكن انتبه إلى كلمة **many**: ليست كل منتجات EOG تحت CC BY 4.0؛ بعضها تحت تراخيص أخرى، وبعض مجموعات VIIRS Nightfire/Boat Detection مشمولة جزئيًا فقط. لذلك:

- يصلح VNL المشمول بالوثيقة للاستخدام وإعادة النشر مع النسبة.
- لا يمتد هذا الحكم تلقائيًا إلى أي ملف EOG آخر، خصوصًا VNF الخام أو منتجات مدفوعة/مقيدة، دون فحص صفحة المنتج والملف.
- سجّل اسم المنتج وإصداره بدقة، مثل `VNL V2.1` أو `VNL V2.2` و`average_masked` إن استُخدم، وتاريخ التنزيل.

### 3.2 صيغة الإشعار التي تطلبها EOG

لأي منتج مشتق، بما فيه الرسوم والتمثيلات المصورة، تطلب وثيقة EOG إشعارًا على صورة:

> This product was made utilizing VIIRS Nighttime Lights (VNL) data produced by the Earth Observation Group, Payne Institute for Public Policy, Colorado School of Mines.

وإذا ضاق المكان في صورة صغيرة، تسمح الوثيقة بسطر الاعتماد المختصر:

> Source: EOG, Colorado School of Mines.

كما تقول الوثيقة إن الرسوم كبيرة الحجم المصنوعة من بيانات EOG يجب أن تحمل شعار Earth Observation Group، والشعارات متاحة من صفحة EOG الرسمية للشعارات. عمليًا:

- **خريطة/رسم كبير قابل للتنزيل أو الطباعة:** الإشعار الكامل + شعار EOG إن كان الرسم فعلًا من بيانات EOG.
- **بطاقة ويب صغيرة/صورة مصغرة:** ‏`Source: EOG, Colorado School of Mines.` مع رابط إلى صفحة «المصادر والتراخيص» التي تحمل الإشعار الكامل.
- لا تضع شعار EOG على خرائط NASA فقط؛ ذلك يوحي بمصدر غير مستخدم.

### 3.3 اقتباس EOG المناسب

للتقارير والمنشورات تطلب EOG اقتباس ورقة أو أكثر من قائمتها. للسلسلة السنوية VNL، الاقتباس الأنسب عادة:

> Elvidge, C. D., Zhizhin, M., Ghosh, T., Hsu, F.-C., & Taneja, J. (2021). Annual time series of global VIIRS nighttime lights derived from monthly averages: 2012 to 2019. *Remote Sensing*, 13(5), 922. https://doi.org/10.3390/rs13050922

وللمنتج الشهري/المنهج العام يمكن إضافة:

> Elvidge, C. D., Baugh, K., Zhizhin, M., Hsu, F. C., & Ghosh, T. (2017). VIIRS night-time lights. *International Journal of Remote Sensing*, 38, 5860–5879.

---

## 4) حدود المحافظات المفتوحة

### 4.1 الخيار الموصى به: OCHA COD-AB عبر HDX

المجموعة المقصودة هي:

> OCHA Field Information Services Section (FISS). *Syrian Arab Republic - Subnational Administrative Boundaries*. Humanitarian Data Exchange (HDX). https://data.humdata.org/dataset/cod-ab-syr

السجلات المفهرسة لهذه المجموعة تصفها بأنها حدود COD-AB للمستويات ADM0–ADM3، وفيها ADM1 بعدد 14 محافظة، وأن ترخيصها **Creative Commons Attribution for Intergovernmental Organisations (CC BY-IGO)**، أي CC BY 3.0 IGO. هذا يسمح بالنسخ والتكييف وإعادة التوزيع مع النسبة وبيان التغييرات، دون إيحاء بتأييد OCHA أو الأمم المتحدة.

**شرط إجرائي قبل الاعتماد النهائي:** افتح صفحة HDX وقت التنزيل واحفظ في سجل المصادر:

- عنوان المجموعة والجهة المساهمة كما يظهران؛
- رقم إصدار COD-AB وتاريخ الصلاحية/المراجعة؛
- اسم ملف ADM1 المنزّل وصيغته؛
- حقل الترخيص حرفيًا ورابطه؛
- تاريخ التنزيل وبصمة الملف إن أمكن.

لا تثبّت رقم إصدار في الموقع من هذه الوثيقة؛ الإصدارات تتحدث، والنسبة الصحيحة هي لإصدار الملف المستخدم فعلًا.

### 4.2 geoBoundaries بديلًا أو وسيطًا

geoBoundaries قاعدة حدود مفتوحة الترخيص توثّق مصدر وترخيص كل حد. لكن هنا فخ مهم:

- تصف geoBoundaries قاعدة بياناتها إجمالًا بأنها مورد **CC BY 4.0** وأن شرط الاستخدام هو الإقرار/النسبة.
- مع ذلك، ملف سوريا نفسه مصدره الأصلي UNCS/UNOCHA، وسجلات ملفات سوريا الإنسانية تذكر **CC BY 3.0 IGO** بوصفه ترخيص الحد الأصلي.

لذلك إن أخذنا الملف من geoBoundaries، فالنسبة الآمنة ثلاثية:

1. المصدر الأصلي كما في سجل الملف، مثل United Nations Cartographic Section (UNCS) and United Nations Office for the Coordination of Humanitarian Affairs (UNOCHA), OCHA ROSC؛
2. ترخيص الملف المحدد كما يعيده سجل geoBoundaries؛
3. geoBoundaries نفسها واقتباس Runfola et al. (2020).

> Runfola, D., et al. (2020). geoBoundaries: A global database of political administrative boundaries. *PLoS ONE*, 15(4), e0231866. https://doi.org/10.1371/journal.pone.0231866

وعلى الويب تطلب geoBoundaries وضع اسمها مع رابط إلى موقعها في مكان بارز على الصفحة التي تستخدم الحدود. لا تستبدل ترخيص الملف الأصلي بعبارة عامة «geoBoundaries CC BY 4.0» إذا كان سجل سوريا يقول CC BY 3.0 IGO.

### 4.3 خيارات حدود أخرى وقيودها

| المصدر | الوضع | الحكم للمشروع |
|---|---|---|
| **Natural Earth** | كل بياناته النقطية والمتجهة في **الملك العام**؛ لا إذن ولا نسبة لازمة، والنسبة اختيارية بصيغة «Made with Natural Earth.» | ممتاز لخريطة سياق/حدود دولة مبسطة. لكن هندسته معمّمة لخرائط صغيرة/متوسطة المقياس؛ لا يُفضَّل وحده أساسًا لتجميع محافظات دقيق إن توفر COD-AB |
| **OpenStreetMap** | البيانات تحت **ODbL**: نسبة + مشاركة بالمثل لقواعد البيانات المشتقة عند توزيعها علنًا | ممكن، لكنه يضيف التزام ODbL إلى أي قاعدة حدود مشتقة نوزعها. تجنّبه في النسخة الأولى ما لم نحتج هندسة OSM تحديدًا، حتى لا تختلط التزامات المشاركة بالمثل مع ترخيص مجمّعاتنا |
| **GADM** | مجاني للاستخدام الأكاديمي وغير التجاري؛ **إعادة التوزيع أو الاستخدام التجاري غير مسموحين دون إذن مسبق** | **لا تستخدمه** في موقع/مستودع يعيد نشر الهندسة أو ملفات مشتقة قابلة للتنزيل، رغم شيوعه. كونه «مجاني التنزيل» لا يجعله مفتوح الترخيص |

### 4.4 تنبيه حدود سياسي/منهجي

الحدود الإدارية أداة تجميع إحصائي، لا موقف من المشروع بشأن السيادة أو السيطرة أو الوضع القانوني لأي منطقة. أضف في صفحة المنهجية:

> تُستخدم الحدود الإدارية المنشورة من المصدر المذكور لغرض التجميع الإحصائي فقط. لا يعني عرضها أو تسمياتها تبنّي المشروع لأي موقف بشأن الوضع القانوني أو السياسي لأي منطقة، وقد لا تعكس تغيّرات إدارية لاحقة لتاريخ إصدار المصدر.

ولا تحذف هذا التنبيه عند إعادة نشر الخرائط منفصلة عن الموقع؛ ضعه في صفحة المصادر واربطه من تذييل الخريطة.

---

## 5) ‏GGFR وحرق الغاز — فقط إن أُضيفت طبقة حرق

### 5.1 هل نحتاجه؟

ليس لازمًا لمؤشر إضاءة ليلية عام. يصبح ذا صلة فقط إذا أردنا:

- تفسير بقع شديدة السطوع قرب حقول النفط/الغاز؛
- إنشاء طبقة منفصلة «حرق غاز»؛
- أو اختبار حساسية يستبعد/يعلّم مواقع الحرق حتى لا تُقرأ كإضاءة سكنية.

إن لم نستخدمه، لا نذكره في نسبة الموقع؛ النسبة للمصادر المستخدمة فعلًا فقط.

### 5.2 ترخيص قاعدة البيانات مقابل حقوق التقارير

صفحة **Global Gas Flaring Database** في كتالوج بيانات البنك الدولي تقول:

- التقديرات السنوية ينتجها **Global Gas Flaring Reduction Partnership (GGFR)** الذي يديره البنك الدولي، بالشراكة مع NOAA وColorado School of Mines؛
- التصنيف: Public؛
- **License: Creative Commons Attribution 4.0**.

إذن يجوز استخدام أرقام/ملفات قاعدة البيانات المشمولة وتكييفها وإعادة نشرها مع النسبة وبيان التغييرات.

لكن تقارير **Global Gas Flaring Tracker** نفسها تحمل حقوق نشر للبنك الدولي وتسمح بإعادة الإنتاج لأغراض غير تجارية مع نسبة كاملة. لذلك:

- **أرقام قاعدة البيانات CC BY 4.0:** قابلة لإعادة النشر بحسب ترخيص الكتالوج.
- **نصوص التقرير ورسومه وصوره:** لا تنسخها بافتراض أنها CC BY 4.0؛ أعد رسم الرقم بنفسك وانسب البيانات، أو اطلب/تحقق من إذن خاص.
- **بيانات Cedigaz** المستخدمة في معايرة تقديرات GGFR على مستوى البلد ليست بياناتنا ولا يمنحنا ترخيص GGFR حق إعادة نشر مدخلات Cedigaz الخام؛ ننشر فقط مخرجات GGFR المشمولة أو مجمّعاتنا منها.

### 5.3 صيغة نسبة GGFR

> Gas-flaring estimates: World Bank Global Gas Flaring Reduction Partnership (GGFR), *Global Gas Flaring Database*, licensed under CC BY 4.0. GGFR estimates are produced in partnership with NOAA and the Colorado School of Mines. Accessed YYYY-MM-DD. Aggregated/modified by the Syrian Night Lighting Indicator; the World Bank and GGFR do not endorse this product.

إن استُخدمت طبقة حرق من EOG Nightfire بدل قاعدة GGFR، فلا تستخدم نسبة GGFR؛ ارجع إلى ترخيص منتج VNF المحدد، لأن وثيقة EOG تشمل «select subsets» فقط من VNF تحت CC BY 4.0.

---

## 6) ما يجوز إعادة نشره؟

| المادة | NASA VNP46A3/VJ146A3 | EOG VNL | حدود OCHA COD-AB / geoBoundaries سوريا | GGFR Database |
|---|---|---|---|---|
| **مجمّعات محافظة/شهر أو سنة** | نعم، مع اقتباس NASA وبيان طريقة التجميع | نعم، CC BY 4.0 مع إشعار EOG وبيان التعديل | نعم؛ انسب الحدود إذا كانت الهندسة/الأسماء/الرموز جزءًا من الجدول أو الخريطة | نعم، CC BY 4.0 مع النسبة وبيان التعديل |
| **خرائط ورسوم من صنعنا** | نعم، مع نسبة NASA في التذييل أو صفحة مرتبطة بوضوح | نعم، مع إشعار EOG؛ شعار EOG للرسوم الكبيرة، والسطر المختصر للصور الصغيرة | نعم، مع نسبة مصدر الحدود وترخيصه وبيان التبسيط إن وجد | نعم لأرقام قاعدة البيانات؛ لا تنسخ رسوم تقرير GGFR نفسها |
| **قصاصة راستر لسوريا / بلاطات / GeoTIFF مشتق** | نعم من جهة ترخيص NASA، مع النسبة وبيان القص/إعادة الإسقاط/الترشيح | نعم تحت CC BY 4.0 مع النسبة وبيان التغييرات | لا ينطبق | لا ينطبق غالبًا |
| **الملفات الخام كما نُزّلت** | يجوز قانونًا بحسب LAADS «no restrictions on redistribution»، لكن لا يُنصح باستضافة نسخة خام ضخمة في GitHub؛ اربط بالمصدر وانشر مجمّعاتنا وقصاصات صغيرة موثقة عند الحاجة | يجوز تحت CC BY 4.0 مع النسبة، لكن الأفضل الربط بالمصدر وعدم ادعاء أن النسخة منتجنا | يجوز تحت CC BY 3.0 IGO مع النسبة؛ إن بسّطنا الهندسة فانشرها بوصفها نسخة معدّلة واذكر التبسيط | يجوز لملفات قاعدة البيانات CC BY 4.0 مع النسبة؛ لا تعِد نشر مدخلات طرف ثالث غير مشمولة |
| **إعادة الترخيص باسم المشروع** | لا ندّعي ملكية الخام ولا نمنع غيرنا من حق منحه المصدر | تبقى CC BY 4.0 واسم EOG ملازمًا | تبقى تحت ترخيص المصدر الأصلي؛ مساهمتنا في التبسيط/التنسيق فقط يمكن ترخيصها منا | تبقى CC BY 4.0 واسم GGFR/World Bank ملازمًا |
| **استخدام تجاري مستقبلي** | لا قيد في وثيقة LAADS المذكورة | مسموح CC BY 4.0 | مسموح ضمن CC BY 3.0 IGO مع النسبة وعدم الإيحاء بالتأييد | مسموح لقاعدة البيانات CC BY 4.0؛ نصوص التقارير غير التجارية حكمها مختلف |

### قواعد نشر عملية للمستودع والموقع

1. **انشر المجمّعات أولًا:** CSV/JSON على مستوى المحافظة والشهر، مع قاموس بيانات وسجل مصادر. هذا هو منتج المشروع الحقيقي.
2. **لا ترفع أرشيفًا خامًا ضخمًا** لمجرد أن الترخيص يسمح؛ الحجم وحدود GitHub وإعادة التوزيع غير الضرورية أسباب عملية كافية للربط بالمصدر الأصلي.
3. إن نشرت قصاصة راستر أو هندسة مبسطة، ضع بجانبها ملف `NOTICE` أو حقل نسبة في البيانات الوصفية، لا في README وحده.
4. كل تنزيل يجب أن يحمل: المصدر، الإصدار، تاريخ الوصول، الترخيص، ووصف التعديلات. النسبة التي تنفصل عن الملف عند تنزيله نسبة ناقصة.
5. لا تضع علامة `© Syrian Night Lighting Indicator` على خريطة توحي بأن كل طبقاتها ملكنا؛ الصياغة الصحيحة: «حساب وتصميم: المشروع؛ البيانات: المصادر المذكورة».

---

## 7) الترخيص المقترح للمشروع

### 7.1 الكود: MIT

يُقترح ترخيص كود المشروع الأصلي تحت **MIT License** لأنه:

- بسيط ومتوافق مع إعادة الاستخدام البحثي والتجاري؛
- لا يفرض مشاركة بالمثل على من يبني على الكود؛
- يفصل بوضوح بين حقوق الكود وحقوق البيانات.

يوضع نص MIT في `LICENSE` مع سنة وحامل حقوق يقررهما Fahad قبل النشر، مثل:

```text
Copyright (c) YYYY Fahad Samara
```

> لا يُكتب الاسم/السنة نهائيًا في ملف الترخيص إلا بقرار صاحب المشروع؛ هذه الوثيقة تقترح الصيغة ولا تنشئ الترخيص بنفسها.

### 7.2 البيانات المشتقة والوثائق: CC BY 4.0 لمساهمتنا فقط

يُقترح أن تكون المجمّعات والمؤشرات والوثائق والرسوم التي ينشئها المشروع تحت **Creative Commons Attribution 4.0 International (CC BY 4.0)**، مع بند نطاق صريح:

> يغطي CC BY 4.0 حقوق المشروع في اختياره وتنسيقه وحساباته ومجمّعاته ونصوصه ورسومه الأصلية فقط. لا يمنح هذا الترخيص أي حق إضافي في البيانات أو الحدود الأصلية، ولا يلغي شروط NASA أو EOG أو OCHA/geoBoundaries أو GGFR. عند إعادة استخدام أي مخرج، يجب نسبة المشروع والمصادر الأصلية معًا وبيان التغييرات.

هذا مهم خصوصًا إذا احتوى ملف واحد على:

- قيمة مجمّعة من NASA؛
- اسم/رمز محافظة من OCHA؛
- وهندسة مبسطة من COD-AB.

عندها لا يكفي أن يقول المستخدم «CC BY 4.0 من المشروع»؛ يجب أن ينسب OCHA أيضًا لأن الهندسة/الأسماء ما تزال خاضعة لترخيصها.

### 7.3 ملفات الترخيص المقترحة في المستودع

| الملف | المحتوى |
|---|---|
| `LICENSE` | نص MIT للكود فقط، مع سطر نطاق في أعلاه أو في README يوضح أنه لا يشمل البيانات |
| `LICENSE-DATA.md` | CC BY 4.0 لمجمّعات/وثائق المشروع + بند عدم ادعاء ملكية الخام + قائمة المصادر الأصلية وتراخيصها |
| `NOTICE.md` أو `ATTRIBUTION.md` | نصوص النسبة الكاملة الجاهزة أدناه، محدثة بالإصدارات وتواريخ الوصول |
| `data/manifest.json` أو `docs/data-sources.md` | سجل لكل ملف مدخل: المصدر، المنتج، الإصدار، DOI/الرابط، الترخيص، تاريخ التنزيل، التعديلات، وبصمة الملف عند الإمكان |

> لا تضع ملف `LICENSE` واحدًا غامضًا يغطي «المشروع كله». الفصل بين الكود والبيانات المشتقة والبيانات الأصلية هو جوهر الامتثال هنا.

---

### 7.4 قرار صاحب المشروع (طُبّق)

بقرار Fahad (2026-12-23): **كود المشروع تحت MIT License** وحامل
الحقوق Fahad Samara (النص في `LICENSE`)، و**المجمّعات/الوثائق
المشتقة تحت CC BY 4.0** في حدود حقوق المشروع فيها (النص وبند النطاق
في `LICENSE-DATA.md`)، مع بقاء إسناد NASA Black Marble (مع DOI)
وOGIM وOCHA واجباً حيث دخلت الحساب. لا يمنح أيٌّ من الترخيصين حقاً
إضافياً في البيانات الأصلية. الخيارات التي كانت موثقة قبل القرار:

1. **الكود:** (أ) MIT كما في §7.1 (ومثل مشروع المطار)؛ (ب) Apache-2.0؛
   (ج) بلا ترخيص مفتوح (كل الحقوق محفوظة) مع التصريح بذلك بدل الفراغ.
2. **المجمّعات/الوثائق:** (أ) CC BY 4.0 لمساهمة المشروع فقط كما في §7.2
   (ومثل مشروع المطار)؛ (ب) CC0 لمساهمتنا؛ (ج) بلا ترخيص مفتوح.
   في كل حال إسناد NASA/OCHA/OGIM يبقى واجباً.
3. **حامل الحقوق والسنة** حرفياً، وهل يظهر شريك/اسم المشروع كحامل مشارك.

### 7.5 الإسناد في المخرجات (منفَّذ في الكود)

يضمّن `src/pipeline.py` إسناد NASA في كل مخرج يولّده: حقل `attribution`
(acknowledgment + citation + DOI للمنتج المستخدم فعلاً) في ملفات
المجمّعات الشهرية وprovenance و`latest.json` و`cities.json`، ونص
الإسناد مدمجاً في `governorates.geojson`، وعمودي
`source_doi`/`source_citation` في `series.csv` — حتى يسافر الإسناد مع
البيانات عند انفصالها عن الموقع (§6.4).

## 8) نصوص جاهزة للنسخ

استبدل الحقول بين الأقواس المعقوفة قبل النشر، واحذف أي مصدر لم يدخل الحساب فعلًا.

### 8.1 تذييل موقع قصير — عربي، NASA + حدود OCHA ‏(الافتراضي)

```text
البيانات: NASA Black Marble VNP46A3/VJ146A3 عبر NASA Earthdata/LAADS DAAC؛ حدود المحافظات: OCHA COD-AB عبر HDX (CC BY 3.0 IGO). التجميع والحساب والتصميم: مؤشر الإضاءة الليلية في سوريا. لا يعني ذكر المصادر تأييدها لهذا المؤشر.
```

إن استُخدم منتج NASA واحد فقط، احذف الآخر من السطر.

### 8.2 تذييل موقع قصير — English, NASA + OCHA boundaries

```text
Data: NASA Black Marble VNP46A3/VJ146A3 via NASA Earthdata/LAADS DAAC; governorate boundaries: OCHA COD-AB via HDX (CC BY 3.0 IGO). Aggregation, calculations and design: Syrian Night Lighting Indicator. Source acknowledgement does not imply endorsement.
```

### 8.3 سطر خريطة/رسم صغير

```text
المصدر: NASA Black Marble [VNP46A3/VJ146A3]؛ الحدود: OCHA COD-AB/HDX. حساب المشروع.
```

```text
Source: NASA Black Marble [VNP46A3/VJ146A3]; boundaries: OCHA COD-AB/HDX. Project calculation.
```

إذا كان الرسم مبنيًا على EOG VNL بدل NASA أو إضافة إليه:

```text
Source: EOG, Colorado School of Mines. Boundaries: OCHA COD-AB/HDX. Project calculation.
```

وللرسم الكبير من EOG استخدم الإشعار الكامل في 8.6، لا السطر المختصر وحده.

### 8.4 صفحة «المصادر والتراخيص» — عربي كامل

```markdown
## المصادر والتراخيص

يعتمد هذا المؤشر على بيانات إضاءة ليلية شهرية من منتج NASA Black Marble
[VNP46A3 و/أو VJ146A3، الإصدار 2.0]، التي حُصل عليها من NASA Level 1 and
Atmosphere Archive and Distribution System Distributed Active Archive Center
(LAADS DAAC) عبر NASA Earthdata. بيانات LAADS DAAC متاحة للمشاركة المفتوحة
دون قيود على الاستخدام اللاحق أو إعادة التوزيع، مع طلب النسبة والاقتباس.
القصّ على سوريا، والترشيح، والتجميع على مستوى المحافظة، وحساب المؤشرات،
والتفسيرات المعروضة هنا من عمل المشروع وليست منتجًا من NASA، ولا تعني
نسبة المصدر أن NASA تؤيد هذا المؤشر أو نتائجه.

حدود المحافظات من مجموعة OCHA Field Information Services Section (FISS)،
*Syrian Arab Republic - Subnational Administrative Boundaries* (COD-AB)،
عبر Humanitarian Data Exchange (HDX)، والمرخصة بموجب Creative Commons
Attribution 3.0 Intergovernmental Organisations (CC BY 3.0 IGO).
[بُسّطت الهندسة/عُدّلت الأسماء أو الرموز لغرض العرض والتجميع؛ اذكر التعديل الفعلي.]
تُستخدم الحدود للتجميع الإحصائي فقط، ولا يعني عرضها تبنّي المشروع لأي موقف
بشأن الوضع القانوني أو السياسي لأي منطقة.

كود المشروع مرخص بموجب MIT. المجمّعات والوثائق والرسوم الأصلية للمشروع
مرخصة بموجب CC BY 4.0 في حدود حقوق المشروع فيها فقط؛ أما البيانات والحدود
الأصلية فتبقى تحت شروط مصادرها، ويجب نسبتها عند أي إعادة استخدام.
```

### 8.5 README — English, ready to paste

```markdown
## Data sources, attribution and licensing

Nighttime-light inputs are from NASA Black Marble
[VNP46A3 and/or VJ146A3, version 2.0], obtained from the NASA Level 1 and
Atmosphere Archive and Distribution System Distributed Active Archive Center
(LAADS DAAC) via NASA Earthdata. LAADS DAAC data are openly shared without
restriction on subsequent use or redistribution; acknowledgement and citation
are requested. Clipping to Syria, filtering, governorate-level aggregation,
indicator calculations and interpretation are by this project and are not NASA
products. Acknowledgement does not imply NASA endorsement.

Governorate boundaries are from OCHA Field Information Services Section (FISS),
*Syrian Arab Republic - Subnational Administrative Boundaries* (COD-AB), via the
Humanitarian Data Exchange (HDX), licensed under the Creative Commons
Attribution 3.0 Intergovernmental Organisations licence (CC BY 3.0 IGO).
[Geometry was simplified / names or codes were adapted for display and
aggregation — describe the actual change.] Boundaries are used for statistical
aggregation only; their display does not imply a position on the legal or
political status of any area.

Project code is licensed under the MIT License. Original project aggregates,
documentation and graphics are licensed under CC BY 4.0 only to the extent of
the project's rights in them. Upstream data and boundaries remain under their
source terms and must be attributed on reuse; this project does not claim
ownership of the raw upstream data.
```

### 8.6 إضافة EOG VNL — عند الاستخدام فقط

أضف إلى صفحة المصادر وREADME، وضع الإشعار الكامل على الرسوم/الخرائط الكبيرة:

```markdown
This product was made utilizing VIIRS Nighttime Lights (VNL) data produced by
the Earth Observation Group, Payne Institute for Public Policy, Colorado School
of Mines. EOG VNL data are licensed under the Creative Commons Attribution 4.0
International licence (CC BY 4.0). [Describe modifications: clipping,
filtering, aggregation to governorate level, resampling, etc.] EOG does not
endorse this product.
```

نسخة عربية للشرح، مع إبقاء إشعار EOG الإنجليزي كما هو على الرسم:

```markdown
استُخدمت بيانات VIIRS Nighttime Lights (VNL) من Earth Observation Group (EOG)،
Payne Institute for Public Policy, Colorado School of Mines، المرخصة بموجب
CC BY 4.0. [اذكر التعديلات: القص، الترشيح، التجميع على مستوى المحافظة...]
ولا يعني ذلك تأييد EOG لهذا المؤشر.
```

### 8.7 إضافة GGFR — عند استخدام طبقة حرق الغاز فقط

```markdown
Gas-flaring estimates are from the World Bank Global Gas Flaring Reduction
Partnership (GGFR), *Global Gas Flaring Database*, licensed under CC BY 4.0.
GGFR estimates are produced in partnership with NOAA and the Colorado School of
Mines. Accessed [YYYY-MM-DD]. [Describe aggregation/modification.] The World
Bank and GGFR do not endorse this product.
```

```markdown
تقديرات حرق الغاز من قاعدة بيانات Global Gas Flaring Database التابعة لشراكة
GGFR في البنك الدولي، والمرخصة بموجب CC BY 4.0، وتُنتج تقديرات GGFR
بالشراكة مع NOAA وColorado School of Mines. تاريخ الوصول: [YYYY-MM-DD].
[اذكر التجميع/التعديل.] ولا يعني ذلك تأييد البنك الدولي أو GGFR لهذا المؤشر.
```

### 8.8 بديل الحدود geoBoundaries — عند الاستخدام فقط

```markdown
Governorate boundaries: [original source exactly as recorded for the Syria file,
e.g. United Nations Cartographic Section (UNCS) and United Nations Office for
the Coordination of Humanitarian Affairs (UNOCHA), OCHA ROSC], via
[geoBoundaries](https://www.geoboundaries.org), licensed under
[licence exactly as recorded for the Syria file, e.g. CC BY 3.0 IGO].
[Describe simplification or other changes.] See Runfola et al. (2020),
https://doi.org/10.1371/journal.pone.0231866.
```

لا تنشر هذه الصيغة بالأقواس؛ املأ المصدر والترخيص من سجل ملف سوريا المنزّل حرفيًا.

### 8.9 بيانات وصفية لملف تنزيل CSV/JSON

ضع في ملف مرافق `*.metadata.json` أو في رأس قاموس البيانات:

```json
{
  "dataset": "Syria governorate monthly nighttime-light aggregates",
  "producer": "Syrian Night Lighting Indicator",
  "licence_of_project_contribution": "CC BY 4.0",
  "upstream_sources": [
    {
      "name": "NASA Black Marble VNP46A3/VJ146A3 v2",
      "provider": "NASA Earthdata / LAADS DAAC",
      "doi": ["10.5067/VIIRS/VNP46A3.002", "10.5067/VIIRS/VJ146A3.002"],
      "terms": "Openly shared without restriction; acknowledgement and citation requested",
      "accessed": "YYYY-MM-DD",
      "modifications": "Clipped to Syria; filtered; aggregated by governorate"
    },
    {
      "name": "Syrian Arab Republic - Subnational Administrative Boundaries (COD-AB)",
      "provider": "OCHA FISS via HDX",
      "licence": "CC BY 3.0 IGO",
      "accessed": "YYYY-MM-DD",
      "modifications": "ADM1 boundaries used for aggregation; geometry simplified for display"
    }
  ],
  "attribution_required": "Attribute the Syrian Night Lighting Indicator and all upstream sources listed here; indicate changes. Upstream raw data are not owned or relicensed by the project."
}
```

احذف DOI أي منتج لم يُستخدم، وأضف EOG/GGFR فقط إن دخلا الملف فعلًا.

### 8.10 اقتباس المشروع نفسه عند إعادة استخدام مجمّعاته

```text
Syrian Night Lighting Indicator. *Syria governorate monthly nighttime-light
aggregates* [Dataset], version [x.y.z], accessed [YYYY-MM-DD]. Licensed under
CC BY 4.0 for the project's original contribution. Upstream sources: NASA
Black Marble [VNP46A3/VJ146A3] via NASA Earthdata/LAADS DAAC; governorate
boundaries from OCHA COD-AB via HDX (CC BY 3.0 IGO). Changes from upstream
data: [clipping/filtering/aggregation as documented].
```

---

## 9) قائمة تحقق قبل أي نشر

- [ ] كل مصدر مذكور في الموقع دخل الحساب فعلًا، وكل مصدر دخل الحساب مذكور.
- [ ] سُجّل لكل مدخل: المنتج، الإصدار، DOI/الرابط، الترخيص حرفيًا، تاريخ التنزيل، واسم الملف.
- [ ] اقتباس NASA منسوخ من صفحة المنتج/الإصدار المستخدم، لا من منتج مشابه.
- [ ] إن استُخدم EOG VNL: الإشعار الكامل على الرسوم الكبيرة، والسطر المختصر فقط حيث يضيق المكان، وبيان التعديلات واقتباس ورقة VNL.
- [ ] إن استُخدمت حدود OCHA/geoBoundaries: الترخيص من سجل الملف المحدد، وبيان التبسيط، وتنبيه أن الحدود للتجميع الإحصائي فقط.
- [ ] لم يُستخدم GADM في أي هندسة منشورة أو قابلة للتنزيل.
- [ ] إن دخلت هندسة OSM: رُوجع التزام ODbL والمشاركة بالمثل قبل النشر، ولم تُخلط بلا قرار صريح.
- [ ] إن أُضيف GGFR: النسبة لقاعدة البيانات CC BY 4.0، ولم تُنسخ نصوص/رسوم تقارير GGFR أو مدخلات Cedigaz.
- [ ] `LICENSE` للكود MIT فقط، و`LICENSE-DATA.md` يوضح أن CC BY 4.0 لمساهمة المشروع فقط.
- [ ] لا شعار أو صياغة توحي بتأييد NASA أو EOG أو OCHA أو البنك الدولي.
- [ ] كل ملف تنزيل يحمل نسبة وبيانات وصفية ترافقه بعد انفصاله عن الموقع.
- [ ] قرر Fahad حامل حقوق الكود وسنة الترخيص قبل إنشاء ملفات الترخيص النهائية.

---

## 10) سجل مصادر مقترح لكل عملية تنزيل

```yaml
- source_id: nasa-vnp46a3-v2
  title: "VIIRS/NPP Lunar BRDF-Adjusted Nighttime Lights Monthly L3 Global 15 arc second Linear Lat Lon Grid"
  provider: "NASA Earthdata / LAADS DAAC"
  product: "VNP46A3"
  version: "2.0"
  doi: "10.5067/VIIRS/VNP46A3.002"
  licence_or_terms: "Openly shared without restriction; acknowledgement and citation requested"
  accessed: "YYYY-MM-DD"
  files: []
  modifications: "Clipped to Syria; filtered; aggregated by governorate"
  attribution_text: "NASA VIIRS Land Science Investigator-led Processing System (2025), via NASA Earthdata/LAADS DAAC"
```

كرر البنية نفسها لـVJ146A3 وEOG VNL وحدود COD-AB وGGFR عند استخدامها، مع حقل `licence_url` وحقل `sha256` للملف المنزّل إن أمكن.

---

## 11) روابط المصادر الرسمية

### NASA Black Marble وLAADS

- NASA Earthdata — VNP46A3 v2: https://earthdata.nasa.gov/data/catalog/laads-vnp46a3-2
- NASA Earthdata — VJ146A3 v2: https://www.earthdata.nasa.gov/data/catalog/laads-vj146a3-2
- LAADS DAAC — VNP46A3: https://ladsweb.modaps.eosdis.nasa.gov/missions-and-measurements/products/VNP46A3
- LAADS DAAC — VJ146A3: https://ladsweb.modaps.eosdis.nasa.gov/missions-and-measurements/products/VJ146A3
- LAADS DAAC Data Use Guidelines and Copyright: https://modaps.modaps.eosdis.nasa.gov/services/faq/LAADS_Data-Use_Citation_Policies.pdf

### EOG VNL

- EOG Products - Data Access and Licensing: https://eogdata.mines.edu/files/EOG_products_CC_License.pdf
- شعارات EOG: https://eogdata.mines.edu/products/logo
- CC BY 4.0: https://creativecommons.org/licenses/by/4.0/

### الحدود

- HDX — Syrian Arab Republic - Subnational Administrative Boundaries: https://data.humdata.org/dataset/cod-ab-syr
- CC BY 3.0 IGO: http://creativecommons.org/licenses/by/3.0/igo/legalcode
- geoBoundaries — تنزيلات البلدان: https://www.geoboundaries.org/countryDownloads.html
- Runfola et al. (2020), geoBoundaries: https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0231866
- Natural Earth — Terms of Use: https://www.naturalearthdata.com/about/terms-of-use/
- GADM — License: https://gadm.org/license.html

### GGFR

- World Bank Data Catalog — Global Gas Flaring Database: https://datacatalog.worldbank.org/search/dataset/0037743/global-gas-flaring-database
