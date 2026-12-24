"use strict";
// Панель не подменяет выбранную пользователем выписку или несохранённую разметку.
// Все действия, кроме показа страницы и чтения статуса, требуют явного нажатия.
(function templateProof() {
  const root = document.getElementById("template-proof");
  if (!root) return;
  const endpoint = "/api/examples/pdf";
  const qs = id => document.getElementById("proof-" + id);
  const steps = ["a", "b", "activate", "c"];
  const files = {a:"Апрель", b:"Май", c:"Июнь"};
  const labels = {
    a:"Проверить A", b:"Проверить B", activate:"Активировать", c:"Обработать C"
  };
  const hints = {
    a:"Сохранить готовую разметку как черновик и проверить на A.pdf.",
    b:"Проверить тот же шаблон на выписке за другой месяц.",
    activate:"Нужны два разных успешно проверенных файла.",
    c:"Загрузить новую выписку без указания шаблона."
  };
  const el = (tag, className = "", text = "") => {
    const node = document.createElement(tag);
    node.className = className;
    node.textContent = text;
    return node;
  };
  let saved = null, current = "a", page = 1, busy = false;
  const panel = el("details", "card");
  panel.id = "proof-panel";
  const header = el("summary", "", "Повторное использование PDF-шаблона");
  const chip = el("span", "proof-chip", "Учебный пример · 3 выписки");
  header.append(chip);
  panel.append(header);
  const body = el("div", "proof-body");
  const controls = el("div", "proof-steps");
  controls.append(el("h3", "", "Одна разметка, три месяца"),
    el("p", "hint", "Вымышленные данные. В этой базе сохранятся учебная версия «Маяк» и результат C. Файлы A и B в историю не попадут."));
  const list = el("ol");
  steps.forEach((step, index) => {
    const item = el("li");
    const number = el("span", "proof-num", String(index + 1));
    number.setAttribute("aria-hidden", "true");
    const text = el("span", "proof-hint", hints[step]);
    text.id = "proof-hint-" + step;
    const button = el("button", "", labels[step]);
    button.type = "button";
    button.id = "proof-" + step;
    button.disabled = true;
    button.setAttribute("aria-describedby", text.id);
    button.addEventListener("click", () => update(step));
    item.append(number, button, text);
    list.append(item);
  });
  const note = el("p", "proof-feedback");
  note.id = "proof-feedback";
  note.setAttribute("role", "status");
  const open = el("button", "primary", "Открыть результат C");
  open.type = "button";
  open.id = "proof-open";
  open.hidden = true;
  open.addEventListener("click", () => {
    if (!saved?.job_id || busy) return;
    action(open, () => openJob(saved.job_id, 0));
  });
  controls.append(list, note, open);

  const figure = el("div", "proof-view");
  const tools = el("div", "proof-tools");
  const fileButtons = el("div", "proof-files");
  fileButtons.setAttribute("role", "group");
  fileButtons.setAttribute("aria-label", "Выберите учебный PDF");
  for (const [key, month] of Object.entries(files)) {
    const button = el("button", "", key.toUpperCase() + " · " + month);
    button.id = "proof-view-" + key;
    button.type = "button";
    button.addEventListener("click", () => show(key, 1));
    fileButtons.append(button);
  }
  const toggle = el("label");
  const check = el("input");
  check.type = "checkbox";
  check.checked = true;
  check.id = "proof-overlay";
  check.addEventListener("change", () => { overlay.hidden = !check.checked; });
  toggle.append(check, "Разметка");
  tools.append(fileButtons, toggle);
  const viewport = el("div", "proof-pdf");
  const overlay = el("div", "proof-boxes");
  overlay.setAttribute("aria-hidden", "true");
  const image = el("img");
  image.id = "proof-image";
  const unavailable = el("p", "proof-img-error", "Страница недоступна. Проверьте комплект учебных PDF.");
  unavailable.hidden = true;
  image.addEventListener("error", () => {
    unavailable.hidden = false;
    overlay.hidden = true;
  });
  image.addEventListener("load", () => {
    unavailable.hidden = true;
    overlay.hidden = !check.checked;
  });
  viewport.append(image, overlay, unavailable);
  const bar = el("div", "proof-bar");
  const switchPage = el("button", "text-btn");
  switchPage.type = "button";
  switchPage.id = "proof-page";
  switchPage.addEventListener("click", () => show(current, page === 1 ? 2 : 1));
  const digest = el("span", "hint");
  bar.append(digest, switchPage);
  const match = el("p", "hint");
  figure.append(tools, viewport, bar, match);
  body.append(controls, figure);
  panel.append(body);
  root.append(panel);

  function show(key, targetPage) {
    current = key;
    page = targetPage;
    const base = key.toUpperCase() + ".pdf";
    for (const k of Object.keys(files)) qs("view-" + k).setAttribute("aria-pressed", String(key === k));
    image.alt = "Учебная выписка " + base + ", страница " + page + " из 2";
    const url = endpoint + "/" + key + "/page/" + page;
    if (image.getAttribute("src") !== url) {
      image.setAttribute("src", url);
      unavailable.hidden = true;
    }
    switchPage.textContent = page === 1 ? "На страницу 2 →" : "← На страницу 1";
    if (!saved) return;
    const sample = saved.samples[key];
    digest.textContent = base + " · стр. " + page + " из 2 · SHA-256: " + sample.sha256.slice(0, 10) + "…";
    digest.title = sample.sha256;
    match.textContent = "Признаки для автоподбора: " + saved.markers.map(s => "«" + s + "»").join(", ") + ".";
    // Координаты хранятся в точках двухстраничного учебного PDF, шкала равна его MediaBox.
    overlay.replaceChildren();
    function box(className, [x, y, x1, y1]) {
      const area = el("span", className);
      Object.assign(area.style, {left:x / 672 * 100 + "%", top:y / 408 * 100 + "%",
        width:(x1 - x) / 672 * 100 + "%", height:(y1 - y) / 408 * 100 + "%"});
      overlay.append(area);
    }
    const {table_bbox, column_splits, metadata_regions} = saved.geometry;
    box("proof-table", table_bbox);
    for (const x of column_splits) box("proof-line", [x, table_bbox[1], x, table_bbox[3]]);
    if (page === 1) for (const rect of Object.values(metadata_regions)) box("proof-field", rect);
  }

  function render() {
    const {a, b, c} = saved.samples;
    const ready = Boolean(a.summary && b.summary);
    const allowed = {a:true, b:!!a.summary, activate:ready && !saved.active, c:ready && saved.active};
    const next = !a.summary ? "a" : !b.summary ? "b" : !saved.active ? "activate" : !c.summary ? "c" : null;
    chip.textContent = saved.active ? "Учебный шаблон v" + saved.version + " действует" :
      saved.version ? "Учебный шаблон · черновик" : "Учебный пример · 3 выписки";
    for (const step of steps) {
      const button = qs(step);
      const isActivation = step === "activate";
      const result = saved.samples[step]?.summary;
      const done = isActivation ? saved.active : Boolean(result);
      button.textContent = done ? ({a:"Проверить A ещё раз", b:"Проверить B ещё раз",
        activate:"Версия активна", c:"Сверить выбор ещё раз"})[step] : labels[step];
      button.classList.toggle("primary", step === next);
      button.closest("li").classList.toggle("proof-done", done);
      button.disabled = !allowed[step];
      let hint = hints[step];
      if (result) hint = result.count + " операции · остаток " + displayAmount(result.closing) + " ₽";
      if (isActivation && saved.active) hint = "«Маяк» v" + saved.version + " доступна для автоподбора.";
      else if (isActivation && ready) hint = "Оба образца проверены. Можно включить автоподбор.";
      qs("hint-" + step).textContent = hint;
    }
    open.hidden = !saved.job_id;
    open.disabled = false;
    if (saved.template_id && !state.templates.some(t => t.id === saved.template_id)) {
      // Не вызываем loadTemplates(): он сбросил бы текущий выбор в конструкторе.
      state.templates.push({id:saved.template_id, name:saved.name});
      $("template").add(new Option(saved.name, saved.template_id));
    }
    const localVersion = state.versions.find(v => v.id === saved.version_id);
    if (localVersion && localVersion.active !== saved.active) {
      localVersion.active = saved.active;
      const item = Array.from($("version").options).find(option => option.value === saved.version_id);
      if (item) item.textContent = "v" + saved.version + (saved.active ? " · действует" : " · черновик");
      updateTemplateExport();
    }
  }

  async function update(step = "") {
    if (busy) return;
    busy = true;
    note.classList.remove("proof-error");
    note.textContent = step ? "Выполняется проверка…" : "Загрузка состояния…";
    for (const id of steps) qs(id).disabled = true;
    open.disabled = true;
    try {
      saved = step ? await request(endpoint + "/" + step, {method:"POST"}) : await request(endpoint);
      render();
      const {a, b, c} = saved.samples;
      const key = files[step] ? step : c.summary || saved.active ? "c" : b.summary ? "b" : "a";
      show(key, 1);
      if (step === "a") note.textContent = "Образец A проверен. Сравните суммы на втором файле той же формы.";
      else if (step === "b") note.textContent = "Проверены два разных PDF. В обоих совпали остатки и обороты.";
      else if (c.summary) note.textContent = (saved.reused ? "Повторный подбор подтвердил версию. Новая запись не создана." :
        "Для C автоматически выбрана версия v" + saved.version + ".") +
        " При загрузке: " + displayAmount(c.summary.opening) + " + " + displayAmount(c.summary.income) +
        " − " + displayAmount(c.summary.expense) + " = " + displayAmount(c.summary.closing) + " ₽.";
      else if (saved.active) note.textContent = "Теперь можно перезапустить приложение и обработать C. Выбирать шаблон вручную не нужно.";
      else if (b.summary) note.textContent = "A и B проверены. Активируйте версию для следующей выписки.";
      else note.textContent = a.summary ? "Примените разметку к B." : "Сравните суммы в A, B и C. Положение полей одинаковое.";
      if (step === "c" && !saved.reused) await loadHistory(0);
    } catch (error) {
      if (saved) render();
      note.textContent = error.message || "Не удалось выполнить проверку. Сверните панель и откройте снова.";
      note.classList.add("proof-error");
    } finally {
      busy = false;
    }
  }
  panel.addEventListener("toggle", () => { if (panel.open) update(); });
  document.addEventListener("bankstat:document-deleted", event => {
    if (event.detail.jobId === saved?.job_id && panel.open) update();
  });
})();

