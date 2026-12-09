# TON AI Trading Bot

🤖 Автономный AI-бот для торговли токенами в TON экосистеме

[![Python 3.8+](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

## ⚠️ ВНИМАНИЕ

Это **экспериментальный проект** для образовательных целей. Используйте только средства, которые готовы потерять полностью. Автор не несет ответственности за финансовые потери.

## 🎯 Возможности

- 🤖 **AI-управление**: Gemini 3.5 Flash-Lite принимает торговые решения
- 💱 **DEX интеграция**: Реальные swap на DeDust
- 📊 **Мониторинг рынка**: Реальные данные с DEX
- 💰 **Покупка и продажа**: Поддержка TON → jetton и jetton → TON на DeDust
- 📝 **История сделок**: Полное логирование всех операций
- 🔧 **Настраиваемость**: Гибкие параметры торговли
- 🛡️ **Безопасность**: Режим симуляции по умолчанию, приватные ключи в .env
- ⚡ **Google AI Studio API**: Прямое подключение к Gemini API

## 🚀 Быстрый старт

### 1. Установка

**Windows:**
```bash
install.bat
```

**Linux/Mac:**
```bash
bash install.sh
```

### 2. Настройка

Создайте `.env` файл:
```bash
cp .env.example .env
```

Заполните:
- `WALLET_MNEMONIC` - 24 слова seed-фразы
- `GEMINI_API_KEY` - API ключ Google AI Studio
- `ENABLE_REAL_TRADING` - false (симуляция) или true (реальные сделки)

### 3. Проверка

```bash
python -m unittest discover -s tests -v
```

### 4. Запуск

```bash
python main.py
```

## 📁 Структура проекта

```
AI_TON/
├── main.py              # Основной цикл бота
├── wallet.py            # TON кошелек
├── ai_trader.py         # AI логика
├── market_data.py       # Данные с DEX
├── dex_handler.py       # Выполнение сделок
├── gas_estimator.py     # Оценка газа продажи через эмуляцию
├── sell_once.py         # Разовая продажа или предварительная оценка
├── config.py            # Конфигурация
├── trade_logger.py      # Логирование
├── cli.py               # CLI интерфейс
├── tests/               # Автономные тесты Gemini и формата транзакций
├── check_balance.py     # Проверка баланса
├── view_markets.py      # Просмотр рынков
├── requirements.txt     # Зависимости
└── .env.example         # Пример конфигурации
```

## 🛠️ Команды CLI

```bash
python cli.py balance    # Показать баланс
python cli.py markets    # Показать рынки
python cli.py trades     # История сделок
python cli.py run        # Запустить бота
```

## ⚙️ Настройки

В `.env` файле:

```env
# AI Configuration
GEMINI_API_KEY=your_google_ai_studio_key
GEMINI_TIMEOUT=30
GEMINI_MODEL=gemini-3.5-flash-lite

# Trading Configuration
MIN_TRADE_AMOUNT=0.1          # Минимальная сумма сделки (TON)
MAX_TRADE_AMOUNT=1.0          # Максимальная сумма сделки (TON)
CHECK_INTERVAL=60             # Интервал проверки (секунды)
ENABLE_REAL_TRADING=false     # Реальная торговля (true/false)
```

⚠️ **ВАЖНО**: По умолчанию бот работает в режиме **симуляции**. Для реальных сделок установите `ENABLE_REAL_TRADING=true`

Продажа получает jetton vault из DeDust Factory и использует payload Jetton Vault
(`0xe3a0d482`). Котировка запрашивается у пула через `estimate_swap_out`;
при ошибке котировки отправка отменяется. `SLIPPAGE_BPS=100` задаёт допуск 1%,
`SWAP_DEADLINE_SECONDS=300` — срок действия обмена в секундах.

Балансы токенов обновляются из сети.

Перед продажей бот подбирает прикладываемую сумму TON и `forward_ton_amount`
через эмуляцию всей цепочки сообщений в TonAPI. В эмуляцию передаётся сообщение
с пустой подписью. Бот проверяет событие обмена и выплату TON на кошелёк,
затем добавляет запас `GAS_MARGIN_BPS` (по умолчанию 20%). При ошибке эмуляции
отправка отменяется.

`GAS_MAX_BUDGET_TON=0.3` ограничивает прикладываемую сумму сверху.
Фактическая сумма подбирается для каждой продажи; комиссия кошелька
рассчитывается отдельно. `TONAPI_API_KEY` можно задать для доступа с API-ключом.

Оценка газа разовой продажи 0.1 STON по публичному адресу:

```bash
python sell_once.py --amount 0.1 --preview --address YOUR_WALLET_ADDRESS
```

Разовая продажа:

```bash
python sell_once.py --amount 0.1 --execute
```

## 📊 Как это работает

1. **Подключение**: Бот подключается к TON сети и DeDust API
2. **Анализ**: Получает данные о пулах ликвидности и балансах
3. **Решение**: AI анализирует рынок и принимает решение (купить/продать/держать)
4. **Расчет**: Запрашивает резервы пула и рассчитывает min_out с 1% slippage
5. **Исполнение**: Выполняет сделку на DeDust
6. **Логирование**: Записывает результат в историю
7. **Повтор**: Ждет интервал и повторяет цикл

### AI стратегия:

- **Покупка**: TON → Token (когда цена выгодная)
- **Держание**: Ждет роста цены токенов
- **Продажа**: Token → TON (фиксирует прибыль)

AI видит все ваши балансы и может самостоятельно решить продать токены для получения прибыли.

## 🔒 Безопасность

- ✅ Используйте **отдельный кошелек** для экспериментов
- ✅ Храните приватные ключи в `.env`
- ✅ Начинайте с **малых сумм** (1-2 TON)
- ✅ Мониторьте активность бота
- ✅ Добавьте `.env` в `.gitignore`

## 📝 Лицензия

MIT License - см. [LICENSE](LICENSE)

## ⚠️ Disclaimer

Этот проект предоставляется "как есть" без каких-либо гарантий. Криптовалютная торговля несет существенный риск потери средств. Автор не несет ответственности за любые финансовые потери, возникшие в результате использования этого ПО.

## 🔗 Ресурсы

- [TON Documentation](https://ton.org/docs)
- [DeDust Docs](https://docs.dedust.io)
- [Gemini API](https://ai.google.dev/gemini-api/docs)
- [pytoniq](https://github.com/yungwine/pytoniq)

## 📈 Roadmap

- [x] Реализация реальных swap транзакций (DeDust)
- [x] Интеграция с Google AI Studio API
- [x] Режим симуляции для безопасного тестирования
- [x] Покупка токенов (TON → Token)
- [x] Формирование продажи токенов (Token → TON)
- [x] Автоматический расчет slippage (1%)
- [x] Поддержка 6 токенов (USDT, STON, DUST, wsTON, GOMINING)
- [ ] Арбитраж между пулами
- [ ] Stop-loss / Take-profit
- [ ] Веб-интерфейс
- [ ] Telegram уведомления
- [ ] Backtesting
- [ ] Multi-wallet поддержка

---

**Сделано с ❤️ для TON экосистемы**

*Удачи в экспериментах! 🚀*
