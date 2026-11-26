# ============================================================
# CRYPTOBOTAI — BOT FREE v2.0
# Estrategia: cruce de EMA 8/55 + filtro de tendencia EMA 100 (velas 30m)
# Largo si EMA8 cruza sobre EMA55 y el precio está sobre EMA100;
# corto al revés. Take profit 8% / Stop loss 3% (sobre el precio).
#
# BACKTEST BTCUSDT, 12 meses (20-11-2025 a 20-11-2026), sin costos, sin apalancar:
#   +101,2% | 37 operaciones | win rate 45,9% | pérdida máxima -11,5%
# ADVERTENCIA: es un resultado histórico, elegido entre unas 400.000
# combinaciones probadas con esos mismos datos. No garantiza resultados
# futuros; con comisiones, slippage y funding reales sería menor.
#
# INSTALACION (una sola vez)
#   1. Instala Python 3.11+ desde python.org
#   2. En la terminal (cmd):   py -m pip install requests pandas ta
#
# USO
#   Modo PAPER (simulado, sin dinero ni API keys) — recomendado para empezar:
#       py free_bot.py
#   Modo TESTNET (dinero ficticio; keys de testnet.binancefuture.com):
#       set MODO=TESTNET
#       set API_KEY=tu_key
#       set API_SECRET=tu_secret
#       py free_bot.py
#   Modo REAL (dinero real, bajo tu responsabilidad):
#       set MODO=REAL
#       set CONFIRMO_REAL=SI
#       (y tus API keys reales, sin permiso de retiro)
#   En Mac/Linux usa `export` en vez de `set` y `python3` en vez de `py`.
#
# SEGURIDAD
#   - Nunca pegues ni compartas tus API keys. Crea la key SOLO con permiso de
#     Futures (nunca retiros) y restringe la IP si puedes.
#   - Cuenta de Binance Futures en One-way Mode. El bot usa margen aislado.
#   - Los TP/SL se colocan con las órdenes "algo" de Binance (obligatorias
#     desde dic-2025 para STOP_MARKET/TAKE_PROFIT_MARKET). Si no se puede
#     colocar el Stop Loss, el bot cierra la posición y se detiene.
#   - Opera al cierre de cada vela (no con la vela en curso), largos y
#     cortos, una posición a la vez.
# ============================================================

import os, sys, time, csv, json, hmac, hashlib, math
from datetime import datetime
from urllib.parse import urlencode
import requests
import pandas as pd
import ta

# ─────────────────────────────────────────────────────────────
#  CONFIGURACION DEL USUARIO
# ─────────────────────────────────────────────────────────────
# MODO:  PAPER   = simulado, sin dinero y sin API keys (recomendado para empezar)
#        TESTNET = dinero ficticio en testnet.binancefuture.com (requiere keys de testnet)
#        REAL    = dinero real (requiere keys reales y CONFIRMO_REAL=SI)
MODO        = os.environ.get("MODO", "PAPER").upper()
API_KEY     = os.environ.get("API_KEY", "PEGA_TU_API_KEY_AQUI")
API_SECRET  = os.environ.get("API_SECRET", "PEGA_TU_API_SECRET_AQUI")

CAPITAL_PCT   = 0.20     # % del balance que se usa como margen en cada operación
LEVERAGE      = 5        # apalancamiento. EXPOSICION = CAPITAL_PCT x LEVERAGE
PAPER_CAPITAL = float(os.environ.get("PAPER_CAPITAL", "10000"))   # solo modo PAPER
# EXPOSICION 1.0 (20% x 5x) reproduce el backtest. Menos exposición = menos
# ganancia y menos pérdida; más exposición, al revés (y riesgo de liquidación).

# ─────────────────────────────────────────────────────────────
#  ESTRATEGIA (no editar si quieres reproducir el backtest)
# ─────────────────────────────────────────────────────────────
BOT_ID       = "free"
NOMBRE       = "BOT FREE v2.0"
DESCRIPCION  = "Cruce EMA 8/55 + filtro EMA 100 | 30m | TP 8% / SL 3%"
INTERVAL     = "30m"
EMA_RAPIDA   = 8
EMA_LENTA    = 55
EMA_FILTRO   = 100
TAKE_PROFIT  = 0.08
STOP_LOSS    = 0.03

SYMBOL    = "BTCUSDT"
EXPOSICION = CAPITAL_PCT * LEVERAGE
PERIODO_MS = {"15m": 900_000, "30m": 1_800_000, "1h": 3_600_000}[INTERVAL]
DATA_URL   = "https://fapi.binance.com"                      # datos de mercado (públicos)
TRADE_URL  = ("https://testnet.binancefuture.com" if MODO == "TESTNET"
              else "https://fapi.binance.com")
LOG_FILE    = f"track_record_{BOT_ID}_{MODO.lower()}.csv"
ESTADO_FILE = f"estado_{BOT_ID}_{MODO.lower()}.json"
STEP, TICK, MIN_NOTIONAL = 0.001, 0.1, 100.0                 # se actualizan al conectar
OFFSET = 0                                                   # desfase reloj local vs Binance (ms)


# ═════════════════════════════════════════════════════════════
#  INDICADORES Y SEÑAL
# ═════════════════════════════════════════════════════════════
def indicadores(df):
    df["ema_r"] = ta.trend.ema_indicator(df["close"], window=EMA_RAPIDA)
    df["ema_l"] = ta.trend.ema_indicator(df["close"], window=EMA_LENTA)
    df["ema_f"] = ta.trend.ema_indicator(df["close"], window=EMA_FILTRO)
    return df


def senal(df, i=None):
    """Evalúa la vela cerrada i (por defecto la última). Devuelve 'LONG', 'SHORT' o None."""
    i = len(df) - 1 if i is None else i
    if i < 1:
        return None
    a, b = df.iloc[i - 1], df.iloc[i]
    if pd.isna([a.ema_r, a.ema_l, b.ema_r, b.ema_l, b.ema_f]).any():
        return None
    cruce_arriba = a.ema_r < a.ema_l and b.ema_r > b.ema_l
    cruce_abajo = a.ema_r > a.ema_l and b.ema_r < b.ema_l
    if cruce_arriba and b.close > b.ema_f:
        return "LONG"
    if cruce_abajo and b.close < b.ema_f:
        return "SHORT"
    return None


def resumen(df):
    b = df.iloc[-1]
    return (f"P {b.close:,.0f} | EMA{EMA_RAPIDA} {b.ema_r:,.0f} EMA{EMA_LENTA} {b.ema_l:,.0f} "
            f"EMA{EMA_FILTRO} {b.ema_f:,.0f}")


# ═════════════════════════════════════════════════════════════
#  CONEXION CON BINANCE (sin librerías externas de Binance)
# ═════════════════════════════════════════════════════════════
def firmar(query, secret):
    return hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()


def api(metodo, ruta, params=None, firmado=False, base=None):
    params = dict(params or {})
    if firmado:
        params["timestamp"] = int(time.time() * 1000) + OFFSET
        params["recvWindow"] = 10000
    q = urlencode(params)
    if firmado:
        q += "&signature=" + firmar(q, API_SECRET)
    r = requests.request(metodo, (base or TRADE_URL) + ruta + "?" + q,
                         headers={"X-MBX-APIKEY": API_KEY}, timeout=15)
    try:
        d = r.json()
    except ValueError:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
    if isinstance(d, dict) and isinstance(d.get("code"), int) and d["code"] < 0:
        raise RuntimeError(f"Binance {d['code']}: {d.get('msg')}")
    return d


def fmt(x):
    return f"{x:.8f}".rstrip("0").rstrip(".")


def a_paso(x, paso):
    return round(math.floor(x / paso + 1e-9) * paso, 8)


def a_tick(x):
    return round(round(x / TICK) * TICK, 8)


def velas():
    """Últimas 1000 velas CERRADAS (la vela en curso se descarta) con indicadores."""
    d = api("GET", "/fapi/v1/klines",
            {"symbol": SYMBOL, "interval": INTERVAL, "limit": 1000}, base=DATA_URL)
    df = pd.DataFrame(d, columns=["open_time", "open", "high", "low", "close", "volume",
                                  "close_time", "qav", "nt", "tbb", "tbq", "ig"])
    for c in ["open", "high", "low", "close"]:
        df[c] = pd.to_numeric(df[c])
    df["open_time"] = df["open_time"].astype("int64")
    df["close_time"] = df["close_time"].astype("int64")
    df = df[df["close_time"] < int(time.time() * 1000) + OFFSET].reset_index(drop=True)
    return indicadores(df)


def balance():
    if MODO == "PAPER":
        return ESTADO["paper_balance"]
    err = None
    for ruta in ("/fapi/v3/balance", "/fapi/v2/balance"):
        try:
            for b in api("GET", ruta, firmado=True):
                if b["asset"] == "USDT":
                    return float(b.get("balance") or b.get("crossWalletBalance"))
        except Exception as e:
            err = e
    raise RuntimeError(f"No pude leer el balance: {err}")


def posicion_real():
    """Posición abierta en Binance: (lado, precio_entrada, cantidad) o None."""
    err, datos = None, None
    for ruta in ("/fapi/v3/positionRisk", "/fapi/v2/positionRisk"):
        try:
            datos = api("GET", ruta, {"symbol": SYMBOL}, firmado=True)
            break
        except Exception as e:
            err = e
    if datos is None:
        raise RuntimeError(f"No pude leer la posición: {err}")
    for p in datos:
        amt = float(p["positionAmt"])
        if amt != 0:
            return ("LONG" if amt > 0 else "SHORT"), float(p["entryPrice"]), abs(amt)
    return None


def cancelar_ordenes_pendientes():
    """Cancela TP/SL pendientes (órdenes algo y normales). Evita órdenes huérfanas."""
    if MODO == "PAPER":
        return
    for metodo, ruta in (("DELETE", "/fapi/v1/algoOpenOrders"),
                         ("DELETE", "/fapi/v1/allOpenOrders")):
        try:
            api(metodo, ruta, {"symbol": SYMBOL}, firmado=True)
        except Exception as e:
            print(f"  (aviso al cancelar órdenes pendientes {ruta}: {e})")


def orden_algo(tipo, lado_cierre, trigger):
    return api("POST", "/fapi/v1/algoOrder",
               {"algoType": "CONDITIONAL", "symbol": SYMBOL, "side": lado_cierre,
                "type": tipo, "triggerPrice": fmt(trigger), "closePosition": "true"},
               firmado=True)


def cerrar_a_mercado(pos):
    lado_cierre = "SELL" if pos["lado"] == "LONG" else "BUY"
    api("POST", "/fapi/v1/order",
        {"symbol": SYMBOL, "side": lado_cierre, "type": "MARKET",
         "quantity": fmt(pos["qty"]), "reduceOnly": "true"}, firmado=True)


# ═════════════════════════════════════════════════════════════
#  ESTADO, REGISTRO
# ═════════════════════════════════════════════════════════════
ESTADO = {"paper_balance": PAPER_CAPITAL, "pos": None}


def guardar_estado(pos):
    ESTADO["pos"] = pos
    with open(ESTADO_FILE, "w", encoding="utf-8") as f:
        json.dump(ESTADO, f)


def cargar_estado():
    if os.path.isfile(ESTADO_FILE):
        with open(ESTADO_FILE, encoding="utf-8") as f:
            ESTADO.update(json.load(f))


def log(accion, lado, precio, qty, pnl_precio=None, pnl_cuenta=None, pnl_usd=None,
        motivo="", bal=None):
    nuevo = not os.path.isfile(LOG_FILE)
    with open(LOG_FILE, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if nuevo:
            w.writerow(["Fecha", "Hora", "Modo", "Accion", "Lado", "Precio", "Cantidad",
                        "PnL_precio_%", "PnL_cuenta_%", "PnL_USD", "Motivo", "Balance"])
        ahora = datetime.now()
        w.writerow([ahora.strftime("%Y-%m-%d"), ahora.strftime("%H:%M:%S"), MODO, accion,
                    lado, precio, qty,
                    "" if pnl_precio is None else f"{pnl_precio:.2f}",
                    "" if pnl_cuenta is None else f"{pnl_cuenta:.2f}",
                    "" if pnl_usd is None else f"{pnl_usd:.2f}",
                    motivo, "" if bal is None else f"{bal:.2f}"])


def hora():
    return datetime.now().strftime("%H:%M:%S")


# ═════════════════════════════════════════════════════════════
#  OPERACIONES
# ═════════════════════════════════════════════════════════════
def niveles(lado, px):
    s = 1 if lado == "LONG" else -1
    return a_tick(px * (1 + s * TAKE_PROFIT)), a_tick(px * (1 - s * STOP_LOSS))


def proteger(pos):
    """Coloca SL y TP en Binance (órdenes algo, closePosition). Sin SL no se opera."""
    lado_cierre = "SELL" if pos["lado"] == "LONG" else "BUY"
    try:
        orden_algo("STOP_MARKET", lado_cierre, pos["sl"])
        print(f"  ✓ Stop Loss en {pos['sl']:,.1f}")
    except Exception as e:
        print(f"  ✗ No pude colocar el Stop Loss: {e}")
        print("    Cierro la posición para no quedar sin protección.")
        cerrar_a_mercado(pos)
        cancelar_ordenes_pendientes()
        raise SystemExit("Bot detenido. Revisa que la API Key tenga permiso de Futures, "
                         "que la cuenta esté en modo One-way y vuelve a intentar.")
    try:
        orden_algo("TAKE_PROFIT_MARKET", lado_cierre, pos["tp"])
        print(f"  ✓ Take Profit en {pos['tp']:,.1f}")
    except Exception as e:
        print(f"  ⚠ No pude colocar el Take Profit ({e}). El bot lo vigilará por software.")
        pos["tp_software"] = True


def abrir(lado, px_cierre, t_ms):
    bal = balance()
    qty = a_paso(bal * CAPITAL_PCT * LEVERAGE / px_cierre, STEP)
    if qty * px_cierre < MIN_NOTIONAL:
        print(f"  ⚠ Señal {lado} ignorada: la operación ({qty * px_cierre:,.0f} USDT) "
              f"es menor al mínimo de Binance ({MIN_NOTIONAL:,.0f} USDT). Sube CAPITAL_PCT o el balance.")
        return None
    if MODO == "PAPER":
        entrada = px_cierre
    else:
        o = api("POST", "/fapi/v1/order",
                {"symbol": SYMBOL, "side": "BUY" if lado == "LONG" else "SELL",
                 "type": "MARKET", "quantity": fmt(qty), "newOrderRespType": "RESULT"},
                firmado=True)
        entrada = float(o.get("avgPrice") or 0) or px_cierre
    tp, sl = niveles(lado, entrada)
    pos = dict(lado=lado, entrada=entrada, qty=qty, tp=tp, sl=sl, t_ms=t_ms,
               bal_ini=bal, tp_software=False)
    print(f"  ▶ ABRIR {lado} @ {entrada:,.1f} | cantidad {qty} | TP {tp:,.1f} | SL {sl:,.1f}")
    if MODO != "PAPER":
        proteger(pos)
    guardar_estado(pos)
    log("ABRIR", lado, entrada, qty, motivo=f"{NOMBRE} | TP {tp} SL {sl}", bal=bal)
    return pos


def buscar_toque(pos):
    """Revisa velas de 1 minuto desde la entrada: ¿se tocó el TP o el SL?
    Si ambos en la misma vela, cuenta el SL (igual que el backtest)."""
    s = 1 if pos["lado"] == "LONG" else -1
    inicio = pos["t_ms"]
    while True:
        d = api("GET", "/fapi/v1/klines",
                {"symbol": SYMBOL, "interval": "1m", "startTime": int(inicio), "limit": 1500},
                base=DATA_URL)
        for k in d:
            hi, lo = float(k[2]), float(k[3])
            tp_ok = hi >= pos["tp"] if s == 1 else lo <= pos["tp"]
            sl_ok = lo <= pos["sl"] if s == 1 else hi >= pos["sl"]
            if sl_ok:
                return "SL", pos["sl"]
            if tp_ok:
                return "TP", pos["tp"]
        if len(d) < 1500:
            return None
        inicio = d[-1][0] + 60_000


def cerrar(pos, motivo, nivel):
    cancelar_ordenes_pendientes()
    if nivel is None:
        nivel = float(api("GET", "/fapi/v1/ticker/price", {"symbol": SYMBOL},
                          base=DATA_URL)["price"])
    s = 1 if pos["lado"] == "LONG" else -1
    pnl_precio = s * (nivel - pos["entrada"]) / pos["entrada"] * 100
    if MODO == "PAPER":
        pnl_usd = pos["bal_ini"] * EXPOSICION * pnl_precio / 100
        ESTADO["paper_balance"] = pos["bal_ini"] + pnl_usd
        bal_fin = ESTADO["paper_balance"]
    else:
        time.sleep(2)
        bal_fin = balance()
        pnl_usd = bal_fin - pos["bal_ini"]           # real, incluye comisiones
    pnl_cuenta = pnl_usd / pos["bal_ini"] * 100
    print(f"  ■ CERRAR {pos['lado']} por {motivo} @ {nivel:,.1f} | precio {pnl_precio:+.2f}% | "
          f"cuenta {pnl_cuenta:+.2f}% ({pnl_usd:+,.2f} USDT) | balance {bal_fin:,.2f}")
    log("CERRAR", pos["lado"], nivel, pos["qty"], pnl_precio, pnl_cuenta, pnl_usd, motivo, bal_fin)
    guardar_estado(None)
    return None


def vigilar(pos):
    if MODO == "PAPER":
        t = buscar_toque(pos)
        return cerrar(pos, t[0], t[1]) if t else pos
    if posicion_real() is None:                      # Binance la cerró (TP/SL) o se cerró a mano
        t = buscar_toque(pos)
        return cerrar(pos, *(t if t else ("MANUAL/OTRO", None)))
    if pos.get("tp_software"):
        t = buscar_toque(pos)
        if t and t[0] == "TP":
            cerrar_a_mercado(pos)
            return cerrar(pos, "TP (software)", pos["tp"])
    return pos


def recuperar(pos_estado):
    """Al reiniciar: retoma la posición abierta (PAPER: del archivo; otros: de Binance)."""
    if MODO == "PAPER":
        if pos_estado:
            print(f"  ⚠ Retomo posición simulada {pos_estado['lado']} @ {pos_estado['entrada']:,.1f}")
        return pos_estado
    real = posicion_real()
    if not real:
        cancelar_ordenes_pendientes()
        return None
    lado, entrada, qty = real
    tp, sl = niveles(lado, entrada)
    pos = dict(lado=lado, entrada=entrada, qty=qty, tp=tp, sl=sl,
               t_ms=int(time.time() * 1000) + OFFSET, bal_ini=balance(), tp_software=False)
    print(f"  ⚠ Posición {lado} abierta en Binance @ {entrada:,.1f}: la retomo y recoloco TP/SL")
    cancelar_ordenes_pendientes()
    proteger(pos)
    guardar_estado(pos)
    return pos


def conectar():
    global OFFSET, STEP, TICK, MIN_NOTIONAL
    OFFSET = api("GET", "/fapi/v1/time", base=DATA_URL)["serverTime"] - int(time.time() * 1000)
    try:
        info = api("GET", "/fapi/v1/exchangeInfo", base=DATA_URL)
        sim = next(s for s in info["symbols"] if s["symbol"] == SYMBOL)
        for f in sim["filters"]:
            if f["filterType"] == "LOT_SIZE":
                STEP = float(f["stepSize"])
            elif f["filterType"] == "PRICE_FILTER":
                TICK = float(f["tickSize"])
            elif f["filterType"] == "MIN_NOTIONAL":
                MIN_NOTIONAL = float(f.get("notional", MIN_NOTIONAL))
    except Exception as e:
        print(f"  (uso filtros por defecto de {SYMBOL}: {e})")
    if MODO == "PAPER":
        return
    if api("GET", "/fapi/v1/positionSide/dual", firmado=True).get("dualSidePosition"):
        raise SystemExit("Tu cuenta está en Hedge Mode. Cámbiala a One-way Mode en Binance Futures.")
    try:
        api("POST", "/fapi/v1/marginType", {"symbol": SYMBOL, "marginType": "ISOLATED"}, firmado=True)
    except Exception as e:
        if "-4046" not in str(e):
            print(f"  (aviso margen aislado: {e})")
    api("POST", "/fapi/v1/leverage", {"symbol": SYMBOL, "leverage": LEVERAGE}, firmado=True)


def validar():
    if MODO not in ("PAPER", "TESTNET", "REAL"):
        raise SystemExit("MODO debe ser PAPER, TESTNET o REAL.")
    if MODO != "PAPER" and API_KEY.startswith("PEGA_TU"):
        raise SystemExit("Faltan tus API Keys (variables API_KEY y API_SECRET).")
    if MODO == "REAL" and os.environ.get("CONFIRMO_REAL", "").upper() != "SI":
        raise SystemExit("MODO REAL usa dinero real. Si estás seguro, define CONFIRMO_REAL=SI.")


def banner():
    print("=" * 66)
    print(f"  CRYPTOBOTAI — {NOMBRE}")
    print(f"  {DESCRIPCION}")
    print(f"  Modo: {MODO} | {SYMBOL} {INTERVAL} | TP {TAKE_PROFIT*100:g}% / SL {STOP_LOSS*100:g}%")
    print(f"  Margen {CAPITAL_PCT*100:g}% x {LEVERAGE}x = exposición {EXPOSICION:g}"
          f"{' (igual al backtest)' if abs(EXPOSICION - 1) < 1e-9 else ' (el backtest usó 1.0)'}")
    print("  Backtest = resultado histórico, sin costos; no garantiza resultados futuros.")
    print(f"  Registro: {LOG_FILE}")
    print("=" * 66)


# ═════════════════════════════════════════════════════════════
#  LOOP PRINCIPAL
# ═════════════════════════════════════════════════════════════
def main():
    validar()
    banner()
    conectar()
    cargar_estado()
    pos = recuperar(ESTADO.get("pos"))
    if MODO == "PAPER":
        print(f"  Balance simulado: {ESTADO['paper_balance']:,.2f} USDT")
    ahora = int(time.time() * 1000) + OFFSET
    periodo = ahora // PERIODO_MS
    # al iniciar no se opera la vela que ya cerró hace rato: se espera al próximo cierre
    procesado = periodo if ahora - periodo * PERIODO_MS > 60_000 else None
    print(f"\n[{hora()}] Esperando el próximo cierre de vela {INTERVAL}...\n")
    while True:
        try:
            ahora = int(time.time() * 1000) + OFFSET
            periodo = ahora // PERIODO_MS
            if pos:
                pos = vigilar(pos)
            if periodo != procesado and ahora - periodo * PERIODO_MS >= 3000:
                df = velas()
                if int(df["open_time"].iloc[-1]) == (periodo - 1) * PERIODO_MS:
                    procesado = periodo
                    lado = senal(df)
                    print(f"[{hora()}] Vela cerrada | {resumen(df)} | señal: {lado or '—'}"
                          f"{' | posición abierta: ' + pos['lado'] if pos else ''}")
                    if lado and not pos:
                        pos = abrir(lado, float(df["close"].iloc[-1]), periodo * PERIODO_MS)
                elif ahora - periodo * PERIODO_MS > 120_000:
                    procesado = periodo
                    print(f"[{hora()}] La vela no estuvo disponible a tiempo; se omite este ciclo.")
            time.sleep(20)
        except KeyboardInterrupt:
            print("\nBot detenido por el usuario."
                  f"{' ¡Ojo: hay una posición abierta con TP/SL en Binance!' if pos and MODO != 'PAPER' else ''}")
            break
        except Exception as e:
            print(f"[{hora()}] Error: {e} — reintento en 30s")
            time.sleep(30)


if __name__ == "__main__":
    main()
