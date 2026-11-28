#!/usr/bin/env python3
"""
signal_reader.py — чита сигнали од Telegram каналот и ги запишува во фајл.

НЕ содржи никакви лозинки, токени или API клучеви.
Најавата е со QR код (еднаш) — сесијата се чува локално (signal_reader.session).

КОРИСТЕЊЕ:
  python3 signal_reader.py --login                  # еднаш: QR најава
  python3 signal_reader.py                          # чита и пишува во signals.txt + signals.jsonl
  python3 signal_reader.py --once                   # една проверка
  python3 signal_reader.py --channel -1003722469436 --interval 10

ИЗЛЕЗ:
  <out>.txt    — читлив лог:  <UTC> | bot/version | SIGNAL | SYMBOL | k=v ... | raw JSON
  <out>.jsonl  — по еден raw #signal JSON на линија (за bot_trader.py --feed)
"""
import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone

try:
    from telethon import TelegramClient
except ImportError:
    print("❌ Недостасува telethon:  pip3 install telethon qrcode pillow")
    sys.exit(1)

# Telethon публични демо креденцијали (не се тајна, не се поврзани со твојот акаунт)
API_ID = 2040
API_HASH = "b18441a1ff607e10a989891a5462e627"

SESSION = os.path.join(os.path.dirname(os.path.abspath(__file__)), "signal_reader")
DEFAULT_CHANNEL = "-1003722469436"
OUR_BOTS = {"trend", "daily"}


def log(msg):
    print(f"{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} {msg}")


def render_qr(url):
    try:
        import qrcode
    except ImportError:
        print("❌ За QR: pip3 install qrcode pillow")
        return
    try:
        png = os.path.join(os.path.dirname(os.path.abspath(__file__)), "login_qr.png")
        qrcode.make(url).save(png)
        log(f"📷 QR зачуван: {png}")
        try:
            if sys.platform == "darwin":
                os.system(f"open {png}")
            elif os.name == "nt":
                os.startfile(png)  # type: ignore
            else:
                os.system(f"xdg-open {png} 2>/dev/null &")
        except Exception:
            pass
    except Exception:
        pass
    try:
        q = qrcode.QRCode(border=2, box_size=1)
        q.add_data(url)
        q.make(fit=True)
        q.print_ascii(invert=True)
    except Exception:
        pass


async def login():
    client = TelegramClient(SESSION, API_ID, API_HASH)
    await client.connect()
    if await client.is_user_authorized():
        me = await client.get_me()
        log(f"✅ Веќе најавен како {me.first_name or ''} (@{me.username or me.phone})")
        await client.disconnect()
        return True
    print("\n  📱 НАЈАВА СО QR\n  1. Telegram на телефон\n  2. Settings → Devices → Link Desktop Device\n  3. Скенирај го QR-от\n")
    deadline = time.time() + 240
    qr = await client.qr_login()
    render_qr(qr.url)
    while time.time() < deadline:
        try:
            await qr.wait(timeout=25)
            me = await client.get_me()
            log(f"✅ Најавен како {me.first_name or ''} (@{me.username or me.phone})")
            await client.disconnect()
            return True
        except asyncio.TimeoutError:
            log("⏱ QR истече — нов код")
            try:
                qr = await client.qr_login()
                render_qr(qr.url)
            except Exception as e:
                log(f"❌ {e}")
                break
    await client.disconnect()
    return False


def parse_signal(text):
    """Извлекува #signal JSON од пораката."""
    if not text or "#signal" not in text:
        return None
    try:
        raw = text[text.index("#signal") + len("#signal"):].strip()
        sig = json.loads(raw)
    except Exception:
        return None
    if not isinstance(sig, dict):
        return None
    if sig.get("bot") not in OUR_BOTS or not sig.get("version"):
        return None
    if sig.get("signal") == "STATUS":
        return None
    return sig


def format_line(sig, when):
    bits = []
    for k in ("price", "sl_pct", "tp_pct"):
        if sig.get(k) is not None:
            bits.append(f"{k}={sig[k]}")
    if sig.get("pnl") is not None:
        bits.append(f"pnl={sig['pnl']} ret_pct={sig.get('ret_pct', 0)}")
        if sig.get("reason"):
            bits.append(f"reason={sig['reason']}")
    raw = json.dumps(sig, separators=(",", ":"), ensure_ascii=False)
    who = f"{sig.get('bot')}/{sig.get('version')}"
    return (f"{when} | {who} | {sig.get('signal')} | {sig.get('symbol')} | "
            f"{' '.join(bits)} | {raw}")


async def resolve_channel(client, channel):
    cands = []
    if str(channel).lstrip("-").isdigit():
        cands.append(int(channel))
    cands += [channel, str(channel).lstrip("@")]
    for c in cands:
        try:
            return await client.get_entity(c)
        except Exception:
            continue
    return None


async def run(channel, out_base, interval, once):
    txt_path = out_base + ".txt"
    jsonl_path = out_base + ".jsonl"
    state_path = out_base + ".offset"
    if not os.path.exists(txt_path):
        open(txt_path, "w", encoding="utf-8").write(
            "# Сигнали: <UTC> | bot/version | SIGNAL | SYMBOL | k=v | raw JSON\n")
    pos = 0
    try:
        pos = int(open(state_path).read().strip() or 0)
    except Exception:
        pos = 0

    client = TelegramClient(SESSION, API_ID, API_HASH)
    await client.connect()
    if not await client.is_user_authorized():
        log("❌ Нема најава. Прво: python3 signal_reader.py --login")
        await client.disconnect()
        return
    me = await client.get_me()
    entity = await resolve_channel(client, channel)
    if entity is None:
        log(f"❌ Не можам да го најдам каналот {channel} (член ли си?)")
        await client.disconnect()
        return
    log(f"✅ {me.first_name or ''} — читам „{getattr(entity, 'title', channel)}“ → {txt_path}, {jsonl_path}")

    last_id = pos
    t0 = time.time()
    while True:
        try:
            msgs = await asyncio.wait_for(client.get_messages(entity, limit=50), timeout=25)
            new = sorted([m for m in msgs if m.id > last_id], key=lambda m: m.id)
            for m in new:
                last_id = m.id
                sig = parse_signal(m.message or "")
                if not sig:
                    continue
                when = m.date.strftime("%Y-%m-%dT%H:%M:%SZ")
                with open(txt_path, "a", encoding="utf-8") as f:
                    f.write(format_line(sig, when) + "\n")
                with open(jsonl_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(sig, separators=(",", ":"), ensure_ascii=False) + "\n")
                log(f"  📩 {sig.get('bot')}/{sig.get('version')} {sig.get('signal')} {sig.get('symbol')}")
            with open(state_path, "w") as f:
                f.write(str(last_id))
        except Exception as e:
            log(f"⚠️ {e}")
            try:
                await client.disconnect()
                await client.connect()
                entity = await resolve_channel(client, channel)
            except Exception:
                pass
        if once:
            break
        if time.time() - t0 > 300:
            log("── сè уште читам ──")
            t0 = time.time()
        await asyncio.sleep(interval)
    await client.disconnect()


def main():
    ap = argparse.ArgumentParser(description="Чита SN89/Telegram сигнали во фајл (без клучеви)")
    ap.add_argument("--login", action="store_true", help="QR најава (еднаш)")
    ap.add_argument("--channel", default=DEFAULT_CHANNEL, help="канал id или @username")
    ap.add_argument("--out", default="signals", help="основно име на излезните фајлови")
    ap.add_argument("--interval", type=int, default=10, help="секунди помеѓу проверки")
    ap.add_argument("--once", action="store_true", help="една проверка, па излез")
    args = ap.parse_args()
    if args.login:
        ok = asyncio.run(login())
        if ok:
            print("\n  Следно:  python3 signal_reader.py\n")
        return
    asyncio.run(run(args.channel, args.out, args.interval, args.once))


if __name__ == "__main__":
    main()
