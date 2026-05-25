# -*- coding: utf-8 -*-
"""
Silver DCA Trading Bot for OKX  v5
- FIXED: layer basina ~1 USD degerinde alim (qty = round(1.0 / (price * ct_val)))
- FIXED: TP seviyesi her alimda acikca loglanir
- Kar dagilimi: %10 spot, %45 order buyutur, %45 margin arttirir
"""

import os, sys, time, hmac, hashlib, base64, json, math, logging
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import List, Optional
import requests

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("silver_bot.log", encoding="utf-8"),
    ],
)
log = logging.getLogger("SilverBot")

# ── Config ────────────────────────────────────────────────────────────────────
BASE_URL         = "https://www.okx.com"
INST_ID          = "XAG-USDT-SWAP"
TARGET_USDT_PER_LAYER = 1.0     # her katmanda ~1 USD degerinde gummus al
ENTRY_DROP_CENT  = 0.01         # her 1 cent dususte 1 alim
MAX_LAYERS       = 10           # max 10 katman
TP_PERCENT       = 0.003        # ortalama + %0.3
LOOP_INTERVAL    = 3
SANDBOX          = False

PROFIT_TO_SPOT   = 0.10
PROFIT_TO_ORDER  = 0.45
PROFIT_TO_MARGIN = 0.45

API_KEY    = os.getenv("OKX_API_KEY",    "YOUR_API_KEY")
SECRET_KEY = os.getenv("OKX_SECRET_KEY", "YOUR_SECRET_KEY")
PASSPHRASE = os.getenv("OKX_PASSPHRASE", "YOUR_PASSPHRASE")

@dataclass
class Layer:
    price:    float
    qty:      int        # kontrat adedi
    order_id: str

@dataclass
class BotState:
    layers:           List[Layer] = field(default_factory=list)
    avg_price:        float = 0.0
    total_qty:        int   = 0
    tp_order_id:      Optional[str] = None
    tp_price:         float = 0.0
    last_buy_price:   Optional[float] = None
    target_per_layer: float = TARGET_USDT_PER_LAYER
    extra_margin:     float = 0.0
    total_saved_spot: float = 0.0
    cycle:            int   = 0
    buying_locked:    bool  = False
    running:          bool  = True

state = BotState()

# ── OKX helpers ───────────────────────────────────────────────────────────────
def _sign(ts, method, path, body=""):
    msg = ts + method.upper() + path + body
    mac = hmac.new(SECRET_KEY.encode(), msg.encode(), hashlib.sha256)
    return base64.b64encode(mac.digest()).decode()

def _hdr(method, path, body=""):
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    h = {
        "OK-ACCESS-KEY":        API_KEY,
        "OK-ACCESS-SIGN":       _sign(ts, method, path, body),
        "OK-ACCESS-TIMESTAMP":  ts,
        "OK-ACCESS-PASSPHRASE": PASSPHRASE,
        "Content-Type":         "application/json",
    }
    if SANDBOX:
        h["x-simulated-trading"] = "1"
    return h

def _get(path, params=None):
    qs = ("?" + "&".join(f"{k}={v}" for k, v in params.items())) if params else ""
    r = requests.get(BASE_URL + path + qs, headers=_hdr("GET", path + qs), timeout=10)
    return r.json()

def _post(path, body):
    b = json.dumps(body)
    r = requests.post(BASE_URL + path, headers=_hdr("POST", path, b), data=b, timeout=10)
    return r.json()

def get_mark_price():
    d = _get("/api/v5/public/mark-price", {"instType": "SWAP", "instId": INST_ID})
    return float(d["data"][0]["markPx"])

def get_instrument():
    d = _get("/api/v5/public/instruments", {"instType": "SWAP", "instId": INST_ID})
    info   = d["data"][0]
    ct_val = float(info["ctVal"])   # XAG per contract  e.g. 0.01
    min_sz = float(info["minSz"])   # minimum contracts e.g. 1
    lot_sz = float(info["lotSz"])   # lot step          e.g. 1
    log.info(f"Instrument: ctVal={ct_val} XAG | minSz={min_sz} | lotSz={lot_sz}")
    return ct_val, min_sz, lot_sz

def set_leverage_isolated():
    res = _post("/api/v5/account/set-leverage", {
        "instId":  INST_ID,
        "lever":   "1",            # kaldiracsiz, saf deger esasli
        "mgnMode": "isolated"
    })
    code = res.get("code")
    if code == "0":
        log.info("Leverage set: 1x isolated OK")
    else:
        log.warning(f"Leverage warning: {res}")

def add_margin(amount_usdt):
    res = _post("/api/v5/account/position/margin-balance", {
        "instId":  INST_ID,
        "posSide": "net",
        "type":    "add",
        "amt":     str(round(amount_usdt, 4))
    })
    if res.get("code") == "0":
        log.info(f"[MARGIN+] +{amount_usdt:.4f} USDT")
    else:
        log.warning(f"Add margin failed: {res}")

def transfer_to_spot(amount_usdt):
    res = _post("/api/v5/asset/transfer", {
        "ccy":  "USDT",
        "amt":  str(round(amount_usdt, 4)),
        "from": "18",
        "to":   "6",
    })
    if res.get("code") == "0":
        log.info(f"[SPOT<-] +{amount_usdt:.4f} USDT to spot")
    else:
        log.warning(f"Spot transfer failed: {res}")

# ── Qty hesabi: ~1 USD degerinde kac kontrat? ─────────────────────────────────
def calc_qty(price, ct_val, min_sz, lot_sz, target_usd):
    """
    1 kontrat = ct_val XAG = ct_val * price USDT
    Hedef: target_usd USDT degerinde kontrat al
    qty = target_usd / (ct_val * price)   -> asagiya yuvarla, lot_sz'e snap
    """
    one_ct_usd = ct_val * price                  # 1 kontrat kac USD
    raw_qty    = target_usd / one_ct_usd         # kac kontrat lazim
    steps      = math.floor(raw_qty / lot_sz)    # lot adimina snap
    qty        = int(steps * lot_sz)
    if qty < min_sz:
        qty = int(min_sz)
    log.info(f"Qty calc: 1ct={one_ct_usd:.4f} USD | raw={raw_qty:.2f} | final={qty} ct (~{qty*one_ct_usd:.4f} USD)")
    return qty

def place_market_buy(ct_val, min_sz, lot_sz, price):
    qty = calc_qty(price, ct_val, min_sz, lot_sz, state.target_per_layer)
    if qty < 1:
        log.warning("qty < 1, skipping")
        return None
    body = {
        "instId":  INST_ID,
        "tdMode":  "isolated",
        "side":    "buy",
        "ordType": "market",
        "sz":      str(qty),
    }
    res = _post("/api/v5/trade/order", body)
    if res.get("code") != "0":
        log.error(f"Buy error: {res}")
        return None
    oid = res["data"][0]["ordId"]
    value_usd = qty * ct_val * price
    log.info(f"BUY {qty} ct @ ~{price:.4f} = ~{value_usd:.4f} USD | id={oid}")
    return Layer(price=price, qty=qty, order_id=oid)

def cancel_order(oid):
    _post("/api/v5/trade/cancel-order", {"instId": INST_ID, "ordId": oid})
    log.info(f"Order cancelled: {oid}")

def place_tp_order(avg, total_qty):
    tp = round(avg * (1 + TP_PERCENT), 4)
    body = {
        "instId":  INST_ID,
        "tdMode":  "isolated",
        "side":    "sell",
        "ordType": "limit",
        "px":      str(tp),
        "sz":      str(int(total_qty)),
    }
    res = _post("/api/v5/trade/order", body)
    if res.get("code") != "0":
        log.error(f"TP order error: {res}")
        return None, 0
    oid = res["data"][0]["ordId"]
    log.info(f"TP ORDER SET: {int(total_qty)} ct @ {tp:.4f} USDT | id={oid}")
    log.info(f"  Avg entry : {avg:.4f}")
    log.info(f"  TP target : {tp:.4f}  (+{TP_PERCENT*100:.1f}%)")
    log.info(f"  Need price to rise: +{tp-avg:.4f} USDT")
    return oid, tp

def check_filled(oid):
    res = _get("/api/v5/trade/order", {"instId": INST_ID, "ordId": oid})
    return res["data"][0].get("state", "") == "filled"

def recalc():
    if not state.layers:
        state.avg_price = 0.0
        state.total_qty = 0
        return
    cost = sum(l.price * l.qty for l in state.layers)
    qty  = sum(l.qty for l in state.layers)
    state.avg_price = cost / qty
    state.total_qty = qty
    log.info(f"Avg={state.avg_price:.4f} | TotalQty={qty} ct | Layers={len(state.layers)}/{MAX_LAYERS}")

def refresh_tp():
    if state.tp_order_id:
        cancel_order(state.tp_order_id)
        state.tp_order_id = None
        state.tp_price    = 0.0
    if state.layers:
        oid, tp = place_tp_order(state.avg_price, state.total_qty)
        state.tp_order_id = oid
        state.tp_price    = tp

def calc_liq(ct_val):
    if not state.layers:
        return 0.0
    total_mgn = state.target_per_layer * len(state.layers) + state.extra_margin
    notional  = state.avg_price * state.total_qty * ct_val
    maint     = 0.005 * notional
    base_qty  = state.total_qty * ct_val
    return max(state.avg_price - (total_mgn - maint) / base_qty, 0.0)

def handle_tp_fill(ct_val):
    state.cycle += 1
    gross   = (state.tp_price - state.avg_price) * state.total_qty * ct_val
    to_spot = gross * PROFIT_TO_SPOT
    to_ord  = gross * PROFIT_TO_ORDER
    to_mgn  = gross * PROFIT_TO_MARGIN

    log.info(f"=== TP FILLED === cycle={state.cycle} profit=+{gross:.6f} USDT")
    log.info(f"  -> SPOT:    +{to_spot:.6f} USDT  (10%)")
    log.info(f"  -> ORDER+:  +{to_ord:.6f}  USDT  (45%) => target/layer now {state.target_per_layer+to_ord/MAX_LAYERS:.6f}")
    log.info(f"  -> MARGIN+: +{to_mgn:.6f}  USDT  (45%)")

    transfer_to_spot(to_spot)
    state.total_saved_spot  += to_spot
    state.target_per_layer  += to_ord / MAX_LAYERS
    state.extra_margin      += to_mgn

    state.layers.clear()
    state.avg_price      = 0.0
    state.total_qty      = 0
    state.tp_order_id    = None
    state.tp_price       = 0.0
    state.last_buy_price = None
    state.buying_locked  = False

# ── Main loop ─────────────────────────────────────────────────────────────────
def run():
    log.info("=== Silver DCA Bot v5 starting ===")
    set_leverage_isolated()
    ct_val, min_sz, lot_sz = get_instrument()

    mark = get_mark_price()
    est_qty = calc_qty(mark, ct_val, min_sz, lot_sz, TARGET_USDT_PER_LAYER)
    log.info(f"Current mark: {mark:.4f} | Est qty per layer: {est_qty} ct (~{est_qty*ct_val*mark:.4f} USD)")
    log.info(f"Max layers: {MAX_LAYERS} | Max exposure: ~{MAX_LAYERS * TARGET_USDT_PER_LAYER:.1f} USD")

    while state.running:
        try:
            mark = get_mark_price()
            log.info(f"Mark={mark:.4f} | Layers={len(state.layers)}/{MAX_LAYERS} | TP={state.tp_price:.4f if state.tp_price else 0}")

            # ── TP fill check ────────────────────────────────────────────────
            if state.tp_order_id and check_filled(state.tp_order_id):
                handle_tp_fill(ct_val)
                if state.extra_margin > 0.5:
                    add_margin(state.extra_margin)
                    state.extra_margin = 0.0
                time.sleep(LOOP_INTERVAL)
                continue

            # ── DCA buy ──────────────────────────────────────────────────────
            should_buy = False
            if state.last_buy_price is None:
                should_buy = True
            elif mark <= state.last_buy_price - ENTRY_DROP_CENT:
                should_buy = True

            if should_buy and len(state.layers) < MAX_LAYERS and not state.buying_locked:
                state.buying_locked = True
                layer = place_market_buy(ct_val, min_sz, lot_sz, mark)
                if layer:
                    state.layers.append(layer)
                    state.last_buy_price = round(mark, 2)
                    recalc()
                    refresh_tp()
                    liq = calc_liq(ct_val)
                    log.info(f"Liq~{liq:.4f} | Safety distance={mark-liq:.4f} USDT")
                state.buying_locked = False

        except KeyboardInterrupt:
            log.info("Stopped.")
            state.running = False
        except Exception as e:
            log.error(f"Error: {e}", exc_info=True)

        time.sleep(LOOP_INTERVAL)

if __name__ == "__main__":
    run()
