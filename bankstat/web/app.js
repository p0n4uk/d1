"use strict";
const $ = (id) => document.getElementById(id);
const state = { file: null, format: null, headers: [], sampleRows: [], previewUrl: null, pdfImageUrl: null, pdfWidth: 0, pdfHeight: 0, pdfPageCount: 0, pdfMode: "area", pdfDrag: null, templates: [], versions: [], jobId: null, job: null, jobResult: null, jobOffset: 0, pageSize: 100, jobPageRequestId: 0, sourceLines: null, sourceLine: 1, sourceShowAll: false, sourcePdfPage: 1, sourcePdfPageCount: 0, regions: {}, firstBox: null, rules: [], formDirty: false, activeTab: "workspace" };
const REGION_LABELS = {opening_balance:"Начальный остаток", closing_balance:"Конечный остаток", total_income:"Всего поступило", total_expense:"Всего списано", period_start:"Начало периода", period_end:"Конец периода", account:"Счёт", currency:"Валюта", bank:"Банк"};
const GENERIC_HEADER = /^Столбец \d+$/;
const PAGE_SIZE = 100;
const PAGE_SIZE_OPTIONS = [10, 25, 50, 100];
const HISTORY_PAGE_SIZE = 10;
const HISTORY_PAGE_SIZE_OPTIONS = [5, 10, 25, 50];
const historyState = {offset: 0, limit: HISTORY_PAGE_SIZE, requestId: 0};
const pdfMetadataInputs = [["label-opening","opening_balance"],["label-closing","closing_balance"],["label-total-income","total_income"],["label-total-expense","total_expense"],["label-period-start","period_start"],["label-period-end","period_end"],["label-currency","currency"],["label-account","account"],["label-bank","bank"]];
const fields = [
  ["posting_date", "Дата операции"], ["document_date", "Дата документа"],
  ["document_number", "Номер документа"], ["bank_id", "Банковский ID"],
  ["amount", "Сумма"], ["income", "Приход"], ["expense", "Расход"],
  ["direction", "Направление"],
  ["purpose", "Назначение"], ["payer", "Плательщик"], ["payee", "Получатель"],
  ["payer_inn", "ИНН плательщика"], ["payee_inn", "ИНН получателя"],
  ["payer_account", "Счёт плательщика"], ["payee_account", "Счёт получателя"],
  ["account", "Счёт"], ["currency", "Валюта"], ["balance_after", "Остаток после операции"]
];
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"})[c]);
function announce(message, error = false, origin = document.activeElement) {
  const panel = $("notice");
  panel.replaceChildren();
  panel.classList.toggle("error", Boolean(message && error));
  if (!message) return;
  const text = document.createElement("span");
  text.textContent = message;
  const close = document.createElement("button");
  close.type = "button";
  close.id = "notice-dismiss";
  close.title = "Закрыть сообщение (Esc)";
  close.setAttribute("aria-label", "Закрыть сообщение");
  close.addEventListener("click", () => {
    const restore = document.activeElement === close;
    announce("");
    if (restore && origin?.isConnected) origin.focus({preventScroll:true});
  });
  panel.append(text, close);
}
function inlineAction(panel, label, callback) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "text-btn dismiss-inline";
  button.textContent = label;
  button.addEventListener("click", callback);
  panel.append(" ", button);
}
function collapseDiagnostics(panel) {
  panel.open = false;
  panel.querySelector("summary").focus({preventScroll:true});
}
document.addEventListener("click", event => {
  const close = event.target.closest("[data-collapse-diagnostics]");
  if (close) collapseDiagnostics(close.closest(".diagnostics"));
});
document.addEventListener("keydown", event => {
  if (event.key !== "Escape" || event.defaultPrevented || event.isComposing || event.repeat ||
      document.querySelector('dialog[open], [aria-modal="true"]:not([hidden])')) return;
  const target = document.activeElement;
  if (target?.matches("select") || (target?.matches("input[type=search]") && target.value)) return;
  const close = $("notice-dismiss");
  const details = target?.closest(".diagnostics[open]");
  if (close) close.click();
  else if (details) collapseDiagnostics(details);
  else return;
  event.preventDefault();
});
function errorMessage(body, response) { const detail = body?.detail; return typeof detail === "object" ? detail.message || detail.code : typeof detail === "string" ? detail : `HTTP ${response.status}`; }
async function request(path, options = {}) {
  let response;
  try { response = await fetch(path, options); } catch (_) { throw new Error("Не удалось связаться с локальным сервером."); }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(errorMessage(body, response));
  return body;
}
function syncAcceptState() {
  const button = $("accept");
  if (!button) return;
  button.disabled = !state.job || state.job.review_status === "accepted" || ["error","ocr_required"].includes(state.job.status);
}
function syncPdfNavButtons() {
  const prev = $("pdf-prev-page"), next = $("pdf-next-page");
  if (!prev || !next) return;
  const page = Number($("pdf-page-number").value) || 1;
  const total = state.pdfPageCount || 0;
  prev.disabled = total <= 1 || page <= 1;
  next.disabled = total <= 1 || page >= total;
}
async function action(button, work) {
  button.classList.add("is-busy");
  button.disabled = true;
  if ($("notice").classList.contains("error")) announce("");
  try { await work(); } catch (error) { announce(error.message, true, button); }
  finally {
    button.classList.remove("is-busy");
    if (button === $("accept")) syncAcceptState();
    else if (button === $("export-1c")) oneCExport.syncButton();
    else if (button === $("pdf-prev-page") || button === $("pdf-next-page")) syncPdfNavButtons();
    else button.disabled = false;
  }
}
// Переходы по оглавлению не добавляют шагов в историю: «Назад» сразу возвращает к работе.
let guideOrigin = null;
const guideReturnLabels = {
  "guide-formats": "К новой выписке", "guide-templates": "К шаблону",
  "guide-review": "К операциям", "guide-export-1c": "К проверке выгрузки", "guide-rules": "К правилам категорий"
};
function switchTab(tabName, {pushHistory = true, scrollTarget = null, opener = null} = {}) {
  const isGuide = tabName === "guide";
  const wasGuide = state.activeTab === "guide";
  if (isGuide && !wasGuide && opener) {
    guideOrigin = {opener, top: window.scrollY, left: window.scrollX,
                   offset: opener.getBoundingClientRect().top};
  }
  if (pushHistory && isGuide) {
    const hash = scrollTarget ? "#" + scrollTarget : "#guide";
    if (wasGuide) history.replaceState(history.state, "", hash);
    else history.pushState({fromWorkspace: true}, "", hash);
  }
  state.activeTab = isGuide ? "guide" : "workspace";
  $("tab-workspace").hidden = isGuide;
  $("tab-guide").hidden = !isGuide;
  $("tab-btn-workspace").setAttribute("aria-selected", String(!isGuide));
  $("tab-btn-guide").setAttribute("aria-selected", String(isGuide));
  if (isGuide) {
    $("guide-back-label").textContent = guideReturnLabels[guideOrigin?.opener.dataset.guideTarget] || "К выпискам";
    $("guide-search").value = "";
    filterGuide("");
    const section = scrollTarget && $(scrollTarget)?.matches(".guide-section") ? $(scrollTarget) : null;
    if (section) {
      section.tabIndex = -1;
      section.focus({preventScroll: true});
      section.scrollIntoView({block: "start", behavior: "instant"});
    } else {
      window.scrollTo({top: 0, behavior: "instant"});
      $("guide-search").focus({preventScroll: true});
    }
  } else if (wasGuide) {
    const origin = guideOrigin;
    const restore = () => {
      if (state.activeTab !== "workspace") return;
      const trigger = origin?.opener;
      const available = trigger?.getClientRects().length;
      (available ? trigger : $("tab-btn-workspace")).focus({preventScroll: true});
      // Если размер окна изменился, восстанавливаем позицию относительно элемента, открывшего справку.
      const top = available ? window.scrollY + trigger.getBoundingClientRect().top - origin.offset : origin?.top;
      window.scrollTo({left: origin?.left || 0, top: top || 0, behavior: "instant"});
    };
    restore();
    // После popstate браузер может сам прокрутить страницу. Повторяем восстановление в следующем кадре.
    requestAnimationFrame(restore);
  }
}
function returnFromGuide() {
  if (state.activeTab !== "guide") return;
  if (guideOrigin && history.state?.fromWorkspace) {
    history.back();
  } else {
    // Если справку открыли по закладке, history.back() может увести за пределы приложения.
    history.replaceState(null, "", "#workspace");
    switchTab("workspace", {pushHistory: false});
  }
}
function filterGuide(query) {
  const normalized = (query || "").trim().toLocaleLowerCase("ru").replace(/ё/g, "е");
  let visible = 0;
  for (const section of document.querySelectorAll(".guide-section")) {
    const text = section.textContent.toLocaleLowerCase("ru").replace(/ё/g, "е");
    const match = !normalized || text.includes(normalized);
    section.hidden = !match;
    if (match) visible++;
  }
  if ($("guide-search-empty")) $("guide-search-empty").hidden = visible > 0;
}
function uploadData(file, extras = {}) {
  const data = new FormData(); data.append("file", file);
  for (const [key, value] of Object.entries(extras)) data.append(key, value);
  return data;
}
function requireFile() { const file = $("file").files[0]; if (!file) throw new Error("Сначала выберите файл."); return file; }
function selectOptions(select, options, emptyLabel) {
  select.replaceChildren();
  if (emptyLabel !== null) select.add(new Option(emptyLabel, ""));
  for (const [label, value] of options) select.add(new Option(label, value));
}
function updateFormat() {
  const format = $("format").value;
  $("csv-options").hidden = format !== "csv";
  $("pdf-options").hidden = format !== "pdf";
  $("mapping-area").hidden = format === "one_c";
  $("metadata-labels").hidden = format === "one_c";
  $("direction-options").hidden = format === "one_c";
  $("skip-column").closest("label").hidden = format === "one_c";
  $("encoding").closest("label").hidden = format === "pdf";
  $("decimal-separator").closest("label").hidden = format === "one_c";
  $("thousands-separator").closest("label").hidden = format === "one_c";
}
function mappingOptions() {
  const headers = state.headers;
  const guess = header => {
    const name = header.trim().toLocaleLowerCase("ru");
    if (["дата", "дата операции", "дата проводки", "date", "posting date"].includes(name)) return "posting_date";
    if (["дата документа", "дата платёжного документа", "дата платежного документа", "document date"].includes(name)) return "document_date";
    if (["номер документа", "номер платёжного документа", "номер платежного документа", "document number"].includes(name)) return "document_number";
    if (["валюта", "currency"].includes(name)) return "currency";
    if (["сумма", "amount", "сумма операции"].includes(name)) return "amount";
    if (["назначение", "назначение платежа", "описание операции", "purpose", "description"].includes(name)) return "purpose";
    if (["получатель", "payee"].includes(name)) return "payee";
    if (["плательщик", "payer"].includes(name)) return "payer";
    if (["payer inn", "payer_inn", "инн плательщика", "иннплательщика", "плательщикинн"].includes(name)) return "payer_inn";
    if (["payee inn", "payee_inn", "инн получателя", "иннполучателя", "получательинн"].includes(name)) return "payee_inn";
    if (["приход", "поступление", "income", "credit"].includes(name)) return "income";
    if (["расход", "списание", "expense", "debit"].includes(name)) return "expense";
    if (["direction", "type", "transaction type", "тип операции", "вид операции", "направление"].includes(name)) return "direction";
    if (["счет", "счёт", "расчетный счет", "account"].includes(name)) return "account";
    if (["остаток", "остаток средств", "balance"].includes(name)) return "balance_after";
    return "";
  };
  $("mapping").innerHTML = headers.map((header, index) => {
    const sample = state.sampleRows.find(row => row.values?.[header])?.values?.[header] || "";
    const flags = $("format").value === "pdf" ? `<span class="column-flags"><label><input type="checkbox" data-row-start="${esc(header)}"> по этому столбцу начинается операция</label><label><input type="checkbox" data-continuation="${esc(header)}"> текст переносится на следующие строки</label></span>` : "";
    return `<label>Столбец ${index + 1}: ${esc(header)} <select data-column="${esc(header)}"><option value="">Не использовать</option>${fields.map(([key, label]) => `<option value="${esc(key)}">${esc(label)}</option>`).join("")}</select><small class="column-sample">${esc(sample.slice(0, 80))}</small>${flags}</label>`;
  }).join("");
  for (const select of $("mapping").querySelectorAll("select[data-column]")) select.value = guess(select.dataset.column);
  selectOptions($("skip-column"), headers.map(h => [h,h]), "Нет");
}
function applyColumnMapping(mapping = {}) {
  if (Object.keys(mapping).length) for (const select of $("mapping").querySelectorAll("select[data-column]")) select.value = "";
  for (const select of $("mapping").querySelectorAll("select[data-column]")) {
    const chosen = Object.entries(mapping).find(([, column]) => column === select.dataset.column);
    if (chosen) select.value = chosen[0];
  }
}
function restoreColumnOptions(config) {
  applyColumnMapping(config.column_map);
  $("skip-column").value = config.skip_rows?.[0]?.column || "";
  $("skip-value").value = config.skip_rows?.[0]?.equals || "";
  for (const input of $("mapping").querySelectorAll("input[data-row-start]")) input.checked = (config.row_start_columns || []).includes(input.dataset.rowStart);
  for (const input of $("mapping").querySelectorAll("input[data-continuation]")) input.checked = (config.continuation_columns || []).includes(input.dataset.continuation);
}
function readConfig() {
  const format = $("format").value, config = {};
  for (const [element, key] of [["date-format","date_format"],["account","account"]]) if ($(element).value.trim()) config[key] = $(element).value.trim();
  if (format !== "pdf" && $("encoding").value) config.encoding = $("encoding").value;
  if (format !== "one_c" && ($("decimal-separator").value || $("thousands-separator").value)) {
    const decimal = $("decimal-separator").value, thousands = $("thousands-separator").value;
    if (!decimal || !thousands || decimal === thousands) throw new Error("Для суммы выберите разные десятичный разделитель и разделитель тысяч.");
    config.amount_format = {decimal_separator:decimal, thousands_separator:thousands};
  }
  const required = [...$("required").selectedOptions].map(o => o.value);
  if (required.length) config.required_fields = required;
  if (format !== "one_c") {
    const map = {};
    for (const select of $("mapping").querySelectorAll("select[data-column]")) if (select.value) {
      if (map[select.value]) throw new Error(`Поле «${fields.find(([key]) => key === select.value)?.[1] || select.value}» назначено двум столбцам.`);
      map[select.value] = select.dataset.column;
    }
    if (Object.keys(map).length) config.column_map = map;
    if ($("skip-column").value && $("skip-value").value) config.skip_rows = [{column:$("skip-column").value, equals:$("skip-value").value}];
    config.unsigned_direction = $("unsigned-direction").value;
    const splitValues = id => $(id).value.split(";").map(value => value.trim()).filter(Boolean);
    const inflow = splitValues("inflow-values"), outflow = splitValues("outflow-values");
    if (inflow.length || outflow.length) config.direction_values = {...(inflow.length ? {inflow} : {}), ...(outflow.length ? {outflow} : {})};
    if ($("balance-order").value) {
      if (!map.balance_after || !map.amount) throw new Error("Для сверки по остатку назначьте столбцы «Сумма» и «Остаток после операции».");
      config.balance_order = $("balance-order").value;
    }
    const currency = $("statement-currency").value.trim().toUpperCase();
    if (currency) config.statement_currency = currency;
    const metadataLabels = Object.fromEntries(pdfMetadataInputs.map(([id, key]) => [key, $(id).value.trim()]).filter(([, value]) => value));
    if (Object.keys(metadataLabels).length) config.metadata_labels = metadataLabels;
  }
  if (format === "csv") {
    if ($("delimiter").value) config.delimiter = $("delimiter").value === "tab" ? "\t" : $("delimiter").value;
    if ($("header-row").value) config.header_row = Number($("header-row").value);
    if ($("headerless").checked) config.headerless = true;
  } else if (format === "pdf") {
    const strategy = $("table-strategy").value;
    if (strategy !== "auto") config.table_strategy = strategy;
    if ($("table-number").value) config.table_number = Number($("table-number").value);
    if ($("start-column").value.trim()) config.start_column = $("start-column").value.trim();
    const bbox = ["bbox-left","bbox-top","bbox-right","bbox-bottom"].map(id => $(id).value);
    if (bbox.some(Boolean)) {
      if (bbox.some(value => value === "")) throw new Error("Заполните все четыре координаты области таблицы.");
      config.table_bbox = bbox.map(Number);
      if (config.table_bbox[0] >= config.table_bbox[2] || config.table_bbox[1] >= config.table_bbox[3]) throw new Error("Правая и нижняя границы области должны быть больше левой и верхней.");
    }
    const splitText = $("column-splits").value.trim();
    if (strategy === "manual") {
      if (!config.table_bbox || !splitText) throw new Error("Для ручной разметки выделите область таблицы и добавьте границы столбцов.");
      const splits = splitText.split(/[;\s]+/).map(Number);
      if (splits.some(value => !Number.isFinite(value)) || splits.some((value, index) => index && value <= splits[index - 1])
          || splits.some(value => value <= config.table_bbox[0] || value >= config.table_bbox[2])) throw new Error("Границы столбцов должны идти слева направо внутри выделенной области.");
      config.column_splits = splits;
    }
    const labels = $("header-labels").value.split(",").map(value => value.trim()).filter(Boolean);
    if (labels.length) config.header_labels = labels;
    config.join_continuations = $("join-continuations").checked;
    config.join_across_pages = $("join-pages").checked;
    const names = $("column-names").value.split(";").map(value => value.trim()).filter(Boolean);
    if (names.length) config.column_names = names;
    if ($("max-row-height").value) config.max_row_height = Number($("max-row-height").value);
    const first = firstPageBox();
    if ($("first-page-bbox").value.trim() && !first) throw new Error("Область 1-й страницы: четыре числа через точку с запятой, например 35; 400; 580; 760.");
    if (first) config.first_page_bbox = first;
    const flagged = attribute => [...$("mapping").querySelectorAll(`input[${attribute}]:checked`)].map(input => input.getAttribute(attribute));
    const starts = flagged("data-row-start"), continued = flagged("data-continuation");
    if (starts.length) config.row_start_columns = starts;
    if (continued.length) { config.continuation_columns = continued; config.join_continuations = true; }
    if (Object.keys(state.regions).length) config.metadata_regions = Object.fromEntries(Object.entries(state.regions).map(([key, region]) => [key, region.page === 1 ? region.bbox : region]));
  }
  return config;
}
function fillConfig(config, {preserveChanges = false} = {}) {
  for (const [element, key] of [["encoding","encoding"],["date-format","date_format"],["account","account"],["header-row","header_row"],["table-number","table_number"],["start-column","start_column"]]) $(element).value = config[key] ?? "";
  $("delimiter").value = config.delimiter === "\t" ? "tab" : config.delimiter || "";
  $("headerless").checked = !!config.headerless;
  $("decimal-separator").value = config.amount_format?.decimal_separator || "";
  $("thousands-separator").value = config.amount_format?.thousands_separator || "";
  ["bbox-left","bbox-top","bbox-right","bbox-bottom"].forEach((id, index) => { $(id).value = config.table_bbox?.[index] ?? ""; });
  $("column-splits").value = (config.column_splits || []).join("; ");
  $("header-labels").value = (config.header_labels || []).join(", ");
  $("inflow-values").value = (config.direction_values?.inflow || []).join("; ");
  $("outflow-values").value = (config.direction_values?.outflow || []).join("; ");
  $("unsigned-direction").value = config.unsigned_direction || "inflow";
  $("join-continuations").checked = !!config.join_continuations;
  $("join-pages").checked = !!config.join_across_pages;
  $("table-strategy").value = config.table_strategy || "auto";
  for (const [id, key] of pdfMetadataInputs) $(id).value = config.metadata_labels?.[key] || "";
  restoreColumnOptions(config);
  for (const option of $("required").options) option.selected = (config.required_fields || []).includes(option.value);
  $("balance-order").value = config.balance_order || "";
  $("statement-currency").value = config.statement_currency || "";
  $("column-names").value = (config.column_names || []).join("; ");
  $("max-row-height").value = config.max_row_height ?? "";
  $("first-page-bbox").value = (config.first_page_bbox || []).join("; ");
  state.regions = Object.fromEntries(Object.entries(config.metadata_regions || {}).map(([key, region]) => [key, Array.isArray(region) ? {bbox: region, page: 1} : {page: 1, ...region}]));
  renderRegions(); renderPdfOverlay();
  if (!preserveChanges) state.formDirty = false;
}
function firstPageBox() {
  const values = $("first-page-bbox").value.split(/[;\s]+/).filter(Boolean).map(Number);
  return values.length === 4 && values.every(Number.isFinite) && values[0] < values[2] && values[1] < values[3] ? values : null;
}
function renderRegions() {
  const list = $("region-list"); list.replaceChildren();
  for (const [key, region] of Object.entries(state.regions)) {
    const badge = document.createElement("span"); badge.className = "badge";
    badge.textContent = `${REGION_LABELS[key] || key}: стр. ${region.page}, ${region.bbox.map(value => Math.round(value)).join("; ")}`;
    const remove = document.createElement("button"); remove.type = "button"; remove.textContent = "×";
    remove.setAttribute("aria-label", `Убрать область «${REGION_LABELS[key] || key}»`);
    remove.addEventListener("click", () => { delete state.regions[key]; state.formDirty = true; renderRegions(); renderPdfOverlay(); });
    badge.append(remove); list.append(badge);
  }
}
function issueHtml(issues, sourceLinks = false, expanded = null) {
  if (!issues?.length) return sourceLinks ? "" : "<p>Диагностических сообщений нет.</p>";
  const open = expanded ?? issues.some(i => i.severity === "error" || i.code === "ocr_review");
  const levels = {error: ["Ошибки", "Ошибка"], warning: ["Предупреждения", "Предупреждение"], info: ["Справочно", "Справочно"]};
  const counts = Object.entries(levels).flatMap(([key, [title]]) => {
    const n = issues.filter(issue => issue.severity === key).length;
    return n ? [`${title}: ${n}`] : [];
  });
  const rows = issues.map(i => `<div class="issue ${esc(i.severity)}">
    <strong>${levels[i.severity]?.[1] || "Сообщение"}:</strong> ${esc(i.message)}
    <small>${esc(i.code)}${i.source ? ` · ${sourceHtml(i.source, sourceLinks)}` : ""}</small></div>`).join("");
  return `<details class="diagnostics" ${sourceLinks ? `data-job="${esc(state.jobId)}"` : ""} ${open ? "open" : ""}>
    <summary>Диагностика импорта · ${counts.join(" · ")}</summary>
    <button type="button" class="text-btn" data-collapse-diagnostics aria-label="Свернуть сообщения проверки">Свернуть</button>
    <div class="diagnostic-rows" tabindex="0" role="region" aria-label="Сообщения проверки">${rows}</div>
  </details>`;
}
function sourceHtml(source, link = false, compact = false) {
  if (!source) return "—";
  const label = [source.kind, source.record != null ? `запись ${source.record}` : "", source.line != null ? `строка ${source.line}` : "", source.page != null ? `страница ${source.page}` : "", source.column ? `колонка ${source.column}` : "", source.coordinates ? `координаты ${source.coordinates.join(", ")}` : ""].filter(Boolean).map(esc).join(" · ");
  if (!link || (source.kind === "pdf" && !source.page)) return label;
  const caption = compact ? `Стр. ${esc(source.page)}` : label;
  return `<button type="button" class="source-jump${compact ? " pdf-source-link" : ""}"
    data-page="${esc(source.page ?? "")}" data-line="${esc(source.line ?? source.record ?? "")}"
    data-coords="${esc(source.coordinates?.join(",") || "")}" data-column="${esc(source.column || "")}"
    title="${label}">${caption}</button>`;
}
// Форматируем суммы как строки: перевод в Number может привести к потере копеек.
function displayAmount(value) {
  const match = /^(-?)(\d+)(?:\.(\d+))?$/.exec(String(value));
  if (!match) return String(value ?? "—");
  const [, sign, units, fraction = ""] = match;
  return sign + units.replace(/\B(?=(\d{3})+(?!\d))/g, "\u00a0") + "," + fraction.padEnd(2, "0");
}
function transactionHtml(transactions, sourceLinks = false, offset = 0, indices = []) {
  if (!transactions?.length) return sourceLinks && state.filterQuery
    ? "<p>Ничего не найдено. Измените условия или сбросьте фильтры.</p>"
    : "<p>Операций нет. Проверьте формат файла и сообщения об ошибках.</p>";
  const labels = {...Object.fromEntries(fields), document_type: "Вид документа"};
  const rows = transactions.map((tx, index) => {
    const f = tx.fields || {};
    const v = key => f[key]?.normalized;
    const number = (indices[index] ?? offset + index) + 1;
    const incoming = v("direction") === "inflow", outgoing = v("direction") === "outflow";
    const party = (incoming ? v("payer") : v("payee")) || v("payer") || v("payee") || "—";
    const date = String(v("posting_date") || "—").replace(/^(\d{4})-(\d{2})-(\d{2})$/, "$3.$2.$1");
    const amount = displayAmount(v("amount"));
    const signed = incoming || outgoing ? (incoming ? "+ " : "− ") + amount.replace(/^-/, "") : amount;
    const details = Object.entries(f).map(([key, value]) => `<p><strong>${esc(labels[key] || key)}</strong>: ${esc(value.normalized ?? "—")} · исходно: ${esc(value.raw ?? "—")} · ${sourceHtml(value.source, sourceLinks)}${value.transformations?.length ? ` · преобразования: ${esc(value.transformations.join(", "))}` : ""}</p>`).join("");
    return `<tr><td>${sourceLinks ? `<button type="button" class="edit-index" data-edit-index="${number}" aria-label="Исправить операцию ${number}">${number}</button>` : number}</td>
      <td class="tx-date">${esc(date)}</td><td>${esc(party)}</td><td class="tx-purpose">${esc(v("purpose") || "—")}</td>
      <td>${esc(v("category") || "—")}</td>
      <td class="money ${incoming ? "incoming" : ""}">${esc(signed)} ${esc(v("currency") || "")}${!incoming && !outgoing ? "<small>Направление не задано</small>" : ""}</td>
      <td>${sourceLinks && tx.source?.kind === "pdf" && tx.source.page ? sourceHtml(tx.source, true, true) : ""}
        <details><summary>Поля</summary>${sourceHtml(tx.source, sourceLinks)}${details}</details></td></tr>`;
  });
  return `<div class="table-scroll"><table class="transactions"><thead><tr><th>№</th><th>Дата</th><th>Контрагент</th><th>Назначение</th><th>Категория</th><th class="money">Сумма</th><th>Источник</th></tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
}
function showReport(container, report, sourceLinks = false, offset = 0) {
  const result = report.result || report;
  const visibleTransactions = sourceLinks ? result.transactions : result.transactions?.slice(0, PAGE_SIZE);
  container.classList.remove("empty");
  if (sourceLinks) {
    const issues = result.issues || [];
    const previous = container.querySelector(".diagnostics");
    // Подробный журнал остаётся доступен, но не дублирует на экране сводку сверки.
    const expanded = previous?.dataset.job === state.jobId ? previous.open : !state.jobResult.transactions_count;
    const diagnostics = issueHtml(issues, true, expanded);
    container.innerHTML = diagnostics + transactionHtml(visibleTransactions, true, offset, result.indices);
    return;
  }
  container.innerHTML = `<p><span class="badge">${esc(report.format || result.format)}</span><span class="badge ${result.status === "ok" ? "good" : "bad"}">${esc(result.status)}</span> Операций: ${esc(report.transactions_count ?? result.transactions?.length ?? 0)}</p>` +
    (report.required_fields ? `<p>Обязательные поля: ${Object.entries(report.required_fields).map(([k,v]) => `<span class="badge ${v ? "good" : "bad"}">${esc(k)}: ${v ? "есть" : "нет"}</span>`).join(" ")}</p>` : "") +
    transactionHtml(visibleTransactions, sourceLinks, offset) +
    (!sourceLinks && result.transactions?.length > PAGE_SIZE ? `<p>В предварительном просмотре показаны первые ${PAGE_SIZE} из ${result.transactions.length} операций. После обработки доступны все страницы.</p>` : "") +
    issueHtml(report.issues || result.issues, sourceLinks);
}
async function loadTemplates() {
  state.templates = await request("/api/templates");
  selectOptions($("template"), state.templates.map(t => [t.name, t.id]), "Автоподбор / новый");
  await loadVersions();
}
async function loadVersions(selected = "") {
  const templateId = $("template").value;
  const versions = templateId ? await request(`/api/templates/${encodeURIComponent(templateId)}/versions`) : [];
  if ($("template").value !== templateId) return;
  state.versions = versions;
  selectOptions($("version"), state.versions.map(v => [`v${v.version}${v.active ? " · действует" : " · черновик"}`, v.id]), "Без версии");
  if (selected) $("version").value = selected;
  const template = state.templates.find(t => t.id === $("template").value);
  if (template) $("template-name").value = template.name;
  updateTemplateExport();
}
function selectedVersion() { return state.versions.find(v => v.id === $("version").value); }
// Сервер всегда применяет сохранённую версию целиком: не даём молча отбросить правки из предпросмотра.
function requireSavedChanges(version) {
  if (!version || !state.formDirty) return;
  $("builder").open = true;
  throw new Error(`В конструкторе есть несохранённые изменения. Чтобы применить их вместо v${version.version}, нажмите «Сохранить новую версию». Для разовой обработки выберите «Без версии».`);
}
function useVersion() {
  const version = selectedVersion(); if (!version) return;
  $("format").value = version.format; updateFormat(); fillConfig(version.config);
  $("matcher-markers").value = (version.matcher?.markers || []).join("; ");
}
function updateTemplateExport() {
  const id = $("template").value;
  // Без явного выбора API берёт действующую версию, иначе последний черновик.
  const versions = state.versions.filter(version => version.template_id === id);
  const selected = versions.find(version => version.id === $("version").value);
  const exported = selected || versions.find(version => version.active) || versions[versions.length - 1];
  const link = $("export-template");
  link.hidden = !exported;
  if (!exported) { link.removeAttribute("href"); return; }
  const query = selected ? `?version_id=${encodeURIComponent(selected.id)}` : "";
  link.href = `/api/templates/${encodeURIComponent(id)}/export${query}`;
  link.textContent = `Скачать шаблон (JSON) · ${exported.active ? "действующая версия" : "черновик"} v${exported.version}`;
}
async function importTemplate() {
  const file = $("import-template").files[0]; if (!file) return;
  const imported = await request("/api/templates/import", {method:"POST", body:uploadData(file)});
  $("import-template").value = "";
  await loadTemplates(); $("template").value = imported.template.id; await loadVersions(imported.version.id); useVersion(); updateTemplateExport();
  announce(`Шаблон «${imported.template.name}» загружен как черновик. Проверьте его на двух образцах и активируйте.`);
}
async function detect() {
  const file = requireFile(); state.file = file;
  const data = await request("/api/detect", {method:"POST", body:uploadData(file)});
  if ($("file").files[0] !== file) return;
  $("version").value = "";
  state.format = data.format; state.headers = data.headers || [];
  if (data.format) $("format").value = data.format;
  updateFormat();
  const selection = data.selection || {};
  const reasons = {ambiguous:"Несколько близких шаблонов. Выберите версию вручную.",low_confidence:"Уверенного совпадения нет. Настройте шаблон или выберите версию.",unknown_format:"Формат не распознан.",confident_match:"Подходящая версия найдена."};
  $("detection").classList.remove("empty");
  $("detection").innerHTML = `<p><strong>Формат:</strong> ${esc(data.format || "неизвестен")} · ${esc(reasons[selection.reason] || "Выберите настройку.")}</p><p><strong>Колонки:</strong> ${esc(state.headers.join(" · ") || "нет")}</p>${(selection.candidates || []).map(c => `<div class="candidate"><button type="button" data-version="${esc(c.id)}">Выбрать</button> ${esc(c.template_name ? `${c.template_name}, v${c.version}` : c.id)} · балл ${esc(c.score)} · совпало: ${esc((c.matched || []).join(", "))} · отсутствует: ${esc((c.missing || []).join(", "))}</div>`).join("")}${issueHtml(data.issues)}`;
  $("detection").querySelectorAll("[data-version]").forEach(button => button.addEventListener("click", () => chooseVersion(button.dataset.version)));
  if (selection.selected) await chooseVersion(selection.selected);
  else if (await inspectStructure({})) $("builder").open = true;
  if ($("file").files[0] !== file) return;
  announce("Формат определён. Проверьте выбранную версию или настройте поля.");
}
async function inspectStructure(config = null) {
  const file = requireFile();
  const options = config === null ? readConfig() : config;
  const report = await request("/api/structure-preview", {method:"POST", body:uploadData(file,{config:JSON.stringify(options)})});
  if ($("file").files[0] !== file) return false;
  state.format = report.format; state.headers = report.headers || []; state.sampleRows = report.rows || [];
  $("format").value = report.format; updateFormat(); mappingOptions(); restoreColumnOptions(options);
  const panel = $("structure"); panel.classList.remove("empty");
  const table = state.headers.length ? `<div class="structure-scroll"><table><thead><tr><th>№</th>${state.headers.map(h => `<th>${esc(h)}</th>`).join("")}</tr></thead><tbody>${state.sampleRows.map((row, index) => `<tr><td>${index + 1}</td>${state.headers.map(h => `<td>${esc(row.values?.[h] || "")}</td>`).join("")}</tr>`).join("")}</tbody></table></div>` : "<p>Столбцы не найдены. Проверьте диагностику и параметры чтения.</p>";
  panel.innerHTML = `<h3>Первые строки файла</h3><p class="hint">${report.preview_pages ? `Для PDF показаны первые ${report.preview_pages} страницы.` : "Показаны первые 10 строк."} Выберите назначение столбцов в конструкторе ниже.</p>${table}${issueHtml(report.issues)}`;
  if (state.previewUrl) URL.revokeObjectURL(state.previewUrl);
  state.previewUrl = null;
  if (report.format === "pdf") {
    state.previewUrl = URL.createObjectURL(file);
    const frame = document.createElement("iframe"); frame.className = "preview-frame"; frame.title = "Исходный PDF для настройки шаблона";
    frame.src = `${state.previewUrl}#page=1`; panel.append(frame);
  }
  announce("Столбцы показаны. Назначьте каждому нужное поле в конструкторе.");
  return true;
}
function pdfBox() {
  const values = ["bbox-left","bbox-top","bbox-right","bbox-bottom"].map(id => Number($(id).value));
  if (["bbox-left","bbox-top","bbox-right","bbox-bottom"].some(id => $(id).value === "") ||
      values.some(value => !Number.isFinite(value)) || values[0] >= values[2] || values[1] >= values[3]) return null;
  return values;
}
function pdfSplits() {
  return $("column-splits").value.trim().split(/[;\s]+/).filter(Boolean).map(Number).filter(Number.isFinite);
}
function pdfGeometry() {
  const box = pdfBox(), first = firstPageBox();
  const useFirst = first && Number($("pdf-page-number").value) === 1 && state.pdfDrag?.type !== "area";
  // Высота таблицы на первом листе может отличаться, но координаты колонок общие.
  return {
    box, useFirst, visible: useFirst ? first : box,
    left: box && first ? Math.max(box[0], first[0]) : box?.[0],
    right: box && first ? Math.min(box[2], first[2]) : box?.[2]
  };
}
function renderPdfOverlay() {
  const overlay = $("pdf-visual-overlay");
  if (!overlay) return;
  overlay.replaceChildren();
  if (!state.pdfWidth || !state.pdfHeight) return;
  const {visible: box, useFirst} = pdfGeometry();
  if (box) {
    const area = document.createElement("div"); area.className = useFirst ? "pdf-area first" : "pdf-area";
    area.style.left = `${box[0] / state.pdfWidth * 100}%`;
    area.style.top = `${box[1] / state.pdfHeight * 100}%`;
    area.style.width = `${(box[2] - box[0]) / state.pdfWidth * 100}%`;
    area.style.height = `${(box[3] - box[1]) / state.pdfHeight * 100}%`;
    overlay.append(area);
  }
  const page = Number($("pdf-page-number").value) || 1;
  for (const [key, region] of Object.entries(state.regions)) {
    if (region.page !== page) continue;
    const box = document.createElement("div"); box.className = "pdf-region";
    Object.assign(box.style, {left:`${region.bbox[0] / state.pdfWidth * 100}%`, top:`${region.bbox[1] / state.pdfHeight * 100}%`,
      width:`${(region.bbox[2] - region.bbox[0]) / state.pdfWidth * 100}%`, height:`${(region.bbox[3] - region.bbox[1]) / state.pdfHeight * 100}%`});
    const label = document.createElement("span"); label.textContent = REGION_LABELS[key] || key; box.append(label);
    overlay.append(box);
  }
  pdfSplits().forEach((position, index) => {
    const line = document.createElement("button"); line.type = "button"; line.className = "pdf-split";
    line.dataset.splitIndex = index; line.title = `Граница ${index + 1}: X ${position}`;
    line.setAttribute("aria-label", line.title);
    line.style.left = `${position / state.pdfWidth * 100}%`;
    line.style.top = `${(box?.[1] || 0) / state.pdfHeight * 100}%`;
    line.style.height = `${((box?.[3] ?? state.pdfHeight) - (box?.[1] || 0)) / state.pdfHeight * 100}%`;
    overlay.append(line);
  });
}
function pdfPoint(event) {
  const rect = $("pdf-visual-image").getBoundingClientRect();
  return [Math.max(0, Math.min(state.pdfWidth, (event.clientX - rect.left) / rect.width * state.pdfWidth)),
          Math.max(0, Math.min(state.pdfHeight, (event.clientY - rect.top) / rect.height * state.pdfHeight))];
}
function writePdfBox(box) {
  ["bbox-left","bbox-top","bbox-right","bbox-bottom"].forEach((id, index) => { $(id).value = box[index].toFixed(1); });
  renderPdfOverlay();
}
function setPdfMode(mode) {
  state.pdfMode = mode;
  $("pdf-select-area").setAttribute("aria-pressed", String(mode === "area"));
  $("pdf-add-split").setAttribute("aria-pressed", String(mode === "split"));
  $("pdf-first-area").setAttribute("aria-pressed", String(mode === "first"));
  $("pdf-region").setAttribute("aria-pressed", String(mode === "region"));
}
function dragRect(start, point) {
  return [Math.min(start[0],point[0]),Math.min(start[1],point[1]),Math.max(start[0],point[0]),Math.max(start[1],point[1])].map(value => Number(value.toFixed(1)));
}
let pdfPageRequest = 0;
async function openPdfVisual() {
  const file = requireFile();
  if (!file.name.toLowerCase().endsWith(".pdf") && state.format !== "pdf") throw new Error("Выберите PDF-файл.");
  const number = Number($("pdf-page-number").value);
  // До появления новой страницы нельзя привязывать реквизиты к изображению предыдущей.
  const requestId = ++pdfPageRequest;
  const current = () => requestId === pdfPageRequest && $("file").files[0] === file && Number($("pdf-page-number").value) === number;
  state.pdfDrag = null;
  $("pdf-visual-stage").hidden = true;
  const limit = Math.min(state.pdfPageCount || 150, 150);
  if (!Number.isInteger(number) || number < 1 || number > limit) throw new Error(`Укажите страницу от 1 до ${limit}.`);
  let response;
  try { response = await fetch("/api/pdf/page", {method:"POST",body:uploadData(file,{page:String(number)})}); }
  catch (_) { if (!current()) return; throw new Error("Не удалось открыть страницу PDF."); }
  if (!current()) return;
  if (!response.ok) throw new Error(errorMessage(await response.json().catch(() => ({})), response));
  const imageUrl = URL.createObjectURL(await response.blob());
  if (!current()) { URL.revokeObjectURL(imageUrl); return; }
  if (state.pdfImageUrl) URL.revokeObjectURL(state.pdfImageUrl);
  state.pdfImageUrl = imageUrl;
  state.pdfWidth = Number(response.headers.get("X-PDF-Width"));
  state.pdfHeight = Number(response.headers.get("X-PDF-Height"));
  state.pdfPageCount = Number(response.headers.get("X-PDF-Pages"));
  $("pdf-page-number").max = state.pdfPageCount;
  $("pdf-page-total").textContent = `из ${state.pdfPageCount}`;
  const image = $("pdf-visual-image"); image.src = imageUrl;
  try { await image.decode(); }
  catch (_) { if (!current()) return; throw new Error("Не удалось показать страницу PDF."); }
  if (!current()) return;
  $("pdf-visual-stage").hidden = false;
  syncPdfNavButtons();
  renderPdfOverlay();
  announce("Страница открыта. Выделите таблицу и отметьте границы столбцов.");
}
function pdfPointerDown(event) {
  if (!state.pdfWidth || event.button !== 0) return;
  const overlay = $("pdf-visual-overlay"), point = pdfPoint(event);
  const split = event.target.closest(".pdf-split");
  if (split) {
    state.pdfDrag = {type:"split", index:Number(split.dataset.splitIndex), previous:$("column-splits").value};
  } else if (state.pdfMode === "area") {
    state.pdfDrag = {type:"area", start:point, previous:pdfBox()};
  } else if (state.pdfMode === "first" || state.pdfMode === "region") {
    if (state.pdfMode === "first" && Number($("pdf-page-number").value) !== 1) { announce("Отдельная область задаётся только на странице 1.", true); return; }
    const key = $("region-field").value;
    const previous = state.pdfMode === "first" ? $("first-page-bbox").value : state.regions[key];
    state.pdfDrag = {type:state.pdfMode, start:point, key, previous};
  } else {
    const {box, visible, left, right} = pdfGeometry();
    if (!box || point[1] < visible[1] || point[1] > visible[3]) {
      announce("Сначала выделите общую область таблицы. Добавляйте границы внутри таблицы на открытой странице.", true); return;
    }
    if (point[0] <= left + 5 || point[0] >= right - 5) {
      announce("Граница должна проходить внутри таблицы и на первой, и на остальных страницах.", true); return;
    }
    const values = [...pdfSplits(), Number(point[0].toFixed(1))].sort((a,b) => a-b);
    if (values.some((value,index) => index && value - values[index-1] < 5)) return;
    $("column-splits").value = values.join("; "); $("table-strategy").value = "manual";
    state.formDirty = true;
    renderPdfOverlay(); return;
  }
  state.pdfDrag.wasDirty = state.formDirty;
  overlay.setPointerCapture(event.pointerId);
  event.preventDefault();
}
function pdfPointerMove(event) {
  if (!state.pdfDrag) return;
  // Программная запись координат из мыши не вызывает стандартные события input/change.
  state.formDirty = true;
  const point = pdfPoint(event);
  if (state.pdfDrag.type === "area") {
    const start = state.pdfDrag.start;
    writePdfBox([Math.min(start[0],point[0]),Math.min(start[1],point[1]),
                 Math.max(start[0],point[0]),Math.max(start[1],point[1])]);
  } else if (state.pdfDrag.type === "first") {
    $("first-page-bbox").value = dragRect(state.pdfDrag.start, point).join("; "); renderPdfOverlay();
  } else if (state.pdfDrag.type === "region") {
    state.regions[state.pdfDrag.key] = {bbox: dragRect(state.pdfDrag.start, point), page: Number($("pdf-page-number").value) || 1};
    renderPdfOverlay();
  } else {
    const {box, left, right} = pdfGeometry(), values = pdfSplits(), index = state.pdfDrag.index;
    if (!box || index >= values.length) return;
    const lower = Math.max(left + 5, index ? values[index - 1] + 5 : left + 5);
    const upper = Math.min(right - 5, index + 1 < values.length ? values[index + 1] - 5 : right - 5);
    if (lower > upper) return;
    values[index] = Number(Math.min(upper, Math.max(lower, point[0])).toFixed(1));
    $("column-splits").value = values.join("; "); renderPdfOverlay();
  }
  event.preventDefault();
}
function pdfPointerUp(event) {
  const drag = state.pdfDrag;
  if (!drag) return;
  // Случайное дрожание мыши или отмена жеста не должны стирать уже отмеченный реквизит.
  const cancelled = event.type === "pointercancel";
  const tooSmall = (box, min) => !box || box[2] - box[0] < min || box[3] - box[1] < min;
  if (drag.type === "area") {
    const box = pdfBox();
    if (cancelled || tooSmall(box, 10)) {
      if (drag.previous) writePdfBox(drag.previous);
      else ["bbox-left","bbox-top","bbox-right","bbox-bottom"].forEach(id => { $(id).value = ""; });
      state.formDirty = drag.wasDirty;
    } else {
      $("column-splits").value = pdfSplits().filter(value => box[0] < value && value < box[2]).join("; ");
    }
  } else if (drag.type === "first" && (cancelled || tooSmall(firstPageBox(), 10))) {
    $("first-page-bbox").value = drag.previous;
    state.formDirty = drag.wasDirty;
  } else if (drag.type === "region") {
    const key = drag.key, region = state.regions[key];
    if (cancelled || tooSmall(region?.bbox, 4)) {
      if (drag.previous) state.regions[key] = drag.previous;
      else delete state.regions[key];
      state.formDirty = drag.wasDirty;
    } else if (region !== drag.previous) {
      announce(`Область «${REGION_LABELS[key]}» отмечена. Выберите следующий реквизит или проверьте шаблон на файле.`);
    }
    renderRegions();
  } else if (drag.type === "split" && cancelled) {
    $("column-splits").value = drag.previous;
    state.formDirty = drag.wasDirty;
  }
  state.pdfDrag = null;
  renderPdfOverlay();
}
async function chooseVersion(id) {
  const file = $("file").files[0];
  let version = state.versions.find(v => v.id === id);
  if (!version) version = await request(`/api/template-versions/${encodeURIComponent(id)}`);
  if ($("file").files[0] !== file) return;
  $("template").value = version.template_id;
  // Столбцы шаблона (например, названные в ручной разметке PDF) показываются по его же правилам чтения.
  if (file && !await inspectStructure(version.config)) return;
  if ($("file").files[0] !== file) return;
  await loadVersions(id);
  if ($("file").files[0] === file) useVersion();
}
async function preview() {
  const file = requireFile(), format = $("format").value;
  const report = await request("/api/templates/preview", {method:"POST",body:uploadData(file,{format,config:JSON.stringify(readConfig())})});
  if ($("file").files[0] !== file) return;
  // Предпросмотр обновляет карту полей, но не отменяет настройки для текущего файла.
  const config = readConfig(); state.headers = report.headers || state.headers;
  mappingOptions(); fillConfig(config, {preserveChanges:true});
  showReport($("preview-result"), report); announce("Предпросмотр готов. Проверьте обязательные поля и диагностику.");
}
async function saveVersion() {
  const name = $("template-name").value.trim(); if (!name) throw new Error("Укажите название шаблона.");
  const config = readConfig();
  let templateId = $("template").value;
  if (!templateId) { const template = await request("/api/templates",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({name})}); templateId = template.id; await loadTemplates(); $("template").value = templateId; }
  const markers = $("matcher-markers").value.split(";").map(value => value.trim()).filter(Boolean);
  const headers = state.headers.filter(header => header && !GENERIC_HEADER.test(header) && !(config.column_names || []).includes(header));
  const matcher = $("format").value === "one_c"
    ? {markers: [...markers, ...(config.account ? [config.account] : [])]}
    : {headers, markers};
  if ($("format").value !== "one_c" && !headers.length && !markers.length)
    announce("У шаблона нет отличительных признаков: укажите фразы из шапки документа, иначе он будет доступен только для ручного выбора.", true);
  const version = await request(`/api/templates/${encodeURIComponent(templateId)}/versions`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({format:$("format").value,config,matcher})});
  $("manage-templates").open = true;
  await loadVersions(version.id);
  if (selectedVersion()?.id === version.id && JSON.stringify(config) === JSON.stringify(readConfig())) state.formDirty = false;
  announce(`Сохранена версия ${version.version}. Проверьте её на двух разных образцах.`);
}
async function testVersion() {
  const version = selectedVersion(); if (!version) throw new Error("Сначала сохраните или выберите версию.");
  requireSavedChanges(version);
  const first = requireFile(), second = $("second-file").files[0]; if (!second) throw new Error("Выберите второй образец.");
  // Переименованная копия тоже не считается вторым образцом. Проверяем до отправки обеих выписок.
  if (first.size === second.size && first.size <= 10 * 1024 * 1024) {
    const [a, b] = await Promise.all([first.arrayBuffer(), second.arrayBuffer()]);
    const other = new Uint8Array(b);
    if (new Uint8Array(a).every((byte, i) => byte === other[i])) throw new Error("Содержимое образцов совпадает. Выберите другую выписку для проверки версии.");
  }
  const results = [];
  for (const file of [first, second]) results.push(await request(`/api/template-versions/${encodeURIComponent(version.id)}/test`,{method:"POST",body:uploadData(file)}));
  const panel = $("preview-result"); panel.replaceChildren(); panel.classList.remove("empty");
  [first, second].forEach((file, index) => {
    const heading = document.createElement("h3"); heading.textContent = file.name; panel.append(heading);
    const report = document.createElement("div"); panel.append(report); showReport(report, results[index]);
  });
  announce(`Оба образца проверены: ${results.map(r => `${r.transactions_count} операций, статус ${r.status}`).join("; ")}.`);
}
async function activate() {
  const version = selectedVersion(); if (!version) throw new Error("Выберите версию.");
  requireSavedChanges(version);
  await request(`/api/template-versions/${encodeURIComponent(version.id)}/activate`,{method:"POST"});
  await loadVersions(version.id); announce("Версия активирована и доступна для автоматического выбора.");
}
async function process() {
  const file = requireFile();
  const extras = {config: "{}"};
  const version = selectedVersion();
  requireSavedChanges(version);
  if (version) extras.template_version_id = version.id;
  else {
    // Настройки формы применяются, только если их меняли для файла этого формата;
    // иначе сервер сам подбирает действующий шаблон.
    const format = state.format || (await request("/api/detect", {method:"POST", body:uploadData(file)})).format;
    if ($("file").files[0] !== file) return;
    state.format = format;
    if (state.formDirty && $("format").value === format) extras.config = JSON.stringify(readConfig());
  }
  const account = $("account").value.trim();
  const path = `/api/documents${account ? `?account=${encodeURIComponent(account)}` : ""}`;
  const upload = await request(path,{method:"POST",body:uploadData(file,extras)});
  if ($("file").files[0] !== file) { await loadHistory(0); return; }
  await openJob(upload.job_id, 0);
  if (state.jobId !== upload.job_id) return;
  if (["error", "ocr_required"].includes(state.job.status)) announce("Не удалось обработать файл. Проверьте сообщения в разделе «Операции».", true);
}
function historyDate(value) {
  const timestamp = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(value)
    ? `${value.replace(" ", "T")}Z` : value;
  const date = new Date(timestamp);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("ru-RU");
}
async function loadHistory(offset = historyState.offset) {
  const panel = $("history");
  const requestId = ++historyState.requestId;
  panel.setAttribute("aria-busy", "true");
  try {
    const page = await request(`/api/jobs?limit=${historyState.limit}&offset=${offset}`);
    if (requestId !== historyState.requestId) return;
    const lastOffset = page.total ? Math.floor((page.total - 1) / page.limit) * page.limit : 0;
    if (page.offset > lastOffset) return await loadHistory(lastOffset);
    historyState.offset = page.offset;
    const activeJob = page.items.find(item => item.id === state.jobId);
    if (activeJob && $("result-filename")) $("result-filename").textContent = activeJob.filename;
    panel.classList.toggle("empty", !page.items.length);
    if (!page.items.length) {
      panel.textContent = "Сохранённых заданий пока нет. Обработайте файл, чтобы он появился в истории.";
      return;
    }
    const formats = {csv: "CSV", pdf: "PDF", one_c: "1С:КлиентБанк"};
    const statuses = {ok: "Импорт завершён", partial: "Требует проверки", error: "Ошибка", ocr_required: "Нужен OCR"};
    const reviews = {pending: "Нет отметки", accepted: "Принято вручную"};
    const rows = page.items.map(job => `<tr>
      <td>${esc(job.filename)}</td><td>${esc(historyDate(job.created_at))}</td>
      <td>${esc(formats[job.format] || job.format)}</td>
      <td><span class="badge ${job.status === "ok" ? "" : job.status === "partial" ? "review" : "bad"}">${esc(statuses[job.status] || job.status)}</span></td>
      <td>${esc(reviews[job.review_status] || job.review_status)}</td>
      <td><button type="button" data-history-job="${esc(job.id)}" aria-label="Открыть задание файла ${esc(job.filename)}">Открыть</button></td>
    </tr>`).join("");
    const first = page.offset + 1, last = page.offset + page.items.length;
    const currentPage = Math.floor(page.offset / page.limit) + 1;
    const totalPages = Math.max(1, Math.ceil(page.total / page.limit));
    const sizeOptions = HISTORY_PAGE_SIZE_OPTIONS.map(size => `<option value="${size}" ${size === historyState.limit ? "selected" : ""}>${size}</option>`).join("");
    panel.innerHTML = `<table><thead><tr><th scope="col">Файл</th><th scope="col">Создано</th><th scope="col">Формат</th><th scope="col">Импорт</th><th scope="col">Ручная проверка</th><th scope="col">Действие</th></tr></thead><tbody>${rows}</tbody></table>
      <div class="page-controls">
        <button type="button" data-history-offset="0" aria-label="Первая страница истории" ${page.offset === 0 ? "disabled" : ""}>«</button>
        <button type="button" data-history-offset="${Math.max(0, page.offset - page.limit)}" ${page.offset === 0 ? "disabled" : ""}>← Назад</button>
        <span>Стр. ${currentPage} из ${totalPages} · задания ${first}–${last} из ${page.total}</span>
        <button type="button" data-history-offset="${page.offset + page.limit}" ${last >= page.total ? "disabled" : ""}>Вперёд →</button>
        <button type="button" data-history-offset="${lastOffset}" aria-label="Последняя страница истории" ${last >= page.total ? "disabled" : ""}>»</button>
        <label class="inline-control">По <select class="page-size-select" data-history-limit aria-label="Заданий на странице">${sizeOptions}</select></label>
      </div>`;
  } catch (error) {
    if (requestId !== historyState.requestId) return;
    panel.classList.add("empty");
    panel.textContent = `Не удалось загрузить историю: ${error.message} Нажмите «Обновить историю».`;
    inlineAction(panel, "Закрыть сообщение", () => {
      panel.replaceChildren();
      $("refresh-history").focus({preventScroll:true});
    });
  } finally {
    if (requestId === historyState.requestId) panel.setAttribute("aria-busy", "false");
  }
}
function showTextWindow(line = 1, reveal = true) {
  if (!state.sourceLines) return;
  const lines = state.sourceLines;
  const target = Math.min(Math.max(Math.trunc(Number(line)) || 1, 1), lines.length);
  state.sourceLine = target;
  const start = state.sourceShowAll ? 1 : Math.max(1, target - 10);
  const end = state.sourceShowAll ? lines.length : Math.min(lines.length, target + 20);
  const viewer = $("source-lines");
  viewer.replaceChildren();
  let activeRow = null;
  for (let number = start; number <= end; number++) {
    const row = document.createElement("div"); row.className = `source-line${number === target ? " active" : ""}`;
    const label = document.createElement("span"); label.className = "source-line-number"; label.textContent = number;
    const content = document.createElement("span"); content.textContent = lines[number - 1];
    row.append(label, content); viewer.append(row);
    if (number === target) activeRow = row;
  }
  $("source-position").textContent = `Строки ${start}–${end} из ${lines.length} (строка ${target})`;
  const prev = $("source-prev"), next = $("source-next"), input = $("source-line-input"), toggle = $("source-toggle-all");
  if (prev) prev.disabled = state.sourceShowAll || start <= 1;
  if (next) next.disabled = state.sourceShowAll || end >= lines.length;
  if (input) input.value = String(target);
  if (toggle) {
    toggle.hidden = lines.length <= 31 || lines.length > 3000;
    toggle.textContent = state.sourceShowAll ? "Окно 30 строк" : "Весь файл";
  }
  // Десять предыдущих строк могут занимать несколько экранов из-за переноса назначения.
  if (reveal && activeRow) {
    const tall = activeRow.offsetHeight > Math.min(viewer.clientHeight, window.innerHeight * .8);
    activeRow.scrollIntoView({block: tall ? "start" : "center", behavior: "instant"});
  }
}
// Некоторые версии WebView2 игнорируют смену #page в PDF. Запрашиваем изображение
// нужной страницы и отбрасываем запоздалый ответ, если пользователь уже перешёл дальше.
const sourcePdf = {pending: null, url: null};
function releaseSourcePdf() {
  sourcePdf.pending?.abort();
  sourcePdf.pending = null;
  if (sourcePdf.url) URL.revokeObjectURL(sourcePdf.url);
  sourcePdf.url = null;
  $("source-pdf-image")?.remove();
  if ($("source-highlight")) $("source-highlight").hidden = true;
}
function centerSourcePdf() {
  const view = $("source-pdf-viewport"), mark = $("source-highlight");
  if (!view || !mark) return;
  view.scrollTop = mark.hidden ? 0 : mark.offsetTop + (mark.offsetHeight - view.clientHeight) / 2;
  view.scrollLeft = mark.hidden ? 0 : mark.offsetLeft + (mark.offsetWidth - view.clientWidth) / 2;
}
function showPdfLocation(image, selection) {
  const mark = $("source-highlight");
  const width = Number(image.dataset.width), height = Number(image.dataset.height);
  const coords = (selection.coords || "").split(",").map(Number);
  const [x0, y0, x1, y1] = coords;
  mark.hidden = true;
  if (coords.length === 4 && coords.every(Number.isFinite) &&
      x0 >= 0 && y0 >= 0 && x1 > x0 && y1 > y0 && x1 <= width + .01 && y1 <= height + .01) {
    Object.assign(mark.style, {left: x0 / width * 100 + "%", top: y0 / height * 100 + "%",
      width: (x1 - x0) / width * 100 + "%", height: (y1 - y0) / height * 100 + "%"});
    mark.hidden = false;
  }
  $("source-position").textContent = [
    `Страница ${image.dataset.page} из ${state.sourcePdfPageCount}`,
    Number(selection.line) > 0 ? `запись ${selection.line}` : "",
    selection.column || "", mark.hidden && selection.line ? "без точной области" : ""
  ].filter(Boolean).join(" · ");
  centerSourcePdf();
}
function updateSourceControls(target) {
  const input = $("source-pdf-input");
  input.value = String(target);
  input.max = String(state.sourcePdfPageCount || 150);
  $("source-pdf-prev").disabled = target <= 1;
  $("source-pdf-next").disabled = !state.sourcePdfPageCount || target >= state.sourcePdfPageCount;
}
async function setSourcePdfPage(page, selection = {}) {
  const stage = $("source-pdf-stage"), doc = state.job?.document_id;
  if (!doc || !stage || stage.dataset.document !== doc || $("source-panel").hidden) return;
  const target = Math.min(Math.max(Math.trunc(Number(page)) || 1, 1), state.sourcePdfPageCount || 150);
  state.sourcePdfPage = target;
  updateSourceControls(target);
  const current = $("source-pdf-image");
  if (current && Number(current.dataset.page) === target) {
    showPdfLocation(current, selection);
    return;
  }
  releaseSourcePdf();
  const controller = new AbortController();
  sourcePdf.pending = controller;
  const active = () => controller === sourcePdf.pending && stage.isConnected && state.job?.document_id === doc;
  $("source-position").textContent = `Загрузка страницы ${target}…`;
  stage.setAttribute("aria-busy", "true");
  let url;
  try {
    const response = await fetch(`/api/documents/${encodeURIComponent(doc)}/pages/${target}`, {signal: controller.signal});
    if (!active()) return;
    if (!response.ok) throw new Error(errorMessage(await response.json().catch(() => ({})), response));
    const total = Number(response.headers.get("X-PDF-Pages"));
    const width = Number(response.headers.get("X-PDF-Width")), height = Number(response.headers.get("X-PDF-Height"));
    if (!Number.isInteger(total) || total < target || total > 150 || !(width > 0 && height > 0)) {
      throw new Error("Не удалось определить размер страницы.");
    }
    const blob = await response.blob();
    if (!active()) return;
    const image = new Image();
    image.id = "source-pdf-image";
    image.alt = `Исходный документ, страница ${target} из ${total}`;
    Object.assign(image.dataset, {page: target, width, height});
    url = URL.createObjectURL(blob);
    image.src = url;
    await image.decode();
    if (!active()) return;
    state.sourcePdfPageCount = total;
    sourcePdf.url = url;
    url = null;
    stage.prepend(image);
    updateSourceControls(target);
    showPdfLocation(image, selection);
  } catch (error) {
    if (active()) $("source-position").textContent = `Страница ${target} не открыта. ${error.message || "Проверьте исходный файл."}`;
  } finally {
    if (url) URL.revokeObjectURL(url);
    if (active()) {
      sourcePdf.pending = null;
      stage.setAttribute("aria-busy", "false");
    }
  }
}
function toggleSource(visible, selection = null) {
  const panel = $("source-panel");
  panel.hidden = !visible;
  $("source-toggle").setAttribute("aria-pressed", String(visible));
  $("source-toggle").textContent = visible ? "Скрыть исходник" : "Показать исходник";
  if (!visible) {
    releaseSourcePdf();
    return;
  }
  if ($("source-pdf-stage")) setSourcePdfPage(selection?.page || state.sourcePdfPage, selection || {});
  else if (selection?.line) {
    // Клик по замечанию может случиться до загрузки текста исходника.
    state.sourceLine = Number(selection.line) || 1;
    if (state.sourceLines) return showTextWindow(state.sourceLine);
  }
  const bounds = panel.getBoundingClientRect();
  if (bounds.top < 0 || bounds.top > window.innerHeight * .5) panel.scrollIntoView({block: "start"});
}
$("source-toggle").addEventListener("click", () => toggleSource($("source-panel").hidden));
function showSourceReference(selection) {
  toggleSource(true, selection);
}
function prepareSourcePdf(panel, job) {
  const toolbar = document.createElement("div"); toolbar.className = "source-toolbar";
  toolbar.innerHTML = `<button type="button" id="source-pdf-prev" aria-label="Предыдущая страница" disabled>←</button>
    <label class="inline-control">Стр. <input id="source-pdf-input" type="number" min="1" max="150" value="1"></label>
    <button type="button" id="source-pdf-next" aria-label="Следующая страница" disabled>→</button>
    <label class="inline-control">Масштаб <select id="source-zoom"><option value="1">По ширине</option><option value="1.5">150%</option><option value="2">200%</option><option value="3">300%</option><option value="4">400%</option></select></label>`;
  const viewport = document.createElement("div");
  viewport.id = "source-pdf-viewport"; viewport.tabIndex = 0;
  viewport.setAttribute("aria-label", "Просмотр страницы PDF");
  viewport.innerHTML = '<div id="source-pdf-stage"><div id="source-highlight" aria-hidden="true" hidden></div></div>';
  panel.append(toolbar, viewport);
  $("source-pdf-stage").dataset.document = job.document_id;
  $("source-pdf-prev").addEventListener("click", () => setSourcePdfPage(state.sourcePdfPage - 1));
  $("source-pdf-next").addEventListener("click", () => setSourcePdfPage(state.sourcePdfPage + 1));
  $("source-pdf-input").addEventListener("change", event => setSourcePdfPage(event.target.value));
  $("source-pdf-input").addEventListener("keydown", event => {
    if (event.key === "Enter") { event.preventDefault(); event.target.blur(); }
  });
  $("source-zoom").addEventListener("change", event => {
    $("source-pdf-stage").style.width = Number(event.target.value) * 100 + "%";
    centerSourcePdf();
  });
  if (!panel.hidden) setSourcePdfPage(1);
}
async function renderSource(job) {
  const panel = $("source-panel"), url = `/api/documents/${encodeURIComponent(job.document_id)}/source`;
  releaseSourcePdf();
  state.sourceLines = null; state.sourceLine = 1; state.sourceShowAll = false;
  state.sourcePdfPage = 1; state.sourcePdfPageCount = 0;
  panel.classList.remove("empty"); panel.replaceChildren();
  const heading = document.createElement("div"); heading.className = "source-heading";
  heading.innerHTML = '<h3>Исходный документ</h3><button type="button" class="text-btn" id="source-close">Закрыть</button>';
  const position = document.createElement("p"); position.id = "source-position"; position.setAttribute("role", "status");
  panel.append(heading, position);
  $("source-close").addEventListener("click", () => { toggleSource(false); $("source-toggle").focus({preventScroll:true}); });
  if (job.source_format === "pdf") {
    prepareSourcePdf(panel, job);
    return;
  }
  const response = await fetch(url);
  if (!response.ok) throw new Error("Не удалось открыть исходный документ.");
  const encoding = job.decode?.encoding === "utf-8-sig" ? "utf-8" : (job.decode?.encoding || "utf-8");
  const content = new TextDecoder(encoding).decode(await response.arrayBuffer());
  if (state.jobId !== job.id || !heading.isConnected) return;
  state.sourceLines = content.split(/\r\n|\n|\r/);
  const toolbar = document.createElement("div"); toolbar.className = "source-toolbar";
  toolbar.innerHTML = `<button type="button" id="source-prev" disabled>← Назад</button><label class="inline-control">Строка <input id="source-line-input" type="number" min="1" max="${state.sourceLines.length}" value="1"></label><button type="button" id="source-next">Вперёд →</button><button type="button" id="source-toggle-all">Весь файл</button>`;
  panel.append(toolbar);
  toolbar.querySelector("#source-prev").addEventListener("click", () => showTextWindow(Math.max(1, state.sourceLine - 30)));
  toolbar.querySelector("#source-next").addEventListener("click", () => showTextWindow(Math.min(state.sourceLines.length, state.sourceLine + 30)));
  toolbar.querySelector("#source-line-input").addEventListener("change", event => showTextWindow(Number(event.target.value) || 1));
  toolbar.querySelector("#source-toggle-all").addEventListener("click", () => { state.sourceShowAll = !state.sourceShowAll; showTextWindow(state.sourceLine); });
  const viewer = document.createElement("div"); viewer.id = "source-lines"; viewer.className = "source-lines";
  panel.append(viewer); showTextWindow(state.sourceLine, !panel.hidden && state.sourceLine > 1);
}
let filterTimer;
function resetFilters() {
  clearTimeout(filterTimer);
  state.jobPageRequestId++;
  state.filterQuery = "";
  $("filters").reset();
  $("more-filters").textContent = "Даты и суммы";
  $("operation-currency").value = "";
  $("filter-note").textContent = "";
  $("range-filters").hidden = true;
  $("more-filters").setAttribute("aria-expanded", "false");
}
function renderTotals(page) {
  const selector = $("operation-currency"), selected = selector.value;
  const currencies = page.currencies || [];
  if (Array.from(selector.options).slice(1).map(o => o.value).join("|") !== currencies.join("|")) {
    selector.replaceChildren(new Option("Все валюты", ""), ...currencies.map(code => new Option(code, code)));
    selector.value = selected;
  }
  selector.disabled = !currencies.length;
  const stats = page.stats;
  if (!state.filterQuery) state.mixedCurrencies = (stats?.by_currency || []).length > 1 || currencies.length > 1;
  const total = state.jobResult.transactions_count;
  const messages = [state.filterQuery ? `Найдено: ${page.total}${total != null ? ` из ${total}` : ""}. Выгрузка и принятие относятся ко всей выписке.` : ""];
  if (stats?.unknown_direction_count) messages.push(`Без направления: ${stats.unknown_direction_count} (не входят в оборот).`);
  if (stats?.invalid_amount_count) messages.push(`Без корректной суммы: ${stats.invalid_amount_count}.`);
  const ranges = Array.from($("range-filters").querySelectorAll("input")).filter(input => input.value).length;
  $("more-filters").textContent = ranges ? `Даты и суммы (${ranges})` : "Даты и суммы";
  $("filter-note").classList.remove("invalid");
  $("filter-note").textContent = messages.filter(Boolean).join(" ");
  $("operation-stats").innerHTML = (stats?.by_currency || []).map(group => `<div class="totals">
    <div><small>Валюта · операций</small><strong>${esc(group.currency || "Не указана")} · ${esc(group.count)}</strong></div>
    <div><small>Поступило</small><strong class="incoming">${esc(displayAmount(group.inflow))}</strong></div>
    <div><small>Списано</small><strong>${esc(displayAmount(group.outflow))}</strong></div>
    <div><small>Приход − расход</small><strong>${esc(displayAmount(group.net))}</strong></div>
  </div>`).join("");
}
function readFilters() {
  const query = new URLSearchParams();
  for (const [key, raw] of new FormData($("filters"))) {
    let value = raw.trim();
    if (!value) continue;
    if (key.startsWith("amount_")) {
      value = value.replace(/\s+/g, "").replace(",", ".");
      if (!/^\d+(?:\.\d+)?$/.test(value)) throw new Error("Укажите сумму без знака, например 1250,50.");
    }
    query.set(key, value);
  }
  if (query.has("date_from") && query.has("date_to") && query.get("date_from") > query.get("date_to")) {
    throw new Error("Начальная дата должна быть не позже конечной.");
  }
  return query.toString();
}
function applyFilters(delay = 0) {
  clearTimeout(filterTimer);
  // Считаем прошлый запрос устаревшим сразу при вводе, не дожидаясь срабатывания таймера.
  const revision = ++state.jobPageRequestId;
  $("filter-note").classList.remove("invalid");
  $("filter-note").textContent = "Обновление…";
  filterTimer = setTimeout(() => {
    if (state.jobPageRequestId === revision) pageFromControls(0);
  }, delay);
}
$("filters").addEventListener("input", event => applyFilters(event.target.tagName === "SELECT" ? 0 : 300));
$("filters").addEventListener("submit", event => { event.preventDefault(); applyFilters(); });
$("reset-filters").addEventListener("click", () => { resetFilters(); applyFilters(); $("operation-query").focus(); });
$("more-filters").addEventListener("click", () => {
  const show = $("range-filters").hidden;
  $("range-filters").hidden = !show;
  $("more-filters").setAttribute("aria-expanded", String(show));
});
async function pageFromControls(offset, scroll = false) {
  clearTimeout(filterTimer);
  const requestId = ++state.jobPageRequestId;
  try {
    const query = readFilters();
    const changed = query !== (state.filterQuery || "");
    return await loadJobPage(changed ? 0 : offset, scroll, query, requestId);
  } catch (error) {
    if (requestId !== state.jobPageRequestId) return;
    // Ошибка отбора относится только к таблице. Уже сохранённая правка или
    // принятие должны отобразиться в журнале и шапке даже при неверных границах.
    $("filter-note").textContent = error.message;
    $("filter-note").classList.add("invalid");
    inlineAction($("filter-note"), "Сбросить фильтры", () => $("reset-filters").click());
    $("operation-stats").replaceChildren();
    $("result").replaceChildren();
    return false;
  }
}
async function loadJobPage(offset, scroll = false, query = state.filterQuery || "", requestId = ++state.jobPageRequestId) {
  if (!state.jobId || !state.jobResult) throw new Error("Сначала откройте задание.");
  const limit = state.pageSize;
  const page = await request(`/api/jobs/${encodeURIComponent(state.jobId)}/transactions?limit=${limit}&offset=${offset}&${query}`);
  if (requestId !== state.jobPageRequestId) return;
  const lastOffset = page.total ? Math.floor((page.total - 1) / limit) * limit : 0;
  if (offset > lastOffset) return await loadJobPage(lastOffset, scroll, query, requestId);
  state.filterQuery = query;
  state.jobOffset = offset;
  const active = document.activeElement;
  const pageSizeFocused = active?.matches("[data-page-limit]") || false;
  const pagerFocused = active?.matches("[data-page-offset]") || false;
  const effective = {...state.jobResult, transactions:page.items, indices:page.indices, transactions_count:page.total};
  showReport($("result"), effective, true, offset);
  renderTotals(page);
  const first = page.total ? offset + 1 : 0, last = offset + page.items.length;
  const currentPage = page.total ? Math.floor(offset / limit) + 1 : 1;
  const totalPages = Math.max(1, Math.ceil(page.total / limit));
  const sizeOptions = PAGE_SIZE_OPTIONS.map(size => `<option value="${size}" ${size === limit ? "selected" : ""}>${size}</option>`).join("");
  $("result").insertAdjacentHTML("beforeend", `<div class="page-controls"><button type="button" data-page-offset="0" aria-label="Первая страница операций" ${offset === 0 ? "disabled" : ""}>«</button><button type="button" data-page-offset="${Math.max(0, offset - limit)}" ${offset === 0 ? "disabled" : ""}>← Назад</button><span>Стр. ${currentPage} из ${totalPages} · операции ${first}–${last} из ${page.total}</span><button type="button" data-page-offset="${offset + limit}" ${last >= page.total ? "disabled" : ""}>Вперёд →</button><button type="button" data-page-offset="${lastOffset}" aria-label="Последняя страница операций" ${last >= page.total ? "disabled" : ""}>»</button><label class="inline-control">По <select class="page-size-select" data-page-limit aria-label="Операций на странице">${sizeOptions}</select></label></div>`);
  if (pageSizeFocused) $("result").querySelector("[data-page-limit]")?.focus({preventScroll:true});
  if (scroll || pagerFocused) $("result-title").focus({preventScroll:true});
  if (scroll) $("result").scrollIntoView({behavior: "smooth", block: "start"});
  return true;
}
let openJobRevision = 0;
async function openJob(id, historyOffset = historyState.offset, focus = true) {
  if (!id) throw new Error("Введите ID задания.");
  // После правки открываем то же задание заново: одного ID недостаточно, чтобы отличить старый ответ.
  const revision = ++openJobRevision;
  const [job, result, corrections] = await Promise.all([
    request(`/api/jobs/${encodeURIComponent(id)}`), request(`/api/jobs/${encodeURIComponent(id)}/summary`),
    request(`/api/jobs/${encodeURIComponent(id)}/corrections`)]);
  if (revision !== openJobRevision) return;
  const reopening = id === state.jobId;
  announce("");
  if (!reopening) {
    $("result-section").hidden = $("link-result").hidden = true;
    resetFilters();
    clearRulesPreview();
    toggleSource(false);
    $("source-panel").replaceChildren();
    state.sourceLines = null;
    $("correction-area").open = false;
    $("correction-index").value = "1";
    $("correction-field").value = "posting_date";
    syncCorrectionHint();
    $("correction-value").value = $("correction-reason").value = "";
  }
  $("back-to-batch").hidden = true;
  state.jobId = id; state.job = job; state.jobResult = result; $("job-id").value = id;
  // Обе проверки используют один снимок. Исходник начинаем загружать до открытия
  // ссылок на строки, иначе запоздалый ответ сбрасывал выбранную строку на первую.
  const sourceReady = renderSource({...job, source_format: result.format}).catch(error => {
    if (revision !== openJobRevision || state.jobId !== id) return;
    $("source-position").textContent = error.message || "Исходник не открылся.";
  });
  const reviewReady = oneCExport.check(id);
  if (reopening) await pageFromControls(state.jobOffset);
  else await loadJobPage(0);
  if (revision !== openJobRevision) return;
  $("result-section").hidden = $("link-result").hidden = false;
  const statuses = {ok: "Импорт завершён", partial: "Требует проверки", error: "Ошибка", ocr_required: "Нужен OCR"};
  const applied = job.applied_template;
  const versionLabel = applied ? (applied.automatic ? "Автоподбор" : "Шаблон") + ": " +
    applied.name + " · v" + applied.version : "";
  const importLabel = corrections.length && job.status === "partial"
    ? "При импорте требовалась проверка" : (statuses[job.status] || job.status);
  $("result-meta").innerHTML = `<strong id="result-filename">${esc(job.filename || ({one_c:"1С:КлиентБанк", csv:"CSV", pdf:"PDF"})[result.format] || result.format)}</strong>
    <span class="badge ${job.status === "ok" ? "" : job.status === "partial" ? "review" : "bad"}">${esc(importLabel)}</span>
    ${job.review_status === "accepted" ? "<span>Принято вручную</span>" : ""}
    ${versionLabel ? '<span id="applied-template">' + esc(versionLabel) + '</span>' : ""}
    ${corrections.length ? "<span>Учтено правок: " + corrections.length + "</span>" : ""}
    <details><summary>Сведения об обработке</summary>Задание: ${esc(id)} · Версия: ${esc(job.template_version_id || "без сохранённой версии")} · SHA-256: ${esc(job.sha256)}</details>`;
  if (focus) {
    $("result-title").focus({preventScroll:true});
    $("result-section").scrollIntoView({block:"start"});
  }
  $("result-actions").hidden = false;
  $("correction-area").hidden = false;
  $("correction-index").max = String(Math.max(1, result.transactions_count));
  $("corrections").classList.toggle("empty", !corrections.length);
  $("corrections").innerHTML = corrections.length ? corrections.map(c => `<p>Операция ${esc(c.transaction_index + 1)}, ${esc(Object.fromEntries(fields)[c.field] || (c.field === "category" ? "Категория" : c.field))}: ${esc(c.old_value ?? "—")} → ${esc(c.new_value)} · ${esc(c.reason)} · ${esc(c.author)}</p>`).join("") : "Исправлений нет.";
  syncAcceptState();
  $("export-json").href = `/api/jobs/${encodeURIComponent(id)}/export?format=json`;
  $("export-csv").href = `/api/jobs/${encodeURIComponent(id)}/export?format=csv`;
  await loadHistory(historyOffset);
  if (revision !== openJobRevision) return;
  await renderCategories(id);
  if (revision !== openJobRevision) return;
  await Promise.all([sourceReady, reviewReady]);
}
function categoriesHtml(summary, title) {
  if (!summary.total) return `<h3>${esc(title)}</h3><p>Операций нет.</p>`;
  const top = Math.max(...summary.groups.map(group => group.count));
  const countsOnly = state.mixedCurrencies;
  const amountHeaders = countsOnly ? "" : "<th>Приход</th><th>Расход</th>";
  const amountCells = group => countsOnly ? "" : `<td>${esc(displayAmount(group.inflow))}</td><td>${esc(displayAmount(group.outflow))}</td>`;
  return `<h3>${esc(title)}</h3><p>С категорией: ${esc(summary.categorized)} из ${esc(summary.total)} (${esc(Math.round((summary.coverage || 0) * 100))}%)${summary.rules_version ? ` · правила v${esc(summary.rules_version)}` : ""}</p>` +
    (countsOnly ? "<p>В выписке несколько валют. По категориям показано только число операций.</p>" : "") +
    `<table><thead><tr><th>Категория</th><th>Операций</th>${amountHeaders}</tr></thead><tbody>${summary.groups.map(group => `<tr><td>${esc(group.category)}</td><td><span class="category-bar" style="width:${Math.max(4, group.count / top * 120)}px"></span> ${esc(group.count)}</td>${amountCells(group)}</tr>`).join("")}</tbody></table>`;
}
async function renderCategories(id) {
  const summary = await request(`/api/jobs/${encodeURIComponent(id)}/categories`);
  if (id !== state.jobId) return;
  $("categories").hidden = false; $("categories").classList.remove("empty");
  $("categories").innerHTML = categoriesHtml(summary, "Операции по категориям");
}
const RULE_FIELDS = [["purpose","назначение"],["payee","получатель"],["payer","плательщик"],["payee_account","счёт получателя"],["payer_account","счёт плательщика"],["payer_inn","ИНН плательщика"],["payee_inn","ИНН получателя"]];
function renderRules() {
  const body = $("rules-table").tBodies[0]; body.replaceChildren();
  state.rules.forEach((rule, index) => {
    const row = body.insertRow();
    row.innerHTML = `<td>${index + 1}</td><td><input data-key="category" aria-label="Категория правила ${index + 1}" value="${esc(rule.category)}"></td>` +
      `<td><input data-key="keywords" aria-label="Слова правила ${index + 1}" value="${esc((rule.keywords || []).join("; "))}"></td>` +
      `<td><select data-key="direction" aria-label="Направление правила ${index + 1}"><option value="any">любое</option><option value="inflow">приход</option><option value="outflow">расход</option></select></td>` +
      `<td class="rule-fields">${RULE_FIELDS.map(([key, label]) => `<label><input type="checkbox" data-field="${key}" ${(rule.fields || ["purpose","payee","payer"]).includes(key) ? "checked" : ""}>${label}</label>`).join("")}</td>` +
      `<td><button type="button" data-rule-up="${index}" aria-label="Поднять правило ${index + 1}">↑</button> <button type="button" class="danger" data-rule-delete="${index}" aria-label="Удалить правило ${index + 1}">×</button></td>`;
    row.querySelector("select").value = rule.direction || "any";
  });
}
function readRules() {
  return [...$("rules-table").tBodies[0].rows].map((row, index) => {
    const category = row.querySelector('[data-key="category"]').value.trim();
    const keywords = row.querySelector('[data-key="keywords"]').value.split(";").map(value => value.trim()).filter(Boolean);
    const fieldsChosen = [...row.querySelectorAll("input[data-field]:checked")].map(input => input.dataset.field);
    if (!category || !keywords.length || !fieldsChosen.length) throw new Error(`Правило ${index + 1}: укажите категорию, хотя бы одно слово и поле поиска.`);
    return {category, keywords, direction: row.querySelector('[data-key="direction"]').value, fields: fieldsChosen};
  });
}
async function loadRules() {
  const data = await request("/api/category-rules");
  state.rules = data.active?.rules || [];
  $("rules-version").textContent = data.active ? `Действует версия правил ${data.active.version}${data.active.origin === "builtin" ? " (набор по умолчанию)" : ""}; всего версий: ${data.versions.length}.` : "Правила ещё не сохранены.";
  renderRules();
}
let rulesPreviewRevision = 0;
function clearRulesPreview() {
  ++rulesPreviewRevision;
  $("rules-result").classList.add("empty");
  $("rules-result").textContent = "Предпросмотр покажет, как правила применятся к открытой выписке.";
}
async function previewRules() {
  const id = state.jobId;
  if (!id) throw new Error("Сначала откройте выписку из истории или обработайте новый файл.");
  const revision = ++rulesPreviewRevision;
  const summary = await request(`/api/jobs/${encodeURIComponent(id)}/categories/preview`, {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({rules: readRules()})});
  if (id !== state.jobId || revision !== rulesPreviewRevision) return;
  $("rules-result").classList.remove("empty"); $("rules-result").innerHTML = categoriesHtml(summary, "Предпросмотр: правила не сохранены");
  announce("Предпросмотр классификации готов.");
}
async function saveRules() {
  const saved = await request("/api/category-rules", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({rules: readRules()})});
  await loadRules(); clearRulesPreview(); announce(`Сохранена версия правил ${saved.version}. Она применяется к новым обработкам и повторным запускам.`);
}
async function export1c() {
  const id = state.jobId;
  if (!id) throw new Error("Сначала откройте задание.");
  if ($("export-1c-check").dataset.state !== "ready") return;
  let response;
  try { response = await fetch(`/api/jobs/${encodeURIComponent(id)}/export?format=1c`); }
  catch (_) {
    if (id !== state.jobId) return;
    oneCExport.check(id);
    throw new Error("Не удалось связаться с локальным сервером.");
  }
  if (id !== state.jobId) return;
  if (!response.ok) {
    // Между открытием и скачиванием могли измениться правки или доступность исходника.
    const body = await response.json().catch(() => ({}));
    if (id !== state.jobId) return;
    oneCExport.check(id);
    const message = body.detail?.blockers?.[0]?.message || errorMessage(body, response);
    throw new Error(`Файл для 1С не создан. ${message} Проверьте раздел над фильтрами.`);
  }
  const blob = await response.blob();
  if (id !== state.jobId) return;
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a"); link.href = url; link.download = `kl_to_1c_${id.slice(0, 8)}.txt`;
  document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  announce(`Файл для 1С сформирован. Операций: ${response.headers.get("X-Exported-Operations")}.`);
}
async function clearJob() {
  ++openJobRevision;
  oneCExport.clear();
  toggleSource(false);
  resetFilters();
  clearRulesPreview();
  $("result-section").hidden = $("link-result").hidden = true;
  state.job = null; state.jobId = null; state.jobResult = null; state.jobOffset = 0; state.sourceLines = null;
  $("job-id").value = "";
  $("result").textContent = "Документ и связанные задания удалены."; $("result").classList.add("empty");
  $("source-panel").textContent = "Исходный документ удалён."; $("source-panel").classList.add("empty");
  $("result-actions").hidden = true; $("correction-area").hidden = true;
  $("categories").hidden = true; $("categories").replaceChildren();
  await loadHistory();
}
async function deleteDocument() {
  if (!state.job) throw new Error("Сначала откройте задание.");
  const documentId = state.job.document_id, jobId = state.jobId;
  const name = state.job.filename || documentId;
  if (!window.confirm(`Удалить «${name}» из BankStat?\n\n` +
      "Сохранённая копия, связанные задания, результаты и исправления будут удалены безвозвратно. " +
      "Исходный файл на диске и отдельные загрузки, включая повторную обработку, останутся.")) return;
  await request(`/api/documents/${encodeURIComponent(documentId)}`, {method:"DELETE"});
  document.dispatchEvent(new CustomEvent("bankstat:document-deleted", {detail: {documentId, jobId}}));
  if (state.job?.document_id === documentId) await clearJob();
  else await loadHistory();
  announce("Документ и связанные задания удалены.");
}
async function accept() {
  const id = state.jobId;
  await request(`/api/jobs/${encodeURIComponent(id)}/accept`,{method:"POST"});
  if (state.jobId !== id) return;
  await openJob(id, historyState.offset, false);
  if (state.jobId === id) announce($("export-1c-check").dataset.state === "blocked"
    ? "Результат принят. Для выгрузки в 1С по-прежнему нужно устранить ошибки." : "Результат принят.");
}
function syncCorrectionHint() {
  const hints = {
    document_date: "Дата платёжного документа, не дата операции. Формат: ДД.ММ.ГГГГ.",
    posting_date: "Дата операции по выписке. Формат: ДД.ММ.ГГГГ.",
    document_number: "Номер из платёжного документа, не номер строки и не код авторизации.",
    direction: "Укажите «Приход» или «Расход».",
    amount: "Сумма без знака, например 1250,50."
  };
  $("correction-help").textContent = hints[$("correction-field").value] || "";
}
function prepareCorrection(number, field = "") {
  const index = $("correction-index"), select = $("correction-field");
  if (index.value !== String(number) || (field && field !== select.value)) {
    $("correction-value").value = $("correction-reason").value = "";
  }
  index.value = String(number);
  if (field) select.value = field;
  syncCorrectionHint();
  $("correction-area").open = true;
  (field ? $("correction-value") : select).focus({preventScroll: true});
  $("correction-area").scrollIntoView({block: "start"});
}
function correctionValue(field, raw) {
  // Принимаем привычную запись без смены смысла значения в API.
  if (["posting_date", "document_date"].includes(field)) {
    const value = raw.replace(/^(\d{2})\.(\d{2})\.(\d{4})$/, "$3-$2-$1");
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) throw new Error("Укажите дату в формате ДД.ММ.ГГГГ, например 25.07.2025.");
    return value;
  }
  if (field === "direction") {
    const value = raw.toLowerCase();
    if (["приход", "поступление", "inflow"].includes(value)) return "inflow";
    if (["расход", "списание", "outflow"].includes(value)) return "outflow";
    throw new Error("Для направления укажите «Приход» или «Расход».");
  }
  if (field === "amount") {
    if (!/^\d+(?:[,.]\d{1,2})?$/.test(raw)) throw new Error("Укажите сумму без знака и разделителей тысяч, например 1250,50.");
    return raw.replace(",", ".");
  }
  return raw;
}
async function correct() {
  if (!state.jobId) throw new Error("Сначала откройте задание.");
  const id = state.jobId;
  const index = Number($("correction-index").value);
  const raw = $("correction-value").value.trim(), reason = $("correction-reason").value.trim();
  const field = $("correction-field").value;
  const author = ($("correction-author")?.value || "").trim() || "Оператор";
  if (!Number.isInteger(index) || index < 1 || !raw || !reason) throw new Error("Укажите номер операции, новое значение и причину.");
  const value = correctionValue(field, raw);
  await request(`/api/jobs/${encodeURIComponent(id)}/corrections`, {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({transaction_index:index - 1,field,value,reason,author})});
  if (state.jobId !== id) return;
  $("correction-value").value = $("correction-reason").value = "";
  await openJob(id, historyState.offset, false);
  if (state.jobId === id) announce($("export-1c-check").dataset.state === "blocked"
    ? "Исправление сохранено. Для выгрузки в 1С остались ошибки. Нажмите «Что мешает выгрузке?»."
    : "Исправление сохранено. Сверьте результат и нажмите «Принять результат».");
}
async function rerun() { const job = await request(`/api/jobs/${encodeURIComponent(state.jobId)}/rerun`,{method:"POST"}); await openJob(job.job_id, 0); announce("Создано новое задание обработки."); }
function bind(id, fn) { $(id).addEventListener("click", () => action($(id), fn)); }
$("format").addEventListener("change",updateFormat);
$("template").addEventListener("change",() => action($("template"),() => loadVersions()));
$("version").addEventListener("change", () => { useVersion(); updateTemplateExport(); });
function markConfigChange(event) {
  // Счёт текущего файла сервер принимает отдельно от неизменяемой версии (?account=…).
  if (event.target.id === "account" && selectedVersion()) return;
  // Перелистывание PDF и выбор инструмента не меняют параметры извлечения.
  if (!["pdf-page-number", "region-field", "template-name", "matcher-markers"].includes(event.target.id)) state.formDirty = true;
}
$("builder").addEventListener("input", markConfigChange);
$("builder").addEventListener("change", markConfigChange);
let lastSelectedFile;
$("file").addEventListener("change", () => {
  const file = $("file").files[0];
  const replacing = lastSelectedFile && file !== lastSelectedFile;
  lastSelectedFile = file;
  state.pdfDrag = null;
  setPdfMode("area");
  $("pdf-page-number").removeAttribute("max");
  if (replacing) {
    $("template").value = "";
    $("template-name").value = $("matcher-markers").value = "";
    state.versions = [];
    selectOptions($("version"), [], "Без версии");
    fillConfig({});
    updateTemplateExport();
  }
  for (const id of ["process", "detect", "inspect"]) $(id).disabled = !file;
  $("file-caption").textContent = file?.name || "Выберите файл или перетащите его сюда";
  $("file-info").textContent = file ? `${Math.max(1, Math.ceil(file.size / 1024))} КБ · Нажмите, чтобы заменить` : "CSV, PDF или 1С:КлиентБанк (.txt) · до 10 МБ";
  $("preview-result").textContent = "Предпросмотр покажет операции, ошибки и обязательные поля до сохранения.";
  $("preview-result").classList.add("empty");
  announce("");
});
$("file").addEventListener("change",() => { state.file = null; state.format = null; state.headers = []; state.sampleRows = []; if (state.previewUrl) URL.revokeObjectURL(state.previewUrl); state.previewUrl = null; if (state.pdfImageUrl) URL.revokeObjectURL(state.pdfImageUrl); state.pdfImageUrl = null; state.pdfWidth = 0; state.pdfHeight = 0; state.pdfPageCount = 0; $("pdf-visual-stage").hidden = true; $("pdf-page-total").textContent = ""; $("pdf-page-number").value = "1"; syncPdfNavButtons(); $("detection").textContent = "Файл выбран. Нажмите «Определить формат»."; $("detection").classList.add("empty"); $("structure").textContent = "Покажите строки файла, чтобы назначить значения столбцов."; $("structure").classList.add("empty"); mappingOptions(); });
bind("detect",detect); bind("inspect", async () => { if (await inspectStructure()) $("builder").open = true; }); bind("preview",preview); bind("save-version",saveVersion); bind("test-version",testVersion); bind("activate",activate); bind("process",process);
bind("pdf-open-page",openPdfVisual);
bind("pdf-prev-page", async () => {
  const current = Number($("pdf-page-number").value) || 1;
  if (current > 1) { $("pdf-page-number").value = String(current - 1); await openPdfVisual(); }
});
bind("pdf-next-page", async () => {
  const current = Number($("pdf-page-number").value) || 1;
  if (!state.pdfPageCount || current < state.pdfPageCount) { $("pdf-page-number").value = String(current + 1); await openPdfVisual(); }
});
$("pdf-select-area").addEventListener("click",() => setPdfMode("area"));
$("pdf-add-split").addEventListener("click",() => setPdfMode("split"));
$("pdf-remove-split").addEventListener("click",() => {
  const values = pdfSplits();
  if (!values.length) return;
  values.pop(); $("column-splits").value = values.join("; ");
  state.formDirty = true;
  renderPdfOverlay();
});
for (const id of ["bbox-left","bbox-top","bbox-right","bbox-bottom"]) $(id).addEventListener("input",renderPdfOverlay);
$("column-splits").addEventListener("input",() => { if ($("column-splits").value.trim()) $("table-strategy").value = "manual"; renderPdfOverlay(); });
$("pdf-visual-overlay").addEventListener("pointerdown",pdfPointerDown);
$("pdf-visual-overlay").addEventListener("pointermove",pdfPointerMove);
$("pdf-visual-overlay").addEventListener("pointerup",pdfPointerUp);
$("pdf-visual-overlay").addEventListener("pointercancel",pdfPointerUp);
bind("open-job",() => openJob($("job-id").value.trim())); bind("accept",accept); bind("rerun",rerun);
bind("refresh-history", () => loadHistory());
$("job-id").addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.isComposing && !$("open-job").disabled) {
    event.preventDefault();
    $("open-job").click();
  }
});
bind("back-to-history", async () => {
  const id = state.jobId;
  const findButton = () => [...$("history").querySelectorAll("[data-history-job]")]
    .find(item => item.dataset.historyJob === id);
  let button = findButton();
  if (!button && id) {
    // После большого пакета выбранная запись может быть не на первой странице.
    const recent = await request("/api/jobs?limit=100");
    if (state.jobId !== id) return;
    const position = recent.items.findIndex(item => item.id === id);
    if (position >= 0) {
      await loadHistory(Math.floor(position / historyState.limit) * historyState.limit);
      if (state.jobId !== id) return;
      button = findButton();
    }
  }
  const target = button || $("refresh-history");
  target.focus({preventScroll:true});
  target.scrollIntoView({block:"center"});
});
document.querySelectorAll('a[href="#rules-section"]').forEach(link => link.addEventListener("click", () => {
  $("rules-section").open = true;
}));
$("history").addEventListener("click", event => {
  const openButton = event.target.closest("[data-history-job]");
  if (openButton) { action(openButton, () => openJob(openButton.dataset.historyJob)); return; }
  const pageButton = event.target.closest("[data-history-offset]");
  if (pageButton && !pageButton.disabled) action(pageButton, () => loadHistory(Number(pageButton.dataset.historyOffset)));
});
$("history").addEventListener("change", event => {
  const limitSelect = event.target.closest("[data-history-limit]");
  if (!limitSelect) return;
  historyState.limit = Number(limitSelect.value) || HISTORY_PAGE_SIZE;
  loadHistory(0);
});
$("correction-index").addEventListener("input", () => {
  $("correction-value").value = $("correction-reason").value = "";
});
$("correction-field").addEventListener("change", () => {
  $("correction-value").value = $("correction-reason").value = "";
  syncCorrectionHint();
});
bind("correct",correct); bind("delete-document",deleteDocument);
bind("export-1c",export1c);
$("pdf-first-area").addEventListener("click",() => setPdfMode("first"));
$("pdf-region").addEventListener("click",() => setPdfMode("region"));
$("first-page-bbox").addEventListener("input",renderPdfOverlay);
$("pdf-page-number").addEventListener("change", () => {
  syncPdfNavButtons();
  if (state.pdfPageCount && $("file").files[0]) action($("pdf-open-page"), openPdfVisual);
  else renderPdfOverlay();
});
$("import-template").addEventListener("change",() => action($("import-template"),importTemplate));
$("template").addEventListener("change",() => {
  updateTemplateExport();
  if (!$("template").value) {
    // «Новый шаблон» начинается с чистой формы, а не с правил предыдущей версии.
    fillConfig({unsigned_direction: "unknown"}); $("template-name").value = ""; $("matcher-markers").value = "";
    $("statement-currency").value = ""; for (const [id] of pdfMetadataInputs) $(id).value = "";
  }
});
bind("rule-add",() => {
  state.rules = [...(state.rules.length ? readRules() : []), {category:"", keywords:[], direction:"any", fields:["purpose","payee","payer"]}];
  clearRulesPreview(); renderRules();
  $("rules-table").tBodies[0].lastElementChild?.querySelector("[data-key=category]")?.focus();
});
$("rules-table").addEventListener("input", clearRulesPreview);
bind("rules-preview",previewRules); bind("rules-save",saveRules);
$("rules-table").addEventListener("click", event => {
  const remove = event.target.closest("[data-rule-delete]"), up = event.target.closest("[data-rule-up]");
  if (!remove && !up) return;
  const rules = [...$("rules-table").tBodies[0].rows].map(row => ({category: row.querySelector('[data-key="category"]').value, keywords: row.querySelector('[data-key="keywords"]').value.split(";").map(v => v.trim()).filter(Boolean), direction: row.querySelector('[data-key="direction"]').value, fields: [...row.querySelectorAll("input[data-field]:checked")].map(i => i.dataset.field)}));
  if (remove) rules.splice(Number(remove.dataset.ruleDelete), 1);
  else { const index = Number(up.dataset.ruleUp); if (index > 0) [rules[index - 1], rules[index]] = [rules[index], rules[index - 1]]; }
  state.rules = rules; clearRulesPreview(); renderRules();
});
$("result").addEventListener("click", event => {
  const edit = event.target.closest("[data-edit-index]");
  if (edit) { prepareCorrection(edit.dataset.editIndex); return; }
  const pageButton = event.target.closest("[data-page-offset]");
  if (pageButton && !pageButton.disabled) { action(pageButton, () => pageFromControls(Number(pageButton.dataset.pageOffset), true)); return; }
  const jump = event.target.closest(".source-jump");
  if (jump) showSourceReference(jump.dataset);
});
$("result").addEventListener("change", event => {
  const limitSelect = event.target.closest("[data-page-limit]");
  if (!limitSelect) return;
  state.pageSize = Number(limitSelect.value) || PAGE_SIZE;
  if (state.jobId) action(limitSelect, async () => {
    if (await pageFromControls(0)) $("result").querySelector("[data-page-limit]")?.focus({preventScroll:true});
  });
});
// Стрелки только перемещают фокус между вкладками. Enter или пробел открывают выбранную вкладку.
document.querySelector(".top-tabs").addEventListener("keydown", event => {
  if (event.altKey || event.ctrlKey || event.metaKey || event.isComposing || event.defaultPrevented) return;
  const tabs = Array.from(event.currentTarget.querySelectorAll('[role="tab"]'));
  const index = tabs.indexOf(event.target);
  if (index < 0) return;
  const next = {ArrowLeft: (index + tabs.length - 1) % tabs.length,
                ArrowRight: (index + 1) % tabs.length, Home: 0, End: tabs.length - 1}[event.key];
  if (!Number.isInteger(next)) return;
  event.preventDefault();
  tabs[next].focus();
});
$("tab-btn-workspace").addEventListener("click", returnFromGuide);
$("tab-btn-guide").addEventListener("click", event => switchTab("guide", {opener: event.currentTarget}));
$("guide-back-workspace").addEventListener("click", returnFromGuide);
$("guide-search").addEventListener("input", event => {
  filterGuide(event.target.value);
  window.scrollTo({top: 0, behavior: "instant"});
});
document.addEventListener("keydown", event => {
  if (state.activeTab !== "guide" || event.key !== "Escape" || event.isComposing || event.defaultPrevented) return;
  event.preventDefault();
  if (!event.repeat) returnFromGuide();
}, {capture: true});
document.addEventListener("click", event => {
  const opener = event.target.closest("[data-guide-target], [data-open-tab='guide']");
  const toc = event.target.closest(".guide-toc a[href^='#']");
  if (!opener && !toc) return;
  event.preventDefault();
  switchTab("guide", {opener, scrollTarget: toc ? toc.hash.slice(1) : opener.dataset.guideTarget});
});
function readGuideLocation() {
  const hash = location.hash.slice(1);
  if (hash === "guide" || hash.startsWith("guide-")) {
    switchTab("guide", {pushHistory: false, scrollTarget: hash});
  } else if (state.activeTab === "guide") {
    switchTab("workspace", {pushHistory: false});
  }
}
window.addEventListener("popstate", readGuideLocation);
readGuideLocation();

syncPdfNavButtons();
updateFormat(); mappingOptions(); loadTemplates().catch(error => announce(error.message,true)); loadRules().catch(error => announce(error.message,true)); loadHistory();
