#!/usr/bin/env python3
"""
================================================================================
  BotTrader — нови ботови (Trend + Daily, v1 и v2)
================================================================================
  Чита сигнали од Telegram каналот (преку ТВОЈОТ Telegram акаунт) и ги
  тргува на ТВОЈОТ Bybit / Binance акаунт.

  Кој бот да се тргува? Во --setup избираш БРОЕВИ од каталогот, со запирка:
  пример: 1,5,12,14  (Trend·rules + Trend·rules2 + Daily·rules2 + Daily·ai2).
  Секој сигнал во каналот носи #signal JSON со polinjata bot и version —
  апликацијата тргува само за избраните. ДипПоп сигналите (без bot/version) се игнорираат.

  ЗОШТО TELEGRAM АКАУНТ?
  ----------------------
  Каналот е приватен (само членови можат да го читаат). Оваа програма се
  најавува со ТВОЈОТ телефонски број (како во Telegram апликацијата) и ги
  чита пораките како обичен член. Нема сервер, нема API, нема линкови —
  ништо не знае каде е ботот освен Telegram.

  ПРВО ПУШТАЊЕ:
      python bot_trader.py --login      # најава со телефон (еднаш)
      python bot_trader.py --setup      # поставки (коини, левериџ, режим)
      python bot_trader.py              # старт

  КОМАНДИ:
      --login    најава / проверка на Telegram сесија
      --setup    поставки (кои ботови по број, exchange, leverage, paper/live)
      --list     листа на сите достапни ботови (броеви + опис)
      --status   што е отворено сега
      --logout   избриши ја Telegram сесијата
================================================================================
"""

import os
import sys
import json
import time
import asyncio
import argparse
import hashlib
import hmac
import urllib.parse
from datetime import datetime, timezone
from typing import Optional, List, Dict

try:
    import requests
except ImportError:
    print("\n  ❌ Недостасува пакет: requests")
    print("  Инсталирај:  pip install requests telethon\n")
    sys.exit(1)

HAS_TELETHON = True
try:
    from telethon import TelegramClient, events
    from telethon.tl.types import Channel, Chat
    from telethon.errors import (
        SessionPasswordNeededError,
        PhoneNumberInvalidError,
        PhoneNumberBannedError,
        PhoneCodeInvalidError,
        PhoneCodeExpiredError,
        FloodWaitError,
        ApiIdInvalidError,
    )
except ImportError:
    HAS_TELETHON = False  # --list / --test-signal / --setup работат и без него

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
SESSION_PATH = os.path.join(BASE_DIR, "telegram_session")

# Публични Telegram API credentials (исти за сите апарати, не се тајни)
TG_API_ID = 2040
TG_API_HASH = "b18441a1ff607e10a989891a5462e627"

DEFAULT_CONFIG = {
    "channel": "@premtradsignal",
    "tg_api_id": 0,
    "tg_api_hash": "",
    "exchange": "bybit",
    "mode": "paper",
    "leverage": 1,
    "bots": [1],               # броеви од BOT_CATALOG (пример: 1,5,12,14)
    "coins": [],               # опционален филтер по коин (празно = сите)
    "max_positions": 4,
    "bybit_api_key": "",
    "bybit_api_secret": "",
    "binance_api_key": "",
    "binance_api_secret": "",
}

# ============================================================
#  КАТАЛОГ НА БОТОВИ — редоследот е ист како на дашбордот
#  (број -> кој бот + верзија + кратко објаснување)
# ============================================================
BOT_CATALOG = [
    {"id": 1,  "bot": "trend", "version": "rules",  "name": "Trend·rules",  "desc": "4h тренд, само long"},
    {"id": 2,  "bot": "trend", "version": "veto",   "name": "Trend·veto",   "desc": "правила + AI вето"},
    {"id": 3,  "bot": "trend", "version": "auto",   "name": "Trend·auto",   "desc": "AI одлучува long/short"},
    {"id": 4,  "bot": "trend", "version": "ens",    "name": "Trend·ens",    "desc": "2 AI гласаат"},
    {"id": 5,  "bot": "trend", "version": "rules2", "name": "Trend·rules2", "desc": "v2 long+short"},
    {"id": 6,  "bot": "trend", "version": "veto2",  "name": "Trend·veto2",  "desc": "v2 + AI вето"},
    {"id": 7,  "bot": "trend", "version": "auto2",  "name": "Trend·auto2",  "desc": "v2 AI long/short"},
    {"id": 8,  "bot": "trend", "version": "ens2",   "name": "Trend·ens2",   "desc": "v2 2 AI гласаат"},
    {"id": 9,  "bot": "daily", "version": "rules",  "name": "Daily·rules",  "desc": "15m дипови, само long"},
    {"id": 10, "bot": "daily", "version": "veto",   "name": "Daily·veto",   "desc": "правила + AI вето"},
    {"id": 11, "bot": "daily", "version": "ai",     "name": "Daily·ai",     "desc": "AI enter/hold/exit"},
    {"id": 12, "bot": "daily", "version": "rules2", "name": "Daily·rules2", "desc": "v2 дипови + rally shorts"},
    {"id": 13, "bot": "daily", "version": "veto2",  "name": "Daily·veto2",  "desc": "v2 правила + AI вето"},
    {"id": 14, "bot": "daily", "version": "ai2",    "name": "Daily·ai2",    "desc": "v2 AI со shorts"},
    {"id": 15, "bot": "swing", "version": "dayTrendProAI", "name": "dayTrendProAI", "desc": "AI дневни/неделни трендови (приоритет)"},
]

def catalog_entry(bot, version):
    for e in BOT_CATALOG:
        if e["bot"] == bot and e["version"] == version:
            return e
    return None

def selected_bots(cfg):
    # catalog entries избрани во config (по ред на броевите)
    ids = [int(x) for x in cfg.get("bots", []) if str(x).strip().isdigit()]
    return [e for e in BOT_CATALOG if e["id"] in ids]

def print_catalog():
    print("  Достапни ботови (избери по број, со запирка):\n")
    for e in BOT_CATALOG:
        print(f"    {str(e['id']).rjust(2)}) {e['name'].ljust(13)} — {e['desc']}")
    print()

COIN_CHOICES = ["BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "TRX",
                "LINK", "AVAX", "LTC", "BCH", "SUI", "NEAR", "DOT",
                "ARB", "OP", "TIA", "APT", "FIL", "INJ", "SEI"]


# ══════════════════════════════════════════════════════════════════════════
#  CONFIG
# ══════════════════════════════════════════════════════════════════════════
def load_config() -> dict:
    if not os.path.exists(CONFIG_PATH):
        return {}
    try:
        with open(CONFIG_PATH) as f:
            cfg = json.load(f)
    except Exception:
        return {}
    return {**DEFAULT_CONFIG, **cfg}


def save_config(cfg):
    with open(CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)


def ask(q, default=""):
    s = f" [{default}]" if default else ""
    try:
        v = input(f"{q}{s}: ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        sys.exit(0)
    return v or default


# ══════════════════════════════════════════════════════════════════════════
#  TELEGRAM LOGIN
# ══════════════════════════════════════════════════════════════════════════
def normalize_phone(raw: str) -> str:
    """Clean a phone number: remove spaces/dashes/brackets, one leading '+'."""
    s = (raw or "").strip()
    for ch in (" ", "-", "(", ")", ".", "/", "\t", "\u00a0", "\u2013", "\u2014"):
        s = s.replace(ch, "")
    if s.startswith("00"):
        s = "+" + s[2:]
    if s and not s.startswith("+"):
        s = "+" + s
    return s


def phone_looks_valid(p: str) -> bool:
    return p.startswith("+") and p[1:].isdigit() and 8 <= len(p[1:]) <= 15



def get_tg_creds():
    """API credentials — optional override from config.json (tg_api_id/tg_api_hash)."""
    try:
        cfg = load_config()
        return (int(cfg.get("tg_api_id") or TG_API_ID),
                str(cfg.get("tg_api_hash") or TG_API_HASH))
    except Exception:
        return TG_API_ID, TG_API_HASH


def render_qr(url: str):
    """QR за скенирање: зачувај login_qr.png и отвори ја, па ASCII како резерва."""
    try:
        import qrcode
    except ImportError:
        print("\n  ⚠️  Недостасува пакетот 'qrcode' —  pip install qrcode pillow")
        return False
    try:
        png = os.path.join(os.path.dirname(os.path.abspath(__file__)), "login_qr.png")
        qrcode.make(url).save(png)
        print(f"  📱 QR кодот е зачуван: {png}")
        try:
            if sys.platform == "darwin":
                os.system(f"open {png}")
            elif os.name == "nt":
                os.startfile(png)  # type: ignore
            else:
                os.system(f"xdg-open {png} 2>/dev/null &")
        except Exception:
            pass
    except Exception as e:
        print(f"  ⚠️ не можам да ја отворам сликата: {e}")
    try:
        q = qrcode.QRCode(border=2, box_size=1)
        q.add_data(url)
        q.make(fit=True)
        q.print_ascii(invert=True)
        return True
    except ImportError:
        print("\n  ⚠️  Недостасува пакетот 'qrcode'.")
        print("     Инсталирај:  pip install qrcode\n")
        print(f"  Или отвори го овој линк на телефон:\n  {url}\n")
        return False
    except Exception as e:
        print(f"  ⚠️ QR рендер: {e}")
        print(f"  Линк: {url}")
        return False


async def login_with_qr():
    """Login by scanning a QR with the Telegram app (no codes needed)."""
    api_id, api_hash = get_tg_creds()
    client = TelegramClient(SESSION_PATH, api_id, api_hash)
    await client.connect()

    if await client.is_user_authorized():
        me = await client.get_me()
        print(f"  ✅ Веќе најавен како: {me.first_name or ''} (@{me.username or me.phone})")
        await client.disconnect()
        return True

    print("""
  📱 НАЈАВА СО QR КОД

  1. Отвори Telegram на телефон (со твојот број)
  2. Settings (Поставки) → Devices (Уреди)
  3. „Link Desktop Device" (Поврзи уред)
  4. Скенирај го QR кодот подолу 👇
""")

    deadline = time.time() + 240   # 4 минути
    qr = await client.qr_login()
    render_qr(qr.url)

    while time.time() < deadline:
        try:
            await qr.wait(timeout=25)
            # успешно скенирано
            try:
                me = await client.get_me()
                print(f"\n  ✅ Најавен како: {me.first_name or ''} (@{me.username or me.phone})")
            except Exception:
                print("\n  ✅ Најавен.")
            await client.disconnect()
            return True
        except asyncio.TimeoutError:
            # QR истече — нов
            print("\n  ⏳ QR истече, нов код...\n")
            try:
                qr = await client.qr_login()
                render_qr(qr.url)
            except Exception as e:
                print(f"  ❌ {e}")
                await client.disconnect()
                return False
        except SessionPasswordNeededError:
            print("\n  🔐 Имаш 2FA.")
            pwd = ask("  Твојата Telegram лозинка", "")
            try:
                await client.sign_in(password=pwd)
                print("\n  ✅ Најавен.")
                await client.disconnect()
                return True
            except Exception as e:
                print(f"  ❌ {e}")
                await client.disconnect()
                return False
        except Exception as e:
            print(f"\n  ❌ {type(e).__name__}: {e}")
            await client.disconnect()
            return False

    print("\n  ⏱ Времето истече. Пушти --login повторно.\n")
    await client.disconnect()
    return False


async def telegram_login():
    """Interactive login — QR (default) or phone + code."""
    print("\n" + "=" * 64)
    print("  Telegram најава")
    print("=" * 64)
    print("""
  Како сакаш да се најавиш?

    1) 📱 QR КОД  — скенираш со телефон (најлесно, без кодови)
    2) ☎️  ТЕЛЕФОН + КОД — ако QR не работи
""")
    choice = ask("  Избери (1/2)", "1").strip()

    if choice == "2":
        return await login_phone_code()
    return await login_with_qr()


async def login_phone_code():
    """Login with phone number + code."""
    print("""
  Ќе се најавиш со ТВОЈОТ телефонски број.

  Внеси го бројот СО државен код, на пример:
      +49 1512 3456789     (Germany — БЕЗ водечка 0!)
      +389 70 123 456      (Macedonia — БЕЗ водечка 0!)

  ✔ Празни места и цртички се дозволени — програмата ги брише.
  ✔ Мора да почнува со '+' .
""")

    phone = ""
    for _ in range(3):
        raw = ask("  Телефонски број", "")
        if not raw:
            print("  ❌ Откажано")
            return False
        phone = normalize_phone(raw)
        if phone_looks_valid(phone):
            break
        print(f"\n  ❌ „{raw}\" не е валиден број.")
        print("     Треба: + и 8-15 цифри. Пример: +4915123456789\n")
        phone = ""
    if not phone:
        return False

    print(f"\n  📱 Број: {phone}")
    print("     Ако е погрешен, притисни Ctrl+C сега и почни повторно.\n")

    api_id, api_hash = get_tg_creds()
    client = TelegramClient(SESSION_PATH, api_id, api_hash)
    await client.connect()

    if await client.is_user_authorized():
        me = await client.get_me()
        print(f"  ✅ Веќе најавен како: {me.first_name or ''} (@{me.username or me.phone})")
        await client.disconnect()
        return True

    # ── Изпрати код ──
    sent = None
    for attempt in range(2):
        try:
            sent = await client.send_code_request(phone)
            print("  ✅ Кодот е пратен.")
            print("     Погледни ја Telegram апликацијата на ТОЈ телефон.")
            print("     Пораката е од „Telegram\" (не SMS).\n")
            break
        except PhoneNumberInvalidError:
            print(f"\n  ❌ Telegram: бројот „{phone}\" е невалиден.")
            print("     Провери го државниот код (пр. +49 за Германија).\n")
            await client.disconnect()
            return False
        except PhoneNumberBannedError:
            print("\n  ❌ Овој број е блокиран во Telegram.\n")
            await client.disconnect()
            return False
        except FloodWaitError as e:
            print(f"\n  ⏳ Премногу обиди. Почекај {e.seconds} секунди и пушти повторно.\n")
            await client.disconnect()
            return False
        except ApiIdInvalidError:
            print("\n  ❌ API конфигурацијата е невалидна (api_id/api_hash).\n")
            await client.disconnect()
            return False
        except Exception as e:
            print(f"\n  ❌ Грешка: {type(e).__name__}: {e}")
            if attempt == 0:
                again = ask("  Да пробам повторно? (d/n)", "d")
                if again.lower() not in ("d", "y", "да", ""):
                    await client.disconnect()
                    return False
                continue
            await client.disconnect()
            return False

    # ── Внеси код ──
    for attempt in range(3):
        code = ask("  Код од Telegram (5 цифри)", "").strip().replace(" ", "")
        if not code:
            print("  ❌ Откажано")
            await client.disconnect()
            return False
        try:
            await client.sign_in(phone=phone, code=code,
                                 phone_code_hash=sent.phone_code_hash if sent else None)
            break
        except SessionPasswordNeededError:
            print("\n  🔐 Имаш двофакторска заштита (2FA).")
            pwd = ask("  Твојата Telegram лозинка", "")
            if not pwd:
                await client.disconnect()
                return False
            try:
                await client.sign_in(password=pwd)
                break
            except Exception as e:
                print(f"\n  ❌ Погрешна лозинка: {e}\n")
                await client.disconnect()
                return False
        except PhoneCodeInvalidError:
            print(f"\n  ❌ Погрешен код. Обиди {attempt + 1}/3.\n")
            continue
        except PhoneCodeExpiredError:
            print("\n  ❌ Кодот истече. Пушти --login повторно.\n")
            await client.disconnect()
            return False
        except Exception as e:
            print(f"\n  ❌ {type(e).__name__}: {e}\n")
            continue
    else:
        await client.disconnect()
        return False

    try:
        me = await client.get_me()
        print(f"\n  ✅ Најавен како: {me.first_name or ''} (@{me.username or me.phone})")
    except Exception:
        print("\n  ✅ Најавен.")
    await client.disconnect()
    return True


async def telegram_logout():
    if not os.path.exists(SESSION_PATH + ".session"):
        print("  Нема активна сесија")
        return
    api_id, api_hash = get_tg_creds()
    client = TelegramClient(SESSION_PATH, api_id, api_hash)
    await client.connect()
    try:
        await client.log_out()
        print("  ✅ Одјавен. Сесијата е избришана.")
    except Exception as e:
        print(f"  ⚠️ {e}")
    await client.disconnect()
    try:
        os.remove(SESSION_PATH + ".session")
    except Exception:
        pass


def has_session() -> bool:
    return os.path.exists(SESSION_PATH + ".session")


# ══════════════════════════════════════════════════════════════════════════
#  SIGNAL PARSING
# ══════════════════════════════════════════════════════════════════════════
def parse_signal(text: str) -> Optional[dict]:
    if not text or "#signal" not in text:
        return None
    try:
        start = text.index("{", text.index("#signal"))
        depth = 0
        end = start
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        data = json.loads(text[start:end])
        if "signal" in data and "symbol" in data:
            return data
    except Exception:
        return None
    return None


# ══════════════════════════════════════════════════════════════════════════
#  EXCHANGES
# ══════════════════════════════════════════════════════════════════════════
class BaseExchange:
    def __init__(self, cfg):
        self.cfg = cfg
        self._instr = {}

    def instrument(self, symbol): raise NotImplementedError
    def price(self, symbol): raise NotImplementedError
    def set_leverage(self, symbol, lev): raise NotImplementedError
    def set_trading_stop(self, symbol, stop_price, qty): raise NotImplementedError
    def market_order(self, symbol, side, qty, sl, tp, lev): raise NotImplementedError
    def close(self, symbol, qty): raise NotImplementedError
    def balance(self): raise NotImplementedError
    def open_positions(self): raise NotImplementedError

    def size_for(self, symbol, price):
        inst = self.instrument(symbol)
        if not inst or not price:
            return 0.0
        step = inst["step"]
        qty = inst["min_qty"]
        if qty * price < inst["min_notional"]:
            qty = (inst["min_notional"] * 1.2) / price
            qty = round(qty / step) * step
        qty = max(qty, inst["min_qty"])
        return int(round(qty)) if step >= 1 else round(qty, 8)


class BybitX(BaseExchange):
    name = "bybit"

    def __init__(self, cfg):
        super().__init__(cfg)
        self.key = cfg.get("bybit_api_key", "")
        self.secret = cfg.get("bybit_api_secret", "")
        self.base = "https://api.bybit.com"

    def _sign(self, method, path, params):
        ts = str(int(time.time() * 1000))
        if method == "GET":
            q = urllib.parse.urlencode(sorted(params.items())); body = ""
        else:
            q = ""; body = json.dumps(params, separators=(",", ":"))
        payload = ts + self.key + "5000" + q + body
        sig = hmac.new(self.secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
        h = {"X-BAPI-SIGN": sig, "X-BAPI-API-KEY": self.key,
             "X-BAPI-TIMESTAMP": ts, "X-BAPI-RECV-WINDOW": "5000",
             "Content-Type": "application/json"}
        url = self.base + path + (f"?{q}" if q else "")
        if method == "GET":
            return requests.get(url, headers=h, timeout=15).json()
        return requests.post(url, headers=h, data=body, timeout=15).json()

    def instrument(self, symbol):
        if symbol in self._instr:
            return self._instr[symbol]
        try:
            r = requests.get(self.base + "/v5/market/instruments-info",
                             params={"category": "linear", "symbol": symbol}, timeout=10)
            it = r.json()["result"]["list"][0]
            self._instr[symbol] = {
                "min_qty": float(it["lotSizeFilter"]["minOrderQty"]),
                "step": float(it["lotSizeFilter"]["qtyStep"]),
                "min_notional": float(it["lotSizeFilter"].get("minNotionalValue", 5) or 5)}
            return self._instr[symbol]
        except Exception:
            return None

    def price(self, symbol):
        try:
            r = requests.get(self.base + "/v5/market/tickers",
                             params={"category": "linear", "symbol": symbol}, timeout=10)
            return float(r.json()["result"]["list"][0]["lastPrice"])
        except Exception:
            return None

    def set_leverage(self, symbol, lev):
        r = self._sign("POST", "/v5/position/set-leverage",
                       {"category": "linear", "symbol": symbol,
                        "buyLeverage": str(lev), "sellLeverage": str(lev)})
        return r.get("retCode") == 0

    def set_isolated(self, symbol, lev):
        """ИЗОЛИРАН маржин: ликвидацијата зема само маржата на позицијата,
        НЕ целиот баланс (tradeMode 1 = isolated)."""
        r = self._sign("POST", "/v5/position/switch-isolated",
                       {"category": "linear", "symbol": symbol,
                        "tradeMode": 1,
                        "buyLeverage": str(lev), "sellLeverage": str(lev)})
        return r.get("retCode") == 0

    def set_hedge_mode(self):
        """ХЕЏ мод (mode 3): дозволува истовремено LONG + SHORT на истиот коин."""
        r = self._sign("POST", "/v5/position/set-position-mode",
                       {"category": "linear", "symbol": "BTCUSDT", "mode": 3})
        return r.get("retCode") == 0

    def close_side(self, symbol, side, qty):
        """Затвори само ЕДНА страна (за хеџ мод): side='Buy' го затвора шортот,
        side='Sell' го затвора лонгот (reduceOnly)."""
        r = self._sign("POST", "/v5/order/create",
                       {"category": "linear", "symbol": symbol, "side": side,
                        "orderType": "Market", "qty": str(qty), "reduceOnly": True})
        if r.get("retCode") != 0:
            return {"error": r.get("retMsg", r)}
        return {"id": r["result"].get("orderId")}

    def set_trading_stop(self, symbol, stop_price, qty):
        """Ажурирај го стопот на отворената позиција (trailing) — Partial SL."""
        r = self._sign("POST", "/v5/position/set-trading-stop",
                       {"category": "linear", "symbol": symbol,
                        "stopLoss": str(round(stop_price, 8)),
                        "tpslMode": "Partial", "slSize": str(qty)})
        return r.get("retCode") == 0

    def market_order(self, symbol, side, qty, sl, tp, lev):
        p = {"category": "linear", "symbol": symbol, "side": side,
             "orderType": "Market", "qty": str(qty), "leverage": str(lev)}
        if sl: p["stopLoss"] = str(round(sl, 8))
        if tp: p["takeProfit"] = str(round(tp, 8)); p["tpSlMode"] = "Full"
        r = self._sign("POST", "/v5/order/create", p)
        if r.get("retCode") != 0:
            return {"error": r.get("retMsg", r)}
        return {"id": r["result"].get("orderId")}

    def close(self, symbol, qty):
        pos = self.open_positions().get(symbol, {})
        side = "Sell" if pos.get("side") == "LONG" else "Buy"
        r = self._sign("POST", "/v5/order/create",
                       {"category": "linear", "symbol": symbol, "side": side,
                        "orderType": "Market", "qty": str(qty), "reduceOnly": True})
        if r.get("retCode") != 0:
            return {"error": r.get("retMsg", r)}
        return {"id": r["result"].get("orderId")}

    def balance(self):
        r = self._sign("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED"})
        if r.get("retCode") != 0:
            return None
        return float(r["result"]["list"][0].get("totalEquity", 0) or 0)

    def open_positions(self):
        out = {}
        r = self._sign("GET", "/v5/position/list", {"category": "linear", "settleCoin": "USDT"})
        if r.get("retCode") != 0:
            return out
        for p in r["result"]["list"]:
            size = float(p.get("size", 0) or 0)
            if size <= 0:
                continue
            out[p["symbol"]] = {"side": "LONG" if p.get("side") == "Buy" else "SHORT",
                                "size": size,
                                "entry": float(p.get("avgPrice", 0) or 0),
                                "mark": float(p.get("markPrice", 0) or 0),
                                "pnl": float(p.get("unrealisedPnl", 0) or 0)}
        return out


class BinanceX(BaseExchange):
    name = "binance"

    def __init__(self, cfg):
        super().__init__(cfg)
        self.key = cfg.get("binance_api_key", "")
        self.secret = cfg.get("binance_api_secret", "")
        self.base = "https://fapi.binance.com"

    def _sign(self, method, path, params):
        params["timestamp"] = int(time.time() * 1000)
        params["recvWindow"] = 5000
        q = urllib.parse.urlencode(sorted(params.items()))
        sig = hmac.new(self.secret.encode(), q.encode(), hashlib.sha256).hexdigest()
        url = self.base + path + "?" + q + "&signature=" + sig
        h = {"X-MBX-APIKEY": self.key}
        if method == "GET":
            return requests.get(url, headers=h, timeout=15).json()
        return requests.post(url, headers=h, timeout=15).json()

    def instrument(self, symbol):
        if symbol in self._instr:
            return self._instr[symbol]
        try:
            r = requests.get(self.base + "/fapi/v1/exchangeInfo", timeout=10)
            for s in r.json()["symbols"]:
                if s["symbol"] == symbol:
                    f = {x["filterType"]: x for x in s["filters"]}
                    self._instr[symbol] = {
                        "min_qty": float(f["LOT_SIZE"]["minQty"]),
                        "step": float(f["LOT_SIZE"]["stepSize"]),
                        "min_notional": float((f.get("MIN_NOTIONAL") or {}).get("notional", 5.0))}
                    return self._instr[symbol]
        except Exception:
            return None
        return None

    def price(self, symbol):
        try:
            r = requests.get(self.base + "/fapi/v1/ticker/price",
                             params={"symbol": symbol}, timeout=10)
            return float(r.json()["price"])
        except Exception:
            return None

    def set_leverage(self, symbol, lev):
        r = self._sign("POST", "/fapi/v1/leverage", {"symbol": symbol, "leverage": lev})
        return "leverage" in r

    def market_order(self, symbol, side, qty, sl, tp, lev):
        r = self._sign("POST", "/fapi/v1/order",
                       {"symbol": symbol, "side": side, "type": "MARKET", "quantity": qty})
        if "orderId" not in r:
            return {"error": r}
        opp = "SELL" if side == "BUY" else "BUY"
        if sl:
            self._sign("POST", "/fapi/v1/order",
                       {"symbol": symbol, "side": opp, "type": "STOP_MARKET",
                        "stopPrice": round(sl, 8), "closePosition": "true"})
        if tp:
            self._sign("POST", "/fapi/v1/order",
                       {"symbol": symbol, "side": opp, "type": "TAKE_PROFIT_MARKET",
                        "stopPrice": round(tp, 8), "closePosition": "true"})
        return {"id": r["orderId"]}

    def close(self, symbol, qty):
        pos = self.open_positions().get(symbol, {})
        side = "SELL" if pos.get("side") == "LONG" else "BUY"
        r = self._sign("POST", "/fapi/v1/order",
                       {"symbol": symbol, "side": side, "type": "MARKET",
                        "quantity": qty, "reduceOnly": "true"})
        if "orderId" not in r:
            return {"error": r}
        return {"id": r["orderId"]}

    def balance(self):
        r = self._sign("GET", "/fapi/v2/account", {})
        return float(r["totalWalletBalance"]) if "totalWalletBalance" in r else None

    def open_positions(self):
        out = {}
        r = self._sign("GET", "/fapi/v2/positionRisk", {})
        if not isinstance(r, list):
            return out
        for p in r:
            size = abs(float(p.get("positionAmt", 0) or 0))
            if size <= 0:
                continue
            out[p["symbol"]] = {"side": "LONG" if float(p["positionAmt"]) > 0 else "SHORT",
                                "size": size,
                                "entry": float(p.get("entryPrice", 0) or 0),
                                "mark": float(p.get("markPrice", 0) or 0),
                                "pnl": float(p.get("unRealizedProfit", 0) or 0)}
        return out


def make_exchange(cfg):
    return BinanceX(cfg) if cfg["exchange"] == "binance" else BybitX(cfg)


# ══════════════════════════════════════════════════════════════════════════
#  TRADER
# ══════════════════════════════════════════════════════════════════════════
class Trader:
    """Paper/live executor. In paper mode it tracks positions, realized and
    unrealized PnL and persists everything to state_path, so a pm2 process can
    be restarted without losing the day's results."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.ex = make_exchange(cfg)
        self.positions: Dict[str, dict] = {}
        self.start = float(cfg.get("start_capital", 1000))
        self.cash = self.start
        self.realized = 0.0
        # live режим: банкрот = вистинскиот баланс на берзата (ако start_capital <= 0)
        if cfg["mode"] == "live" and self.start <= 0:
            try:
                b = self.ex.balance()
                if b:
                    self.start = b
                    self.cash = b
                    print(f"  💰 Live банкрот: {b:.2f} USDT (од берзата)")
            except Exception as e:
                print(f"  ⚠️ не можам да го прочитам балансот: {e}")
        self.history: List[dict] = []
        self.state_path = cfg.get("state_path", "trader_state.json")
        self._load()

    # ── persistence ──────────────────────────────────────────────
    def _load(self):
        try:
            with open(self.state_path) as f:
                st = json.load(f)
            self.positions = st.get("positions", {})
            self.cash = float(st.get("cash", self.start))
            self.realized = float(st.get("realized", 0.0))
            self.history = st.get("history", [])
            self.consecutive_losses = int(st.get("consecutive_losses", 0))
            self.cooldown_until = float(st.get("cooldown_until", 0))
        except Exception:
            pass
        self.consecutive_losses = getattr(self, "consecutive_losses", 0)
        self.cooldown_until = getattr(self, "cooldown_until", 0.0)

    def _save(self):
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.state_path)), exist_ok=True)
            with open(self.state_path, "w") as f:
                json.dump({"positions": self.positions, "cash": self.cash,
                           "realized": self.realized, "history": self.history,
                           "start": self.start,
                           "consecutive_losses": getattr(self, "consecutive_losses", 0),
                           "cooldown_until": getattr(self, "cooldown_until", 0.0),
                           "updated": datetime.now(timezone.utc).isoformat()},
                          f, indent=2)
        except Exception as e:
            print(f"  ⚠️ state save failed: {e}")

    # ── presentation ─────────────────────────────────────────────
    def banner(self):
        c = self.cfg
        print("=" * 64)
        print(f"  BotTrader — {c['exchange'].upper()} — {c['mode'].upper()} — {c['leverage']}x")
        print("=" * 64)
        sel = selected_bots(c)
        print(f"  Ботови   : {', '.join(e['name'] for e in sel) if sel else '(нема избрани)'}")
        if c.get("coins"):
            print(f"  Коини    : {', '.join(c['coins'])}")
        print(f"  Max pos  : {c['max_positions']}  ·  Старт капитал: {self.start:.2f} EUR")
        if c["mode"] == "live":
            k = c.get(f"{c['exchange']}_api_key", "")
            print(f"  API keys : {'✅ set' if k else '❌ MISSING'}")
        print("=" * 64)

    def equity(self):
        """LIVE: вистинскиот баланс од берзата (не start+realized — тоа двојно брои).
        PAPER: start + realized + unrealized."""
        if self.cfg.get("mode") == "live":
            try:
                b = self.ex.balance()
                if b is not None:
                    return float(b), 0.0
            except Exception:
                pass
        unreal = 0.0
        for sym, p in self.positions.items():
            px = None
            try:
                px = self.ex.price(sym)
            except Exception:
                px = None
            if px is None:
                px = p.get("entry", 0)
            if p["side"] == "LONG":
                unreal += (px - p["entry"]) * p["qty"]
            else:
                unreal += (p["entry"] - px) * p["qty"]
        return self.start + self.realized + unreal, unreal

    def show_status(self):
        t = datetime.now().strftime("%H:%M:%S")
        eq, unreal = self.equity()
        margin_used = sum(p.get("notional", p["qty"] * p["entry"]) / p.get("lev", 1) for p in self.positions.values())
        if self.cfg.get("mode") == "live":
            try:
                real = self.ex.open_positions()
                margin_used = sum(float(v.get("size") or 0) * float(v.get("mark") or v.get("entry") or 0) / int(self.cfg["leverage"]) for v in real.values())
            except Exception:
                pass
        print(f"\n  [{t}] ── СТАТУС ──  equity {eq:,.2f} €  (realized {self.realized:+,.2f}, unreal {unreal:+,.2f})")
        print(f"     маржа искористена: {margin_used:,.2f} € / кеш {self.cash:,.2f} € · отворени {len(self.positions)} · историја {len(self.history)}")
        # резултати ПО БОТ
        bybot = {}
        for h in self.history:
            b = h.get("bot") or h.get("version") or "?"
            x = bybot.setdefault(b, {"pnl": 0.0, "n": 0, "w": 0})
            x["pnl"] += h["pnl"]; x["n"] += 1
            if h["pnl"] > 0: x["w"] += 1
        if bybot:
            print("     ПО БОТ (реализирано):")
            for b, x in sorted(bybot.items(), key=lambda kv: -kv[1]["pnl"]):
                mark = "✅" if x["pnl"] > 0 else ("🔴" if x["pnl"] < 0 else "⚪")
                print(f"       {mark} {b:<16s} {x['pnl']:+,.2f} €  ({x['n']} тр, {x['w']} победи)")
        if self.positions:
            for sym, p in self.positions.items():
                tag = f"{p.get('bot')} " if p.get('bot') else ""
                tp = f"TP {p['tp']:.4f}" if p.get('tp') else "без TP"
                notional = p.get("notional", p["qty"] * p["entry"])
                margin = notional / p.get("lev", 1)
                print(f"       {tag}{sym:9s} {p['side']:5s} {notional:,.0f} € (маржa {margin:.1f} €) @ {p['entry']:.4f} SL {p['sl']:.4f} {tp}")
        else:
            print("     (нема отворени позиции)")
        print()

    # ── signals ──────────────────────────────────────────────────
    def on_signal(self, sig: dict):
        symbol = sig.get("symbol", "")
        action = sig.get("signal", "")
        if action == "STATUS":
            return
        bot = sig.get("bot", "")
        version = sig.get("version", "")
        if not bot or not version:
            print(f"  [скок] {action} {symbol} — сигнал без bot/version (DipPop?)")
            return
        entry = catalog_entry(bot, version)
        if entry is None:
            print(f"  [скок] {action} {symbol} — непознат бот {bot}/{version}")
            return
        if entry["id"] not in [int(x) for x in self.cfg.get("bots", []) if str(x).strip().isdigit()]:
            print(f"  [скок] {action} {symbol} — {entry['name']} не е избран")
            return
        if self.cfg.get("coins"):
            coin = symbol.replace("USDT", "")
            if coin not in self.cfg["coins"]:
                print(f"  [филтер] {symbol} не е во листата на коини")
                return
        print(f"  [сигнал] {entry['name']} — {action} {symbol} @ {sig.get('price')}")
        if "OPEN" in action:
            self.open(sig, entry)
        elif "CLOSE" in action:
            # trailing-превземање: позиција веќе на +trigger → сигналното затворање се игнорира,
            # цената јава со trailing додека не падне trail_dist од врвот
            key = f"{entry['bot']}/{entry['version']}/{symbol}"
            pos = self.positions.get(key)
            if pos and pos.get("trail_on"):
                print(f"  [trailing] {symbol} е во trailing (врв {pos.get('peak')}) — сигналното затворање се игнорира, јаваме")
                return
            self.close(sig, entry)

    def btc_regime_ok(self):
        """Тргувај само кога BTC е во јасен DOWN: 3-дневна промена под прагот."""
        if not self.cfg.get("btc_regime_filter", False):
            return True
        try:
            r = requests.get("https://fapi.binance.com/fapi/v1/klines",
                             params={"symbol": "BTCUSDT", "interval": "1d", "limit": 6}, timeout=10)
            c = [float(x[4]) for x in r.json()]
            ch3 = (c[-1] / c[-4] - 1) * 100
            lim = float(self.cfg.get("btc_regime_max_ch3", -1.0))
            if ch3 >= lim:
                print(f"  ⛔ BTC 3д {ch3:+.2f}% — не е DOWN режим (треба < {lim:.1f}%) — не отворам")
                return False
            print(f"  ✅ BTC 3д {ch3:+.2f}% < {lim:.1f}% — DOWN режим, дозволено")
            return True
        except Exception as e:
            print(f"  ⚠️ BTC режим: {e} — дозволувам")
            return True

    def coin_filter(self, symbol):
        """Филтер како бриџот: само коини со позитивен 3-дневен PnL и без скорешна
        загуба (cooldown). Се чита директно од state-овите на daily ботовите.
        Враќа True ако е дозволен."""
        if not self.cfg.get("coin_filter", False):
            return True
        d = self.cfg.get("daily_state_dir")
        if not d or not os.path.isdir(d):
            return True
        days = float(self.cfg.get("coin_filter_days", 3))
        cooldown_h = float(self.cfg.get("coin_cooldown_hours", 12))
        cutoff = time.time() - days * 86400
        cur, last = 0.0, None
        for v in self.cfg.get("filter_versions", ["ai2", "veto2"]):
            try:
                st = json.load(open(os.path.join(d, f"{v}.json")))
            except Exception:
                continue
            for tr in st.get("trades", []):
                if tr.get("pnl") is None or tr.get("symbol") != symbol:
                    continue
                try:
                    t = float(tr.get("exitT") or 0)
                except Exception:
                    continue
                t = t / 1000.0 if t > 1e11 else t
                if last is None or t >= last[1]:
                    last = (float(tr["pnl"]), t)
                if t >= cutoff:
                    cur += float(tr["pnl"])
        if cur <= 0:
            print(f"  ⛔ {symbol}: 3д PnL {cur:+.2f} ≤ 0 — филтер (како бриџот), не отворам")
            return False
        if last and last[0] < 0 and (time.time() - last[1]) < cooldown_h * 3600:
            print(f"  ⛔ {symbol}: cooldown — последна трговија {last[0]:+.2f} пред {(time.time()-last[1])/3600:.1f}ч")
            return False
        return True

    def reconcile(self):
        """Синхронизација: ако позиција во state не постои на берзата (затворена од SL/TP),
        затвори ја локално и запиши го PnL — инаку „фантомите" блокираат нови трговии."""
        if self.cfg.get("mode") != "live" or not self.positions:
            return
        try:
            real = self.ex.open_positions()
        except Exception:
            return
        changed = False
        for key in list(self.positions.keys()):
            p = self.positions[key]
            sym = p.get("symbol") or key.split("/")[-1]
            if sym in real:
                continue
            try:
                px = self.ex.price(sym) or p["entry"]
            except Exception:
                px = p["entry"]
            pnl = (px - p["entry"]) * p["qty"] if p["side"] == "LONG" else (p["entry"] - px) * p["qty"]
            self.cash += pnl
            self.realized += pnl
            self.history.append({"t": datetime.now(timezone.utc).isoformat(), "symbol": sym,
                                 "bot": p.get("bot") or "?", "version": p.get("bot") or "?",
                                 "side": p["side"], "qty": p["qty"], "entry": p["entry"],
                                 "exit": px, "pnl": pnl, "reason": "exchange (SL/TP)", "lev": p.get("lev", 1)})
            print(f"  🔄 {sym}: не постои на берзата (SL/TP) → затворена локално, PnL {pnl:+.2f}")
            del self.positions[key]
            changed = True
        if changed:
            self._save()

    def check_trailing(self):
        """Trailing stop: кога цената ќе стигне +trail_trigger_pct од влезот, стопот
        почнува да го следи врвот на растојание trail_dist_pct. Ако цената падне
        под trailing стопот → затвори (paper: тука; live: стопот е ажуриран на берзата)."""
        trigger = float(self.cfg.get("trail_trigger_pct", 0) or 0)
        trail = float(self.cfg.get("trail_dist_pct", 0) or 0)
        if not (trigger and trail) or not self.positions:
            return
        for key in list(self.positions.keys()):
            p = self.positions[key]
            sym = p.get("symbol") or key.split("/")[-1]
            px = self.ex.price(sym)
            if not px:
                continue
            long = p["side"] == "LONG"
            peak = p.get("peak", p["entry"])
            if long:
                if px > peak: peak = px
                if not p.get("trail_on") and px >= p["entry"] * (1 + trigger):
                    p["trail_on"] = True
                if p.get("trail_on"):
                    tsl = peak * (1 - trail)
                    if p.get("sl") is None or tsl > p["sl"]:
                        p["sl"] = tsl
                        if self.cfg["mode"] == "live":
                            try: self.ex.set_trading_stop(sym, tsl, p["qty"])
                            except Exception as e: print(f"  ⚠️ trailing SL ({sym}): {e}")
                    if px <= tsl:
                        self._trail_close(key, px, "trailing")
                        continue
            else:
                if px < peak: peak = px
                if not p.get("trail_on") and px <= p["entry"] * (1 - trigger):
                    p["trail_on"] = True
                if p.get("trail_on"):
                    tsl = peak * (1 + trail)
                    if p.get("sl") is None or tsl < p["sl"]:
                        p["sl"] = tsl
                        if self.cfg["mode"] == "live":
                            try: self.ex.set_trading_stop(sym, tsl, p["qty"])
                            except Exception as e: print(f"  ⚠️ trailing SL ({sym}): {e}")
                    if px >= tsl:
                        self._trail_close(key, px, "trailing")
                        continue
            p["peak"] = peak
        self._save()

    def _trail_close(self, key, price, reason):
        p = self.positions.pop(key, None)
        if not p:
            return
        pnl = (price - p["entry"]) * p["qty"] if p["side"] == "LONG" else (p["entry"] - price) * p["qty"]
        self.cash += pnl
        self.realized += pnl
        self.history.append({"t": datetime.now(timezone.utc).isoformat(), "symbol": p.get("symbol"),
                             "bot": p.get("bot") or "?", "version": p.get("bot") or "?",
                             "side": p["side"], "qty": p["qty"], "entry": p["entry"],
                             "exit": price, "pnl": pnl, "reason": reason, "lev": p.get("lev", 1)})
        if self.cfg["mode"] == "live":
            sym = p.get("symbol")
            if sym:
                r = self.ex.close(sym, p["qty"])
                if "error" in r:
                    print(f"  ❌ затворање (trailing) {sym}: {r['error']}")
        print(f"  📉 {reason}: {p['side']} {p.get('symbol')} @ {price:.4f}  PnL {pnl:+.2f}")
        self._save()

    def open(self, sig, entry=None):
        symbol = sig["symbol"]
        key = f"{entry['bot']}/{entry['version']}/{symbol}" if entry else symbol
        # dayTrendProAI (swing): БЕЗ филтри — само неговата AI одлука (сигурност >50% е во сигналот)
        swing = str(sig.get("bot", "")).lower() == "swing"
        if swing:
            print(f"  🕳 dayTrendProAI — без филтри (BTC режим/коин) · сигурност {sig.get('confidence', '?')}")
        else:
            # ── BTC режим (само во DOWN) ──
            if not self.btc_regime_ok():
                return
            # ── филтер на коини (како бриџот) ──
            if not self.coin_filter(symbol):
                return
        # ── заштити ──
        now_ts = time.time()
        if now_ts < getattr(self, "cooldown_until", 0):
            left = int((getattr(self, "cooldown_until", 0) - now_ts) / 3600) + 1
            print(f"  🛑 cooldown активен — уште ~{left}ч (3 загуби по ред / дневен лимит)")
            return
        if self.cfg.get("daily_loss_limit"):
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            today_pnl = sum(h.get("pnl", 0) for h in self.history if h.get("t", "").startswith(today))
            if today_pnl <= -float(self.cfg["daily_loss_limit"]):
                hours = float(self.cfg.get("cooldown_hours", 12))
                self.cooldown_until = max(getattr(self, "cooldown_until", 0), now_ts + hours * 3600)
                self._save()
                print(f"  🛑 дневно нето {today_pnl:+.2f} ≤ лимит −{self.cfg['daily_loss_limit']} € — cooldown {hours:.0f}ч")
                return
        if self.cfg.get("max_trades_per_day"):
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            n_today = sum(1 for h in self.history if h.get("t", "").startswith(today))
            if n_today >= int(self.cfg["max_trades_per_day"]):
                print(f"  🛑 дневен лимит {self.cfg['max_trades_per_day']} трговии достигнат — стоп до утре")
                return
        if key in self.positions:
            return
        if self.cfg.get("one_per_coin") and any(k.split("/", 2)[-1] == symbol for k in self.positions):
            print(f"  [скок] {symbol} — веќе има отворена позиција (една по коин)")
            return
        n_open = len(self.positions)
        if self.cfg["mode"] == "live":
            try:
                n_open = len(self.ex.open_positions())
            except Exception:
                pass
        if n_open >= self.cfg["max_positions"]:
            print(f"  [лимит] макс {self.cfg['max_positions']} позиции (отворени {n_open})")
            return
        price = float(sig["price"]); sl_pct = float(sig["sl_pct"]); tp_pct = float(sig["tp_pct"])
        if sl_pct > 1: sl_pct /= 100.0
        if tp_pct > 1: tp_pct /= 100.0
        # SL override (config): корисникот сака пократок стоп од сигналниот
        if self.cfg.get("sl_pct_override"):
            sl_pct = min(sl_pct, float(self.cfg["sl_pct_override"])) if sl_pct else float(self.cfg["sl_pct_override"])
            if not sl_pct: sl_pct = float(self.cfg["sl_pct_override"])
        lev = int(self.cfg["leverage"])  # процесен левериџ (на пр. 30x), не сигналниот (1x)
        is_long = "LONG" in sig["signal"]
        side = "Buy" if is_long else "Sell"
        sl = price * (1 - sl_pct) if is_long else price * (1 + sl_pct)
        trailing = float(self.cfg.get("trail_trigger_pct", 0) or 0) > 0
        tp = None
        if tp_pct and tp_pct > 0 and not trailing:
            tp = price * (1 + tp_pct) if is_long else price * (1 - tp_pct)
        notional_target = float(self.cfg.get("notional_per_position", 0) or 0)
        alloc = float(self.cfg.get("position_alloc_pct", 0) or 0)
        if alloc > 0:
            # БАНКРОТ-МЕНАЏМЕНТ: СÈ директно од БЕРЗАТА (не локален state)
            eq = 0.0
            margin_used = 0.0
            if self.cfg["mode"] == "live":
                try:
                    bal = self.ex.balance()
                    eq = float(bal) if bal is not None else 0.0
                    real_pos = self.ex.open_positions()
                    for sym2, p2 in real_pos.items():
                        notional2 = float(p2.get("size") or 0) * float(p2.get("mark") or p2.get("entry") or 0)
                        margin_used += notional2 / lev
                except Exception as e:
                    print(f"  ⚠️ берза: {e}")
            if eq <= 0:
                eq, _ = self.equity()
                margin_used = sum(p.get("notional", p["qty"] * p["entry"]) / p.get("lev", 1)
                                  for p in self.positions.values())
            buffer = float(self.cfg.get("buffer_pct", 0) or 0) / 100.0
            margin_target = eq * alloc / 100.0
            margin_avail = max(0.0, eq * (1 - buffer) - margin_used)
            margin = min(margin_target, margin_avail)
            if margin <= 0:
                print(f"  ⛔ {symbol}: нема слободна маржа (eq {eq:.2f} €, зафатено {margin_used:.2f} €)")
                return
            notional_target = margin * lev
        if notional_target > 0:
            # фиксен ноционал по позиција (на пр. 500 €) — заокружи на чекор/мин-лот
            inst = self.ex.instrument(symbol)
            if inst:
                step = float(inst["step"]); min_qty = float(inst["min_qty"])
                qty = max(min_qty, round(notional_target / price / step) * step)
            else:
                qty = notional_target / price
            qty = round(qty, 8)
            margin = qty * price / lev
            notional_actual = qty * price
        else:
            qty = self.ex.size_for(symbol, price)
            margin = qty * price / lev
            notional_actual = qty * price
        if qty <= 0:
            print(f"  ❌ {symbol}: не можам да пресметам големина")
            return
        if self.cfg["mode"] == "live":
            # Левериџ прво (унифиед акаунт), изолиран best-effort (unified го одбива — ок)
            try:
                self.ex.set_leverage(symbol, lev)
            except Exception as e:
                print(f"  ⚠️ set_leverage ({symbol}): {e}")
            try:
                self.ex.set_isolated(symbol, lev)
            except Exception:
                pass
            res = self.ex.market_order(symbol, side, qty, sl, tp, lev)
            if "error" in res:
                # привремен „ab not enough" → обид со помала големина (×0.5, ×0.25)
                for shrink in (0.5, 0.25):
                    q2 = round(qty * shrink, 8)
                    if q2 <= 0:
                        break
                    res = self.ex.market_order(symbol, side, q2, sl, tp, lev)
                    if "error" not in res:
                        qty = q2
                        notional_actual = q2 * price
                        print(f"  ↻ ab not enough → ретри со помала големина qty={q2}")
                        break
            if "error" in res:
                print(f"  ❌ {symbol} {side} одбиено: {res['error']}")
                return
            print(f"  ✅ LIVE {symbol} {side} qty={qty} SL={sl:.6f}" + (f" TP={tp:.6f}" if tp else " (без TP)"))
        else:
            warn = ""
            if margin > self.cash:
                warn = f"  ⚠️ МАРЖА {margin:.2f} > КЕШ {self.cash:.2f}"
            size_txt = f"{notional_actual:.0f} €" if notional_target > 0 else f"мин-лот qty={qty}"
            print(f"  🚀 PAPER [{size_txt} поз.] {entry['name'] if entry else symbol} {'LONG' if is_long else 'SHORT'} "
                  f"{symbol} qty={qty} @ {price:.4f} · ноционал {notional_actual:.2f} € · маржа {margin:.2f} € ({lev}x)"
                  + (f" · стоп {sl:.4f}" if sl else "") + (f" · цел {tp:.4f}" if tp else "") + (warn if warn else ""))
        self.positions[key] = {"bot": entry["name"] if entry else None,
                               "symbol": symbol,
                               "side": "LONG" if is_long else "SHORT",
                               "qty": qty, "entry": price, "sl": sl, "tp": tp,
                               "lev": lev, "notional": notional_actual,
                               "peak": price, "trail_on": False,
                               "opened": datetime.now(timezone.utc).isoformat()}
        self._save()

    def close(self, sig, entry=None):
        symbol = sig["symbol"]
        key = f"{entry['bot']}/{entry['version']}/{symbol}" if entry else symbol
        p = self.positions.get(key)
        if p is None and self.cfg.get("one_per_coin"):
            for k, v in self.positions.items():
                if k.split("/", 2)[-1] == symbol:
                    p = v
                    key = k
                    break
        if p is None and entry is None and symbol in self.positions:
            p = self.positions[symbol]
            key = symbol
        if p is None:
            return
        exit_price = float(sig.get("price") or 0)
        trade_pnl = 0.0
        if exit_price:
            trade_pnl = (exit_price - p["entry"]) * p["qty"] if p["side"] == "LONG" else (p["entry"] - exit_price) * p["qty"]
        if self.cfg["mode"] == "live":
            res = self.ex.close(symbol, p["qty"])
            if "error" in res:
                print(f"  ❌ затворање {symbol}: {res['error']}")
                return
            print(f"  ✅ LIVE затворено {symbol} ({sig['signal']})  PnL {trade_pnl:+.2f}")
        else:
            self.cash += trade_pnl
            print(f"  📉 PAPER затворено {symbol} ({sig['signal']}) @ {exit_price or '—'}  PnL {trade_pnl:+.2f}")
        self.realized += trade_pnl
        # streak: 3 загуби по ред → cooldown до утре
        if trade_pnl < 0:
            self.consecutive_losses = getattr(self, "consecutive_losses", 0) + 1
        else:
            self.consecutive_losses = 0
        if getattr(self, "consecutive_losses", 0) >= int(self.cfg.get("max_consecutive_losses", 3)):
            hours = float(self.cfg.get("cooldown_hours", 12))
            self.cooldown_until = time.time() + hours * 3600
            print(f"  🛑 {self.consecutive_losses} загуби по ред — cooldown {hours:.0f}ч")
        self.history.append({"t": datetime.now(timezone.utc).isoformat(), "symbol": symbol,
                             "bot": p.get("bot") or "?", "version": p.get("bot") or "?",
                             "side": p["side"], "qty": p["qty"], "entry": p["entry"],
                             "exit": exit_price, "pnl": trade_pnl,
                             "reason": sig.get("reason", ""), "lev": p.get("lev", 1)})
        del self.positions[key]
        self._save()



# ══════════════════════════════════════════════════════════════════════════
#  SETUP WIZARD
# ══════════════════════════════════════════════════════════════════════════
def setup_wizard():
    cfg = load_config() or dict(DEFAULT_CONFIG)
    print("\n" + "=" * 64)
    print("  BotTrader — поставки")
    print("=" * 64)
    print("  Притисни ENTER за да ја прифатиш вредноста во загради.\n")

    cfg["channel"] = ask("  Telegram канал", cfg["channel"])

    print("\n  Берза:  1) Bybit   2) Binance")
    ex = ask("  Избери (1/2)", "1" if cfg["exchange"] == "bybit" else "2")
    cfg["exchange"] = "binance" if ex.strip() == "2" else "bybit"

    print()
    print_catalog()
    default_ids = ",".join(str(e["id"]) for e in selected_bots(cfg)) or "1"
    chosen = ask("  Кои ботови да се тргуваат (со запирка)", default_ids)
    ids = []
    for part in chosen.split(","):
        part = part.strip()
        if part.isdigit():
            ids.append(int(part))
    cfg["bots"] = ids
    picked = [e for e in BOT_CATALOG if e["id"] in ids]
    print(f"  → избрани: {', '.join(e['name'] for e in picked) if picked else '(ниту еден)'}")

    try:
        cfg["leverage"] = int(ask("  Левериџ (1 = исто како ботот)", str(cfg["leverage"])))
    except ValueError:
        cfg["leverage"] = 1

    print("\n  (опционално) Ограничи само на одредени коини — празно = сите")
    coins = ask("  Коини (празно = сите)", ",".join(cfg.get("coins", [])))
    cfg["coins"] = [c.strip().upper() for c in coins.split(",") if c.strip()]

    print("\n  Режим:")
    print("    1) PAPER — симулација (без пари) — препорачано прво")
    print("    2) LIVE  — реални пари")
    m = ask("  Избери (1/2)", "1" if cfg["mode"] == "paper" else "2")
    cfg["mode"] = "live" if m.strip() == "2" else "paper"

    if cfg["mode"] == "live":
        print("\n  Внеси ГИ ТВОИТЕ API клучеви (не ги споделувај со никого)")
        print("  Дозволи: Read + Trade, БЕЗ Withdraw")
        if cfg["exchange"] == "bybit":
            cfg["bybit_api_key"] = ask("  Bybit API key", cfg.get("bybit_api_key", ""))
            cfg["bybit_api_secret"] = ask("  Bybit API secret", cfg.get("bybit_api_secret", ""))
        else:
            cfg["binance_api_key"] = ask("  Binance API key", cfg.get("binance_api_key", ""))
            cfg["binance_api_secret"] = ask("  Binance API secret", cfg.get("binance_api_secret", ""))

    save_config(cfg)
    print("\n  ✅ Зачувано во config.json")
    print("  Старт:  python bot_trader.py\n")


# ══════════════════════════════════════════════════════════════════════════
#  MAIN
# ══════════════════════════════════════════════════════════════════════════
async def resolve_channel(client, channel: str):
    """Find the channel entity. Accepts @name, name, t.me/name or -100... id."""
    candidates = []
    ch = channel.strip()
    # нумерички id (-100...) → пробај како int прво
    if ch.lstrip("-").isdigit():
        candidates.append(int(ch))
    candidates.append(ch)
    if ch.startswith("https://t.me/"):
        candidates.append(ch.replace("https://t.me/", ""))
    if ch.startswith("t.me/"):
        candidates.append(ch.replace("t.me/", ""))
    if ch.startswith("@"):
        candidates.append(ch.lstrip("@"))
    else:
        candidates.append("@" + ch)

    for c in candidates:
        try:
            return await client.get_entity(c)
        except Exception:
            continue
    return None


async def run_trader(cfg):
    trader = Trader(cfg)
    trader.banner()

    api_id, api_hash = get_tg_creds()
    client = TelegramClient(SESSION_PATH, api_id, api_hash)
    await client.start()
    me = await client.get_me()
    print(f"  Најавен како: {me.first_name or ''} (@{me.username or me.phone})\n")

    # ── Membership check: only channel members can read signals ──
    entity = await resolve_channel(client, cfg["channel"])
    if entity is None:
        print(f"  ❌ Не можам да го најдам каналот: {cfg['channel']}")
        print("     Можни причини:")
        print("       1) Не си член на каналот — приклучи се прво")
        print("       2) Погрешно име — провери во config.json → \"channel\"")
        print("       3) Каналот е приватен и немаш пристап")
        await client.disconnect()
        return

    title = getattr(entity, "title", None) or str(entity.id)
    try:
        await client.get_messages(entity, limit=1)
        can_read = True
    except Exception as e:
        can_read = False
        print(f"  ⚠️  Не можам да читам пораки: {e}")

    if not can_read:
        print(f"  ❌ Немаш пристап до „{title}\".")
        print("     Само членови на каналот можат да читаат сигнали.")
        print("     Приклучи се на каналот, па пушти ме повторно.")
        await client.disconnect()
        return

    print(f"  ✅ Канал: „{title}\" — пристап потврден (член си)\n")

    if cfg["mode"] == "live":
        b = trader.ex.balance()
        print(f"  баланс: ${b:.2f}" if b is not None
              else "  ⚠️ не можам да го прочитам балансот (провери API клучеви)")

    print(f"  👂 Слушам сигнали во „{title}\"... (Ctrl+C за стоп)\n")

    # Отпорно слушање: ПОЛЛИНГ на нови пораки на секои 20s (не зависи од настани/врска),
    # + trailing проверка + статус на секои 5 мин. Сесијата се проверува/поврзува при потреба.
    last_id = 0
    try:
        msgs = await client.get_messages(entity, limit=1)
        if msgs:
            last_id = msgs[0].id   # првиот старт: само НОВИ пораки
    except Exception:
        pass

    t0 = time.time()
    while True:
        try:
            # тајмаут: ако повикот „виси", го прекинуваме и ја обновуваме сесијата
            try:
                trader.reconcile()
            except Exception as e:
                print(f"  ⚠️ reconcile: {e}")
            msgs = await asyncio.wait_for(client.get_messages(entity, limit=15), timeout=25)
            new = sorted([m for m in msgs if m.id > last_id], key=lambda m: m.id)
            if new:
                last_id = max(m.id for m in new)
                sigs = [parse_signal(m.message or "") for m in new]
                sigs = [x for x in sigs if x]
                # приоритет: swing/dayTrendProAI → daily/ai2 → daily/veto2
                prio = {"swing": 0, "daily": 1}
                sigs.sort(key=lambda x: prio.get(x.get("bot"), 9))
                for sig in sigs:
                    trader.on_signal(sig)
                    trader.show_status()
            try:
                trader.check_trailing()
            except Exception as e:
                print(f"  ⚠️ trailing: {e}")
        except Exception as e:
            # Сесијата/врската е во лоша состојба → целосно обнови (нова сесија + реконект)
            print(f"  ⚠️ poll: {e}")
            print("  🔄 Обновувам Telegram сесија...")
            try:
                await client.disconnect()
            except Exception:
                pass
            try:
                client = TelegramClient(SESSION_PATH, api_id, api_hash)
                await client.connect()
                entity = await resolve_channel(client, cfg["channel"])
                if entity is None:
                    print("  ❌ не можам да го најдам каналот по обновата — чекам и пробувам пак")
                    await asyncio.sleep(60)
                    continue
                try:
                    msgs = await asyncio.wait_for(client.get_messages(entity, limit=1), timeout=25)
                    last_id = msgs[0].id if msgs else last_id
                    print(f"  ✅ Сесијата е обновена (last_id={last_id})")
                except Exception:
                    last_id = 0
            except Exception as e2:
                print(f"  ❌ обновата не успеа: {e2}")
        if time.time() - t0 > 300:
            trader.show_status()
            t0 = time.time()
        await asyncio.sleep(20)


def run_feed(cfg, feed_path, interval=10, once=False, silent=False):
    """Feed mode: чита сигнали од signal_feed.jsonl (истите што одат на Telegram),
    без Telegram најава — работи headless на VPS. Offset се чува во state фајлот,
    па рестарт не прави дупликати; првиот старт прескокнува стара историја."""
    t = Trader(cfg)
    t.banner()
    if not os.path.exists(feed_path):
        open(feed_path, "w").close()
    pos_file = t.state_path + ".pos"
    pos = 0
    try:
        pos = int(open(pos_file).read().strip() or 0)
    except Exception:
        pos = 0

    def current_lines():
        with open(feed_path) as f:
            return f.readlines()

    def process_new():
        nonlocal pos
        lines = current_lines()
        if pos == 0 and lines:  # прв старт: почни од крајот (само НОВИ сигнали)
            pos = len(lines)
        new = lines[pos:]
        for ln in new:
            ln = ln.strip()
            if not ln:
                continue
            try:
                sig = json.loads(ln)
            except Exception:
                continue
            if not sig.get("signal") or not sig.get("bot"):
                continue
            t.on_signal(sig)
        # offset секогаш во посебен .pos фајл (и при првиот скок на историјата)
        pos = len(lines)
        os.makedirs(os.path.dirname(os.path.abspath(pos_file)), exist_ok=True)
        with open(pos_file, "w") as f:
            f.write(str(pos))

    print(f"  👂 Feed: {feed_path} → {t.state_path}")
    if once:
        process_new()
        t.show_status()
        return
    t0 = time.time()
    while True:
        try:
            process_new()
        except Exception as e:
            print(f"  ⚠️ {e}")
        try:
            t.check_trailing()
        except Exception as e:
            print(f"  ⚠️ trailing: {e}")
        if time.time() - t0 > 300:
            t.show_status()
            t0 = time.time()
        time.sleep(interval)


def run_test_signal(cfg):
    """Offline paper test — feed a fake LONG_OPEN + CLOSE and show results."""
    t = Trader(cfg)
    t.banner()
    print("  🧪 ТЕСТ СИГНАЛ (не бара Telegram најава)\n")

    sel = selected_bots(cfg)
    e = sel[0] if sel else BOT_CATALOG[0]
    coin = cfg["coins"][0] if cfg.get("coins") else "SOL"
    symbol = f"{coin}USDT"
    price = t.ex.price(symbol)
    if price is None:
        print(f"  ⚠️ не можам да прочитам цена за {symbol} — користам примерна 100.0")
        price = 100.0
    else:
        print(f"  цена {symbol}: {price}")

    open_sig = {"signal": "LONG_OPEN", "bot": e["bot"], "version": e["version"],
                "symbol": symbol, "price": price,
                "sl_pct": 0.05, "tp_pct": 0.10, "leverage": cfg["leverage"]}
    print(f"\n  ── 1) OPEN LONG ({e['name']}) ──")
    t.on_signal(open_sig)
    t.show_status()

    close_price = round(price * 0.97, 8)
    close_sig = {"signal": "LONG_CLOSE_SL", "bot": e["bot"], "version": e["version"],
                 "symbol": symbol, "price": close_price,
                 "sl_pct": 0.05, "tp_pct": 0.10, "leverage": cfg["leverage"]}
    print(f"  ── 2) CLOSE LONG @ {close_price} (−3%) ──")
    t.on_signal(close_sig)
    t.show_status()

    print("  ✅ Тестот заврши. (`OPEN` + `CLOSE` горе = paper логиката работи)\n")
    print("  Следно за вистински сигнали:")
    print("     python bot_trader.py --login\n")


def main():
    ap = argparse.ArgumentParser(description="BotTrader for PremTradingSig")
    ap.add_argument("--login", action="store_true", help="најава со Telegram телефон")
    ap.add_argument("--logout", action="store_true", help="избриши Telegram сесија")
    ap.add_argument("--setup", action="store_true", help="поставки")
    ap.add_argument("--status", action="store_true", help="преглед на позиции")
    ap.add_argument("--test-signal", action="store_true", help="offline тест на paper логика")
    ap.add_argument("--list", action="store_true", help="листа на ботови (броеви + опис)")
    ap.add_argument("--config", default=None, help="патека до config.json (за повеќе процеси)")
    ap.add_argument("--feed", default=None, help="читај сигнали од feed фајл (без Telegram)")
    ap.add_argument("--interval", type=int, default=10, help="секунди помеѓу проверки (feed)")
    ap.add_argument("--once", action="store_true", help="една проверка на feed, па излез")
    args = ap.parse_args()

    if args.config:
        globals()["CONFIG_PATH"] = args.config

    if args.logout:
        asyncio.run(telegram_logout())
        return

    if (args.login or not (args.list or args.setup or args.status or args.test_signal or args.feed)) and not HAS_TELETHON:
        print("\n  ❌ Недостасува пакет: telethon")
        print("  Инсталирај:  pip install telethon\n")
        sys.exit(1)

    if args.login:
        ok = asyncio.run(telegram_login())
        if ok:
            print("\n  Следно:  python bot_trader.py --setup\n")
        return

    if args.list:
        print("\n" + "=" * 64)
        print("  Достапни ботови")
        print("=" * 64)
        print_catalog()
        print("  Пример за --setup: 1,5,12,14\n")
        return

    if args.setup:
        setup_wizard()
        return

    cfg = load_config()
    if not cfg:
        print("\n  ❌ Нема config.json (или --config фајл)")
        print("  1) python bot_trader.py --setup")
        print("  2) python bot_trader.py --config config-xyz.json --feed signal_feed.jsonl\n")
        sys.exit(1)

    if args.feed:
        try:
            run_feed(cfg, args.feed, interval=args.interval, once=args.once)
        except KeyboardInterrupt:
            print("\n  стоп")
        return

    if args.status:
        t = Trader(cfg)
        t.banner()
        t.show_status()
        return

    if args.test_signal:
        run_test_signal(cfg)
        return

    if not has_session():
        print("\n  ❌ Нема Telegram сесија. Прво најави се:")
        print("     python bot_trader.py --login\n")
        sys.exit(1)

    if cfg["mode"] == "live" and not cfg.get(f"{cfg['exchange']}_api_key"):
        print("\n  ❌ LIVE режим бара API клучеви. Пушти --setup повторно.\n")
        sys.exit(1)

    try:
        asyncio.run(run_trader(cfg))
    except KeyboardInterrupt:
        print("\n  стоп")


if __name__ == "__main__":
    main()
