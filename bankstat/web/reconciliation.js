"use strict";

// Сверка и допуск к выгрузке приходят одним ответом для одной версии задания.
// Фильтры и пагинация меняют список операций, но не контрольные суммы файла.
const reconciliation = (() => {
  const panel = $("reconciliation");
  const totals = $("reconciliation-totals");
  const exportPanel = $("export-1c-check");
  const labels = {income: "Приход", expense: "Расход", closing_balance: "Остаток на конец"};
  const money = value => esc(displayAmount(value));
  const statusText = {
    ok: "Итоги совпадают", mismatch: "Есть расхождения",
    partial: "Сверено", unavailable: "Недостаточно данных"
  };
  const helper = document.createElement("div");
  helper.className = "reconcile-format";
  exportPanel.append(helper);

  // Номер записи не всегда совпадает с физической строкой в исходном файле.
  function sourceLink(source, caption, context = "") {
    if (!source) return caption;
    const {page, line, coordinates} = source;
    const pdf = source.kind === "pdf";
    const position = pdf ? page : line;
    if (!Number.isSafeInteger(position) || position < 1) return caption;
    const where = pdf ? "страница " + page : "строка " + line;
    const title = esc((context ? context + " · " : "") + "Открыть исходник, " + where);
    const coords = Array.isArray(coordinates) ? coordinates.join(",") : "";
    return '<button type="button" class="reconcile-link" data-reconcile-source ' +
      'data-page="' + esc(page ?? "") + '" data-line="' + esc(line ?? "") +
      '" data-column="' + esc(context || source.column) + '" data-coords="' + esc(coords) +
      '" title="' + title + '" aria-label="' + title + '">' +
      (caption || (pdf ? "Стр. " : "Строка ") + position) + '</button>';
  }

  function tableRow(check) {
    const {key, status, expected, actual, diff} = check;
    const name = labels[key];
    const value = expected == null ? "—" : sourceLink(check.source, money(expected), name + ": " + displayAmount(expected));
    // Не переводим значения в Number: Decimal с сервера может быть точнее JS-числа.
    const delta = status === "unavailable" || diff == null ? "—" :
      (status === "mismatch" && !String(diff).startsWith("-") ? "+" : "") + money(diff);
    return '<tr data-check="' + esc(key) + '" data-status="' + esc(status) + '">' +
      '<th scope="row">' + esc(name) + '</th><td data-value="expected">' + value + '</td>' +
      '<td data-value="actual">' + money(actual) + '</td><td data-value="diff">' + delta + '</td></tr>';
  }

  function comparison(data) {
    const currency = data.currency ? " · " + esc(data.currency) : "";
    const html = '<div class="reconcile-grid" role="region" aria-label="Сравнение итогов" tabindex="0">' +
      '<table><thead><tr><th scope="col">Итог' + currency + '</th><th scope="col">В выписке</th>' +
      '<th scope="col">По операциям</th><th scope="col" title="По операциям минус в выписке">Отклонение</th></tr></thead>' +
      '<tbody>' + data.checks.map(tableRow).join("") + '</tbody></table></div>';
    return data.status !== "unavailable" ? html :
      '<details id="reconciliation-values"><summary>Суммы по полям</summary>' + html + '</details>';
  }

  function explanation(data) {
    const {income, expense, closing_balance: closing} = Object.fromEntries(data.checks.map(item => [item.key, item.actual]));
    const opening = data.opening_balance;
    const notes = [];
    if ([opening, income, expense, closing].every(value => value != null)) {
      const first = sourceLink(data.opening_source, money(opening), "Остаток на начало: " + displayAmount(opening));
      notes.push('<span class="reconcile-equation">Остаток на конец: ' + first + " + " +
        money(income) + " − " + money(expense) + " = <strong>" + money(closing) + "</strong></span>");
    } else if (opening != null) {
      notes.push("Остаток на начало: " + sourceLink(data.opening_source, money(opening), "Остаток на начало: " + displayAmount(opening)));
    }
    if (data.status === "mismatch") notes.push("Отклонение: сумма по операциям минус сумма в выписке.");
    const reasons = [...new Set(data.checks.filter(row => row.status === "unavailable").map(row => row.reason).filter(Boolean))];
    if (reasons.length) notes.push(esc(reasons.join(" ")));
    return notes.length ? '<div class="reconcile-note">' + notes.join("<br>") + '</div>' : "";
  }

  function notice(alert) {
    const count = alert.count > 1 ? ' <span>Случаев: ' + esc(alert.count) + '</span>' : "";
    const links = (alert.examples || []).map(({operation, page}) =>
      '<button type="button" class="reconcile-link" data-reconcile-operation="' + esc(operation) + '">' +
      'Операция №' + esc(operation) + (page ? ' · стр. ' + esc(page) : "") + '</button>');
    if (!links.length && alert.source) links.push(sourceLink(alert.source, ""));
    return '<li data-code="' + esc(alert.code) + '"><strong>' + esc(alert.message) + '</strong>' + count +
      (alert.action ? '<p>' + esc(alert.action) + '</p>' : "") +
      (links.length ? '<div class="reconcile-links">' + links.join("") + '</div>' : "") + '</li>';
  }

  function notices(data) {
    // Результат проверки реквизитов и её подсказки уже показаны в колонке 1С.
    const shown = new Set((data.export.warnings || []).map(issue => issue.code));
    const extra = data.alerts.filter(alert => alert.kind === "warning" && !shown.has(alert.code));
    if (!extra.length) return "";
    return '<details id="reconciliation-notices"><summary>Нужно проверить' +
      (extra.length === 1 ? ' <span>· ' + esc(extra[0].message) + '</span>' : ' · замечаний: ' + extra.length) +
      '</summary><ul>' + extra.map(notice).join("") + '</ul></details>';
  }

  function render(data) {
    const {status, checks} = data;
    if (!Object.hasOwn(statusText, status) || !Array.isArray(checks) || checks.length !== 3 ||
        !Array.isArray(data.alerts) || !Object.keys(labels).every(key => checks.some(item => item.key === key))) {
      throw new Error("Не удалось получить контрольные суммы выписки.");
    }
    const passed = checks.filter(check => check.status === "ok").length;
    const label = status === "partial" ? statusText[status] + ": " + passed + " из " + checks.length : statusText[status];
    const header = '<div class="reconcile-heading"><h3>Сверка выписки</h3>' +
      '<span class="reconcile-status" role="status">' + label + '</span>' +
      '<span class="reconcile-count">Всего операций: ' + esc(data.operation_count) + '</span></div>';
    totals.dataset.status = status;
    totals.innerHTML = header + comparison(data) + explanation(data) + notices(data);
    totals.setAttribute("aria-busy", "false");
    helper.replaceChildren();
    if (data.export.ready && !data.export.requires_confirmation) {
      helper.innerHTML = '<strong>1С:КлиентБанк</strong> · 1.03 · Windows-1251' +
        '<p>В файл войдут все операции независимо от фильтров. Загрузите полученный файл в 1С.</p>';
    }
  }

  function clear() {
    totals.dataset.status = "checking";
    totals.setAttribute("aria-busy", "true");
    totals.textContent = "Сверяем итоги выписки…";
    helper.replaceChildren();
    $("reconciliation-return")?.remove();
  }

  function failed() {
    totals.dataset.status = "error";
    totals.setAttribute("aria-busy", "false");
    totals.textContent = "Итоги не проверены. Повторите проверку в блоке выгрузки.";
    helper.replaceChildren();
  }

  // К сверке можно вернуться с той же позиции, включая раскрытое замечание.
  function rememberOrigin(origin) {
    const close = $("source-close");
    if (!close) return;
    $("reconciliation-return")?.remove();
    const back = document.createElement("button");
    back.id = "reconciliation-return";
    back.type = "button";
    back.className = "text-btn";
    back.textContent = "К сверке";
    back.addEventListener("click", () => {
      const target = origin.isConnected && origin.getClientRects().length ? origin : exportPanel;
      target.focus({preventScroll: true});
      target.scrollIntoView({block: "center"});
    });
    close.before(back);
    return back;
  }

  panel.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.hasAttribute("data-reconcile-source")) {
      showSourceReference(button.dataset);
      rememberOrigin(button)?.focus({preventScroll: true});
    } else if (button.dataset.reconcileOperation) {
      rememberOrigin(button);
      action(button, () => oneCExport.showOperation(Number(button.dataset.reconcileOperation)));
    } else if (button.dataset.exportOperation) {
      rememberOrigin(button);
    }
  });

  return {render, clear, failed};
})();
