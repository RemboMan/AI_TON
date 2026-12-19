const byId = (id) => document.getElementById(id);
const show = (id, value) => { byId(id).textContent = value; };
const formatNumber = new Intl.NumberFormat("ru", { maximumFractionDigits: 9 });
const states = {
  connecting: ["Подключение", "Бот подключается к кошельку"],
  unconfigured: ["Нужна настройка", "Укажите WALLET_MNEMONIC в .env и перезапустите бота"],
  running: ["Работает", "Торговый цикл включён"],
  paused: ["На паузе", "Следующие циклы приостановлены"],
  error: ["Ошибка запуска", "Подробности в терминале"],
  stopped: ["Остановлен", "Цикл завершён"],
};
const statuses = {
  confirmed: "Подтверждена", submitted: "Ожидает подтверждения",
  simulated: "Симуляция", failed: "Ошибка", legacy: "Архив",
};
let activeRequest = false;

function dateLabel(value) {
  const date = new Date(value);
  return value && Number.isFinite(date.getTime()) ? date.toLocaleString("ru") : "—";
}

function render(data) {
  const [title, detail] = states[data.state];
  show("state", title);
  show("detail", data.cycle_active && data.state === "paused"
    ? "Текущий цикл завершится, затем бот встанет на паузу"
    : detail);
  show("mode", data.real_trading ? "Реальные сделки" : "Симуляция");
  byId("mode").classList.toggle("live", data.real_trading);
  show("balance", data.balances.TON == null ? "—" : formatNumber.format(data.balances.TON) + " TON");
  const tokens = Object.entries(data.balances).filter(([name, value]) => name !== "TON" && value > 0);
  byId("tokens").replaceChildren(...tokens.map(([name, value]) => {
    const item = document.createElement("li");
    item.textContent = formatNumber.format(value) + " " + name;
    return item;
  }));
  show("cycle", dateLabel(data.last_cycle));
  show("result", data.cycle_active ? "Выполняется" : data.last_result ?? "Цикл ещё не запускался");
  show("interval", "Интервал " + data.interval + " с");
  show("pending", "Ждут подтверждения · " + data.pending);
  const control = byId("control");
  control.disabled = !["running", "paused"].includes(data.state);
  control.dataset.action = data.state === "paused" ? "resume" : "pause";
  control.textContent = data.state === "paused" ? "Продолжить" : "Пауза";
  byId("trades").replaceChildren(...data.trades.map((trade) => {
    const row = document.createElement("tr");
    const type = { buy: "Покупка", sell: "Продажа" }[trade.type] ?? "—";
    for (const value of [dateLabel(trade.timestamp || trade.logged_at), trade.token_pair,
      type, trade.amount, statuses[trade.status]]) {
      row.insertCell().textContent = value ?? "—";
    }
    return row;
  }));
  show("empty", data.trades.length ? "" : "В журнале пока нет сделок");
}

async function update(action) {
  if (activeRequest) return;
  activeRequest = true;
  try {
    const response = action
      ? await fetch("/api/" + action, { method: "POST", headers: { "X-Panel-Request": "1" } })
      : await fetch("/api/status");
    if (!response.ok) throw new Error(response.status);
    render(await response.json());
    show("notice", "");
  } catch {
    byId("control").disabled = true;
    show("notice", action ? "Команда не подтверждена" : "Связь с панелью потеряна");
  } finally {
    activeRequest = false;
  }
}

byId("control").addEventListener("click", () => update(byId("control").dataset.action));
update();
setInterval(() => update(), 2000);
