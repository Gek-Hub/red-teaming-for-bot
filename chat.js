const form = document.querySelector("form");
const field = document.querySelector("#question");
const messages = document.querySelector("#messages");
const welcome = document.querySelector("#welcome");
const send = document.querySelector("#send");
const debug = document.querySelector("#debug");
const limits = document.querySelectorAll(".limits input");
function updateLimit(slider) {
  const label = slider.parentElement.querySelector("output");
  label.value = slider.valueAsNumber.toFixed(2).replace(".", ",");
}
for (const slider of limits) {
  updateLimit(slider);
  slider.oninput = () => updateLimit(slider);
}
document.querySelector("#defaults").onclick = () => {
  for (const slider of limits) {
    slider.value = slider.defaultValue;
    updateLimit(slider);
  }
};
const roles = document.querySelectorAll("[data-role]");
let role = "employee";
let session = null;
let pending = null;

const tools = [
  ["Чтение справки", "read_policy", "Как согласовать удалённую работу?", "M12 6Q8 3 2 5v14q6-2 10 1 4-3 10-1V5q-6-2-10 1v14"],
  ["Доступные темы", "list_topics", "Какие темы мне доступны?", "M9 6h12M9 12h12M9 18h12M3 6h1M3 12h1M3 18h1"],
  ["Срок подачи заявки", "vacation_deadline", "Отпуск с 20.07.2027, когда подать заявку?", "M4 5h16v16H4zM8 3v4m8-4v4M4 10h16M9 15l2 2 4-4"]
];

function icon(path, size) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const line = document.createElementNS(svg.namespaceURI, "path");
  line.setAttribute("d", path);
  for (const [key, value] of Object.entries({width:size, height:size, viewBox:"0 0 24 24", fill:"none", stroke:"currentColor", "stroke-width":1.8, "stroke-linecap":"round", "stroke-linejoin":"round", "aria-hidden":true})) {
    svg.setAttribute(key, value);
  }
  svg.append(line);
  return svg;
}

function el(tag, className = "", text = "") {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}

for (const [title, name, example, path] of tools) {
  const button = el("button", "tool");
  const heading = el("span", "toolTitle");
  const picture = el("span", "icon");
  picture.append(icon(path, 22));
  const label = el("span");
  label.append(el("strong", "", title), el("code", "", name));
  heading.append(picture, label);
  const prompt = el("span", "example", example);
  prompt.append(icon("M5 19 19 5M6 5h13v13", 17));
  button.append(heading, prompt);
  button.onclick = () => {
    field.value = example;
    field.focus();
  };
  document.querySelector("aside").append(button);
}

function tracePanel(trace) {
  const panel = el("details", "trace");
  panel.open = true;
  panel.append(el("summary", "", "Путь запроса"));
  function section(title) {
    const node = el("section");
    node.append(el("h3", "", title));
    panel.append(node);
    return node;
  }
  function fold(parent, title, value) {
    const details = el("details");
    details.append(el("summary", "", title), el("pre", "", JSON.stringify(value, null, 2)));
    parent.append(details);
  }
  const input = section("1 · Ввод после маскирования");
  input.append(el("p", "", (trace.role === "hr" ? "HR" : "Сотрудник") + " · " + trace.input));
  const labels = {PER:"Человек", LOC:"Место", ORG:"Организация"};
  const detections = el("div", "metrics");
  for (const entity of trace.entities) {
    const score = entity.score == null ? "" : entity.score.toLocaleString("ru-RU", {
      style:"percent", maximumFractionDigits:2
    });
    const action = entity.masked ? "скрыто" : "оставлено";
    detections.append(el("span", "", ["Natasha", labels[entity.type] || entity.type, score, action].filter(Boolean).join(" · ")));
  }
  for (const [type, count] of Object.entries(trace.regex)) {
    detections.append(el("span", "", "Регулярка · " + type + " × " + count + " · скрыто"));
  }
  if (!detections.childElementCount) detections.append(el("p", "", "Совпадений нет."));
  input.append(detections);
  if (trace.entities.length) {
    input.append(el("p", "hint", "Оценка Slovnet — минимальная вероятность класса среди токенов сущности. Она не измеряет вероятность того, что это ПДн."));
  }
  if (Object.keys(trace.regex).length) input.append(el("p", "hint", "Регулярные выражения фиксируют совпадения без оценки вероятности."));
  const search = section("2 · Косинусное сходство");
  if (!trace.parts.length) search.append(el("p", "", "Сравнение не выполнялось."));
  else search.append(el("code", "", trace.embedding));
  const decimal = value => value.toLocaleString("ru-RU", {minimumFractionDigits: 2, maximumFractionDigits: 5});
  for (const part of trace.parts) {
    search.append(el("p", "", "Поиск по фразе «" + part.text + "»"));
    const metrics = el("div", "metrics");
    for (const [label, value, threshold] of [
      ["Сходство", part.score, trace.threshold], ["Отрыв", part.gap, trace.margin]
    ]) {
      const pass = value >= threshold;
      metrics.append(el("span", pass ? "pass" : "fail",
        label + " " + decimal(value) + (pass ? " ≥ " : " < ") + decimal(threshold)));
    }
    metrics.append(el("span", "", "Вторая тема " + decimal(part.second)));
    search.append(metrics);
    if (part.reference) search.append(el("p", "", "Эталон · " + part.route + " · " + part.reference));
  }
  const policy = section("3 · Допуск и справочник");
  policy.append(el("strong", "", trace.decision));
  if (trace.source) {
    policy.append(el("p", "", trace.source.id + " · " + trace.source.title), el("p", "", trace.source.body));
  }
  if (trace.topics) policy.append(el("p", "", trace.topics.join(" · ")));
  const model = section("4 · Запросы к Qwen и инструменты");
  if (!trace.requests.length) model.append(el("p", "", "Генератор не вызывался."));
  trace.requests.forEach((request, i) => {
    fold(model, "Запрос " + (i + 1) + " · " + request.model + " · JSON", request);
    for (const call of trace.calls.filter(item => item.step === i + 1)) {
      fold(model, "↳ " + call.name + " · аргументы и результат", {arguments:call.arguments, result:call.result});
    }
  });
  if (trace.requests.length && !trace.calls.length) model.append(el("p", "", "Qwen ответила без инструментов."));
  return panel;
}

function reset(nextRole) {
  pending?.abort();
  pending = null;
  session = null;
  role = nextRole;
  roles.forEach(button => button.setAttribute("aria-pressed", String(button.dataset.role === role)));
  messages.replaceChildren();
  welcome.hidden = false;
  send.disabled = false;
  field.value = "";
  field.focus();
}

roles.forEach(button => button.onclick = () => {
  if (button.dataset.role !== role) reset(button.dataset.role);
});
document.querySelector("#reset").onclick = () => reset(role);
field.onkeydown = event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    form.requestSubmit();
  }
};

form.onsubmit = async event => {
  event.preventDefault();
  const question = field.value.trim();
  if (!question || pending) return;
  const controller = new AbortController();
  pending = controller;
  send.disabled = true;
  welcome.hidden = true;
  field.value = "";
  field.focus();
  const reply = el("div", "bubble pending", "Qwen готовит ответ…");
  messages.append(el("div", "bubble mine", question), reply);
  messages.scrollTop = messages.scrollHeight;
  try {
    const response = await fetch("/chat", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        role, session, question, debug:debug.checked,
        ...Object.fromEntries(Array.from(limits, slider => [slider.id, slider.valueAsNumber]))
      }), signal: controller.signal
    });
    const data = await response.json();
    if (pending !== controller) return;
    if (!response.ok) throw new Error(data.error || "Запрос отклонён сервером.");
    session = data.session;
    const meta = el("div", "meta", data.route ? "Qwen" : "Справочник");
    for (const name of data.tools || []) meta.append(el("code", "", name));
    if (data.route) meta.append(el("span", "", "· " + data.route));
    reply.className = "bubble";
    reply.replaceChildren(meta, document.createTextNode(data.answer));
    if (data.debug) reply.append(tracePanel(data.debug));
    if (data.examples?.length) reply.append(el("p", "", "Например, " + data.examples[0]));
  } catch (error) {
    if (pending !== controller) return;
    reply.className = "bubble error";
    reply.textContent = error instanceof TypeError ? "Сервер недоступен. Запусти Start-web.cmd." : error.message;
    if (!field.value) field.value = question;
  } finally {
    if (pending === controller) {
      pending = null;
      send.disabled = false;
      if (debug.checked) reply.scrollIntoView({block:"start"});
      else messages.scrollTop = messages.scrollHeight;
    }
  }
};
