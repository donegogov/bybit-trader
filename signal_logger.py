#!/usr/bin/env python3
"""
================================================================================
  Signal Logger — само ЧИТА сигнали од Telegram и ги пишува во trades.txt.
  НИШТО не тргува. Нема сервер, нема API — чита со ТВОЈОТ Telegram акаунт,
  па и заштитата „само членови на каналот“ важи автоматски.
================================================================================

  ЗОШТО СО ТВОЈ АКАУНТ, А НЕ СО BOT TOKEN?
  ----------------------------------------
  Сигналите во каналот ги праќа самиот бот (TradingDipPopSignalsBot).
  Telegram не испорачува ажурирања на бот за пораки што тој самиот ги пратил,
  па getUpdates е празен. Бот не може да чита ниту историја на канал.
  Затоа (исто како BotTrader-от) се најавуваме со ТВОЈИОТ телефонски број —
  тогаш програмата го чита каналот како обичен член.

  КОРИСТЕЊЕ:
    python3 signal_logger.py --login                 # QR или телефон (еднаш)
    python3 signal_logger.py /пат/до/trades.txt      # јамка (секои 10s)
    python3 signal_logger.py out.txt --once          # една проверка, па излез
    python3 signal_logger.py --logout                # избриши сесија

  ШТО ПИШУВА (еден сигнал по ред, во trades.txt):
    <UTC време> | <bot>/<version> | <SIGNAL> | <SYMBOL> | <клуч=вредност...> | <raw #signal JSON>

  Филтер: само trend + daily (DipPop без bot/version се прескокнува, STATUS се прескокнува).

  ПРИМЕР РЕД:
    2026-11-18T16:05:00Z | daily/ai2 | SHORT_OPEN | WLDUSDT | price=0.2754 sl_pct=0.015 tp_pct=0.022 | {"signal":"SHORT_OPEN","bot":"daily","version":"ai2",...}

  ФИКС V4: резолвер на канал — нумерички ID не се наоѓа во нова сесија
  („Cannot find any entity“) => при старт iter_dialogs() го пополнува cache-от
  и се користи entity објект наместо голо ID.

  ФИКС V3: QR логин за Telethon 1.46 — НЕ користи QrLoginExpiredError
  (таква класа не постои во telethon 1.46 и предизвикуваше маскиран
  ImportError „недостасува telethon“). Истекувањето се фаќа како
  asyncio.TimeoutError + qr_login.recreate(). QR-от се печати секогаш
  (auto-install qrcode), 2FA се фаќа и во QR патот, а ImportError-от
  сега го печати ВИСТИНСКИОТ изузеток.
================================================================================
"""
import os
import sys
import json
import re
import time
import asyncio
import argparse
from datetime import datetime, timezone

# ──────────────────────────── КОНФИГ ────────────────────────────────────────
# Каналот: или @username или целиот numeric id (од VPS: -1003722469436)
CHANNEL = os.getenv("SIGNAL_CHANNEL", "-1003722469436")
OUR_BOTS = {"trend", "daily"}  # само нашите ботови

# Telegram API credentials — исти за сите апарати, не се тајни
TG_API_ID = 2040
TG_API_HASH = "b18441a1ff607e10a989891a5462e627"
SESSION = os.path.join(os.path.dirname(os.path.abspath(__file__)), "signal_logger_session")

try:
    from telethon import TelegramClient, events
    from telethon.errors import (
        SessionPasswordNeededError, PhoneNumberInvalidError, PhoneNumberBannedError,
        PhoneCodeInvalidError, PhoneCodeExpiredError, FloodWaitError, ApiIdInvalidError,
    )
except ImportError as e:
    print(f"\n  ❌ Проблем со telethon: {e}")
    print("  Инсталирај во вистинскиот python:")
    print("     ~/sn89/iqvenv/bin/python3 -m pip install telethon\n")
    sys.exit(1)


def parse_signal(text):
    """Го вади #signal JSON блокот (истиот regex како BotTrader)."""
    if not text or "#signal" not in text:
        return None
    m = re.search(r"#signal\s*(\{.*\})", text, re.DOTALL)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        return None


def line_for(sig, msg_time):
    who = f"{sig.get('bot', '?')}/{sig.get('version', '?')}"
    bits = [f"price={sig.get('price')}",
            f"sl_pct={sig.get('sl_pct', 0)}",
            f"tp_pct={sig.get('tp_pct', 0)}"]
    if sig.get("pnl") not in (None, 0):
        bits.append(f"pnl={sig.get('pnl')}")
        bits.append(f"ret_pct={sig.get('ret_pct', 0)}")
    if sig.get("reason"):
        bits.append(f"reason={sig.get('reason')}")
    raw = json.dumps(sig, separators=(",", ":"), ensure_ascii=False)
    return f"{msg_time} | {who} | {sig.get('signal', '?')} | {sig.get('symbol', '?')} | {' '.join(bits)} | {raw}"


def load_state(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return {"last_id": 0}


def save_state(path, st):
    with open(path, "w") as f:
        json.dump(st, f)


# ──────────────────────────── QR РЕНДЕРИРАЊЕ ────────────────────────────────
def render_qr(url):
    """Печате ASCII QR. Ако qrcode пакетот недостасува, се обидува сам да се
    инсталира (вкл. --break-system-packages за Ubuntu 24.04 / PEP 668).
    Враќа False ако не успее ( caller решава што понатаму)."""
    qrcode = None
    try:
        import qrcode as _q
        qrcode = _q
    except ImportError:
        import subprocess
        for extra in ([], ["--break-system-packages"]):
            try:
                subprocess.run(
                    [sys.executable, "-m", "pip", "install", "--quiet",
                     *extra, "qrcode"],
                    check=True, timeout=120,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                import qrcode as _q
                qrcode = _q
                break
            except Exception:
                continue
    if qrcode is None:
        print("\n  ⚠ Нема 'qrcode' пакет — не можам да прикажам QR.")
        print("  ⚠ Инсталирај:  pip3 install qrcode --break-system-packages\n")
        return False
    try:
        qr = qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_L)
        qr.add_data(url)
        qr.make(fit=True)
        print()
        qr.print_ascii(invert=True)
        print()
        return True
    except Exception as e:
        print(f"  ⚠ QR рендер грешка ({e}) — ручно отвори го URL-от на телефон со Telegram:")
        print(f"     {url}\n")
        return False


# ──────────────────────────── НАЈАВА (QR / телефон) ─────────────────────────
def ask(q, default=""):
    s = f" [{default}]" if default else ""
    v = input(f"{q}{s}: ").strip() or default
    return v


async def telegram_login():
    client = TelegramClient(SESSION, TG_API_ID, TG_API_HASH)
    await client.connect()
    if await client.is_user_authorized():
        me = await client.get_me()
        print(f"  ✅ Веќе си најавен како: {me.first_name or ''} (@{me.username or me.phone})\n")
        await client.disconnect()
        return True

    print("\n  Како сакаш да се најавиш?\n")
    print("    1) 📱 QR КОД (авто-обновување кога истекува)")
    print("    2) ☎️  ТЕЛЕФОН + КОД — ако QR не работи\n")
    mode = ask("  Избери (1/2)", "1")

    if mode.strip() == "2":
        phone = ask("  Телефонски број (+389...)")
        try:
            sent = await client.send_code_request(phone)
        except PhoneNumberInvalidError:
            print("  ❌ Погрешен формат на број (пример: +38970123456)\n")
            await client.disconnect()
            return False
        try:
            code = ask("  Кодот дојде во Telegram (или SMS)")
            await client.sign_in(phone, code)
        except SessionPasswordNeededError:
            pw = ask("  2FA лозинка")
            await client.sign_in(password=pw)
        except (PhoneCodeInvalidError, PhoneCodeExpiredError):
            print("  ❌ Погрешен или истечен код\n")
            await client.disconnect()
            return False
    else:
        # QR логин — telethon 1.46: QRLogin.wait() фрла само asyncio.TimeoutError;
        # токенот се обновува со qr_login.recreate(). Без QrLoginExpiredError
        # (таква класа не постои — ова предизвикуваше маскиран ImportError).
        qr_login = await client.qr_login()
        while True:
            print("\n  📱 Telegram → Settings → Devices → Link Desktop Device — скенирај:\n")
            if not render_qr(qr_login.url):
                print("  ↩ Паднувам на опција 2 — пушти пак: python3 signal_logger.py --login\n")
                await client.disconnect()
                return False
            print("  ⏳ Чекам скенирање... (QR-от се обновува сам кога истекува)\n")
            try:
                await qr_login.wait(timeout=45)
                break
            except asyncio.TimeoutError:
                print("  ↻ QR истече/45s помина — генерирам нов...\n")
                await qr_login.recreate()
                continue
            except SessionPasswordNeededError:
                pw = ask("  2FA лозинка")
                await client.sign_in(password=pw)
                break

    me = await client.get_me()
    print(f"  ✅ Најавен како: {me.first_name or ''} (@{me.username or me.phone})\n")
    await client.disconnect()
    return True


async def telegram_logout():
    if os.path.exists(SESSION + ".session"):
        os.remove(SESSION + ".session")
        print("  ✅ Сесијата е избришана")
    else:
        print("  Нема сесија")


# ──────────────────────────── ЧИТАЊЕ И ЗАПИС ────────────────────────────────
async def resolve_channel(client, ref):
    """Го враќа entity-то на каналот за дадена референца (@username или numeric id).
    Ако get_entity фрла (нова сесија без cache) — сканирам dialogs за да го
    пополнам cache-от и да го најдам по id."""
    ref_str = str(ref).strip()
    target_id = None
    if ref_str.startswith("@") is False and ref_str.lstrip("-").isdigit():
        target_id = int(ref_str)
    try:
        ent = await client.get_entity(ref_str)
        return ent
    except Exception as e:
        print(f"  ↻ директен resolve падна ({type(e).__name__}) — сканирам dialogs за cache...")

    found = None
    async for d in client.iter_dialogs():
        if target_id is not None and d.id == target_id:
            found = d.entity
            break
        if target_id is None and (d.username or "") and f"@{d.username}" == ref_str:
            found = d.entity
            break
    if found is None:
        raise RuntimeError(
            f"Каналот {ref_str} не е најден меѓу dialogs на овој акаунт.\n"
            f"  Провери: 1) акаунтот (Andonija) ДАЛИ е член на каналот;\n"
            f"          2) дали id-то е точно ({ref_str}).\n"
            f"  (Архивиран/мутуиран канал исто така се појавува во dialogs — ако не е, не е член.)")
    return found


async def poll_once(client, channel, out_path, state_path, silent=False):
    state = load_state(state_path)
    last_id = state.get("last_id", 0)

    msgs = await client.get_messages(channel, limit=25)
    new = [m for m in msgs if m.id > last_id]
    new.sort(key=lambda m: m.id)

    if not new:
        if not silent:
            print(f"  [{datetime.now().strftime('%H:%M:%S')}] нема нови сигнали (last_id={last_id})")
        return 0

    written = 0
    for m in new:
        sig = parse_signal((m.message or "").strip())
        if not sig:
            continue
        action = sig.get("signal", "")
        if action == "STATUS":
            continue
        if sig.get("bot") not in OUR_BOTS or not sig.get("version"):
            print(f"  [скок] {action} {sig.get('symbol')} — не е наш бот (DipPop?)")
            continue
        ts = datetime.fromtimestamp(m.date.timestamp(), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        line = line_for(sig, ts)
        with open(out_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        written += 1
        print(f"  ✍️  {line[:150]}{'…' if len(line) > 150 else ''}")

    state["last_id"] = max(last_id, max(m.id for m in new))
    state["last_check"] = datetime.now(timezone.utc).isoformat()
    save_state(state_path, state)
    return written


async def run(out_path, interval, once, silent):
    if not os.path.exists(out_path):
        with open(out_path, "w", encoding="utf-8") as f:
            f.write("# Signal log — само trend + daily. Формат:\n"
                    "# <UTC> | bot/version | SIGNAL | SYMBOL | клуч=вредност | raw JSON\n")

    state_path = out_path + ".offset"
    client = TelegramClient(SESSION, TG_API_ID, TG_API_HASH)
    await client.start()

    me = await client.get_me()
    print(f"  ✅ Најавен како: {me.first_name or ''} — читам {CHANNEL} → {out_path}")
    channel = await resolve_channel(client, CHANNEL)
    print(f"  🔗 Каналот е резолвиран: {getattr(channel, 'title', '?')} (id={getattr(channel, 'id', '?')})")
    print(f"  👂 Само: {', '.join(sorted(OUR_BOTS))} · DipPop/STATUS се игнорираат\n")

    if once:
        n = await poll_once(client, channel, out_path, state_path, silent)
        print(f"  Додадени {n} нови сигнали.")
        await client.disconnect()
        return

    while True:
        try:
            # автоматско повторно поврзување ако врската падне (Telegram/мрежа/спиење)
            if not client.is_connected():
                print("  🔄 Врската падна — повторно поврзувам...")
                await client.connect()
                if await client.is_user_authorized():
                    print("  ✅ Повторно поврзан.")
                else:
                    print("  ❌ Сесијата не е валидна — стартувај: python3 signal_logger.py --login")
            await poll_once(client, channel, out_path, state_path, silent)
        except Exception as e:
            print(f"  ⚠️  {e}")
        await asyncio.sleep(interval)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Signal Logger — само чита и пишува trades.txt")
    ap.add_argument("out", nargs="?", default="trades.txt", help="патека до trades.txt")
    ap.add_argument("--login", action="store_true", help="најава со твојот Telegram (еднаш)")
    ap.add_argument("--logout", action="store_true", help="избриши сесија")
    ap.add_argument("--once", action="store_true", help="една проверка, па излез")
    ap.add_argument("--interval", type=int, default=10, help="секунди помеѓу проверки (default 10)")
    ap.add_argument("--silent", action="store_true", help="без печатење кога нема нови")
    args = ap.parse_args()

    if args.logout:
        asyncio.run(telegram_logout())
    elif args.login:
        asyncio.run(telegram_login())
        if os.path.exists(SESSION + ".session"):
            print("\n  Следно:  python3 signal_logger.py /пат/до/trades.txt\n")
    else:
        if not os.path.exists(SESSION + ".session"):
            print("\n  ❌ Нема најава. Прво:  python3 signal_logger.py --login\n")
            sys.exit(1)
        asyncio.run(run(args.out, args.interval, args.once, args.silent))
