"""MSTR 做單提醒（免費版）：BTC 出訊號，下個美股開市做 MSTR。只做多，正股或差價合約都用到。
每小時檢查一次，推送去 iPhone 嘅 ntfy app，並記錄模擬單。唔會落單，亦唔需要任何戶口密碼。

入場：BTC 日線（UTC）收市升穿之前 20 日高 -> 下個美股開市買 MSTR
止蝕：入場價 - 2 x MSTR 20 日平均波幅
1R  ：賣三分一，止蝕移去入場價
離場：BTC 日線收市跌穿之前 10 日低 -> 下個美股開市全部走
"""
import datetime as dt, html, json, os, re, time, urllib.error, urllib.request
from zoneinfo import ZoneInfo

NY, UK, UTC = ZoneInfo("America/New_York"), ZoneInfo("Europe/London"), dt.timezone.utc
RISK = 1.0           # 每張單風險，佔戶口 %
STOCK = 0.004        # 正股來回成本：兩次 0.15% 外幣兌換費 + 差價（假設）
CFD, NIGHT = 0.003, 0.0003   # 差價合約來回差價同每晚融資費（假設，實際睇 Trading 212）
HERE = os.path.dirname(os.path.abspath(__file__))
STATE, PAGE = os.path.join(HERE, "state.json"), os.path.join(HERE, "docs", "index.html")


# ---------- 價格 ----------
def get(url):
    for n in range(3):
        try:
            r = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            return json.load(urllib.request.urlopen(r, timeout=30))
        except Exception:
            if n == 2: raise
            time.sleep(5 * (n + 1))

def day(ts, tz=UTC): return dt.datetime.fromtimestamp(ts, tz).date()

def btc_bitstamp():
    d = get("https://www.bitstamp.net/api/v2/ohlc/btcusd/?step=86400&limit=1000")["data"]["ohlc"]
    return [(day(int(x["timestamp"])), float(x["high"]), float(x["low"]), float(x["close"])) for x in d]

def btc_kraken():
    d = get("https://api.kraken.com/0/public/OHLC?pair=XBTUSD&interval=1440")
    if d.get("error"): raise RuntimeError(d["error"])
    rows = next(v for k, v in d["result"].items() if k != "last")
    return [(day(int(x[0])), float(x[2]), float(x[3]), float(x[4])) for x in rows]

def fetch_btc(now):
    errs = []
    for f in (btc_bitstamp, btc_kraken):
        try:
            c = sorted(f())
            if len(c) < 200 or any((b[0] - a[0]).days != 1 for a, b in zip(c, c[1:])): raise RuntimeError("數據唔完整")
            if (now.date() - c[-1][0]).days > 1: raise RuntimeError("數據過時")
            return c
        except Exception as e: errs.append(f"{f.__name__}: {e}")
    raise SystemExit("攞唔到 BTC 價格：" + "；".join(errs))

def fetch_mstr(now):
    for host in ("query1", "query2"):
        try:
            r = get(f"https://{host}.finance.yahoo.com/v8/finance/chart/MSTR?range=2y&interval=1d")["chart"]["result"][0]; break
        except Exception as e: err = e
    else: raise SystemExit(f"攞唔到 MSTR 價格：{err}")
    q = r["indicators"]["quote"][0]; m = {}
    for t, *v in zip(r["timestamp"], q["open"], q["high"], q["low"], q["close"]):
        if all(v): m[day(t, NY)] = tuple(v)
    ny = now.astimezone(NY)
    if ny.time() < dt.time(9, 30): m.pop(ny.date(), None)       # 未開市
    b = [(d, *m[d]) for d in sorted(m)]
    if len(b) < 200 or (ny.date() - b[-1][0]).days > 5: raise SystemExit("MSTR 數據唔完整或者過時")
    return b


# ---------- 規則 ----------
def atr(b):
    tr = [b[0][2] - b[0][3]] + [max(y[2] - y[3], abs(y[2] - x[4]), abs(y[3] - x[4])) for x, y in zip(b, b[1:])]
    out, n, w = [], 0.0, 0.0
    for x in tr: n, w = n * .95 + x, w * .95 + 1; out.append(n / w)
    return out

def signals(btc, today):
    """已收市 BTC 日線 -> {日期: 'buy' / 'sell'}；訊號喺嗰日 UTC 午夜收市後生效"""
    s = {}
    for i in range(20, len(btc)):
        d, _, _, c = btc[i]
        if d >= today: break
        if c > max(x[1] for x in btc[i - 20:i]): s[d] = "buy"
        elif c < min(x[2] for x in btc[i - 10:i]): s[d] = "sell"
    return s

def replay(b, sig, start, locks=()):
    """逐個美股交易日重播。start 之前嘅訊號唔理。locks：已經即市確認到 1R 嘅日子。"""
    N = atr(b); trades, ev, pos, i = [], [], None, 0
    order = [d for d in sorted(sig) if d >= start]
    def out(d, px, why):
        nonlocal pos
        left = 2 / 3 if pos["sold"] else 1.0; g = pos["got"] + left * (px - pos["entry"]) / pos["risk"]; k = pos["entry"] / pos["risk"]
        n = (d - pos["in"]).days
        t = dict(pos, out=d, exit=px, why=why, stock=g - STOCK * k, cfd=g - (CFD + NIGHT * n) * k); trades.append(t); pos = None
        ev.append((f"out-{t['in']}", d, 5, f"全部離場：{why}", f"模擬離場價 ${px:.2f}\n正股 {t['stock']:+.1f}R｜差價合約 {t['cfd']:+.1f}R"))
    for k in range(21, len(b)):
        d, o, h, l, c = b[k]; want = None
        while i < len(order) and order[i] < d: want = sig[order[i]] if not (pos is None and sig[order[i]] == "sell") else None; i += 1
        # want = 上個交易日之後最新嘅有效訊號
        if pos:
            if want == "sell": out(d, o, "BTC 跌穿 10 日低"); continue
            if o <= pos["stop"]: out(d, o, "跳空跌穿止蝕" if not pos["sold"] else "跳空跌穿入場價"); continue
        elif want == "buy":
            r = 2 * N[k - 1]
            pos = {"in": d, "entry": o, "risk": r, "stop": o - r, "sold": False, "got": 0.0}
            ev.append((f"in-{d}", d, 5, "開市：買 MSTR", f"開市價 ${o:.2f}\n止蝕 ${o - r:.2f}（-{r / o:.1%}）\n到 ${o + r:.2f} 賣三分一\n{size(r / o)}"))
        if not pos: continue
        one = pos["entry"] + pos["risk"]; lock = str(d) in locks and not pos["sold"]
        if l <= pos["stop"] and not lock: out(d, pos["stop"], "打止蝕" if not pos["sold"] else "回到入場價"); continue
        if not pos["sold"] and (h >= one or lock):
            first = pos["stop"]; pos.update(sold=True, got=1 / 3, stop=pos["entry"])
            ev.append((f"1r-{pos['in']}", d, 5, "到 1R：賣三分一", f"目標 ${one:.2f}\n餘下嘅止蝕移去入場價 ${pos['entry']:.2f}"))
            if l <= first: out(d, pos["entry"], "回到入場價")
    left = [sig[x] for x in order[i:]]; pend = None
    for x in left:
        if x == "sell": pend = "sell" if pos else None
        elif not pos: pend = "buy"
    return trades, ev, pos, pend, N[-1]

def size(stop):
    v = 1000 * RISK / 100 / stop
    return f"每 £1,000 戶口風險 {RISK:g}%：\n・正股：買約 £{v:.0f}\n・差價合約：同樣 £{v:.0f} 倉位，保證金約 £{v / 5:.0f}，另有隔夜費"

def next_open(now):
    ny = now.astimezone(NY); op = ny.replace(hour=9, minute=30, second=0, microsecond=0)
    if ny >= op: op += dt.timedelta(days=1)
    while op.weekday() > 4: op += dt.timedelta(days=1)
    u = op.astimezone(UK); return f"{u.month}月{u.day}日 {u:%H:%M}"


# ---------- 推送 ----------
def push(pr, title, msg):
    """成功回傳 True；暫時性問題回傳 False（下個鐘再試）；設定錯就停低講明原因"""
    print(f"[{pr}] {title} | {msg}")
    topic = os.environ.get("NTFY_TOPIC", "").strip().rstrip("/").split("/")[-1]   # 貼咗成條網址都得
    if not topic: raise SystemExit("::error::NTFY_TOPIC is empty / 未填頻道名")
    if not re.fullmatch(r"[-_A-Za-z0-9]{1,64}", topic):
        raise SystemExit("::error::NTFY_TOPIC has invalid characters. Use only letters, numbers, - and _ / 頻道名只可以用英文、數字、- 同 _")
    head = {"Content-Type": "application/json"}; token = os.environ.get("NTFY_TOKEN", "").strip()
    if token: head["Authorization"] = "Bearer " + token
    body = json.dumps({"topic": topic, "title": title, "message": msg, "priority": pr}).encode(); why = ""
    for n in range(4):
        try:
            urllib.request.urlopen(urllib.request.Request("https://ntfy.sh", data=body, headers=head), timeout=30).read(); return True
        except urllib.error.HTTPError as e:
            try: why = f"HTTP {e.code} {json.loads(e.read()).get('error', '')}"
            except Exception: why = f"HTTP {e.code}"
            if e.code in (400, 401, 403, 404): raise SystemExit(f"::error::ntfy refused: {why}")
        except OSError as e: why = f"{type(e).__name__}"
        if n < 3: time.sleep(10 * (n + 1))
    print(f"::warning::ntfy not reached, will retry next hour: {why}"); return False


# ---------- 網頁 ----------
def stats(t):
    n = len(t)
    if not n: return '<p class="m">未有已完成嘅單。</p>'
    f = lambda k: (f"{sum(x[k] > 0 for x in t) / n:.0%}", f"{sum(x[k] for x in t) * RISK:+.1f}%")
    a, b = f("stock"), f("cfd")
    return f'<table><tr><th></th><th>單數</th><th>勝率</th><th>戶口變化</th></tr><tr><td>正股</td><td>{n}</td><td>{a[0]}</td><td>{a[1]}</td></tr><tr><td>差價合約</td><td>{n}</td><td>{b[0]}</td><td>{b[1]}</td></tr></table>'

def rows(t):
    return "".join(f'<div class="t"><div><b>${x["entry"]:.2f} → ${x["exit"]:.2f}</b><br><span class="m">{x["in"]} 至 {x["out"]}｜{html.escape(x["why"])}</span></div><div class="{"g" if x["stock"] > 0 else "r"}">{x["stock"]:+.1f}R</div></div>' for x in reversed(t))

def chart(b, trades, pos, n=130):
    c = b[-n:]; n = len(c); lo, hi = min(x[3] for x in c), max(x[2] for x in c); pad = (hi - lo) * .06; lo -= pad; hi += pad
    W, H, R = 720, 300, 64; w = (W - R) / n; y = lambda v: H - (v - lo) / (hi - lo) * H; ix = {x[0]: j for j, x in enumerate(c)}
    s = "".join(f'<path d="M0 {y(v):.1f}H{W - R}" stroke="#eee"/><text x="{W - R + 6}" y="{y(v) + 5:.1f}">${v:.0f}</text>' for v in [lo + (hi - lo) * f for f in (.1, .37, .63, .9)])
    for j, (_, o, h, l, cl) in enumerate(c):
        x = j * w + w / 2
        s += f'<path d="M{x:.1f} {y(h):.1f}V{y(l):.1f}" stroke="#999"/><rect x="{x - w * .33:.1f}" y="{y(max(o, cl)):.1f}" width="{w * .66:.1f}" height="{max(abs(y(o) - y(cl)), 1):.1f}" fill="{"#fff" if cl >= o else "#999"}" stroke="#999"/>'
    for t in trades + ([pos] if pos else []):
        for key, px, col, d in (("in", "entry", "#2a78d6", 1), ("out", "exit", "#333", -1)):
            if t.get(key) in ix: s += f'<path d="M{ix[t[key]] * w + w / 2:.1f} {y(t[px]) + 5 * d:.1f}l-8 {13 * d}h16z" fill="{col}" stroke="#fff"/>'
    return f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="MSTR 最近 {n} 個交易日">{s}</svg>'

def page(now, btc, b, live, pos, pend, old, started, stop):
    done = [x for x in btc if x[0] < now.date()]; hi, lo, px = max(x[1] for x in done[-20:]), min(x[2] for x in done[-10:]), btc[-1][3]
    if pos: st = f'揸緊 MSTR｜入場 ${pos["entry"]:.2f}｜止蝕 ${pos["stop"]:.2f}'
    else: st = "冇持倉"
    act = {"buy": f"準備買：{next_open(now)} 開市", "sell": f"準備走：{next_open(now)} 開市", None: "暫時唔使做嘢"}[pend]
    return f'''<!doctype html><html lang="zh-HK"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>MSTR 做單提醒</title>
<style>body{{font:16px/1.5 -apple-system,"PingFang HK",sans-serif;color:#555;background:#fff;max-width:720px;margin:0 auto;padding:20px 16px 48px}}h1{{font-size:28px;line-height:1.25;margin:0;color:#333}}h2{{font-size:18px;margin:32px 0 8px;color:#333}}b{{color:#333}}.m{{color:#767676;font-size:14px}}.t{{display:flex;justify-content:space-between;gap:12px;padding:12px 0;border-top:1px solid #eee}}.t>div:last-child{{font-weight:600;white-space:nowrap}}.g{{color:#177245}}.r{{color:#b3261e}}svg{{width:100%;height:auto;margin-top:16px}}text{{font-size:15px;fill:#767676}}table{{width:100%;border-collapse:collapse;margin:8px 0 12px;font-variant-numeric:tabular-nums}}th,td{{text-align:right;padding:10px 0;border-top:1px solid #eee}}th{{font-weight:400;color:#767676;font-size:14px;border:0}}th:first-child,td:first-child{{text-align:left}}td{{color:#333}}</style>
<h1>{act}</h1><div class="m">{st}<br>更新：{now.astimezone(UK):%Y-%m-%d %H:%M} 英國時間</div>{chart(b, old + live, pos)}
<p class="m">MSTR 日線，最近 130 個交易日。白＝升，灰＝跌。藍色三角＝買，黑色三角＝走。</p>
<h2>BTC 離訊號幾遠</h2><div class="t"><div>現價</div><div>${px:,.0f}</div></div><div class="t"><div>買入：日線收市高過</div><div>${hi:,.0f}（{hi / px - 1:+.1%}）</div></div><div class="t"><div>離場：日線收市低過</div><div>${lo:,.0f}（{lo / px - 1:+.1%}）</div></div><div class="t"><div>而家入場嘅止蝕闊度</div><div>約 {stop:.0%}</div></div>
<h2>實時模擬成績</h2><p class="m">由 {started} 開始，每張單風險 {RISK:g}%。</p>{stats(live)}{rows(live)}
<h2>歷史回放</h2><p class="m">同一套規則放返 {old[0]["in"] if old else "過去"} 之後，唔係實時成績。</p>{stats(old)}{rows(old)}
<p class="m">正股成本假設 0.4%；差價合約假設 0.3% 加每晚 0.03%。實際費用睇 Trading 212。單價係日線模擬，唔係你嘅成交價。只作提醒同記錄，唔係投資建議。</p></html>'''


# ---------- 主程式 ----------
def main(now=None):
    now = now or dt.datetime.now(UTC); btc, b = fetch_btc(now), fetch_mstr(now); sig = signals(btc, now.date())
    new = not os.path.exists(STATE)
    S = {"rule": "mstr-1", "started": str(now.date()), "sent": [], "locks": [], "archive": []} if new else json.load(open(STATE, encoding="utf-8"))
    if S.get("rule") != "mstr-1": raise SystemExit("state.json 屬於舊版，請先刪除佢")
    start = dt.date.fromisoformat(S["started"])
    # 由開始前一日收市嘅訊號起計，咁第一日都唔會漏
    live, ev, pos, pend, N = replay(b, sig, start - dt.timedelta(days=1), set(S["locks"]))
    if new:
        S["sent"] = [e[0] for e in ev]
        if not push(3, "MSTR 提醒已經連接", f"BTC ${btc[-1][3]:,.0f}｜MSTR ${b[-1][4]:.2f}\n由而家開始記錄模擬單。"):
            raise SystemExit("::error::ntfy busy, please run again / ntfy 太繁忙，請再行一次")
    for key, d, pr, title, msg in ev:
        if key in S["sent"]: continue
        if key.startswith("1r-") and str(d) not in S["locks"]: S["locks"].append(str(d))
        late = f"\n遲到提醒：呢件事發生喺 {d}" if d < now.astimezone(NY).date() else ""
        if push(pr, title, msg + late): S["sent"].append(key)
    stop = 2 * N / b[-1][4]; uk = now.astimezone(UK)
    if pend and 8 <= uk.hour < 22:      # 唔會半夜嘈你
        last = max(d for d in sig if sig[d] == pend); key = f"pend-{pend}-{next_open(now)}"
        if key not in S["sent"]:
            if pend == "buy": ok = push(4, "準備買 MSTR", f"BTC 突破 20 日高（{last}）\n{next_open(now)} 開市買\n估計止蝕闊度 {stop:.1%}\n{size(stop)}")
            else: ok = push(4, "準備走 MSTR", f"BTC 跌穿 10 日低（{last}）\n{next_open(now)} 開市全部走")
            if ok: S["sent"].append(key)
    S["sent"], S["locks"] = S["sent"][-300:], S["locks"][-50:]
    S["archive"] = [{k: (str(v) if isinstance(v, dt.date) else v) for k, v in t.items()} for t in live]
    old = [t for t in replay(b, sig, b[21][0])[0] if t["out"] < start]
    json.dump(S, open(STATE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.makedirs(os.path.dirname(PAGE), exist_ok=True)
    open(PAGE, "w", encoding="utf-8").write(page(now, btc, b, live, pos, pend, old, start, stop))

if __name__ == "__main__":
    main()
