# Bybit Trader (ai2 + veto2)

Тргува на **Bybit** по сигналите од Telegram каналот, само за **daily/ai2** и **daily/veto2**,
со филтер на коини (само профитабилни 3 дена, без скорешна загуба) — истата логика како SN89 бриџот.

## Поставки (config.json)

| клуче | вредност | значење |
|---|---|---|
| `exchange` | bybit | берза |
| `mode` | paper / live | симулација или реални пари |
| `bots` | [14, 13] | ai2 (14), veto2 (13) |
| `leverage` | 30 | левериџ |
| `max_positions` | 2 | макс истовремени |
| `position_alloc_pct` | 45 | % од баланс по позиција |
| `sl_pct_override` | 0.013 | стоп 1,3% (со нарачката) |
| `trail_trigger_pct` | 0.02 | од +2% почнува trailing |
| `trail_dist_pct` | 0.004 | следи 0,4% зад врвот |
| `max_consecutive_losses` | 2 | 2 загуби по ред → cooldown |
| `cooldown_hours` | 24 | cooldown трае 24ч |
| `coin_filter` | true | само профитабилни коини (3д) + cooldown 12ч |
| `daily_state_dir` | /root/daily_bot/state | од каде ги чита скоровите на коините |
| `btc_regime_filter` | true | тргувај само кога BTC е во DOWN режим |
| `btc_regime_max_ch3` | -1.0 | BTC 3-дневна промена мора да е под ова (%) |
| `bots` | [15, 14, 13] | dayTrendProAI (15, приоритет) → ai2 (14) → veto2 (13) |

## Две скрипти

| скрипта | што прави |
|---|---|
| `bot_trader.py` | **сам ги чита сигналите** од Telegram (QR најава) и тргува на Bybit |
| `signal_reader.py` | само чита сигнали → `signals.txt` / `signals.jsonl` (без клучеви). Види [README_SIGNAL_READER.md](README_SIGNAL_READER.md) |

Трејдерот може и да чита од фајл (feed режим): `python3 bot_trader.py --config config.json --feed signals.jsonl`

## Инсталација

```bash
pip3 install -r requirements.txt
python3 bot_trader.py --login        # еднаш: QR најава со твојот Telegram
python3 bot_trader.py --config config.json
```

## Заштити

- **BTC режим**: не отвора позиции ако BTC 3-дневната промена е над прагот
- **Филтер на коини**: само коини со позитивен 3-дневен PnL + без скорешна загуба (12ч)
- **2 загуби по ред** → cooldown 24ч
- **Синхронизација со берза**: позиции затворени од SL/TP се бришат локално
- **Trailing** по +2%, SL 1,3% со нарачката

## Безбедност

- Bybit клуч: **само Read + Trade**, БЕЗ Withdraw, со IP ограничување.
- Не го споделувај config.json (содржи клучеви).
- Изолиран маржин се поставува автоматски каде што е дозволено (unified акаунти го одбиваат — нормално).
