"use strict";
// Справочник только читает локальную схему. Запросы к описанным методам не отправляем.
(async function renderReference() {
  const count = document.getElementById("openapi-count");
  const search = document.getElementById("openapi-search");
  const list = document.getElementById("openapi-operations");
  if (window.self !== window.top) document.getElementById("openapi-return").hidden = true;
  function element(tag, text) {
    const node = document.createElement(tag);
    node.textContent = text;
    return node;
  }
  function section(row, heading, value) {
    row.append(element("h3", heading), element("pre", JSON.stringify(value, null, 2)));
  }
  try {
    const response = await fetch("/openapi.json", {cache: "no-store"});
    if (!response.ok) throw new Error();
    const schema = await response.json();
    const models = schema.components?.schemas || {};
    const entries = [];
    for (const [path, methods] of Object.entries(schema.paths)) {
      for (const [method, operation] of Object.entries(methods)) {
        if (!/^(get|post|put|delete|patch|head|options|trace)$/.test(method)) continue;
        const row = document.createElement("details");
        const summary = document.createElement("summary");
        summary.append(element("code", method.toUpperCase()), path);
        row.append(summary);
        if (operation.summary) row.append(element("p", operation.summary));
        if (operation.description) row.append(element("p", operation.description));
        if (operation.parameters) section(row, "Параметры", operation.parameters);
        if (operation.requestBody) section(row, "Тело запроса", operation.requestBody);
        section(row, "Ответы", operation.responses);
        entries.push({row, text: [method, path, operation.summary, operation.description].join(" ").toLowerCase()});
        list.append(row);
      }
    }
    const schemas = document.getElementById("openapi-schemas");
    schemas.querySelector("pre").textContent = JSON.stringify(models, null, 2);
    schemas.hidden = !Object.keys(models).length;
    function filter() {
      const term = search.value.toLowerCase().trim();
      let shown = 0;
      for (const {row, text} of entries) {
        row.hidden = !text.includes(term);
        if (!row.hidden) shown++;
      }
      count.textContent = "OpenAPI " + schema.openapi + " · Методов: " + shown + " из " + entries.length;
    }
    search.addEventListener("input", filter);
    search.disabled = false;
    filter();
  } catch {
    count.textContent = "Не удалось загрузить локальную схему. Закройте справочник и откройте его снова.";
  }
})();
