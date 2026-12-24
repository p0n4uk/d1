"use strict";

// Импорт, проверка человеком и допуск к выгрузке — три независимых состояния.
const oneCExport = (function oneCExportPanel() {
  const panel = $("export-1c-check");
  const button = $("export-1c");
  const reason = $("export-1c-reason");
  let pending = null;

  function syncButton() {
    button.disabled = panel.dataset.state !== "ready" || button.classList.contains("is-busy");
  }

  function display(status, title, content = "", link = "") {
    panel.dataset.state = status;
    panel.setAttribute("aria-busy", String(status === "checking"));
    $("export-1c-title").textContent = title;
    $("export-1c-next").innerHTML = link;
    $("export-1c-info").innerHTML = content;
    reason.hidden = status === "ready";
    reason.disabled = status === "checking";
    reason.textContent = {
      blocked: "Что мешает выгрузке?", checking: "Проверяем реквизиты…",
      review: "Нужно подтверждение", unavailable: "Проверка не завершена"
    }[status] || "";
    syncButton();
  }

  function focusOn(element, block = "center") {
    element.focus({preventScroll: true});
    element.scrollIntoView({block});
  }

  const count = value => value.toLocaleString("ru-RU");
  const plainButton = (target, label) =>
    `<button type="button" class="text-btn" data-export-go="${target}">${label}</button>`;

  function examples(issue) {
    if (!issue.examples?.length) return "";
    const rows = issue.examples.map(({operation, field, page, editable: allowed}) => {
      const editable = allowed !== false && field && Array.from($("correction-field").options).some(option => option.value === field);
      const label = `Операция №${esc(operation)}${page ? ` · стр. ${esc(page)}` : ""}`;
      const edit = editable ? `<button type="button" data-export-edit="${esc(operation)}"
        data-export-field="${esc(field)}" aria-label="Исправить поле «${esc(Object.fromEntries(fields)[field])}» в операции ${esc(operation)}">Исправить</button>` : "";
      return `<span><button type="button" class="text-btn" data-export-operation="${esc(operation)}">${label}</button>${edit}</span>`;
    });
    return `<div class="export-examples">${rows.join("")}</div>`;
  }

  function problem(issue, showCount) {
    const n = showCount && issue.count ? ` <span class="export-affected">Операций: ${count(issue.count)}</span>` : "";
    const linked = examples(issue);
    const extra = linked && issue.count > 3
      ? `<details><summary>Примеры операций (${issue.examples.length})</summary>${linked}</details>` : linked;
    return `<li><strong>${esc(issue.message)}</strong>${n}
      ${issue.action ? `<p>${esc(issue.action)}</p>` : ""}${extra}</li>`;
  }

  function blockers(report) {
    const issues = report.blockers.map(issue => issue.code === "owner_account_invalid"
      ? {...issue, message: "Не удалось определить корректный счёт владельца выписки."} : issue);
    const total = report.operation_count;
    const affected = report.blocked_operation_count;
    // Одна операция может попасть в несколько групп. Число затронутых строк приходит с сервера.
    const scope = affected ? `<span class="export-affected">Затронуто операций: ${count(affected)} из ${count(total)}</span>` : "";
    const allMissing = code => issues.find(issue => issue.code === code && issue.count === total);
    const dates = allMissing("document_date_missing"), numbers = allMissing("document_number_missing");
    let lead = "", remaining = issues;
    if (total > 1 && dates && numbers) {
      // При массовом пропуске не отправляем человека исправлять тысячи строк вручную.
      lead = `<p><strong>Нет даты и номера платёжного документа.</strong>
        ${state.jobResult.format === "pdf" ? "Дата операции и код авторизации не заменяют эти реквизиты." : "Дата операции не заменяет дату документа."}</p>
        <p>Проверьте колонки шаблона. Если реквизитов нет в исходнике, скачайте в банке выписку «1С:КлиентБанк».</p>
        <details><summary>Примеры по полям</summary><div class="export-examples-wrap">
          <div>Дата документа${examples(dates)}</div><div>Номер документа${examples(numbers)}</div>
        </div></details>`;
      remaining = issues.filter(issue => issue !== dates && issue !== numbers);
    }
    const maxVisible = lead ? 1 : 2;
    const list = groups => groups.length ? `<ul class="export-problems">${groups.map(issue => problem(issue, issues.length > 1 && total > 1)).join("")}</ul>` : "";
    const more = remaining.length > maxVisible ? `<details><summary>Другие причины: ${remaining.length - maxVisible}</summary>
      ${list(remaining.slice(maxVisible))}</details>` : "";
    const diagnostics = state.jobResult.issues?.length ? plainButton("diagnostics", "К диагностике импорта") : "";
    return `${scope}${lead}${list(remaining.slice(0, maxVisible))}${more}
      <div class="export-alternatives">Можно сохранить результат:
        <a download href="/api/jobs/${encodeURIComponent(state.jobId)}/export?format=csv">Скачать CSV</a>
        <a download href="/api/jobs/${encodeURIComponent(state.jobId)}/export?format=json">Скачать JSON</a>${diagnostics}
      </div>`;
  }

  function render(report) {
    const warnings = (report.warnings || []).map(item =>
      `<p class="export-warning"><strong>Предупреждение · не мешает выгрузке.</strong> ${esc(item.message)} ${esc(item.action)}</p>`).join("");
    if (!report.ready) {
      display("blocked", "Выгрузка в 1С недоступна", blockers(report) + warnings,
        '<button type="button" class="help-link" data-guide-target="guide-export-1c">Требования 1С</button>');
    } else if (report.requires_confirmation) {
      display("review", "Перед выгрузкой в 1С подтвердите результат",
        `<p>Сверьте операции и исправления с исходником, затем нажмите «Принять результат».</p>${warnings}`,
        plainButton("accept", "К подтверждению"));
    } else {
      display("ready", "Готово к выгрузке в 1С", warnings, plainButton("export-1c", "К выгрузке"));
    }
  }

  /** Поздний ответ по старой выписке или до сохранения правки не должен разрешить экспорт. */
  async function check(id) {
    pending?.abort();
    reconciliation.clear();
    const current = pending = new AbortController();
    display("checking", "Проверяем реквизиты для 1С…");
    const timeout = setTimeout(() => current.abort(), 60000);
    try {
      const snapshot = await request(`/api/jobs/${encodeURIComponent(id)}/reconciliation`, {signal: current.signal});
      if (current !== pending || state.jobId !== id) return;
      const result = snapshot.export;
      if (typeof result?.ready !== "boolean" || typeof result.requires_confirmation !== "boolean" ||
          !Array.isArray(result.blockers) || result.ready !== !result.blockers.length) {
        throw new Error("Сервер не вернул результат проверки.");
      }
      render(result);
      reconciliation.render(snapshot);
      document.dispatchEvent(new CustomEvent("bankstat:checked", {detail: {jobId: id, report: result}}));
    } catch (error) {
      if (current !== pending || state.jobId !== id) return;
      const message = current.signal.aborted ? "Проверка заняла больше минуты." : error.message;
      reconciliation.failed(message);
      document.dispatchEvent(new CustomEvent("bankstat:checked", {detail: {jobId: id, report: null}}));
      display("unavailable", "Не удалось проверить готовность к выгрузке в 1С",
        `<p>${esc(message)} При необходимости сохраните результат в CSV или JSON.</p>`,
        plainButton("retry", "Повторить проверку"));
    } finally {
      clearTimeout(timeout);
      if (pending === current) pending = null;
    }
  }

  /** Номер примера относится ко всей выписке, а не к позиции на странице после фильтрации. */
  async function showOperation(number) {
    const id = state.jobId;
    const find = () => $("result").querySelector(`[data-edit-index="${number}"]`);
    const changed = Boolean(state.filterQuery);
    if (!find() || $("filter-note").classList.contains("invalid")) {
      resetFilters();
      const page = Math.floor((number - 1) / state.pageSize);
      if (!await loadJobPage(page * state.pageSize) || id !== state.jobId) return;
      if (changed) announce(`Чтобы показать операцию №${number}, фильтры сброшены.`);
    }
    const row = find();
    if (!row) throw new Error("Не удалось открыть операцию. Откройте выписку заново.");
    const source = row.closest("tr").querySelector(".source-jump");
    if (source) showSourceReference(source.dataset);
    focusOn(row);
  }

  reason.addEventListener("click", () => focusOn(panel, "start"));
  panel.addEventListener("click", event => {
    const target = event.target.closest("button");
    if (!target) return;
    const {exportGo, exportOperation, exportEdit, exportField} = target.dataset;
    if (exportOperation) return action(target, () => showOperation(Number(exportOperation)));
    if (exportEdit) return prepareCorrection(exportEdit, exportField);
    if (exportGo === "retry") return check(state.jobId);
    if (exportGo === "diagnostics") {
      const diagnostic = $("result").querySelector(".diagnostics");
      if (diagnostic) {
        diagnostic.open = true;
        focusOn(diagnostic.querySelector("summary"));
      } else {
        announce("Чтобы увидеть диагностику импорта, исправьте или сбросьте фильтры.", true);
      }
    } else if (exportGo) {
      focusOn($(exportGo));
    }
  });

  function clear() {
    pending?.abort();
    pending = null;
    reconciliation.clear();
    display("checking", "");
  }

  return {check, clear, syncButton, showOperation};
})();
