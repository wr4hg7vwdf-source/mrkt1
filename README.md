# MRKT Trading Bot

Telegram-бот для автоматической торговли подарками на платформе [MRKT](https://t.me/mrkt) (tgmrkt.io).

## Возможности

- **Мониторинг рынка** — постоянный скан листингов с автоматическим определением floor price
- **Арбитраж** — автоматическая покупка подарков ниже рыночной цены и выставление на продажу
- **Telegram UI** — дашборд с профитом, историей сделок и настройками
- **Ручные операции** — команды `/buy`, `/sell`, `/floor`, `/balance`
- **SQLite** — полная история всех транзакций
- **Anti-detection** — рандомные задержки между запросами, реалистичные заголовки
- **WebSocket** — real-time мониторинг новых листингов (опционально, быстрее polling)
- **Авто-обновление токена** — через Pyrogram session (токен живёт ~30 дней)

## Архитектура

```
mrkt_bot/
├── api/
│   ├── client.py          # Async HTTP-клиент для api.tgmrkt.io
│   ├── token_refresher.py  # Автообновление токена через Pyrogram
│   ├── ws_monitor.py       # WebSocket (Socket.IO) real-time мониторинг
│   └── __init__.py
├── trading/
│   ├── engine.py          # Торговый движок (мониторинг, расчёт, исполнение)
│   └── __init__.py
├── bot/
│   ├── app.py             # Инициализация бота и lifecycle
│   ├── handlers.py        # Telegram handlers (dashboard, history, settings)
│   └── __init__.py
├── db/
│   ├── database.py        # SQLite (trades, settings, floor snapshots)
│   └── __init__.py
└── config.py              # Конфигурация из .env
```

## Быстрый старт

### 1. Установка

```bash
git clone <repo-url>
cd mrkt-trading-bot
pip install -e ".[dev]"
```

### 2. Настройка

```bash
cp .env.example .env
```

Заполните `.env`:

```env
BOT_TOKEN=123456:ABC-DEF...        # Токен Telegram бота от @BotFather
ADMIN_IDS=123456789                 # Ваш Telegram ID (через запятую для нескольких)
MRKT_ACCESS_TOKEN=xxxxxxxx-xxxx... # Токен MRKT (см. ниже)
```

### 3. Как получить MRKT токен

**Вариант A — через DevTools:**
1. Откройте [web.telegram.org](https://web.telegram.org)
2. Зайдите в бот [@mrkt](https://t.me/mrkt) → Open App
3. Откройте DevTools (F12) → Network
4. Найдите запрос к `api.tgmrkt.io/api/v1/auth`
5. Из Response скопируйте `token` (UUID)

**Вариант B — через Pyrogram/Telethon:**
```python
from pyrogram import Client
from pyrogram.raw.functions.messages import RequestAppWebView
from pyrogram.raw.types import InputBotAppShortName, InputUser
from urllib.parse import unquote
import requests

client = Client('session', api_id=YOUR_API_ID, api_hash='YOUR_API_HASH')

async def get_token():
    async with client:
        bot = await client.get_users('mrkt')
        peer = await client.resolve_peer('mrkt')
        bot_input = InputUser(user_id=bot.id, access_hash=bot.raw.access_hash)
        app = InputBotAppShortName(bot_id=bot_input, short_name='app')
        view = await client.invoke(RequestAppWebView(peer=peer, app=app, platform='android'))
        init_data = unquote(view.url.split('tgWebAppData=')[1].split('&tgWebAppVersion')[0])
        r = requests.post('https://api.tgmrkt.io/api/v1/auth', json={'data': init_data})
        return r.json()['token']
```

> Токен действует ~30 дней. Рекомендуется использовать автообновление (см. ниже).

### 4. Автообновление токена (рекомендуется)

Добавьте в `.env`:
```env
TG_API_ID=12345678                    # my.telegram.org → API development tools
TG_API_HASH=abcdef1234567890abcdef    # my.telegram.org → API development tools
TG_SESSION_PATH=sessions/main.session # путь к Pyrogram .session файлу
AUTO_REFRESH_TOKEN=true
```

Создайте Pyrogram сессию:
```python
from pyrogram import Client
app = Client("sessions/main", api_id=12345678, api_hash="your_hash")
app.run()  # войдите по номеру телефона, сессия сохранится
```

Бот будет автоматически обновлять токен каждые 24 часа.

### 5. WebSocket мониторинг (опционально)

Для real-time реакции на новые листинги (быстрее чем polling):
```env
WS_ENABLED=true
```

### 6. Запуск

```bash
python main.py
```

## Команды бота

| Команда | Описание |
|---------|----------|
| `/start` | Главное меню |
| `/balance` | Баланс кошелька |
| `/floor Collection Name` | Floor price коллекции |
| `/buy gift_id` | Купить подарок вручную |
| `/sell gift_id price_ton` | Выставить на продажу |
| `/set key value` | Изменить настройку |

### Inline-кнопки

- **Dashboard** — профит 24h/7d/all, баланс, статус торговли
- **History** — последние сделки с P&L
- **Settings** — все настройки в одном месте
- **Floor Prices** — текущие floor prices коллекций
- **START/STOP Trading** — запуск/остановка торгового движка

## Настройки

| Параметр | Описание | Default |
|----------|----------|---------|
| `min_profit_percent` | Минимальный % профита для покупки | 5.0 |
| `platform_fee_percent` | Комиссия MRKT (при продаже) | 5.0 |
| `poll_interval_sec` | Интервал сканирования (сек) | 10 |
| `max_buy_price_ton` | Макс. цена покупки (TON) | 100.0 |
| `auto_resell_undercut_ton` | Скидка от floor при продаже (TON) | 0.01 |
| `collections_whitelist` | Фильтр коллекций (через запятую) | пусто (все) |

Все настройки можно изменять через `/set` или inline-меню без перезапуска.

## Комиссия MRKT

Комиссия динамическая — определяется сервером и может меняться:
- **Покупка подарков**: 0% от MRKT (только комиссия сети TON)
- **Продажа подарков**: 0–10%, зависит от промо-акций и уровня трейдинга
- **Продажа стикеров**: 10%
- **Discount per level**: более высокий торговый объём снижает комиссию

Бот автоматически пытается определить актуальную комиссию из `/api/v1/me` при запуске.
Если не удалось — используется значение `PLATFORM_FEE_PERCENT` из `.env` (по умолчанию 5%).

## Формула профита

```
sell_price = floor_price - undercut
fee = sell_price × (platform_fee_percent / 100)
net_profit = sell_price - fee - buy_price
profit_percent = (net_profit / buy_price) × 100

Триггер покупки: profit_percent >= min_profit_percent
```

## Добавление сессий

Для работы с несколькими аккаунтами:

1. Создайте Pyrogram-сессию для каждого аккаунта:
   ```bash
   mkdir -p sessions/
   # Используйте скрипт из Вариант B выше
   ```

2. Добавьте в `.env`:
   ```env
   MRKT_ACCESS_TOKEN=token-from-account-1
   ```

3. Для мульти-аккаунта — запустите несколько инстансов с разными `.env` файлами:
   ```bash
   BOT_TOKEN=bot1_token MRKT_ACCESS_TOKEN=token1 python main.py &
   BOT_TOKEN=bot2_token MRKT_ACCESS_TOKEN=token2 python main.py &
   ```

## API Endpoints (для разработки)

Полный список обнаруженных эндпоинтов `api.tgmrkt.io/api/v1`:

<details>
<summary>Развернуть список</summary>

**Торговля подарками:**
- `POST /gifts/saling` — поиск/фильтрация подарков на продаже
- `POST /gifts/buy` — покупка `{ids: [...], prices: {id: nanoTON}}`
- `POST /gifts/sale` — выставить на продажу `{ids: [...], price: nanoTON}`
- `POST /gifts/sale/cancel` — снять с продажи
- `POST /gifts/sale/change-price` — изменить цену
- `GET /gifts/gift/{id}` — детали подарка
- `POST /gifts/by-ids` — подарки по ID
- `POST /gifts/saling/by-ids` — листинги по ID

**Коллекции/метаданные:**
- `GET /gifts/collections` — все коллекции
- `POST /gifts/models` — модели по коллекциям
- `POST /gifts/backdrops` — фоны по коллекциям
- `POST /gifts/symbols` — символы по коллекциям
- `GET /gift-statistics` — статистика торговли

**Профиль/кошелёк:**
- `POST /auth` — авторизация (Telegram initData)
- `GET /me` — профиль
- `GET /balance` — баланс
- `GET /wallet` — кошелёк
- `GET /history` — история транзакций
- `GET /history/pending` — ожидающие транзакции
- `GET /transactions/await` — транзакции на подтверждение

**WebSocket:**
- `wss://ws.tgmrkt.io` — Socket.IO с Bearer-токеном

</details>

## Лицензия

MIT
