const byId = (id) => document.getElementById(id);
const show = (id, value) => { byId(id).textContent = value; };
const formatNumber = new Intl.NumberFormat("ru", { maximumFractionDigits: 9 });
const number = (value) => value == null ? "—" : formatNumber.format(value);
const ton = (value) => value == null ? "—" : number(value) + " TON";
const states = {
  connecting: ["Подключение", "Бот подключается к кошельку"],
  unconfigured: ["Нужна настройка", "Укажите WALLET_MNEMONIC в .env и перезапустите бота"],
  running: ["Работает", "Торговый цикл включён"],
  paused: ["На паузе", "Проверка отправленных сделок продолжается"],
  error: ["Ошибка запуска", "Подробности в терминале"],
  stopped: ["Остановлен", "Цикл завершён"],
};
const statuses = {
  confirmed: "Подтверждена", submitted: "Ожидает подтверждения",
  simulated: "Симуляция", failed: "Ошибка", legacy: "Архив",
};
let poll;
let sendingCommand = false;
let trades = [];
let lastJournal = "";

function dateLabel(value) {
  const date = new Date(value);
  return value && Number.isFinite(date.getTime()) ? date.toLocaleString("ru") : "—";
}

function renderJournal() {
  const filter = byId("filter").value;
  const visible = filter === "all" ? trades : trades.filter((trade) => trade.status === filter);
  const journal = JSON.stringify([filter, visible]);
  if (journal === lastJournal) return;
  lastJournal = journal;
  byId("trades").replaceChildren(...visible.map((trade) => {
    const row = document.createElement("tr");
    const pair = row.insertCell();
    const name = document.createElement("strong");
    name.textContent = trade.token_pair || "—";
    pair.append(name);
    if (typeof trade.reasoning === "string" && trade.reasoning.trim()) {
      const details = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = "Решение бота";
      details.append(summary, trade.reasoning);
      pair.append(details);
    }
    const type = { buy: "Покупка", sell: "Продажа" }[trade.type] ?? "—";
    const dex = { dedust: "DeDust", stonfi: "STON.fi" }[trade.dex] ?? trade.dex;
    const unit = trade.type === "buy" ? "TON" : trade.type === "sell" ? trade.token_pair?.split("/")[1] : null;
    const amount = trade.amount != null && unit ? trade.amount + " " + unit : trade.amount;
    for (const value of [type, amount, dex, dateLabel(trade.timestamp || trade.logged_at)]) {
      row.insertCell().textContent = value ?? "—";
    }
    const status = document.createElement("span");
    status.classList.add("pill", trade.status);
    status.textContent = statuses[trade.status];
    row.insertCell().append(status);
    return row;
  }));
  show("empty", visible.length ? "" : trades.length ? "Сделок с таким статусом пока нет" : "В журнале пока нет сделок");
}

function render(data) {
  const [title, detail] = states[data.state];
  show("state", title);
  byId("state").dataset.state = data.state;
  show("detail", data.cycle_active && data.state === "paused"
    ? "Текущий цикл завершится, затем бот встанет на паузу"
    : detail);
  show("mode", data.real_trading ? "Реальные сделки" : "Симуляция");
  byId("mode").classList.toggle("live", data.real_trading);
  show("balance", number(data.balances.TON));
  let balanceTime = data.balances_at ? "Обновлён " + dateLabel(data.balances_at) : "Ожидаем данные кошелька";
  if (data.balances_unavailable) {
    balanceTime = "Не удалось обновить баланс";
    if (data.balances_at) balanceTime += " · Последнее обновление " + dateLabel(data.balances_at);
  }
  show("balance-time", balanceTime);
  const tokens = Object.entries(data.balances).filter(([name, value]) => name !== "TON" && value > 0);
  byId("tokens").replaceChildren(...tokens.map(([name, value]) => {
    const item = document.createElement("li");
    item.textContent = number(value) + " " + name;
    return item;
  }));
  show("model", data.model);
  show("cycle", dateLabel(data.last_cycle));
  show("result", data.cycle_active ? "Выполняется" : data.last_result ?? "Цикл ещё не запускался");
  show("interval", data.interval + " с");
  show("pending", "Ожидают подтверждения " + number(data.pending));
  show("dedust", number(data.market_pools.dedust));
  show("stonfi", number(data.market_pools.stonfi));

  const stats = data.stats;
  show("turnover", ton(stats.turnover_ton));
  show("fees", ton(stats.fees_ton));
  show("pnl", ton(stats.pnl_ton));
  byId("pnl").classList.toggle("positive", Number(stats.pnl_ton) > 0);
  byId("pnl").classList.toggle("negative", Number(stats.pnl_ton) < 0);
  show("pnl-note", stats.unknown_pnl_sales
    ? "Продаж без данных о себестоимости: " + number(stats.unknown_pnl_sales)
    : stats.pnl_ton == null ? "Пока нет данных" : "По подтверждённым продажам");
  show("confirmed", number(stats.counts.confirmed));
  show("total", "Всего записей: " + number(stats.total));

  const control = byId("control");
  control.disabled = !["running", "paused"].includes(data.state);
  control.dataset.action = data.state === "paused" ? "resume" : "pause";
  control.textContent = data.state === "paused" ? "Продолжить" : "Пауза";
  trades = data.trades;
  renderJournal();
}

async function update(action) {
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
  }
}

function refresh() {
  if (poll || sendingCommand) return;
  poll = update().finally(() => { poll = null; });
}

byId("control").addEventListener("click", async () => {
  if (sendingCommand) return;
  const action = byId("control").dataset.action;
  sendingCommand = true;
  byId("control").disabled = true;
  try {
    await poll;
    await update(action);
  } finally {
    sendingCommand = false;
  }
});
byId("filter").addEventListener("change", renderJournal);
refresh();
setInterval(refresh, 2000);
