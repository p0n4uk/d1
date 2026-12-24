"use strict";
// Системный браузер не получит cookie WebView2, поэтому открываем справку внутри приложения.
(function wireOpenApi() {
  const link = document.getElementById("desktop-openapi-link");
  if (!link) return;
  link.addEventListener("click", event => {
    event.preventDefault();
    const dialog = document.createElement("dialog");
    dialog.id = "desktop-openapi";
    dialog.setAttribute("aria-label", "Справочник OpenAPI");
    const back = document.createElement("button");
    back.id = "desktop-openapi-close";
    back.type = "button";
    back.textContent = "← Вернуться в программу";
    back.addEventListener("click", () => dialog.close());
    const frame = document.createElement("iframe");
    frame.id = "desktop-openapi-frame";
    frame.title = "Методы и модели OpenAPI";
    // Нажатие Esc внутри справки не всплывает в родительский документ.
    frame.addEventListener("load", () => {
      frame.contentDocument?.addEventListener("keydown", event => {
        if (event.key === "Escape") {
          event.preventDefault();
          dialog.close();
        }
      });
    });
    frame.src = "/docs";
    dialog.append(back, frame);
    dialog.addEventListener("close", () => {
      dialog.remove();
      link.focus({preventScroll: true});
    }, {once: true});
    document.body.append(dialog);
    dialog.showModal();
  });
})();

// Этот скрипт подключает только настольная версия. Обычному веб-интерфейсу не нужны методы /desktop.
(async function desktopShell() {
  try {
    const info = await request("/desktop/info");
    const panel = document.createElement("details");
    panel.className = "card";
    panel.id = "desktop-panel";
    panel.open = info.demo;
    if (info.demo) $("local-note").textContent = "Учебная база";
    const heading = document.createElement("summary");
    heading.textContent = info.demo ? "Демонстрация · синтетические данные" : "Настольное приложение";
    panel.append(heading);
    const note = document.createElement("p");
    note.textContent = info.demo
      ? "Вымышленные счета и операции. Рабочая база изолирована. Откройте результат или выберите образец для настройки нового шаблона."
      : "Данные сохраняются на этом компьютере. Закрытие окна завершает локальный сервер.";
    panel.append(note);
    let firstDemoJob;
    if (info.demo) {
      for (const job of info.jobs) {
        const row = document.createElement("div");
        row.className = "row";
        const label = document.createElement("strong");
        label.textContent = job.label;
        const result = document.createElement("button");
        result.type = "button";
        result.textContent = "Открыть результат";
        result.dataset.demoResult = job.file;
        result.addEventListener("click", () => action(result, async () => {
          if (typeof switchTab === "function") switchTab("workspace", {pushHistory: false});
          await openJob(job.job_id);
        }));
        const choose = document.createElement("button");
        choose.type = "button";
        choose.textContent = "Выбрать образец";
        choose.dataset.demoChoose = job.file;
        choose.addEventListener("click", () => action(choose, async () => {
          if (typeof switchTab === "function") switchTab("workspace", {pushHistory: false});
          const response = await fetch("/desktop/samples/" + encodeURIComponent(job.file));
          if (!response.ok) throw new Error("Не удалось открыть образец");
          const transfer = new DataTransfer();
          transfer.items.add(new File([await response.blob()], job.file));
          $("file").files = transfer.files;
          $("file").dispatchEvent(new Event("change"));
          await detect();
          await inspectStructure();
          $("builder").open = true;
          $("file").scrollIntoView({behavior:"smooth", block:"center"});
          announce("Выбран синтетический образец. Назначьте поля, проверьте предпросмотр и сохраните новый шаблон.");
        }));
        const download = document.createElement("a");
        download.textContent = "Скачать исходник";
        download.href = "/desktop/samples/" + encodeURIComponent(job.file);
        download.download = job.file;
        row.append(label, result, choose, download);
        // Список демозаданий формируется при запуске EXE. После обновления страницы
        // не открываем удалённый результат, но оставляем доступ к самому образцу.
        const removedKey = "bankstat:deleted-demo:" + job.job_id;
        const showRemoved = () => {
          const hint = document.createElement("span");
          hint.className = "hint";
          hint.textContent = "Результат удалён. Выберите образец заново или перезапустите демоверсию.";
          result.replaceWith(hint);
        };
        if (sessionStorage.getItem(removedKey)) showRemoved();
        else {
          firstDemoJob ??= job.job_id;
          document.addEventListener("bankstat:document-deleted", ({detail}) => {
            if (detail.jobId !== job.job_id) return;
            showRemoved();
            sessionStorage.setItem(removedKey, "1");
          });
        }
        panel.append(row);
      }
      const exercises = document.createElement("h3");
      exercises.textContent = "Практика с PDF";
      panel.append(exercises);
      for (const sample of info.exercises || []) {
        const row = document.createElement("div");
        row.className = "row";
        const text = document.createElement("div");
        const label = document.createElement("strong");
        label.textContent = sample.label;
        const hint = document.createElement("p");
        hint.className = "hint";
        hint.textContent = sample.hint;
        text.append(label, hint);
        const choose = document.createElement("button");
        choose.type = "button";
        choose.textContent = sample.file === "synthetic_manual.pdf" ? "Начать разметку" : "Выбрать скан";
        choose.dataset.demoExercise = sample.file;
        choose.addEventListener("click", () => action(choose, async () => {
          switchTab("workspace", {pushHistory: false});
          const response = await fetch("/desktop/samples/" + encodeURIComponent(sample.file));
          if (!response.ok) throw new Error("Не удалось открыть учебный PDF.");
          const transfer = new DataTransfer();
          transfer.items.add(new File([await response.blob()], sample.file, {type: "application/pdf"}));
          $("file").files = transfer.files;
          $("file").dispatchEvent(new Event("change"));
          await detect();
          if (sample.file === "synthetic_manual.pdf") {
            $("builder").open = true;
            await openPdfVisual();
            $("pdf-visual").scrollIntoView({block: "start"});
            announce("Выделите таблицу на обычной странице, затем область первой страницы. В справочнике есть пошаговая инструкция.");
          } else {
            $("process").scrollIntoView({block: "center"});
            announce("Скан выбран. Нажмите «Обработать файл»: OCR запустится автоматически, если установлен Tesseract.");
          }
        }));
        const download = document.createElement("a");
        download.textContent = "Скачать PDF";
        download.href = "/desktop/samples/" + encodeURIComponent(sample.file);
        download.download = sample.file;
        row.append(text, choose, download);
        panel.append(row);
      }
      const guide = document.createElement("button");
      guide.type = "button";
      guide.className = "help-link";
      guide.dataset.guideTarget = "guide-pdf";
      guide.textContent = "Как разметить PDF и когда включается OCR";
      panel.append(guide);
      const help = document.createElement("p");
      help.textContent = "Новый CSV: Дата записи → дата операции; Оборот → сумма; Содержание → назначение; Счет → счёт; Валюта → валюта; Документ → номер документа. Формат даты ДД.ММ.ГГГГ. Для этого учебного CSV в поле «Сумма без знака и типа» выберите «Считать приходом». В ошибочном CSV дата и сумма неверны. PDF: откройте страницу и проверьте таблицу. Категории доступны под результатом.";
      panel.append(help);
      const training = document.createElement("p");
      training.textContent = "Для проверки нового CSV-шаблона: первый файл — карточка выше; второй учебный файл и отдельный контрольный файл: ";
      for (const name of ["synthetic_new_train2.csv", "synthetic_new_holdout.csv"]) {
        const link = document.createElement("a");
        link.href = "/desktop/samples/" + name; link.download = name; link.textContent = name;
        training.append(link, " ");
      }
      panel.append(training);
    }
    const png = document.createElement("button");
    png.type = "button";
    png.id = "desktop-download-png";
    png.textContent = "Скачать PNG выбранного PDF (страница 1)";
    png.addEventListener("click", () => action(png, async () => {
      const file = requireFile();
      if (!/\.pdf$/i.test(file.name)) throw new Error("Сначала выберите PDF в поле файла.");
      const body = uploadData(file, {page:"1"});
      const response = await fetch("/api/pdf/page", {method:"POST", body});
      if (!response.ok) throw new Error("Не удалось получить страницу PDF");
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url; link.download = "statement-page-1.png";
      document.body.append(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
    }));
    panel.append(png);
    const location = document.createElement("p");
    location.className = "hint";
    location.textContent = "Данные: " + info.data_dir;
    panel.append(location);
    if (info.demo) document.querySelector(".workspace-nav").after(panel);
    else $("history-section").after(panel);
    if (firstDemoJob) await openJob(firstDemoJob, 0, false);
  } catch (error) { announce(error.message, true); }
})();
