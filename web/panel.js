const byId = (id) => document.getElementById(id);
const show = (id, value) => { byId(id).textContent = value; };
const formatNumber = new Intl.NumberFormat("ru", { maximumFractionDigits: 9 });
const number = (value) => value == null ? "—" : formatNumber.format(value);
const ton = (value) => value == null ? "—" : number(value) + " TON";
const states = {
  demo: ["Демонстрация", "Учебные данные для просмотра панели"],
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
let lastCycles = "";

const stages = {
  confirmation: "Подтверждение", balance: "Баланс", market: "Рынок",
  gemini: "Gemini", execution: "Исполнение",
};

function renderDiagnostics(data) {
  byId("pending-orders").hidden = !data.pending_orders.length;
  byId("pending-list").replaceChildren(...data.pending_orders.map((order) => {
    const item = document.createElement("li");
    const age = order.age_seconds == null ? "время отправки неизвестно" : number(order.age_seconds) + " с ожидания";
    item.textContent = [order.pair || "Заявка", age, order.needs_review ? "Нужна ручная сверка" : "Ожидает подтверждения"].join(" · ");
    const check = document.createElement("span");
    const result = order.check_result === "error" ? "Ошибка TonAPI" : "Окончательного результата пока нет";
    check.textContent = order.checked_at ? dateLabel(order.checked_at) + " · " + result : "Проверка ещё не выполнялась в этом запуске";
    item.append(check);
    if (order.expired) {
      const expiry = document.createElement("span");
      expiry.textContent = "Срок подписи истёк. Проверьте, успела ли сеть принять заявку.";
      item.append(expiry);
    }
    if (order.message_hash) {
      const link = document.createElement("a");
      link.href = "https://tonviewer.com/transaction/" + order.message_hash;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = "Проверить хеш в Tonviewer";
      item.append(link);
    }
    return item;
  }));
  const encoded = JSON.stringify(data.cycles);
  if (encoded === lastCycles) return;
  lastCycles = encoded;
  const items = data.cycles.map((cycle) => {
    const item = document.createElement("li");
    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.textContent = [dateLabel(cycle.timestamp), stages[cycle.stage], cycle.result].filter(Boolean).join(" · ");
    details.append(summary);
    const action = { hold: "Удерживать", buy: "Купить", sell: "Продать" }[cycle.type || cycle.action];
    for (const value of [[action, cycle.token_pair, cycle.amount].filter(Boolean).join(" "), cycle.reasoning, cycle.detail]) {
      if (!value) continue;
      const line = document.createElement("span");
      line.textContent = value;
      details.append(line);
    }
    item.append(details);
    return item;
  });
  if (!items.length) {
    const item = document.createElement("li");
    item.textContent = "Циклов пока нет";
    items.push(item);
  }
  byId("cycle-list").replaceChildren(...items);
}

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
    if (trade.reasoning || trade.network_fees_ton != null) {
      const details = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = "Детали сделки";
      details.append(summary);
      const fields = [
        trade.reasoning,
        trade.input != null ? `Обмен: ${number(trade.input)} ${trade.input_unit} → ${number(trade.output)} ${trade.output_unit}` : null,
        trade.balance_change_ton != null ? "Изменение кошелька: " + ton(trade.balance_change_ton) : null,
        trade.network_fees_ton != null ? "Сетевая комиссия: " + ton(trade.network_fees_ton) : null,
        trade.cost_basis_ton != null ? "Себестоимость: " + ton(trade.cost_basis_ton) : null,
        trade.pnl_ton != null ? "Реализованный PnL: " + ton(trade.pnl_ton) : null,
      ];
      for (const value of fields.filter(Boolean)) {
        const line = document.createElement("span");
        line.className = "trade-detail";
        line.textContent = value;
        details.append(line);
      }
      if (typeof trade.transaction_hash === "string" && /^[a-f0-9]{64}$/i.test(trade.transaction_hash)) {
        const link = document.createElement("a");
        link.href = "https://tonviewer.com/transaction/" + trade.transaction_hash;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = "Транзакция в Tonviewer";
        details.append(link);
      }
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
  show("mode", data.state === "demo" ? "Учебные данные" : data.real_trading ? "Реальные сделки" : "Симуляция");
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
  show("wallet-costs", ton(stats.wallet_costs_ton));
  show("failed-costs", "Из них ошибки: " + ton(stats.failed_costs_ton));
  const volumes = Object.entries(stats.volumes);
  byId("volumes").replaceChildren(...(volumes.length ? volumes : [["—", null]]).map(([unit, amount]) => {
    const item = document.createElement("li");
    item.textContent = amount == null ? unit : number(amount) + " " + unit;
    return item;
  }));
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
  renderDiagnostics(data);
  renderJournal();
}

async function update(action) {
  try {
    const scope = byId("scope").value;
    const query = "?scope=" + encodeURIComponent(scope);
    const response = action
      ? await fetch("/api/" + action + query, { method: "POST", headers: { "X-Panel-Request": "1" } })
      : await fetch("/api/status" + query);
    if (!response.ok) throw new Error(response.status);
    const data = await response.json();
    if (byId("scope").value !== scope) return;
    render(data);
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
byId("scope").addEventListener("change", refresh);
refresh();
setInterval(refresh, 2000);
