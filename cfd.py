"""MSTR 進取多空（差價合約）。同一個 repository 內共用 bot.py 嘅價格同推送功能，成績獨立記錄。
做多：BTC 日線收市升穿 20 日高 -> 下個美股開市買；BTC 收市跌穿 10 日低 -> 下個開市走。中途唔止賺。
做空：MSTR 收市跌穿 50 日最低收市價，而且日均波幅 >= 4% -> 下個開市沽；MSTR 收市升穿 25 日最高收市價 -> 下個開市平倉。
止蝕：兩邊都係 2 倍 20 日平均波幅。做多訊號優先，會先平咗空單。
"""
import datetime as dt, html, json, os
import bot
from bot import NY, UK, UTC, CFD, NIGHT

RISK = {1: 2.0, -1: 1.0}     # 每張單風險，佔戶口 %：做多、做空
STATE, PAGE = os.path.join(bot.HERE, "state_cfd.json"), os.path.join(bot.HERE, "docs", "cfd.html")
WORD = {1: "做多", -1: "做空"}

def size(sd, stop):
    v = 1000 * RISK[sd] / 100 / stop
    return f"每 £1,000 戶口風險 {RISK[sd]:g}%：倉位約 £{v:.0f}，保證金約 £{v / 5:.0f}"

def short_sig(b, N, k):
    """第 k 日收市後：(開空訊號, 平空訊號)"""
    c = [x[4] for x in b[max(0, k - 50):k]]
    if len(c) < 50: return False, False
    return b[k][4] < min(c) and N[k] / b[k][4] >= .04, b[k][4] > max(c[-25:])

def replay(b, sig, start, sides=(1, -1)):
    N = bot.atr(b); trades, ev, pos, i = [], [], None, 0; order = [d for d in sorted(sig) if d >= start]
    def out(d, px, why):
        nonlocal pos
        n = (d - pos["in"]).days; R = pos["side"] * (px - pos["entry"]) / pos["risk"] - (CFD + NIGHT * n) * pos["entry"] / pos["risk"]
        t = dict(pos, out=d, exit=px, why=why, R=R); trades.append(t); pos = None
        ev.append((f"out-{t['side']}-{t['in']}", d, 5, f"進取：平{'多' if t['side'] > 0 else '空'}倉", f"{why}\n模擬離場價 ${px:.2f}（{R:+.1f}R）"))
    def enter(d, o, sd, r):
        nonlocal pos
        pos = {"in": d, "side": sd, "entry": o, "risk": r, "stop": o - sd * r}
        ev.append((f"in-{sd}-{d}", d, 5, f"進取：{WORD[sd]} MSTR", f"開市價 ${o:.2f}\n止蝕 ${pos['stop']:.2f}（{-sd * r / o:+.1%}）\n唔設止賺，等平倉通知\n{size(sd, r / o)}"))
    for k in range(51, len(b)):
        d, o, h, l, c = b[k]; want = None
        while i < len(order) and order[i] < d: want = sig[order[i]] if not (sig[order[i]] == "sell" and not (pos and pos["side"] > 0)) else None; i += 1
        go, cover = short_sig(b, N, k - 1) if b[k - 1][0] >= start else (False, False)
        if 1 not in sides: want = None
        if -1 not in sides: go = False
        if pos:
            s = pos["side"]
            if s > 0 and want == "sell": out(d, o, "BTC 跌穿 10 日低")
            elif s < 0 and want == "buy": out(d, o, "BTC 突破，轉做多")
            elif s < 0 and cover: out(d, o, "MSTR 升穿 25 日高")
            elif s * (o - pos["stop"]) <= 0: out(d, o, "跳空穿止蝕")
        if not pos:
            if want == "buy": enter(d, o, 1, 2 * N[k - 1])
            elif go: enter(d, o, -1, 2 * N[k - 1])
        if pos and (l <= pos["stop"] if pos["side"] > 0 else h >= pos["stop"]): out(d, pos["stop"], "打止蝕")
    return trades, ev, pos, order[i:], N

def pending(b, sig, left, pos, N, now, start):
    """下個開市要做嘅嘢"""
    ny = now.astimezone(NY); k = len(b) - 1
    if b[k][0] == ny.date() and ny.time() < dt.time(16, 0): k = None        # 今日未收市
    go, cover = short_sig(b, N, k) if k is not None and b[k][0] >= start else (False, False)
    want = None
    for d in left: want = sig[d] if not (sig[d] == "sell" and not (pos and pos["side"] > 0)) else None
    if want == "buy" and not (pos and pos["side"] > 0): return "buy"
    if pos and pos["side"] > 0: return "close" if want == "sell" else None
    if pos: return "cover" if cover else None
    return "short" if go else None

PLAN = {"buy": "準備做多", "short": "準備做空", "close": "準備平多倉", "cover": "準備平空倉"}

def table(t):
    if not t: return '<p class="m">未有已完成嘅單。</p>'
    r = ""
    for nm, q in (("做多", [x for x in t if x["side"] > 0]), ("做空", [x for x in t if x["side"] < 0]), ("合計", t)):
        r += f'<tr><td>{nm}</td><td>{len(q)}</td><td>{f"{sum(x["R"] > 0 for x in q) / len(q):.0%}" if q else "–"}</td><td>{f"{sum(x["R"] * RISK[x["side"]] for x in q):+.1f}%" if q else "–"}</td></tr>'
    return f'<table><tr><th></th><th>單數</th><th>勝率</th><th>戶口變化</th></tr>{r}</table>'

def rows(t):
    return "".join(f'<div class="t"><div><b>{WORD[x["side"]]} ${x["entry"]:.2f} → ${x["exit"]:.2f}</b><br><span class="m">{x["in"]} 至 {x["out"]}｜{html.escape(x["why"])}</span></div><div class="{"g" if x["R"] > 0 else "r"}">{x["R"]:+.1f}R</div></div>' for x in reversed(t))

def page(now, btc, b, live, pos, pend, old, start, N):
    done = [x for x in btc if x[0] < now.date()]; hi, px = max(x[1] for x in done[-20:]), btc[-1][3]; m = b[-1][4]; lo = min(x[4] for x in b[-51:-1])
    css = open(os.path.join(bot.HERE, "bot.py"), encoding="utf-8").read().split("<style>")[1].split("</style>")[0].replace("{{", "{").replace("}}", "}")
    if pos:
        s = pos["side"]; st = f'{WORD[s]}緊｜入場 ${pos["entry"]:.2f}｜止蝕 ${pos["stop"]:.2f}｜帳面 {s * (m - pos["entry"]) / pos["risk"]:+.1f}R'
    else: st = "冇持倉"
    act = f"{PLAN[pend]}：{bot.next_open(now)} 開市" if pend else "暫時唔使做嘢"
    line = lambda a, c: f'<div class="t"><div>{a}</div><div>{c}</div></div>'
    return f'''<!doctype html><html lang="zh-HK"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>MSTR 進取多空</title><style>{css}</style>
<h1>{act}</h1><div class="m">MSTR 進取多空｜{st}<br>更新：{now.astimezone(UK):%Y-%m-%d %H:%M} 英國時間</div>{bot.chart(b, old + live, pos)}
<p class="m">MSTR 日線。藍色三角＝開倉（多或空），黑色三角＝平倉。</p>
<h2>離訊號幾遠</h2>{line("做多：BTC 日線收市高過", f"${hi:,.0f}（{hi / px - 1:+.1%}）")}{line("做空：MSTR 收市低過", f"${lo:.2f}（{lo / m - 1:+.1%}）")}{line("MSTR 日均波幅（做空要 4% 以上）", f"{N[-1] / m:.1%}")}
<h2>實時模擬成績</h2><p class="m">由 {start} 開始。每張單風險：做多 {RISK[1]:g}%，做空 {RISK[-1]:g}%。</p>{table(live)}{rows(live)}
<h2>歷史回放</h2><p class="m">同一套規則，唔係實時成績。</p>{table(old)}{rows(old)}
<p class="m">成本假設：來回 0.3% 加每晚 0.03%，實際睇 Trading 212。只作提醒同記錄，唔係投資建議。</p></html>'''

def main(now=None):
    now = now or dt.datetime.now(UTC); btc, b = bot.fetch_btc(now), bot.fetch_mstr(now); sig = bot.signals(btc, now.date())
    new = not os.path.exists(STATE)
    S = {"rule": "cfd-1", "started": str(now.date()), "sent": [], "archive": []} if new else json.load(open(STATE, encoding="utf-8"))
    start = dt.date.fromisoformat(S["started"]); since = start - dt.timedelta(days=1)
    live, ev, pos, left, N = replay(b, sig, since); pend = pending(b, sig, left, pos, N, now, since)
    if new:
        S["sent"] = [e[0] for e in ev]
        if not bot.push(3, "進取多空已經連接", f"MSTR ${b[-1][4]:.2f}\n由而家開始記錄模擬單，做多同做空都會通知。"): raise SystemExit("::error::ntfy busy, please run again / ntfy 太繁忙，請再行一次")
    for key, d, pr, title, msg in ev:
        if key in S["sent"]: continue
        late = f"\n遲到提醒：呢件事發生喺 {d}" if d < now.astimezone(NY).date() else ""
        if bot.push(pr, title, msg + late): S["sent"].append(key)
    if pend and 8 <= now.astimezone(UK).hour < 22:
        key = f"pend-{pend}-{bot.next_open(now)}"
        if key not in S["sent"]:
            sd = {"buy": 1, "short": -1}.get(pend); st = 2 * N[-1] / b[-1][4]
            extra = f"\n估計止蝕闊度 {st:.1%}\n{size(sd, st)}" if sd else ""
            if pos and pend == "buy": extra = "\n要先平咗空單" + extra
            if bot.push(4, "進取：" + PLAN[pend], f"{bot.next_open(now)} 開市執行{extra}"): S["sent"].append(key)
    S["sent"] = S["sent"][-300:]; S["archive"] = [{k: (str(v) if isinstance(v, dt.date) else v) for k, v in t.items()} for t in live]
    old = [t for t in replay(b, sig, b[51][0])[0] if t["out"] < start]
    json.dump(S, open(STATE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.makedirs(os.path.dirname(PAGE), exist_ok=True); open(PAGE, "w", encoding="utf-8").write(page(now, btc, b, live, pos, pend, old, start, N))

if __name__ == "__main__":
    main()
