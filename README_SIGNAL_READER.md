# signal_reader.py — читач на сигнали (без лозинки/клучеви)

Самостојна скрипта која ги чита сигналите од Telegram каналот и ги запишува во два фајла.
**Не содржи никакви лозинки, токени или API клучеви.** Најавата е со QR код (еднаш).

## Што прави

- Чита само пораки со `#signal` од нашите ботови (`trend`/`daily`) — DipPop и `STATUS` се игнорираат
- Пишува:
  - `signals.txt` — читлив лог: `<UTC> | bot/version | SIGNAL | SYMBOL | k=v ... | raw JSON`
  - `signals.jsonl` — по еден raw JSON на линија (за `bot_trader.py --feed`)
  - `signals.offset` — последен прочитан id (нема дупликати по рестарт)

## Инсталација

```bash
pip3 install telethon qrcode pillow
python3 signal_reader.py --login      # еднаш — скенирај QR (Telegram → Settings → Devices)
```

## Употреба

```bash
python3 signal_reader.py              # чита континуирано (на 10s) → signals.txt + signals.jsonl
python3 signal_reader.py --once       # само една проверка
python3 signal_reader.py --channel @premtradsignal --interval 5
```

## Во комбинација со bot_trader.py

**Опција 1 (најпросто):** `bot_trader.py` сам ги чита сигналите — не ти треба оваа скрипта.

**Опција 2 (два процеси):** читачот пишува, трејдерот чита фајл:

```bash
python3 signal_reader.py &                                    # читач (Telegram → signals.jsonl)
python3 bot_trader.py --config config.json --feed signals.jsonl
```

Така трејдерот не мора сам да се најавува на Telegram.

## Безбедност

- Сесијата се чува локално во `signal_reader.session` (не ја качувај на GitHub — во `.gitignore` е)
- Нема лозинки во кодот — само QR најава што ја правиш ти
