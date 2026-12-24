"use strict";

(function batchImport() {
  const panel = $("batch-import");
  const list = $("batch-results");
  const status = $("batch-status");
  const progress = $("batch-progress");
  const maxBytes = 10 * 1024 * 1024;
  const maxFiles = 100;
  const maxSelection = 1000;
  const maxSkippedRows = 10;
  const labels = {
    pending: "В очереди", processing: "Обработка…", ok: "Импорт завершён",
    partial: "Проверьте данные", ocr_required: "Нужен OCR", error: "Ошибка",
    skipped: "Пропущен", cancelled: "Отменено", deleted: "Результат удалён"
  };
  let items = [];
  let completedJobs = [];
  let filter = "all";
  const summary = $("batch-summary");
  const groups = {all: "Все", ready: "Готовы к 1С", attention: "На проверку", error: "Не обработаны"};
  const returnToBatch = $("back-to-batch");

  // «Файл прочитан» не означает «выгрузка разрешена»: после импорта получаем
  // решение валидатора. При недоступной проверке готовность не предполагаем.
  function setReadiness(item, check) {
    if (!check || typeof check.ready !== "boolean" || typeof check.requires_confirmation !== "boolean") {
      item.readiness = "unknown";
    } else {
      item.readiness = !check.ready ? "blocked" : check.requires_confirmation ? "review" : "ready";
    }
  }

  function groupOf(item) {
    if (!item.selected || ["pending", "processing", "deleted", "cancelled"].includes(item.state)) return null;
    if (item.state === "error" || !item.jobId) return "error";
    return item.readiness === "ready" ? "ready" : "attention";
  }

  function applyFilter() {
    for (const item of items) {
      if (item.row) item.row.hidden = filter !== "all" && groupOf(item) !== filter;
    }
    for (const button of summary.querySelectorAll("button")) {
      button.setAttribute("aria-pressed", String(button.dataset.batchFilter === filter));
    }
  }

  function refreshSummary(phase) {
    summary.hidden = phase !== "complete";
    if (summary.hidden) {
      filter = "all";
      applyFilter();
      return;
    }
    const counts = {ready: 0, attention: 0, error: 0};
    for (const item of items) {
      const group = groupOf(item);
      if (group) counts[group]++;
    }
    if (!counts[filter]) filter = "all";
    if (!summary.childElementCount) {
      for (const [key, title] of Object.entries(groups)) {
        const button = document.createElement("button");
        button.type = "button";
        button.dataset.batchFilter = key;
        button.setAttribute("aria-controls", "batch-results");
        button.textContent = title;
        summary.append(button);
      }
    }
    for (const button of summary.querySelectorAll("button")) {
      const key = button.dataset.batchFilter;
      button.textContent = groups[key] + (key === "all" ? "" : " · " + counts[key]);
      button.disabled = key !== "all" && !counts[key];
    }
    applyFilter();
  }

  summary.addEventListener("click", event => {
    const button = event.target.closest("[data-batch-filter]");
    if (!button || button.disabled) return;
    filter = button.dataset.batchFilter;
    applyFilter();
    list.scrollTop = 0;
  });

  // При исправлениях и принятии выписки меняется и итог пакета.
  document.addEventListener("bankstat:checked", ({detail}) => {
    const item = items.find(row => row.jobId === detail.jobId);
    returnToBatch.hidden = !item;
    if (!item) return;
    setReadiness(item, detail.report);
    updateRow(item);
    refreshSummary(panel.dataset.phase);
  });

  returnToBatch.addEventListener("click", () => {
    panel.open = true;
    const active = items.find(row => row.jobId === state.jobId);
    if (active && active.row.hidden) {
      filter = "all";
      applyFilter();
    }
    const target = active?.row?.querySelector(".batch-open") || panel.querySelector("summary");
    target.focus({preventScroll: true});
    target.scrollIntoView({block: "center"});
  });

  const busy = () => ["running", "stopping", "cancelling"].includes(panel.dataset.phase);
  const retryable = item => item.state === "error" && !item.jobId;

  function skipReason(file) {
    if (!/\.(csv|txt|pdf)$/i.test(file.name)) return "другой формат";
    if (!file.size) return "пустой файл";
    if (file.size > maxBytes) return "больше 10 МБ";
    return "";
  }

  function updateRow(item) {
    const row = item.row;
    row.dataset.batchState = item.state;
    const checkbox = row.querySelector("input");
    checkbox.hidden = panel.dataset.phase !== "ready" || item.state === "skipped";
    checkbox.checked = item.selected;
    checkbox.disabled = checkbox.hidden;
    const readinessLabel = {
      blocked: "Есть ошибки для 1С", ready: "Готов к 1С",
      review: "Подтвердите результат", unknown: "Готовность не проверена"
    };
    const label = !item.selected && item.state === "pending" ? "Не выбран"
      : item.state === "ocr_required" || item.state === "error" || !item.jobId
        ? labels[item.state] : (readinessLabel[item.readiness] || labels[item.state]);
    row.dataset.batchGroup = groupOf(item) || "";
    row.querySelector(".batch-outcome").textContent = item.message ? `${label}: ${item.message}` : label;
    // API возвращает результат целиком. До ответа показываем активность, а не выдуманный процент.
    const meter = row.querySelector("[data-batch-progress]");
    meter.hidden = !item.selected || ["cancelled", "deleted"].includes(item.state);
    meter.setAttribute("aria-valuetext", label);
    if (item.state === "processing") meter.removeAttribute("value");
    else meter.value = meter.hidden || item.state === "pending" ? 0 : 1;
    const cancel = row.querySelector("[data-batch-cancel]");
    cancel.hidden = !item.selected || item.state !== "pending" || panel.dataset.phase === "ready";
    const open = row.querySelector(".batch-open");
    open.hidden = !item.jobId;
    if (item.jobId) open.dataset.batchOpen = item.jobId;
    else delete open.dataset.batchOpen;
  }

  function showMessage(message, isError = false) {
    status.classList.toggle("error", isError);
    status.textContent = message;
  }

  /** Итоги считаются по отмеченным файлам, а не по числу попыток или HTTP-ответов. */
  function refresh(phase) {
    panel.dataset.phase = phase;
    refreshSummary(phase);
    const choosing = phase === "ready";
    const selected = items.filter(item => item.selected);
    const total = selected.length;
    const pending = selected.filter(item => item.state === "pending").length;
    const current = selected.find(item => item.state === "processing");
    const cancelled = selected.filter(item => item.state === "cancelled").length;
    const done = total - pending - cancelled - Number(Boolean(current));
    const failed = selected.filter(item => item.state === "error").length;
    const deleted = selected.filter(item => item.state === "deleted").length;
    const review = selected.filter(item => ["partial", "ocr_required"].includes(item.state)).length;
    const retry = items.filter(retryable).length;

    for (const id of ["batch-files", "batch-folder", "batch-choose-files", "batch-choose-folder", "batch-clear"]) {
      $(id).disabled = busy();
    }
    $("batch-clear").hidden = phase === "empty";
    $("batch-actions").hidden = !items.some(item => item.state !== "skipped");
    $("batch-selection-hint").hidden = $("batch-all-label").hidden = !choosing;
    const selectAll = $("batch-all");
    selectAll.indeterminate = total > 0 && items.some(item => item.state === "pending" && !item.selected);
    selectAll.checked = total > 0 && !selectAll.indeterminate;
    $("batch-start").hidden = busy() || phase === "complete";
    $("batch-start").disabled = busy() || !pending;
    $("batch-start").textContent = phase === "paused" ? "Продолжить" : "Обработать выбранные";
    $("batch-stop").hidden = phase !== "running" || !pending;
    $("batch-cancel").hidden = !pending || choosing;
    const hint = $("batch-active-hint");
    hint.hidden = !current;
    if (current) {
      hint.querySelector("bdi").textContent = current.name;
      hint.querySelector("span").textContent = pending
        ? "Пауза и отмена действуют только на ожидающие файлы. Текущий будет обработан до конца."
        : "Текущий файл уже обрабатывается. Прервать его нельзя.";
    }
    $("batch-retry").hidden = busy() || !retry || pending > 0;
    $("batch-retry").textContent = `Повторить без результата (${retry})`;
    $("batch-open-last").hidden = !completedJobs.length || busy();
    progress.hidden = !total || choosing;
    progress.max = total || 1;
    progress.value = done;
    const deletedNote = deleted ? ` · Удалено: ${deleted}` : "";
    const cancelledNote = cancelled ? ` · Отменено: ${cancelled}` : "";
    $("batch-count").textContent = total ? (choosing ? `· выбрано: ${total}` : `· ${done} из ${total}${cancelledNote}`) : "";

    if (phase === "empty") showMessage("");
    else if (phase === "complete") {
      // В числе завершённых есть и нераспознанные файлы. Успех импорта показываем отдельно.
      showMessage("Проверено файлов: " + done + " из " + total + cancelledNote + deletedNote);
    }
    else if (choosing) showMessage(total ? `К обработке: ${total}` : "Отметьте хотя бы один файл.");
    else {
      const prefix = {
        running: "Обработка", stopping: "Пауза после текущего файла", paused: "Пауза",
        cancelling: "Завершаем текущий файл"
      };
      showMessage(`${prefix[phase]}: ${done} из ${total}. Импортировано: ${done - failed - review - deleted} · На проверку: ${review} · Ошибок: ${failed}${cancelledNote}${deletedNote}`);
    }
  }

  function reset(message = "") {
    items = [];
    completedJobs = [];
    returnToBatch.hidden = true;
    list.replaceChildren();
    list.hidden = $("batch-skipped").hidden = true;
    refresh("empty");
    if (message) {
      showMessage(message, true);
      $("batch-clear").hidden = false;
    }
  }

  /** Сначала проверяем весь выбор: при превышении лимита нельзя молча запустить его начало. */
  function selectFiles(files) {
    if (busy()) return;
    reset();
    if (!files.length) return reset("В папке нет файлов. Выберите другую папку.");
    if (files.length > maxSelection) return reset("В списке больше 1 000 файлов. Выберите папку поменьше.");
    const skipped = [];
    const reasons = new Map();
    for (const file of files) {
      const name = file.webkitRelativePath || file.name;
      const reason = skipReason(file);
      if (reason) {
        reasons.set(reason, (reasons.get(reason) || 0) + 1);
        if (skipped.length < maxSkippedRows) {
          skipped.push({name, selected: false, state: "skipped", message: reason});
        }
      } else {
        if (items.length >= maxFiles) return reset("Подходящих файлов больше 100. Разделите их на несколько пакетов.");
        items.push({name, file, selected: true, state: "pending"});
      }
    }
    const eligible = items.length;
    const excluded = files.length - eligible;
    if (excluded) {
      const counts = [...reasons].map(([reason, count]) => `${reason}: ${count}`).join(", ");
      const note = excluded > maxSkippedRows ? ` Показаны первые ${maxSkippedRows} пропущенных.` : "";
      $("batch-skipped").textContent = `Пропущено: ${excluded} (${counts}).${note}`;
      $("batch-skipped").hidden = false;
    }
    items.push(...skipped);
    refresh(eligible ? "ready" : "empty");
    if (!eligible) {
      showMessage("Нет подходящих файлов. Выберите непустые CSV, PDF или TXT до 10 МБ.", true);
      $("batch-clear").hidden = false;
    }
    list.innerHTML = items.map((item, index) => `<li>
      <div class="batch-file">
        <label><input type="checkbox" data-batch-select="${index}"><bdi>${esc(item.name)}</bdi></label>
        <progress data-batch-progress value="0" max="1" aria-label="Обработка: ${esc(item.name)}"></progress>
      </div>
      <span class="batch-outcome"></span>
      <button type="button" class="text-btn batch-open" aria-label="Открыть результат: ${esc(item.name)}" hidden>Открыть</button>
      <button type="button" class="text-btn" data-batch-cancel="${index}" aria-label="Отменить: ${esc(item.name)}" hidden>Отменить</button>
    </li>`).join("");
    items.forEach((item, index) => {
      item.row = list.children[index];
      updateRow(item);
    });
    list.hidden = false;
    list.scrollTop = 0;
  }

  /** Убираем только ещё не отправленные файлы. Активный запрос нельзя безопасно отозвать. */
  function cancelPending(target = null) {
    const phase = panel.dataset.phase;
    if (!["running", "stopping", "paused"].includes(phase)) return;
    for (const item of items) {
      if ((target && target !== item) || !item.selected || item.state !== "pending") continue;
      if (item.key) {
        // Отменён только повтор. Исходный запрос мог сохраниться, поэтому оставляем его ключ.
        item.state = "error";
        item.message = "Повтор отменён";
      } else {
        item.state = "cancelled";
        item.file = null;
      }
      updateRow(item);
    }
    const waiting = items.some(item => item.selected && item.state === "pending");
    refresh(waiting ? phase : (busy() ? "cancelling" : "complete"));
  }

  async function processOne(item) {
    // Путь нужен только для различения одноимённых файлов в списке. В историю попадает лишь имя.
    const body = new FormData();
    body.append("file", item.file, item.file.name);
    // При потере ответа повторяем тот же запрос, а не создаём второе задание в истории.
    item.key ??= crypto.getRandomValues(new Uint32Array(4)).join("-");
    const result = await request("/api/documents", {
      method: "POST", headers: {"Idempotency-Key": item.key}, body
    });
    if (!result.job_id) throw new Error("Сервер не вернул номер задания.");
    item.documentId = result.document_id;
    item.jobId = result.job_id;
    completedJobs.push(item.jobId);
    item.file = null;
    if (result.status !== "error" && result.status !== "ocr_required") {
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 60000);
      try {
        const check = await request("/api/jobs/" + encodeURIComponent(item.jobId) + "/export/1c-check",
          {signal: controller.signal});
        setReadiness(item, check);
      } catch {
        // Сам документ уже сохранён. Не предлагаем повторный импорт из-за сбоя сверки.
        setReadiness(item, null);
      } finally {
        clearTimeout(timeout);
      }
    }
    if (item.state !== "deleted") item.state = result.status;
  }

  /** Один запрос за раз: PDF и OCR используют общие ресурсы локального приложения.
   * Остановка не отменяет начатый запрос: сервер мог уже сохранить документ. */
  async function run(retry = false) {
    if (busy()) return;
    if (retry) {
      for (const item of items.filter(retryable)) {
        item.state = "pending";
        item.message = "";
      }
    }
    const queue = items.filter(item => item.selected && item.state === "pending");
    if (!queue.length) return;
    refresh("running");
    items.forEach(updateRow);
    try {
      for (const item of queue) {
        if (panel.dataset.phase !== "running") break;
        // Снимок очереди сделан до старта: файл могли убрать, пока обрабатывался предыдущий.
        if (item.state !== "pending") continue;
        item.state = "processing";
        updateRow(item);
        refresh("running");
        try {
          await processOne(item);
        } catch (error) {
          item.state = "error";
          item.message = error.message;
        }
        updateRow(item);
      }
      refresh(panel.dataset.phase);
      await loadHistory(0);
    } catch (error) {
      announce(error.message, true, panel.querySelector("summary"));
    } finally {
      refresh(queue.some(item => item.state === "pending") ? "paused" : "complete");
    }
  }

  for (const kind of ["files", "folder"]) {
    const input = $(`batch-${kind}`);
    const button = $(`batch-choose-${kind}`);
    if (kind === "folder" && !("webkitdirectory" in input)) button.hidden = true;
    button.addEventListener("click", () => input.click());
    input.addEventListener("change", () => {
      selectFiles(input.files);
      input.value = "";
    });
  }

  // Одиночное перетаскивание остаётся штатным. Папку читаем только через системный диалог.
  const drop = $("file-drop");
  drop.addEventListener("dragover", event => {
    if (event.dataTransfer.types.includes("Files")) event.preventDefault();
  });
  drop.addEventListener("drop", event => {
    const transfer = event.dataTransfer;
    const directory = [...transfer.items].some(item => item.webkitGetAsEntry?.()?.isDirectory);
    if (!directory && transfer.files.length < 2) return;
    event.preventDefault();
    panel.open = true;
    if (busy()) return announce("Дождитесь окончания обработки или остановите очередь.", true);
    if (directory) {
      announce("Чтобы добавить папку вместе с подпапками, нажмите «Выбрать папку».", false);
      $("batch-choose-folder").focus();
    } else {
      selectFiles(transfer.files);
      panel.scrollIntoView({block: "nearest"});
    }
  });
  list.addEventListener("change", event => {
    if (panel.dataset.phase !== "ready" || !event.target.matches("[data-batch-select]")) return;
    const item = items[Number(event.target.dataset.batchSelect)];
    item.selected = event.target.checked;
    updateRow(item);
    refresh("ready");
  });
  $("batch-all").addEventListener("change", event => {
    if (panel.dataset.phase !== "ready") return;
    for (const item of items) {
      if (item.state === "pending") item.selected = event.target.checked;
      updateRow(item);
    }
    refresh("ready");
  });
  list.addEventListener("click", event => {
    const cancel = event.target.closest("[data-batch-cancel]");
    if (cancel) {
      const item = items[Number(cancel.dataset.batchCancel)];
      if (item) cancelPending(item);
      return;
    }
    const button = event.target.closest("[data-batch-open]");
    if (button) action(button, () => openJob(button.dataset.batchOpen, 0));
  });
  // После повтора порядок завершения может отличаться от порядка строк в списке.
  document.addEventListener("bankstat:document-deleted", ({detail}) => {
    const item = items.find(row => row.documentId === detail.documentId || row.jobId === detail.jobId);
    if (!item) return;
    completedJobs = completedJobs.filter(id => id !== item.jobId);
    if (item.jobId === state.jobId) returnToBatch.hidden = true;
    item.jobId = null;
    item.state = "deleted";
    updateRow(item);
    refresh(panel.dataset.phase);
  });
  $("batch-open-last").addEventListener("click", event =>
    action(event.currentTarget, () => openJob(completedJobs[completedJobs.length - 1], 0)));
  $("batch-start").addEventListener("click", () => run());
  $("batch-retry").addEventListener("click", () => run(true));
  $("batch-stop").addEventListener("click", () => {
    if (panel.dataset.phase === "running") refresh("stopping");
  });
  $("batch-cancel").addEventListener("click", () => cancelPending());
  $("batch-clear").addEventListener("click", () => {
    reset();
    $("batch-choose-files").focus({preventScroll: true});
  });
})();
