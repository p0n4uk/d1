"use strict";
// Uses the workspace's local request, escaping and decimal display helpers.
(function analytics() {
  const panel = $("analytics-panel");
  const report = $("analytics-report");
  const picker = $("analytics-picker");
  const status = $("analytics-status");
  const search = $("analytics-search");
  const pageSize = 8;
  const maxJobs = 20;
  let revision = 0;
  let applied = [];
  let selected = new Set();
  let historyRows = [];
  let historyTotal = null;
  let offset = 0;

  const money = value => esc(displayAmount(value));
  const period = value => value ? esc(value.split("-").reverse().join(".")) : "Дата неизвестна";
  const range = item => item.date_from === item.date_to ? period(item.date_from)
    : `${period(item.date_from)} – ${period(item.date_to)}`;
  const sumHeader = "<th>Приход</th><th>Расход</th><th>Разница</th>";
  const sumCells = item => `<td>${money(item.inflow)}</td><td>${money(item.outflow)}</td><td>${money(item.net)}</td>`;

  // Use approximate numbers for bar lengths only. All printed amounts stay decimal strings.
  function bar(value, max, kind) {
    const ratio = Number(value) / max;
    const width = Number.isFinite(ratio) ? Math.min(100, Math.max(0, 100 * ratio)) : 0;
    return `<i aria-hidden="true" class="analytics-bar ${kind}" style="width:${width}%"></i>`;
  }

  function trends(group) {
    const unit = group.trend_unit === "day" ? "дням" : "месяцам";
    if (!group.trend.length) return `<p class="hint">Для динамики нужны операции с датой и суммой.</p>`;
    const largest = group.trend.reduce((max, row) => Math.max(max, Number(row.inflow), Number(row.outflow)), 0);
    const heading = `Динамика по ${unit}`;
    return `<h4>${heading}</h4>
      <div class="analytics-scroll" tabindex="0" role="region" aria-label="${heading}">
        <table class="analytics-trend">
          <thead><tr><th>Период</th>${sumHeader}</tr></thead>
          <tbody>${group.trend.map(row => `<tr><th scope="row">${period(row.period)}</th>
            <td>${money(row.inflow)}${bar(row.inflow, largest, "income")}</td>
            <td>${money(row.outflow)}${bar(row.outflow, largest, "expense")}</td>
            <td>${money(row.net)}</td></tr>`).join("")}</tbody>
        </table>
      </div>
      <p class="hint">Только периоды с операциями. Шкала прихода и расхода общая.</p>`;
  }

  function categories(group) {
    const rows = group.top_categories;
    return `<h4>Крупнейшие статьи расхода</h4>
      <div class="analytics-categories">${rows.length ? rows.map(row => `<div>
        <span>${esc(row.category || "Без категории")} <small>× ${esc(row.count)}</small></span>
        <strong>${money(row.outflow)}</strong>
        ${bar(row.outflow, group.outflow, "expense")}
      </div>`).join("") : `<p class="hint">Нет списаний с известной суммой.</p>`}</div>
      ${rows.length ? `<p class="hint">До пяти категорий. Полоса показывает долю всех списаний в этой валюте.</p>` : ""}`;
  }

  function comparison(group, jobs) {
    if (jobs.length < 2) return "";
    const rows = jobs.map(job => {
      if (!job.included || (group.source_job_id && group.source_job_id !== job.job_id)) return "";
      const totals = job.by_currency.find(item => item.currency === group.currency);
      return totals ? `<tr><th scope="row">${esc(job.filename)}<small>${range(job)}</small></th>${sumCells(totals)}</tr>` : "";
    }).join("");
    return `<h4>По выпискам</h4>
      <div class="analytics-scroll" role="region" aria-label="Сравнение выписок" tabindex="0">
        <table class="analytics-comparison">
          <thead><tr><th>Файл и период</th>${sumHeader}</tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`;
  }

  function largestRows(group, jobs) {
    if (!group.largest_outflows.length) return "";
    const rows = group.largest_outflows.map(item => {
      const job = jobs.find(job => job.job_id === item.job_id);
      const source = jobs.length > 1 ? `${esc(job?.filename)} · ` : "";
      const label = item.payee || item.purpose || item.category || "Без описания";
      const purpose = item.payee && item.purpose ? `<small>${esc(item.purpose)}</small>` : "";
      return `<li><div>${esc(label)}${purpose}
        <small>${period(item.date)} · ${source}операция № ${esc(item.index + 1)}</small>
        </div><strong>${money(item.amount)}</strong></li>`;
    }).join("");
    return `<details class="analytics-largest"><summary>Крупнейшие списания (${group.largest_outflows.length})</summary>
      <ol>${rows}</ol></details>`;
  }

  function currencySection(group, jobs, index) {
    const name = group.currency || "Валюта не указана";
    const source = group.source_filename ? ` · ${esc(group.source_filename)}` : "";
    const peak = group.peak_outflow;
    const biggest = group.largest_outflows[0];
    const insights = group.insights.map(text => esc(text));
    if (peak && group.trend.length > 1) {
      insights.unshift(`Максимум списаний за ${group.trend_unit === "day" ? "день" : "месяц"}: <strong>${money(peak.outflow)}</strong> (${period(peak.period)}).`);
    }
    if (biggest) {
      const label = biggest.payee || biggest.purpose || biggest.category;
      insights.push(`Крупнейшее списание: <strong>${money(biggest.amount)}</strong> · ${period(biggest.date)}${label ? " · " + esc(label) : ""}.`);
    }
    return `<section class="analytics-group" data-currency="${esc(group.currency)}" id="analytics-group-${index}">
      <h3 tabindex="-1">${esc(name)} <small>${range(group)}${source}</small></h3>
      <div class="totals">
        <div><small>Операций</small><strong>${esc(group.count)}</strong></div>
        <div><small>Приход · ${esc(group.inflow_count)}</small><strong class="incoming">${money(group.inflow)}</strong></div>
        <div><small>Расход · ${esc(group.outflow_count)}</small><strong>${money(group.outflow)}</strong></div>
        <div><small>Разница</small><strong>${money(group.net)}</strong></div>
      </div>
      ${insights.length ? `<ul class="analytics-insights">${insights.map(text => `<li>${text}</li>`).join("")}</ul>` : ""}
      ${comparison(group, jobs)}
      <div class="analytics-charts"><div>${trends(group)}</div><div>${categories(group)}</div></div>
      ${largestRows(group, jobs)}
    </section>`;
  }

  function render(data) {
    const {jobs, warnings, quality, by_currency: groups} = data;
    const title = jobs.length === 1 ? esc(jobs[0].filename)
      : `Учтено выписок: ${esc(data.included_count)} из ${esc(data.requested_count)}`;
    const messages = warnings.map(item => `<li>${esc(item.message)}</li>`).join("");
    const links = groups.length > 1 ? `<div class="inline-actions analytics-links">Перейти:
      ${groups.map((group, i) => `<button type="button" data-group="${i}">${esc(group.currency || `Без валюты · ${group.source_filename}`)}</button>`).join("")}
      </div>` : "";
    report.innerHTML = `<h3>${title} · ${range(data)}</h3>
      <p class="hint">Операций: ${esc(data.count)}. Учитываются полные выписки с исправлениями, без фильтров таблицы. Разница — приход минус расход, не остаток на счёте.</p>
      ${messages ? `<div class="analytics-warnings"><strong>Что проверить</strong><ul>${messages}</ul></div>` : ""}
      <details class="analytics-quality"><summary>Качество данных · вне денежных итогов: ${esc(quality.excluded_amount_count)}</summary>
        <p>Без суммы: ${esc(quality.invalid_amount_count)} · Без направления: ${esc(quality.unknown_direction_count)} · Без даты: ${esc(quality.invalid_date_count)} · Без валюты: ${esc(quality.unknown_currency_count)} · Расходов без категории: ${esc(quality.uncategorized_outflow_count)} · Исправлено: ${esc(quality.corrected_count)}</p>
        <p>Одну строку могут затронуть несколько замечаний. Без суммы или направления операция не меняет итоги, без даты не попадает в динамику. Валюты не пересчитываются.</p>
      </details>
      ${links}${groups.map((group, index) => currencySection(group, jobs, index)).join("")}
      ${!data.count ? `<p>В выбранных выписках нет операций. Проверьте диагностику или выберите другие файлы.</p>` : ""}`;
  }

  function mode(picking) {
    picker.hidden = !picking;
    $("analytics-pick").hidden = picking;
    $("analytics-cancel").hidden = !applied.length;
    report.hidden = picking;
    status.replaceChildren();
    $("analytics-body").scrollTop = 0;
  }

  function retry(error, callback) {
    status.textContent = error.message || "Не удалось получить данные.";
    inlineAction(status, "Повторить", callback);
  }

  async function analyze(ids) {
    const current = ++revision;
    applied = ids;
    mode(false);
    report.replaceChildren();
    status.textContent = "Считаем итоги…";
    $("analytics-pick").focus({preventScroll:true});
    try {
      const data = await request("/api/analytics", {
        method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({job_ids:ids})
      });
      if (current !== revision) return;
      render(data);
      status.textContent = "";
    } catch (error) {
      if (current === revision) retry(error, () => analyze(ids));
    }
  }

  function updateChoice() {
    $("analytics-count").textContent = `Выбрано: ${selected.size} из ${maxJobs}`;
    $("analytics-apply").disabled = $("analytics-clear").disabled = !selected.size;
    for (const box of $("analytics-jobs").querySelectorAll("[data-job-id]")) {
      box.checked = selected.has(box.dataset.jobId);
      box.disabled = !box.checked && selected.size >= maxJobs;
    }
  }

  // Fetch only enough history for this page. A rare search may scan all pages.
  async function showJobs(start) {
    const current = ++revision;
    const query = search.value.trim().toLowerCase();
    const matches = job => job.filename.toLowerCase().includes(query);
    const list = $("analytics-jobs");
    const page = $("analytics-page");
    const prev = $("analytics-prev"), next = $("analytics-next");
    prev.disabled = next.disabled = true;
    list.replaceChildren();
    status.replaceChildren();
    page.textContent = "Поиск…";
    try {
      const results = historyRows.filter(matches);
      while (results.length <= start + pageSize && (historyTotal === null || historyRows.length < historyTotal)) {
        const batch = await request(`/api/jobs?limit=100&offset=${historyRows.length}`);
        if (current !== revision) return;
        historyRows.push(...batch.items);
        results.push(...batch.items.filter(matches));
        historyTotal = batch.total;
        if (!batch.items.length) break;
      }
      offset = start;
      const rows = results.slice(start, start + pageSize);
      const states = {ok:"Обработано", partial:"Требует проверки", error:"Ошибка", ocr_required:"Нужен OCR"};
      list.innerHTML = rows.map(job => `<label>
        <input type="checkbox" data-job-id="${esc(job.id)}">
        <span>${esc(job.filename)}${job.id === state.jobId ? " · открыта" : ""}</span>
        <small>${esc(historyDate(job.created_at))} · ${esc(states[job.status] || job.status)}</small>
        </label>`).join("");
      prev.disabled = !start;
      next.disabled = start + pageSize >= results.length;
      page.textContent = rows.length ? `${start + 1}–${start + rows.length}${historyRows.length >= historyTotal ? " из " + results.length : ""}`
        : query ? "Ничего не найдено" : "История пуста";
      list.scrollTop = 0;
      updateChoice();
    } catch (error) {
      if (current !== revision) return;
      page.textContent = "";
      retry(error, () => showJobs(start));
    }
  }

  function pick() {
    selected = new Set(applied);
    mode(true);
    search.value = "";
    search.focus();
    updateChoice();
    showJobs(0);
  }

  function open(id) {
    applied = [];
    historyRows = [];
    historyTotal = null;
    panel.showModal();
    if (id) analyze([id]);
    else pick();
  }

  $("analytics-open").addEventListener("click", () => open(state.jobId));
  $("analytics-history").addEventListener("click", () => open(null));
  $("analytics-close").addEventListener("click", () => panel.close());
  panel.addEventListener("close", () => {
    if (panel.open) return;
    ++revision;
    report.replaceChildren();
    $("analytics-jobs").replaceChildren();
    historyRows = [];
    selected.clear();
  });
  window.addEventListener("popstate", () => { if (panel.open) panel.close(); });
  $("analytics-pick").addEventListener("click", pick);
  $("analytics-cancel").addEventListener("click", () => analyze(applied));
  $("analytics-apply").addEventListener("click", () => analyze([...selected]));
  $("analytics-clear").addEventListener("click", () => {
    selected.clear();
    updateChoice();
    search.focus();
  });
  $("analytics-jobs").addEventListener("change", event => {
    const id = event.target.dataset.jobId;
    if (!id) return;
    if (event.target.checked) selected.add(id);
    else selected.delete(id);
    updateChoice();
  });
  search.addEventListener("input", () => showJobs(0));
  $("analytics-prev").addEventListener("click", () => showJobs(offset - pageSize));
  $("analytics-next").addEventListener("click", () => showJobs(offset + pageSize));
  report.addEventListener("click", event => {
    const link = event.target.closest("[data-group]");
    if (!link) return;
    const group = $(`analytics-group-${link.dataset.group}`);
    group.scrollIntoView({block:"start"});
    group.querySelector("h3").focus({preventScroll:true});
  });
})();
