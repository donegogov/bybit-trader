#!/usr/bin/env python3
"""
sn89_bridge.py — SN89 (InfiniteQuant, netuid 89) bridge за trades.txt
======================================================================
Чита trades.txt (од signal_logger.py), ги филтрира сигналите чиј coin
навистина го нуди SN89, и ги поднесува преку neurons/miner.py.

ШТО ПРАВИ:
  1. Го следи крајот на trades.txt (poll на секои N сек.)
  2. Парсира редови:  <UTC> | <bot>/<ver> | <SIGNAL> | <SYMBOL> | k=v... | {json}
  3. Мапира SYMBOL -> SN89 pair (WLDUSDT -> WLDUSD, BTCUSDT -> BTCUSD, EURUSD -> EURUSD)
  4. Проверува дали pair-от постои во data/signals-bands.json (листата на SN89, авто-ажурирање)
  5. Мапира насока: LONG_OPEN->LONG, SHORT_OPEN->SHORT; CLOSE_*/STATUS/DipPop -> SKIP
  6. Поштува локални лимити: дневна квота + минимален gap меѓу повици
  7. Спречува overlap: не поднесува ист/спротивен pair додека претходниот е во grade window
     (crypto 8h, forex/metals/commodities/indices 12h, equities 48h)
  8. Повикува: <python3.10> neurons/miner.py --wallet.name X --wallet.hotkey Y submit --pair P --direction D
  9. Сè логира во bridge.log + state.json (offset, дневен бројач, отворени повици)

КОРИСТЕЊЕ:
  python3 sn89_bridge.py                 # јамка (poll на секои 15s)
  python3 sn89_bridge.py --once          # една проверка на trades.txt
  python3 sn89_bridge.py --dry-run       # без submit, само што би направил
  python3 sn89_bridge.py --once --dry-run

ПОДГОТОВКА (еднаш):
  git clone https://github.com/DeltaCompute24/InfiniteQuant-Subnet ~/sn89/InfiniteQuant-Subnet
  # ВАЖНО: Python 3.10 (timelock нема wheels за 3.11/3.12!)
  #   Ubuntu 24.04: sudo apt install python3.10 python3.10-venv  (deadsnakes PPA ако треба)
  python3.10 -m venv ~/sn89/iqvenv && ~/sn89/iqvenv/bin/pip install -r ~/sn89/InfiniteQuant-Subnet/requirements.txt
  btcli subnet register --netuid 89 --wallet.name mywallet --wallet.hotkey miner

  # Blob hosting (задолжително за submit — шифрираниот сигнал мора да е на јавен URL):
  #   Најлесно: DM "/token" до IQ Signals Bot -> добиваш SN89_FEED_TOKEN
  #   (тој token го активира и owner blob relay — zero-setup).
  #   Алтернативно: свој S3/R2 bucket (env променливи во README "Blob hosting").
  #   Постави во ~/.sn89/env.sh:  export SN89_FEED_TOKEN=...   и source-ирај пред старт.

  # старт под systemd/nohup:
  #   nohup python3 sn89_bridge.py >> ~/.sn89/bridge.out 2>&1 &
"""

import argparse
import json
import os
import re
import hashlib
import hmac
import subprocess
import urllib.parse

import requests
import sys
import time
from datetime import datetime
from pathlib import Path

# ── КОНФИГУРАЦИЈА (смени според својот setup) ────────────────────────────────
REPO_DIR    = os.path.expanduser("~/sn89/InfiniteQuant-Subnet")   # клониран repo
VENV_PY     = os.path.expanduser("~/sn89/iqvenv/bin/python")      # python3.10 во venv
TRADES_FILE = os.path.expanduser("/root/iq-bybit/trades.txt")             # од signal_logger.py
STATE_FILE  = os.path.expanduser("/root/iq-bybit/state.json")
LOG_FILE    = os.path.expanduser("/root/iq-bybit/bridge.log")
WALLET_NAME = "mywallet"
WALLET_HOTKEY = "miner"
POLL_SEC    = 15
DRY_RUN_DEFAULT = False

# Лимити (минерот сам чита config.submission_rules_as_of; тука само за pre-filter)
BYBIT_KEY_HARD    = os.environ.get("BYBIT_KEY", "")
BYBIT_SECRET_HARD = os.environ.get("BYBIT_SECRET", "")

TRAIL_TRIGGER_PCT = 0.02   # по +2% профит почнува trailing
TRAIL_DIST_PCT    = 0.004  # следи 0.4% зад врвот
TRAIL_STATE_FILE  = "/root/iq-bybit/trailing.json"

DAILY_CAP   = 3       # submits по UTC ден (консензус: 3/ден од 2026-07-18; 6 порано)
MIN_GAP_MIN = 60      # минути меѓу повици
FALLBACK_HOURS = 18   # ако нема сигнал од ПРОФИТАБИЛНИ верзии толку време → земи fallback
RANK_DAYS      = 3    # прозорец за рангирање (3 дена = побрзо се прилагодува на пазарот)
COOLDOWN_HOURS = 12   # коин што неодамна загубил (последна затворена = минус) → пауза

# КОИ ВЕРЗИИ СМЕЕ ДА ПОДНЕСУВА — само daily/ai2 и daily/veto2 (приоритет ai2 → veto2).
# rules2 и trend верзиите НЕ се поднесуваат. Дополнително, верзија со негативно
# рангирање (3 дена) автоматски се прескокнува.
BTC_REGIME_MAX_CH3 = -2.0   # тргувај само ако BTC 3-дневна промена < ова
ALLOWED_VERSIONS = {"swing/dayTrendProAI", "daily/ai2", "daily/veto2"}
VERSION_PRIORITY  = {"swing/dayTrendProAI": 0, "daily/ai2": 1, "daily/veto2": 2}

# Grade window по asset_class (од SN89 правила)
GRADE_WINDOW_H = {
    "crypto": 8, "forex": 12, "forex-commodities": 12,
    "commodities": 12, "indices": 12, "equities": 48,
}
DEFAULT_WINDOW_H = 12

# Специјални мапирања (Binance symbol -> SN89 pair)
SYMBOL_OVERRIDES = {
    "1000PEPEUSDT": "KPEPEUSD", "1000PEPEUSD": "KPEPEUSD",
    "PEPEUSDT": "KPEPEUSD", "PEPEUSD": "KPEPEUSD",
}

# ── BYBIT ИЗВРШУВАЊЕ (исто како IQ, само наместо subnet) ───────────────
def _bybit(method, path, params):
    key = os.environ.get("BYBIT_KEY", "") or BYBIT_KEY_HARD
    secret = os.environ.get("BYBIT_SECRET", "") or BYBIT_SECRET_HARD
    ts = str(int(time.time() * 1000))
    if method == "GET":
        q = urllib.parse.urlencode(sorted(params.items())); body = ""
    else:
        q = ""; body = json.dumps(params, separators=(",", ":"))
    sig = hmac.new(secret.encode(), (ts + key + "5000" + q + body).encode(), hashlib.sha256).hexdigest()
    h = {"X-BAPI-SIGN": sig, "X-BAPI-API-KEY": key, "X-BAPI-TIMESTAMP": ts,
         "X-BAPI-RECV-WINDOW": "5000", "Content-Type": "application/json"}
    url = "https://api.bybit.com" + path + (f"?{q}" if q else "")
    try:
        if method == "GET":
            return requests.get(url, headers=h, timeout=15).json()
        return requests.post(url, headers=h, data=body, timeout=15).json()
    except Exception as e:
        log(f"  ⚠️ bybit: {e}")
        return {}

def _bal():
    r = _bybit("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED"})
    try:
        return float(r["result"]["list"][0].get("totalEquity") or 0)
    except Exception:
        return 0.0

def _positions():
    r = _bybit("GET", "/v5/position/list", {"category": "linear", "settleCoin": "USDT"})
    out = {}
    try:
        for p in r["result"]["list"]:
            if float(p.get("size") or 0) > 0:
                out[p["symbol"]] = {"side": p["side"], "size": float(p["size"]),
                                    "entry": float(p.get("avgPrice") or 0)}
    except Exception:
        pass
    return out

def _instr(symbol):
    r = _bybit("GET", "/v5/market/instruments-info", {"category": "linear", "symbol": symbol})
    try:
        f = r["result"]["list"][0]["lotSizeFilter"]
        return float(f["minOrderQty"]), float(f["qtyStep"])
    except Exception:
        return 0.0, 0.0

def _px(symbol):
    r = _bybit("GET", "/v5/market/tickers", {"category": "linear", "symbol": symbol})
    try:
        return float(r["result"]["list"][0]["lastPrice"])
    except Exception:
        return None

def bybit_open(symbol, direction, dry_run):
    lev = int(os.environ.get("BYBIT_LEV", "30"))
    alloc = float(os.environ.get("BYBIT_ALLOC", "45"))
    sl_pct = float(os.environ.get("BYBIT_SL", "0.013"))
    pos = _positions()
    if symbol in pos:
        log(f"  ⛔ {symbol}: веќе има позиција")
        return False
    if len(pos) >= 2:
        log(f"  ⛔ веќе {len(pos)} позиции (макс 2)")
        return False
    px = _px(symbol)
    if not px:
        log(f"  ⚠️ нема цена {symbol}")
        return False
    bal = _bal()
    margin = bal * alloc / 100.0
    notional = margin * lev
    qty = notional / px
    minq, step = _instr(symbol)
    if step <= 0:
        log(f"  ⚠️ нема лот-инфо {symbol}")
        return False
    qty = max(minq, round(qty / step) * step)
    side = "Buy" if direction == "LONG" else "Sell"
    sl = px * (1 - sl_pct) if direction == "LONG" else px * (1 + sl_pct)
    if dry_run:
        log(f"  [DRY] BYBIT {side} {symbol} qty={qty} SL={sl:.6f} (~{notional:.0f} €)")
        return True
    _bybit("POST", "/v5/position/set-leverage",
           {"category": "linear", "symbol": symbol, "buyLeverage": str(lev), "sellLeverage": str(lev)})
    r = _bybit("POST", "/v5/order/create",
               {"category": "linear", "symbol": symbol, "side": side, "orderType": "Market",
                "qty": str(qty), "stopLoss": str(round(sl, 8))})
    ok = r.get("retCode") == 0
    log(f"  {'↗' if ok else '✗'} BYBIT {side} {symbol} qty={qty} SL {sl_pct*100:.1f}% → {r.get('retMsg')}")
    return ok

def bybit_close_old(symbol, dry_run):
    pos = _positions()
    p = pos.get(symbol)
    if not p:
        return False
    side = "Sell" if p["side"] == "Buy" else "Buy"
    if dry_run:
        log(f"  [DRY] BYBIT CLOSE {symbol}")
        return True
    r = _bybit("POST", "/v5/order/create",
               {"category": "linear", "symbol": symbol, "side": side,
                "orderType": "Market", "qty": str(p["size"]), "reduceOnly": True})
    ok = r.get("retCode") == 0
    log(f"  {'↳' if ok else '✗'} BYBIT затворен {symbol} → {r.get('retMsg')}")
    return ok

# ── TRAILING STOP (како bybit-trader) ────────────────────────────────
def _trail_load():
    try:
        return json.load(open(TRAIL_STATE_FILE))
    except Exception:
        return {}

def _trail_save(d):
    try:
        json.dump(d, open(TRAIL_STATE_FILE, "w"), indent=1)
    except Exception as e:
        log(f"  ⚠️ trailing state: {e}")

def check_trailing():
    """Кога профитот > +2% → SL се подига 0.4% под врвот (LONG) / над врвот (SHORT).
    Кога цената падне 0.4% од врвот → затвори и земи го максимумот."""
    tr = _trail_load()
    pos = _positions()
    if not pos:
        # нема позиции → исчисти го трајлингот
        if tr:
            _trail_save({})
        return
    changed = False
    for sym, p in list(pos.items()):
        px = _px(sym)
        if not px:
            continue
        entry = p.get("entry") or px
        is_long = p["side"] == "Buy"
        st = tr.get(sym) or {}
        # иницијализирај
        if not st:
            st = {"entry": entry, "peak": px if is_long else px, "trail_on": False, "side": p["side"]}
            tr[sym] = st
            changed = True
        # профит во %
        profit = (px / entry - 1) * 100 if is_long else (entry / px - 1) * 100
        # ажурирај врв
        if is_long:
            if px > st["peak"]:
                st["peak"] = px
        else:
            if px < st["peak"]:
                st["peak"] = px
        # активирај trailing по +2%
        if profit >= TRAIL_TRIGGER_PCT * 100 and not st.get("trail_on"):
            st["trail_on"] = True
            log(f"  📈 {sym}: профит {profit:+.2f}% → TRAILING активиран (врв {st['peak']:.4f})")
            changed = True
        if st.get("trail_on"):
            tsl = st["peak"] * (1 - TRAIL_DIST_PCT) if is_long else st["peak"] * (1 + TRAIL_DIST_PCT)
            # подигни SL на берзата
            if st.get("sl_set") != round(tsl, 6):
                r = _bybit("POST", "/v5/position/trading-stop",
                           {"category": "linear", "symbol": sym, "stopLoss": str(round(tsl, 8)),
                            "tpslMode": "Full", "positionIdx": 0})
                if r.get("retCode") == 0:
                    st["sl_set"] = round(tsl, 6)
                    log(f"  🔧 {sym}: SL подигнат на {tsl:.4f} (врв {st['peak']:.4f})")
                    changed = True
                elif "not modified" not in str(r.get("retMsg", "")):
                    log(f"  ⚠️ {sym}: SL не се постави → {r.get('retMsg')}")
            # затвори ако паднал 0.4% од врвот
            hit = (px <= tsl) if is_long else (px >= tsl)
            if hit:
                log(f"  🟢 {sym}: TRAILING затвора (цена {px:.4f} ≤ стоп {tsl:.4f})")
                _close_position(sym, p, "trailing")
                tr.pop(sym, None)
                changed = True
    if changed:
        _trail_save(tr)

def _close_position(sym, p, why):
    side = "Sell" if p["side"] == "Buy" else "Buy"
    r = _bybit("POST", "/v5/order/create",
               {"category": "linear", "symbol": sym, "side": side,
                "orderType": "Market", "qty": str(p["size"]), "reduceOnly": True})
    if r.get("retCode") == 0:
        log(f"  ✓ {sym} затворена ({why})")
    else:
        log(f"  ✗ {sym} не се затвори: {r.get('retMsg')}")

# ── Помошни ─────────────────────────────────────────────────────────────────
def log(msg):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass

def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except (FileNotFoundError, ValueError):
        return {"offset": 0, "submits": [], "open": {}}

def save_state(st):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(st, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_FILE)

def load_bands():
    """Листата на дозволени парови од repo-то (се ажурира со веригата)."""
    p = Path(REPO_DIR) / "data" / "signals-bands.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return {k: v for k, v in d.get("bands", {}).items()}
    except Exception as e:
        log(f"⚠ не можам да прочитам bands ({e}) — користам последна позната листа")
        return load_state().get("bands_cache", {})

def symbol_to_pair(sym: str, bands: dict):
    """WLDUSDT -> WLDUSD; EURUSD -> EURUSD; XAUUSDm -> XAUUSD"""
    s = (sym or "").strip().upper()
    if s in SYMBOL_OVERRIDES:
        cand = SYMBOL_OVERRIDES[s]
        return cand if cand in bands else None
    base = re.sub(r"(USDT|USDC|USD|PERP|\.P|M)$", "", s)
    for cand in (base + "USD", s):
        if cand in bands:
            return cand
    return None

LINE_RE = re.compile(
    r"^(\S+)\s*\|\s*([^|]+?)\s*\|\s*([A-Z_]+)\s*\|\s*([A-Za-z0-9.\-_]+)\s*\|")

def parse_line(line: str):
    m = LINE_RE.match(line.strip())
    if not m:
        return None
    ts, bot_ver, signal, symbol = m.group(1), m.group(2).strip(), m.group(3), m.group(4).upper()
    if "/" not in bot_ver:          # DipPop без bot/version -> прескокни
        return None
    return {"ts": ts, "bot_ver": bot_ver, "signal": signal, "symbol": symbol}

def direction_map(sig: str):
    if sig in ("LONG_OPEN", "LONG"):      return "LONG"
    if sig in ("SHORT_OPEN", "SHORT"):    return "SHORT"
    return None                            # CLOSE_*, STATUS, друго -> skip

def build_rankings():
    """Профитабилност (последни RANK_DAYS дена) по бот/верзија и по коин.

    Враќа (ver_rank, coin_rank, last_pnl):
      ver_rank[bot/ver]  — сума на pnl (сите затворени трговии во прозорецот)
      coin_rank[symbol]  — сума на pnl по коин
      last_pnl[symbol]   — (pnl, ts) на ПОСЛЕДНАТА затворена трговија по коин
    Правило: поднесувај само коини со coin_rank > 0; коин чија последна
    трговија е минус → cooldown (COOLDOWN_HOURS) без поднесување.
    """
    ver, coin, last = {}, {}, {}
    path = Path(TRADES_FILE)
    if not path.exists():
        return ver, coin, last
    cutoff = time.time() - RANK_DAYS * 86400
    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = LINE_RE.match(ln.strip())
        if not m:
            continue
        bot_ver = m.group(2).strip()
        symbol = m.group(4).upper()
        if "/" not in bot_ver:
            continue
        try:
            t = datetime.fromisoformat(m.group(1).replace("Z", "+00:00")).timestamp()
        except Exception:
            t = 0
        pnl = 0.0
        try:
            pnl = float(json.loads("{" + ln.rsplit("{", 1)[1]).get("pnl") or 0)
        except Exception:
            pnl = 0.0
        # последна ЗАТВОРЕНА трговија по коин — само CLOSE сигнали (OPEN има pnl=0 и не смее да брише)
        if "CLOSE" in m.group(3).strip().upper() and (symbol not in last or t >= last[symbol][1]):
            last[symbol] = (pnl, t)
        if t < cutoff:
            continue
        ver[bot_ver] = ver.get(bot_ver, 0) + pnl
        coin[symbol] = coin.get(symbol, 0) + pnl
    return ver, coin, last

# ── Главна логика ───────────────────────────────────────────────────────────
def process(st, dry_run):
    try:
        check_trailing()
    except Exception as e:
        log(f"  ⚠️ trailing: {e}")
    bands = load_bands()
    if bands:
        st["bands_cache"] = bands

    now = time.time()
    today = int(now // 86400)
    submits = [t for t in st.get("submits", []) if int(t // 86400) == today]
    # чисти отворени повици чиј grade window изминал
    open_calls = {}
    for pair, info in st.get("open", {}).items():
        win_h = GRADE_WINDOW_H.get(info.get("asset_class"), DEFAULT_WINDOW_H)
        if now - info["ts"] < win_h * 3600:
            open_calls[pair] = info
    st["submits"], st["open"] = submits, open_calls

    path = Path(TRADES_FILE)
    if not path.exists():
        log(f"⚠ нема {TRADES_FILE}")
        return st
    data = path.read_text(encoding="utf-8", errors="replace")
    lines = data.splitlines()
    offset = st.get("offset", 0)
    new = lines[offset:]
    if not new:
        return st

    last_submit = max([*submits, 0], default=0)

    # рангирања по профитабилност (верзии + коини) — за избор на најдобар сигнал
    ver_rank, coin_rank, last_pnl = build_rankings()

    candidates = []        # (ln_idx, sig, pair, direction, asset_class, win_h)
    first_candidate = None
    for i, ln in enumerate(new):
        sig = parse_line(ln)
        if not sig:
            continue
        if sig["signal"] in ("STATUS",):
            continue
        direction = direction_map(sig["signal"])
        if not direction:
            log(f"  – skip {sig['signal']} {sig['symbol']} (не е OPEN сигнал)")
            continue
        pair = symbol_to_pair(sig["symbol"], bands)
        if not pair:
            log(f"  – skip {sig['symbol']} -> не е на SN89 листата ({len(bands)} парови)")
            continue
        asset_class = bands[pair].get("asset_class", "")
        win_h = GRADE_WINDOW_H.get(asset_class, DEFAULT_WINDOW_H)
        if pair in open_calls:
            prev = open_calls[pair]
            same_dir = prev["direction"] == direction
            why = "истата насока уште отворена" if same_dir else \
                  "СПРОТИВНА насока додека претходната е во grade window (overlap казна!)"
            log(f"  – skip {pair} {direction}: {why}")
            continue
        if first_candidate is None:
            first_candidate = i
        if sig["bot_ver"] not in ALLOWED_VERSIONS:
            log(f"  – skip {sig['bot_ver']} {sig['symbol']}: верзијата не е на листата (само daily/ai2 + daily/veto2)")
            continue
        candidates.append((i, sig, pair, direction, asset_class, win_h))


    if len(submits) >= DAILY_CAP:
        log(f"  – квота {DAILY_CAP}/ден полна — нема да поднесам повеќе денес")
        st["offset"] = len(lines)
        save_state(st)
        return st
    if not candidates:
        st["offset"] = len(lines)
        save_state(st)
        return st

    # Коин мора да е профитабилен (coin_rank>0) и да не е во cooldown (неодамна загубил)
    def coin_ok(c):
        sym = c[1]["symbol"]
        if coin_rank.get(sym, 0) <= 0:
            return False
        lp, lt = last_pnl.get(sym, (0, 0))
        if lp < 0 and now - lt < COOLDOWN_HOURS * 3600:
            return False
        return True

    # Прифатливо = дозволена верзија (ai2/veto2), профитабилна верзија (3д) + профитабилен коин
    # САМО по КОИН (3-дневен PnL > 0 + cooldown) — НЕ по верзија
    # НО: dayTrendProAI (swing) е БЕЗ филтри — неговата AI одлука е доволна
    # КОИН-ФИЛТЕР (само swing е без филтри)
    ok = [c for c in candidates
          if c[1]["bot_ver"] in ALLOWED_VERSIONS
          and (c[1]["bot_ver"] == "swing/dayTrendProAI" or coin_ok(c))]

    if not ok:
        log("  🛑 нема сигнал од ai2/veto2 со профитабилен коин — не поднесувам, кандидатите остануваат")
        st["offset"] = offset + first_candidate
        save_state(st)
        return st

    # Приоритет: ai2 (0) → veto2 (1); во иста верзија — попрофитабилен коин прв
    ok.sort(key=lambda c: (VERSION_PRIORITY.get(c[1]["bot_ver"], 99),
                           -coin_rank.get(c[1]["symbol"], 0)))
    chosen = ok[0]

    if now - last_submit < MIN_GAP_MIN * 60:
        wait = int((MIN_GAP_MIN * 60 - (now - last_submit)) / 60) + 1
        log(f"  – skip {chosen[2]} {chosen[3]}: gap — уште ~{wait} мин")
        st["offset"] = len(lines)
        save_state(st)
        return st

    _, sig, pair, direction, asset_class, _ = chosen
    comment = f"dippop:{sig['bot_ver']}@{sig['ts']}"
    ok = bybit_open(sig["symbol"], direction, dry_run)
    if ok:
        submits.append(now)
        open_calls[pair] = {"ts": now, "direction": direction, "asset_class": asset_class}
    last_submit = max(last_submit, now)

    st["offset"] = len(lines)
    st["submits"], st["open"] = submits, open_calls
    save_state(st)
    return st

def main():
    global WALLET_NAME, WALLET_HOTKEY, TRADES_FILE, REPO_DIR, VENV_PY
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--interval", type=int, default=POLL_SEC)
    ap.add_argument("--wallet-name", default=WALLET_NAME,
                    help="btcli wallet.name (default: mywallet)")
    ap.add_argument("--wallet-hotkey", default=WALLET_HOTKEY,
                    help="btcli hotkey име (default: miner)")
    ap.add_argument("--trades", default=TRADES_FILE,
                    help="патека до trades.txt од signal_logger")
    ap.add_argument("--repo", default=REPO_DIR,
                    help="патека до клонираното InfiniteQuant-Subnet")
    ap.add_argument("--python", default=VENV_PY,
                    help="патека до python3.10 во venv")
    args = ap.parse_args()

    WALLET_NAME, WALLET_HOTKEY = args.wallet_name, args.wallet_hotkey
    TRADES_FILE = os.path.expanduser(args.trades)
    REPO_DIR = os.path.expanduser(args.repo)
    VENV_PY = os.path.expanduser(args.python)

    st = load_state()
    log(f"bridge стартува: wallet={WALLET_NAME}/{WALLET_HOTKEY} trades={TRADES_FILE} "
        f"repo={REPO_DIR} {'DRY-RUN' if args.dry_run else 'LIVE'}")
    while True:
        st = process(st, args.dry_run)
        if args.once:
            break
        time.sleep(args.interval)

if __name__ == "__main__":
    main()
