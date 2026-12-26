#!/usr/bin/env python3
"""Build the VOO/QQQM DCA tracker page (dca/index.html).

Runs inside GitHub Actions (weekly schedule + manual workflow_dispatch)
and locally. Lots come from lots.json next to this script; daily closes
are fetched from Yahoo Finance, falling back to the Nasdaq API.
No credentials are needed and none may be added here: this repo is public.
"""
import json, datetime, os, sys, urllib.request
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.abspath(__file__))
BJ = ZoneInfo("Asia/Shanghai")
ET = ZoneInfo("America/New_York")
TODAY_BJ = datetime.datetime.now(BJ).date()

def _latest_saturday(today):
    return today - datetime.timedelta(days=(today.weekday() + 2) % 7)

SAT = (datetime.date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1
       else _latest_saturday(TODAY_BJ))
FRI = SAT - datetime.timedelta(days=1)
PREV_FRI = SAT - datetime.timedelta(days=8)

_snapshot = json.load(open(os.path.join(BASE, "lots.json")))
lots = [{"ticker": l["ticker"], "date": datetime.date.fromisoformat(l["date"]),
         "qty": l["qty"], "cost": l["cost"]} for l in _snapshot["lots"]]
sales = [{"ticker": s["ticker"], "date": datetime.date.fromisoformat(s["date"]),
          "qty": s["qty"], "cost_basis": s["cost_basis"],
          "proceeds_net": s["proceeds"] - s.get("commission", 0)}
         for s in _snapshot.get("sales", [])]
SNAPSHOT_DATE = _snapshot.get("snapshot_date", "")

def _get_json(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
        "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))

def _fetch_yahoo(ticker):
    d = _get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
                  "?range=2y&interval=1d")
    res = d["chart"]["result"][0]
    closes = res["indicators"]["quote"][0]["close"]
    out = {}
    for ts, c in zip(res["timestamp"], closes):
        if c is None:
            continue
        day = datetime.datetime.fromtimestamp(ts, ET).date()
        out[str(day)] = float(c)
    # Yahoo sometimes leaves the newest bar's close null while meta already
    # carries that session's closing price; use it once the session is over.
    meta = res.get("meta") or {}
    rmt, rmp = meta.get("regularMarketTime"), meta.get("regularMarketPrice")
    if rmt and rmp:
        mday = datetime.datetime.fromtimestamp(rmt, ET)
        if str(mday.date()) not in out and mday.time() >= datetime.time(16, 0):
            out[str(mday.date())] = float(rmp)
    return out

def _fetch_nasdaq(ticker):
    d = _get_json(f"https://api.nasdaq.com/api/quote/{ticker}/historical"
                  "?assetclass=etf&fromdate=2025-06-01&limit=9999")
    out = {}
    for row in d["data"]["tradesTable"]["rows"]:
        day = datetime.datetime.strptime(row["date"], "%m/%d/%Y").date()
        out[str(day)] = float(row["close"].replace("$", "").replace(",", ""))
    return out

def fetch_closes(ticker):
    errors = []
    for name, fn in (("yahoo", _fetch_yahoo), ("nasdaq", _fetch_nasdaq)):
        try:
            px = fn(ticker)
        except Exception as e:  # noqa: BLE001 - fall through to next source
            errors.append(f"{name}: {e}")
            continue
        if not px:
            errors.append(f"{name}: empty")
            continue
        # Drop an unfinished US session (today ET, before the 16:00 close).
        now_et = datetime.datetime.now(ET)
        today_et = str(now_et.date())
        if today_et in px and now_et.time() < datetime.time(16, 0):
            del px[today_et]
        latest = max(px)
        age = (TODAY_BJ - datetime.date.fromisoformat(latest)).days
        if age > 10:
            errors.append(f"{name}: latest close {latest} is {age} days old")
            continue
        print(f"{ticker}: {len(px)} closes via {name}, latest {latest} {px[latest]:.2f}")
        return px
    raise SystemExit(f"ERROR: could not fetch {ticker} closes ({'; '.join(errors)})")

PX = {t: fetch_closes(t) for t in ("VOO", "QQQM")}
LATEST = {t: PX[t][max(PX[t].keys())] for t in PX}
PX_DATE = max(max(PX[t].keys()) for t in PX)

def fri_close(ticker, fri):
    s = str(fri)
    if s in PX[ticker]:
        return PX[ticker][s]
    prev = fri - datetime.timedelta(days=1)
    while str(prev) not in PX[ticker] and prev >= fri - datetime.timedelta(days=5):
        prev -= datetime.timedelta(days=1)
    return PX[ticker].get(str(prev), LATEST[ticker])

sats = []
s = datetime.date(2026, 5, 23)
while s <= SAT:
    sats.append(s)
    s += datetime.timedelta(days=7)

DIV = {'VOO': (datetime.date(2026, 9, 30), 0.94)}

def build(ticker):
    bq = bc = 0.0
    weekly = {sat: [0.0, 0.0] for sat in sats}
    sold = {sat: [0.0, 0.0, 0.0] for sat in sats}  # qty, cost basis, net proceeds
    for lot in lots:
        if lot['ticker'] != ticker:
            continue
        ld = lot['date']
        if ld < datetime.date(2026, 5, 17):
            bq += lot['qty']; bc += lot['cost']
        else:
            for sat in sats:
                if sat - datetime.timedelta(days=6) <= ld <= sat:
                    weekly[sat][0] += lot['qty']; weekly[sat][1] += lot['cost']
                    break
    for sale in sales:
        if sale['ticker'] != ticker:
            continue
        sd = sale['date']
        for sat in sats:
            if sat - datetime.timedelta(days=6) <= sd <= sat:
                sold[sat][0] += sale['qty']
                sold[sat][1] += sale['cost_basis']
                sold[sat][2] += sale['proceeds_net']
                break
    rows = []
    cq, cc, cdiv, prev_v = bq, bc, 0.0, 0.0
    for sat in sats:
        fri = sat - datetime.timedelta(days=1)
        wq, wc = weekly[sat]
        sq, sc, sp = sold[sat]
        cq += wq - sq; cc += wc - sc
        dd, amt = DIV.get(ticker, (None, 0))
        if dd and sat >= dd + datetime.timedelta(days=3):
            cdiv = amt
        p = LATEST[ticker] if sat == sats[-1] else fri_close(ticker, fri)
        val = cq * p
        profit = val - cc + cdiv
        wk_chg = val - prev_v - wc + sp
        wk_ret = wk_chg / prev_v if prev_v else 0
        prev_v = val
        rows.append({'d': sat.isoformat(), 'w': round(wc, 2), 'c': round(cc, 2),
                     'q': round(cq, 4), 'p': round(p, 2), 'v': round(val, 2),
                     'div': round(cdiv, 2), 'pf': round(profit, 2),
                     'r': round(profit / cc, 4) if cc else 0,
                     'wk': round(wk_chg, 2), 'wkr': round(wk_ret, 4)})
    return {'ticker': ticker, 'rows': rows}

voo = build('VOO'); qqqm = build('QQQM')

# index weekly: PREV_FRI close -> FRI close
index_rows = []
for ticker, label in (('VOO', '标普500'), ('QQQM', '纳斯达克100')):
    prev = PX[ticker].get(str(PREV_FRI), fri_close(ticker, PREV_FRI))
    curr = PX[ticker].get(str(FRI), LATEST[ticker])
    index_rows.append({'label': label, 'prev': round(prev, 2), 'curr': round(curr, 2),
                       'chg': round(curr / prev - 1, 4)})

data = {'updated': TODAY_BJ.isoformat(), 'px_date': PX_DATE, 'voo': voo, 'qqqm': qqqm, 'index': index_rows}
# latest confirmed DCA buy per ETF (for 本周投入 table)
recent_buys = []
for t in ('VOO', 'QQQM'):
    tl = sorted([l for l in lots if l['ticker'] == t], key=lambda x: x['date'])
    last = tl[-1]['date']
    day = [l for l in tl if l['date'] == last]
    q = sum(l['qty'] for l in day); c = sum(l['cost'] for l in day)
    n = len(set(x['date'].isocalendar()[:2] for x in tl if x['date'] >= datetime.date(2026, 5, 18)))
    recent_buys.append({'ticker': t, 'date': last.isoformat(), 'cost': round(c, 2),
                        'qty': round(q, 4), 'px': round(c / q, 2), 'n': n})
data['recent_buys'] = recent_buys
data_json = json.dumps(data, ensure_ascii=False)

vr, qr = voo['rows'][-1], qqqm['rows'][-1]

def legend(items):
    h = '<div class="legend">'
    for color, name in items:
        h += f'<span><i class="swb" style="background:{color}"></i>{name}</span>'
    return h + '</div>'

# ---------------- page ----------------
html = '''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>简单致富之百万定投</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
:root{--ink:#1a2433;--mut:#68758a;--faint:#8b96a8;--line:#dde3ec;
  --blue:#1f6fb2;--navy:#0e2238;--red:#c62828;--grn:#178a4c;--accent:#d9232e}
html{scroll-behavior:smooth}
body{font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC",
  "Hiragino Sans GB","Microsoft YaHei",sans-serif;background:#e9edf3;
  color:var(--ink);-webkit-font-smoothing:antialiased;
  text-rendering:optimizeLegibility}
.page{max-width:1440px;margin:0 auto;padding:20px 24px 10px}
td,.tile-num,.pos-num{font-variant-numeric:tabular-nums;
  font-feature-settings:"tnum" 1}
header.top{background:linear-gradient(90deg,#0b1d30 0,#122c47 58%,#173a5c 100%);
  color:#fff;border-radius:10px;padding:18px 22px;margin-bottom:14px;
  display:flex;justify-content:space-between;align-items:center;gap:18px;
  flex-wrap:wrap;border-bottom:3px solid var(--accent)}
.brand{display:flex;align-items:center;gap:14px;min-width:0}
.logo{flex:0 0 auto}
header.top h1{font-size:21px;letter-spacing:1.2px;font-weight:800;white-space:nowrap}
header.top .sub{color:#a9bfd6;font-size:12px;margin-top:5px;letter-spacing:.3px}
.upd-row{display:flex;align-items:center;gap:11px;flex-wrap:wrap}
.upd-btn{display:inline-block;background:#ffd76a;color:#173f63;border-radius:6px;
  padding:8px 18px;font-size:13.5px;font-weight:800;text-decoration:none;
  transition:filter .15s ease}
.upd-btn:hover{filter:brightness(1.07)}
.upd-hint{color:#a9bfd6;font-size:11.5px;max-width:210px;line-height:1.5}
.tiles{display:grid;grid-template-columns:repeat(4,1fr);background:#fff;
  border:1px solid var(--line);border-radius:10px;margin-bottom:14px;overflow:hidden}
.tile{padding:16px 20px 14px;border-left:1px solid #edf1f6}
.tile:first-child{border-left:none}
.tile-label{font-size:11.5px;color:var(--mut);letter-spacing:1.4px;font-weight:600}
.tile-num{font-size:29px;font-weight:800;letter-spacing:-.4px;line-height:1.2;margin-top:5px}
.tile-sub{font-size:12px;color:var(--faint);margin-top:4px}
.layout{display:grid;grid-template-columns:minmax(0,1fr) 462px;gap:14px;
  align-items:start}
section{background:#fff;border:1px solid var(--line);border-radius:10px;
  padding:18px 20px;margin-bottom:14px}
.sec-head{display:flex;justify-content:space-between;align-items:baseline;gap:10px;
  border-bottom:1px solid #edf1f6;padding-bottom:10px;margin-bottom:12px}
.sec-head h3{font-size:16px;letter-spacing:.5px;font-weight:800;white-space:nowrap}
.sec-head .dim{color:var(--faint);font-size:12px;font-weight:500;text-align:right}
section h4{font-size:13px;color:#3d4c61;font-weight:700;margin:16px 0 2px;letter-spacing:.4px}
.hsub{font-weight:400;color:var(--faint);font-size:12px}
.wrap{overflow-x:auto}
table{width:100%;border-collapse:separate;border-spacing:0;font-size:13px}
thead th{color:var(--mut);font-weight:600;padding:8px 8px;font-size:11.5px;
  white-space:nowrap;letter-spacing:.6px;border-bottom:1px solid var(--line);
  text-align:right;background:#fff}
thead th:first-child{text-align:left}
tbody td{padding:10px 8px;border-bottom:1px solid #f0f3f8;text-align:right;
  white-space:nowrap;color:#2a3547;font-size:13.5px}
tbody td:first-child{text-align:left}
tbody tr:last-child td{border-bottom:none}
tbody tr:hover td{background:#f7fafd}
tbody td.lbl{font-weight:800;color:#24344a}
.pos-name{font-weight:800;font-size:14px}
#postab td{padding:10px 4px;font-size:12px}
#postab th{padding:8px 5px;font-size:11px}
.pos-sub{font-size:11px;color:var(--faint);margin-top:2px}
.pos-pf{font-weight:700}
.pos-pct{font-size:11.5px;margin-top:2px}
.up{color:var(--red);font-weight:700}.down{color:var(--grn);font-weight:700}
.pill{display:inline-block;padding:2px 9px;border-radius:999px;font-size:11.5px;
  font-weight:700;white-space:nowrap}
.pill.up{color:var(--red);background:#fdecea}
.pill.dn{color:var(--grn);background:#e4f5ea}
.alloc{display:flex;align-items:center;gap:22px;padding:4px 2px}
.alloc-legend{flex:1}
.alloc-row{display:flex;align-items:center;gap:9px;padding:8px 0;
  border-bottom:1px solid #f0f3f8;font-size:13.5px}
.alloc-row:last-child{border-bottom:none}
.alloc-dot{width:10px;height:10px;border-radius:3px;flex:0 0 auto}
.alloc-name{font-weight:800}
.alloc-val{margin-left:auto;text-align:right}
.alloc-pct{color:var(--mut);font-size:12px;margin-left:8px}
img.chart{width:100%;height:auto;display:block;margin-top:4px}
.chart-box{position:relative;width:100%;margin-top:4px;cursor:crosshair;overflow:hidden}
.chart-box canvas{display:block}
.chart-tip{position:absolute;display:none;background:rgba(14,34,56,.94);color:#e8f0f8;
  border-radius:7px;padding:8px 11px;font-size:12px;line-height:1.7;pointer-events:none;
  z-index:5;white-space:nowrap;box-shadow:0 6px 18px rgba(14,34,56,.3);
  font-variant-numeric:tabular-nums}
.tip-date{color:#9db8d2;font-size:11px;margin-bottom:1px}
.tip-dot{display:inline-block;width:8px;height:8px;border-radius:2px;margin-right:6px}
.range-row{display:flex;justify-content:space-between;align-items:center;gap:10px;
  flex-wrap:wrap;margin-bottom:14px}
.range-title{font-size:13px;color:var(--mut);font-weight:600;letter-spacing:.5px}
.range-group{display:flex;background:#fff;border:1px solid var(--line);
  border-radius:7px;overflow:hidden}
.range-btn{border:none;background:#fff;padding:8px 18px;font-size:13px;cursor:pointer;
  color:var(--mut);font-weight:600;border-left:1px solid #edf1f6}
.range-btn:first-child{border-left:none}
.range-btn:hover{color:var(--ink)}
.range-btn.active{background:#173a5c;color:#fff}
.plan-row{display:flex;justify-content:space-between;padding:9px 0;
  border-bottom:1px solid #f0f3f8;font-size:13.5px}
.plan-row:last-child{border-bottom:none}
.plan-k{color:var(--mut)}
.plan-v{font-weight:700;font-variant-numeric:tabular-nums}
.legend{display:flex;gap:18px;justify-content:center;font-size:12.5px;
  color:#7c8798;margin:4px 0 2px}
.legend .swb{display:inline-block;width:16px;height:3px;border-radius:2px;
  margin-right:7px;vertical-align:middle}
details{margin-top:2px}
summary{cursor:pointer;color:#33506e;font-size:14px;font-weight:700;
  padding:10px 2px;list-style:none}
summary::-webkit-details-marker{display:none}
summary:before{content:"▸ ";font-size:12px;color:#aeb9c8}
details[open] summary:before{content:"▾ "}
table.detail{min-width:820px;font-size:12.5px}
table.detail tbody td{padding:8.5px 10px;font-size:12.5px;color:#3d4c61}
table.detail tbody tr:last-child td{font-weight:800;background:#fff8e6}
.btn{display:inline-block;background:#173a5c;color:#fff;border:none;border-radius:6px;
  padding:10px 18px;font-size:13.5px;margin:4px 8px 4px 0;cursor:pointer;font-weight:600}
.btn:hover{background:#1f4c76}
.btn-sm{padding:8px 15px;font-size:13px}
.note{font-size:12.5px;color:var(--mut);line-height:1.95;margin-top:14px}
.note b{color:var(--ink)}
section.quote{background:#fffdf4;border-color:#eee3bd}
.quote .qmark{font-size:24px;color:#dfb63a;line-height:1;margin-bottom:4px}
.quote .qtext{font-size:15px;line-height:1.85;color:#24344a;font-weight:600}
.quote .qtext .en{display:block;font-weight:400;font-size:12.5px;color:#7c8798;
  margin-top:6px;line-height:1.65}
.quote .qauthor{text-align:right;font-size:12px;color:#9a8a5a;margin-top:9px}
footer{text-align:center;color:#9aa7ba;font-size:12px;margin:22px 0 12px;letter-spacing:1px}
@media(max-width:1020px){
  .layout{grid-template-columns:minmax(0,1fr)}
  .col-side{display:grid;grid-template-columns:1fr 1fr;gap:14px}
  .col-side section{margin-bottom:0}
  .col-side .quote{grid-column:1/-1}
}
@media(max-width:680px){
  .page{padding:12px 10px 6px}
  .tiles{grid-template-columns:1fr 1fr}
  .tile{border-top:1px solid #edf1f6}
  .tile:nth-child(-n+2){border-top:none}
  .tile:nth-child(3){border-left:none}
  .tile-num{font-size:23px}
  .col-side{grid-template-columns:minmax(0,1fr)}
  header.top h1{font-size:19px;white-space:normal}
  section{padding:16px 14px}
  tbody td{font-size:12.5px;padding:9px 5px}
  thead th{padding:8px 5px}
}
</style>
</head>
<body id="top">
<div class="page">
<header class="top">
  <div class="brand">
    <svg class="logo" viewBox="0 0 48 48" width="40" height="40" aria-hidden="true">
      <rect x="1.5" y="1.5" width="45" height="45" rx="9" fill="#12283f"/>
      <path d="M10 33 L19 25 L24 29 L37 15" stroke="#ffffff" stroke-width="3.4" fill="none"
            stroke-linecap="round" stroke-linejoin="round"/>
      <path d="M29.5 15 h7.5 v7.5" stroke="#d9232e" stroke-width="3.4" fill="none"
            stroke-linecap="round" stroke-linejoin="round"/>
      <circle cx="10" cy="33" r="2.7" fill="#ffd76a"/>
    </svg>
    <div class="brand-text">
      <h1>简单致富之百万定投</h1>
      <div class="sub">VOO / QQQM 定投跟踪 · 每周六自动更新 · 价格截至 __PXDATE__ 收盘 · 投入快照截至 __SNAP__</div>
    </div>
  </div>
  <div class="upd-row">
    <a class="upd-btn" target="_blank" rel="noopener"
       href="https://github.com/breakchen2012-lgtm/mcworld-site/actions/workflows/update-dca.yml">↻ 立即更新</a>
    <span class="upd-hint">点开后点绿色 Run workflow，约 1 分钟后刷新本页</span>
  </div>
</header>

__TILES__

<div class="range-row">
  <span class="range-title">图表时间范围（全部图表同步）</span>
  <div class="range-group">
    <button class="range-btn" data-range="5">近1月</button>
    <button class="range-btn" data-range="13">近3月</button>
    <button class="range-btn active" data-range="0">全部</button>
  </div>
</div>

<div class="layout">
<main class="col-main">
  <section id="combo">
    <div class="sec-head"><h3>组合收益率 <span class="dim">VOO + QQQM · 每周</span></h3></div>
    <div class="chart-box" data-chart="combo"></div>
  </section>

  <section id="voo">
    <div class="sec-head"><h3>VOO <span class="dim">标普500</span></h3></div>
    <h4>累计投入 vs 市值<span class="hsub">（每周）</span></h4>
    <div class="chart-box" data-chart="voo_v"></div>
    __LEGEND_V__
    <h4>收益率<span class="hsub">（每周）</span></h4>
    <div class="chart-box" data-chart="voo_r"></div>
  </section>

  <section id="qqqm">
    <div class="sec-head"><h3>QQQM <span class="dim">纳斯达克100</span></h3></div>
    <h4>累计投入 vs 市值<span class="hsub">（每周）</span></h4>
    <div class="chart-box" data-chart="qqqm_v"></div>
    __LEGEND_V__
    <h4>收益率<span class="hsub">（每周）</span></h4>
    <div class="chart-box" data-chart="qqqm_r"></div>
  </section>

  <section id="detail">
    <div class="sec-head"><h3>每周明细</h3></div>
    <details id="d-voo"><summary>VOO 每周明细</summary>
      <div class="wrap"><table id="tb-voo" class="detail">__TABLE_VOO__</table></div>
      <div style="margin-top:10px"><button class="btn btn-sm" onclick="dl('voo')">下载 VOO CSV</button></div>
    </details>
    <details id="d-qqqm"><summary>QQQM 每周明细</summary>
      <div class="wrap"><table id="tb-qqqm" class="detail">__TABLE_QQ__</table></div>
      <div style="margin-top:10px"><button class="btn btn-sm" onclick="dl('qqqm')">下载 QQQM CSV</button></div>
    </details>
  </section>

  <section id="export">
    <div class="sec-head"><h3>导出数据</h3></div>
    <button class="btn" onclick="dl('voo')">下载 VOO 明细 (CSV)</button>
    <button class="btn" onclick="dl('qqqm')">下载 QQQM 明细 (CSV)</button>
    <div class="note">
    <b>口径说明</b><br>
    · 指数涨跌取对应 ETF 跟踪指数的近似值（VOO≈标普500、QQQM≈纳斯达克100）。<br>
    · 定投均价 = 累计投入 ÷ 持有股数；利润 = 市值 − 累计投入 + 累计分红；收益率 = 利润 ÷ 累计投入。<br>
    · VOO 含 2026-04-01 手动买入底仓（$1,336.22）；QQQM 无定投前持仓。SPY 不在统计内。<br>
    · 本页面仅为个人记账，不构成投资建议。
    </div>
  </section>
</main>

<aside class="col-side">
  <section id="positions">
    <div class="sec-head"><h3>持仓</h3><span class="dim">快照截至 __SNAP__</span></div>
    __POSITIONS__
  </section>

  <section id="alloc">
    <div class="sec-head"><h3>资产配置</h3><span class="dim">按市值</span></div>
    __ALLOC__
  </section>

  <section id="idx">
    <div class="sec-head"><h3>指数本周涨跌</h3><span class="dim">__IDX_RANGE__</span></div>
    <div class="wrap"><table id="indextab">__TABLE_INDEX__</table></div>
  </section>

  <section id="buy">
    <div class="sec-head"><h3>最近买入</h3><span class="dim">快照截至 __SNAP__</span></div>
    <div class="wrap"><table id="buytab">__TABLE_BUY__</table></div>
  </section>

  <section id="plan">
    <div class="sec-head"><h3>定投计划</h3><span class="dim">执行中</span></div>
    __PLAN__
  </section>

  <section class="quote">
    <div class="qmark">❝</div>
__QUOTE__
  </section>
</aside>
</div>

<footer>简单致富之百万定投 · VOO / QQQM DCA · 每周六更新</footer>
</div>
<script>
const DATA = __DATA__;

function dl(which){
  const t = DATA[which];
  let csv = '日期,本周投入$,累计投入$,股数,收盘价$,市值$,本周涨跌$,本周涨跌幅,累计分红$,利润$,收益率\\n';
  t.rows.forEach(r=>{ csv += [r.d, r.w.toFixed(2), r.c.toFixed(2), r.q, r.p.toFixed(2), r.v.toFixed(2), r.wk.toFixed(2), (r.wkr*100).toFixed(2)+'%', r.div.toFixed(2), r.pf.toFixed(2), (r.r*100).toFixed(2)+'%'].join(',') + '\\n'; });
  const blob = new Blob(['\ufeff' + csv], {type:'text/csv;charset=utf-8'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = t.ticker + '_dca_weekly.csv';
  a.click();
}
const CHARTS = __SERIES__;
let RANGE = 0; // 0 = all, else last N points

function fmtMoney(v){ return (v<0?'-$':'$') + Math.abs(v).toLocaleString('en-US',{maximumFractionDigits:0}); }
function fmtPct(v){ return (v*100>=0?'+':'') + (v*100).toFixed(2) + '%'; }
function fmtVal(type,v){ return type==='pct' ? fmtPct(v) : fmtMoney(v); }

function drawChart(box){
  const cfg = CHARTS[box.dataset.chart];
  if(!cfg) return;
  const n = cfg.dates.length;
  const start = RANGE>0 ? Math.max(0, n-RANGE) : 0;
  const dates = cfg.dates.slice(start);
  const lines = cfg.lines.map(l=>({...l, data:l.data.slice(start)}));
  const W = box.clientWidth, H = box.clientWidth < 560 ? 205 : 255;
  const dpr = window.devicePixelRatio || 1;
  let canvas = box.querySelector('canvas');
  if(!canvas){ canvas = document.createElement('canvas'); box.appendChild(canvas);
    const tip = document.createElement('div'); tip.className='chart-tip'; box.appendChild(tip); }
  canvas.width = W*dpr; canvas.height = H*dpr;
  canvas.style.width = '100%'; canvas.style.height = H+'px';
  const ctx = canvas.getContext('2d'); ctx.scale(dpr,dpr);
  const padL=52, padR=30, padT=16, padB=26;
  const iw=W-padL-padR, ih=H-padT-padB;
  let lo=Infinity, hi=-Infinity;
  lines.forEach(l=>l.data.forEach(v=>{ lo=Math.min(lo,v); hi=Math.max(hi,v); }));
  if(cfg.zero){ lo=Math.min(lo,0); hi=Math.max(hi,0); }
  const span=(hi-lo)||1; lo-=span*0.10; hi+=span*0.14;
  const X=i=>padL + (dates.length<2?iw/2:iw*i/(dates.length-1));
  const Y=v=>padT + ih*(1-(v-lo)/(hi-lo));
  ctx.clearRect(0,0,W,H);
  ctx.font='11px -apple-system,"PingFang SC",sans-serif';
  // grid + y labels
  for(let g=0; g<=4; g++){
    const v=lo+(hi-lo)*g/4, y=Y(v);
    ctx.strokeStyle='#edf1f6'; ctx.lineWidth=1;
    ctx.beginPath(); ctx.moveTo(padL,y); ctx.lineTo(W-padR,y); ctx.stroke();
    ctx.fillStyle='#98a2b3'; ctx.textAlign='right'; ctx.textBaseline='middle';
    ctx.fillText(cfg.type==='pct' ? ((v*100>=0?'+':'')+(v*100).toFixed(1)+'%') : fmtMoney(v), padL-7, y);
  }
  if(cfg.zero && lo<0 && hi>0){
    ctx.strokeStyle='#c7d0dc'; ctx.setLineDash([4,3]);
    ctx.beginPath(); ctx.moveTo(padL,Y(0)); ctx.lineTo(W-padR,Y(0)); ctx.stroke();
    ctx.setLineDash([]);
  }
  // x labels
  ctx.fillStyle='#98a2b3'; ctx.textAlign='center'; ctx.textBaseline='top';
  const step=Math.max(1, Math.ceil(dates.length/6));
  dates.forEach((d,i)=>{ if(i%step===0 || i===dates.length-1)
    ctx.fillText(d.slice(5), Math.min(Math.max(X(i),padL+14),W-padR-14), H-padB+7); });
  const hover = box._hover;
  lines.forEach(l=>{
    const col = l.colorBySign ? (l.data[l.data.length-1]>=0 ? '#c62828' : '#178a4c') : l.color;
    l._col = col;
    if(l.fill){
      const base = cfg.zero ? Y(0) : padT+ih;
      const grad = ctx.createLinearGradient(0,padT,0,padT+ih);
      grad.addColorStop(0, col+'2e'); grad.addColorStop(1, col+'05');
      ctx.beginPath();
      l.data.forEach((v,i)=> i?ctx.lineTo(X(i),Y(v)):ctx.moveTo(X(i),Y(v)));
      ctx.lineTo(X(l.data.length-1), base); ctx.lineTo(X(0), base);
      ctx.closePath(); ctx.fillStyle=grad; ctx.fill();
    }
    ctx.beginPath();
    ctx.strokeStyle=col; ctx.lineWidth=1.4; ctx.lineJoin='round'; ctx.lineCap='round';
    ctx.setLineDash(l.dashed?[4,3]:[]);
    l.data.forEach((v,i)=> i?ctx.lineTo(X(i),Y(v)):ctx.moveTo(X(i),Y(v)));
    ctx.stroke(); ctx.setLineDash([]);
    // end dot + label
    const lx=X(l.data.length-1), ly=Y(l.data[l.data.length-1]);
    ctx.beginPath(); ctx.arc(lx,ly,3.2,0,7); ctx.fillStyle=col; ctx.fill();
    ctx.lineWidth=1.4; ctx.strokeStyle='#fff'; ctx.stroke();
    const label=fmtVal(cfg.type, l.data[l.data.length-1]);
    ctx.font='bold 11px -apple-system,"PingFang SC",sans-serif';
    const tw=ctx.measureText(label).width+12;
    const bx=Math.min(lx-tw+4, W-padR-tw), by=l.dashed? ly+8 : ly-24;
    ctx.fillStyle='rgba(255,255,255,.95)';
    ctx.strokeStyle='#e2e8f0'; ctx.lineWidth=1;
    ctx.beginPath(); ctx.roundRect(bx,by,tw,17,4); ctx.fill(); ctx.stroke();
    ctx.fillStyle=col; ctx.textAlign='center'; ctx.textBaseline='middle';
    ctx.fillText(label, bx+tw/2, by+8.5);
    ctx.font='11px -apple-system,"PingFang SC",sans-serif';
  });
  // hover crosshair
  const tip = box.querySelector('.chart-tip');
  if(hover!=null && hover>=0 && hover<dates.length){
    const x=X(hover);
    ctx.strokeStyle='#b8c4d4'; ctx.lineWidth=1; ctx.setLineDash([3,3]);
    ctx.beginPath(); ctx.moveTo(x,padT); ctx.lineTo(x,padT+ih); ctx.stroke();
    ctx.setLineDash([]);
    let html='<div class="tip-date">'+dates[hover]+'</div>';
    lines.forEach(l=>{
      ctx.beginPath(); ctx.arc(x,Y(l.data[hover]),3.4,0,7);
      ctx.fillStyle=l._col; ctx.fill(); ctx.lineWidth=1.4;
      ctx.strokeStyle='#fff'; ctx.stroke();
      html+='<div><span class="tip-dot" style="background:'+l._col+'"></span>'
        +l.name+' <b>'+fmtVal(cfg.type,l.data[hover])+'</b></div>';
    });
    tip.innerHTML=html; tip.style.display='block';
    const tw=tip.offsetWidth;
    tip.style.left=Math.min(Math.max(x-tw/2,2), W-tw-2)+'px';
    tip.style.top='6px';
  } else { tip.style.display='none'; }
  box._geom={X,dates};
}
function drawAll(){ document.querySelectorAll('.chart-box').forEach(drawChart); drawSparks(); }
function drawSparks(){
  document.querySelectorAll('canvas.spark').forEach(cv=>{
    const data=CHARTS.sparks[cv.dataset.ticker]; if(!data) return;
    const dpr=window.devicePixelRatio||1, W=58, H=26;
    cv.width=W*dpr; cv.height=H*dpr; cv.style.width=W+'px'; cv.style.height=H+'px';
    const ctx=cv.getContext('2d'); ctx.scale(dpr,dpr);
    const lo=Math.min(...data), hi=Math.max(...data), span=(hi-lo)||1;
    const col=data[data.length-1]>=data[0]?'#c62828':'#178a4c';
    ctx.beginPath(); ctx.strokeStyle=col; ctx.lineWidth=1.3; ctx.lineJoin='round';
    data.forEach((v,i)=>{ const x=2+(W-4)*i/(data.length-1),
      y=3+(H-6)*(1-(v-lo)/span); i?ctx.lineTo(x,y):ctx.moveTo(x,y); });
    ctx.stroke();
  });
}
document.querySelectorAll('.chart-box').forEach(box=>{
  const move=e=>{
    const r=box.getBoundingClientRect();
    const cx=(e.touches?e.touches[0].clientX:e.clientX)-r.left;
    const g=box._geom; if(!g) return;
    let best=0,bd=1e9;
    g.dates.forEach((d,i)=>{ const dd=Math.abs(g.X(i)-cx); if(dd<bd){bd=dd;best=i;} });
    box._hover=best; drawChart(box);
  };
  box.addEventListener('mousemove',move);
  box.addEventListener('touchmove',move,{passive:true});
  box.addEventListener('mouseleave',()=>{ box._hover=null; drawChart(box); });
  box.addEventListener('touchend',()=>{ box._hover=null; drawChart(box); });
});
document.querySelectorAll('.range-btn').forEach(btn=>{
  btn.addEventListener('click',()=>{
    document.querySelectorAll('.range-btn').forEach(b=>b.classList.remove('active'));
    btn.classList.add('active');
    RANGE=parseInt(btn.dataset.range,10);
    drawAll();
  });
});
let _rz; window.addEventListener('resize',()=>{ clearTimeout(_rz); _rz=setTimeout(drawAll,120); });
drawAll();
</script>
</body>
</html>'''

html = html.replace('__DATA__', data_json)
html = html.replace('__LEGEND_V__', legend([('#9db2c8', '累计投入 $'), ('#1f6fb2', '市值 $')]))

# ---------- static pre-render: summary/quote/tables as HTML (readable with JS disabled,
# e.g. iOS Files preview / in-app viewers). JS remains only for CSV export. ----------
QUOTES = [
 ("股市是把钱从没有耐心的人手里，转移到有耐心的人手里的装置。",
  "The stock market is a device for transferring money from the impatient to the patient.",
  "沃伦·巴菲特 Warren Buffett"),
 ("通过定期投资指数基金，一个对投资一无所知的人，实际上能跑赢大多数专业投资者。",
  "By periodically investing in an index fund, the know-nothing investor can actually outperform most investment professionals.",
  "沃伦·巴菲特 Warren Buffett"),
 ("别在干草堆里找针，直接买下整个干草堆！",
  "Don't look for the needle in the haystack. Just buy the haystack!",
  "约翰·博格 John Bogle"),
 ("时间是你的朋友，冲动是你的敌人。",
  "Time is your friend; impulse is your enemy.",
  "约翰·博格 John Bogle"),
 ("大钱不是靠买卖赚来的，而是靠等待。",
  "The big money is not in the buying and selling, but in the waiting.",
  "查理·芒格 Charlie Munger"),
 ("投资者为躲避回调而损失的钱，远多于回调本身造成的损失。",
  "Far more money has been lost by investors preparing for corrections than has been lost in corrections themselves.",
  "彼得·林奇 Peter Lynch"),
 ("聪明的投资者是现实主义者：向乐观者卖出，从悲观者手中买入。",
  "The intelligent investor is a realist who sells to optimists and buys from pessimists.",
  "本杰明·格雷厄姆 Benjamin Graham"),
 ("让我赚大钱的从来不是思考，而是静坐不动。",
  "It was never my thinking that made the big money for me. It always was my sitting.",
  "杰西·利弗莫尔 Jesse Livermore"),
 ("在别人贪婪时恐惧，在别人恐惧时贪婪。",
  "Be fearful when others are greedy, and greedy when others are fearful.",
  "沃伦·巴菲特 Warren Buffett"),
 ("你无法预测未来，但你可以为未来做好准备。",
  "You can't predict, but you can prepare.",
  "霍华德·马克斯 Howard Marks"),
 ("我们最喜欢的持有期限是：永远。",
  "Our favorite holding period is forever.",
  "沃伦·巴菲特 Warren Buffett"),
 ("买股票就是买公司，买公司就是买这家公司未来现金流的折现。",
  None,
  "段永平"),
 ("坚持到底，穿越牛熊。",
  "Stay the course.",
  "约翰·博格 John Bogle"),
 ("花得比赚得少，把结余投出去，远离负债。",
  "Spend less than you earn \u2014 invest the surplus \u2014 avoid debt.",
  "JL·柯林斯《简单致富之路》 JL Collins"),
]

def _pct(x):
    return ('+' if x >= 0 else '') + f'{x * 100:.2f}%'

def _sgn_dollar(x):
    return ('+' if x >= 0 else '\u2212') + f'${abs(x):,.2f}'

def _quote_html():
    wk = SAT.isocalendar()[1]
    zh, en, by = QUOTES[wk % len(QUOTES)]
    en_html = f'<span class="en">{en}</span>' if en else ''
    return (f'  <div class="qtext">{zh}{en_html}</div>\n'
            f'  <div class="qauthor">\u2014\u2014 {by}</div>')

def _m(x):
    return f'{x:,.2f}'

def _tiles_html():
    tv = vr['v'] + qr['v']; tc = vr['c'] + qr['c']; tpf = vr['pf'] + qr['pf']
    tr = tpf / tc if tc else 0
    cls = 'up' if tpf >= 0 else 'down'
    wk = tv - (voo['rows'][-2]['v'] + qqqm['rows'][-2]['v'])
    wk_cls = 'up' if wk >= 0 else 'down'
    tiles = [
        ('组合市值', f'${tv:,.2f}',
         f'本周 <span class="{wk_cls}">{_sgn_dollar(wk)}</span>', ''),
        ('累计投入', f'${tc:,.2f}', f'快照截至 {SNAPSHOT_DATE}', ''),
        ('累计收益', _sgn_dollar(tpf), '含分红 $0.94', cls),
        ('累计收益率', _pct(tr), '红涨绿跌', cls),
    ]
    h = ['<div class="tiles">']
    for label, num, sub, c in tiles:
        h.append(f'<div class="tile"><div class="tile-label">{label}</div>'
                 f'<div class="tile-num {c}">{num}</div>'
                 f'<div class="tile-sub">{sub}</div></div>')
    return ''.join(h) + '</div>'

def _positions_html():
    h = ['<div class="wrap"><table id="postab"><thead><tr><th>标的</th><th>股数</th>'
         '<th>均价</th><th>现价</th><th>市值</th><th>盈亏</th><th>走势</th></tr></thead><tbody>']
    for t, label in ((voo, '标普500'), (qqqm, '纳斯达克100')):
        r = t['rows'][-1]
        avg = r['c'] / r['q']
        pc = 'up' if r['pf'] >= 0 else 'down'
        h.append(
            f'<tr><td><div class="pos-name">{t["ticker"]}</div>'
            f'<div class="pos-sub">{label}</div></td>'
            f'<td>{r["q"]:.4f}</td><td>{_m(avg)}</td><td>{_m(r["p"])}</td>'
            f'<td>{_m(r["v"])}</td>'
            f'<td><div class="pos-pf {pc}">{_sgn_dollar(r["pf"])}</div>'
            f'<div class="pos-pct {pc}">{_pct(r["r"])}</div></td>'
            f'<td><canvas class="spark" width="58" height="26" data-ticker="{t["ticker"]}"></canvas></td></tr>')
    tv = vr['v'] + qr['v']; tpf = vr['pf'] + qr['pf']
    tc = vr['c'] + qr['c']; tr = tpf / tc if tc else 0
    pc = 'up' if tpf >= 0 else 'down'
    h.append(
        f'<tr><td><div class="pos-name">全部</div></td><td>—</td><td>—</td><td>—</td>'
        f'<td><b>{_m(tv)}</b></td>'
        f'<td><div class="pos-pf {pc}">{_sgn_dollar(tpf)}</div>'
        f'<div class="pos-pct {pc}">{_pct(tr)}</div></td><td>—</td></tr>')
    return ''.join(h) + '</tbody></table></div>'

def _alloc_html():
    tv = vr['v'] + qr['v']
    parts = [(voo, '#1f6fb2'), (qqqm, '#e08a2e')]
    circ = 2 * 3.14159265 * 54
    segs = []
    offset = circ * 0.25
    rows = []
    for t, col in parts:
        share = t['rows'][-1]['v'] / tv if tv else 0
        seg = share * circ
        segs.append(
            f'<circle cx="70" cy="70" r="54" fill="none" stroke="{col}" '
            f'stroke-width="17" stroke-dasharray="{max(seg - 2, 0):.1f} {circ:.1f}" '
            f'stroke-dashoffset="{offset:.1f}"/>')
        offset -= seg
        rows.append(
            f'<div class="alloc-row"><span class="alloc-dot" '
            f'style="background:{col}"></span>'
            f'<span class="alloc-name">{t["ticker"]}</span>'
            f'<span class="alloc-val">${t["rows"][-1]["v"]:,.2f}'
            f'<span class="alloc-pct">{share * 100:.1f}%</span></span></div>')
    svg = ('<svg width="140" height="140" viewBox="0 0 140 140" aria-hidden="true">'
           '<circle cx="70" cy="70" r="54" fill="none" stroke="#edf1f6" '
           'stroke-width="17"/>' + ''.join(segs) +
           f'<text x="70" y="66" text-anchor="middle" font-size="12" '
           f'fill="#8b96a8">总市值</text>'
           f'<text x="70" y="86" text-anchor="middle" font-size="16" '
           f'font-weight="800" fill="#1a2433">${tv:,.0f}</text></svg>')
    return ('<div class="alloc">' + svg + '<div class="alloc-legend">'
            + ''.join(rows) + '</div></div>')

def _plan_html():
    rows = [
        ('每周投入', 'VOO $100 + QQQM $100'),
        ('已投期数', f"VOO {sum(1 for l in lots if l['ticker']=='VOO')} 期 · "
                      f"QQQM {sum(1 for l in lots if l['ticker']=='QQQM')} 期"),
        ('累计投入', f'${vr["c"] + qr["c"]:,.2f}'),
        ('页面更新', '每周六自动 · 可手动立即更新'),
        ('目标', '定投到 65 岁以后，不择时'),
    ]
    return ''.join(
        f'<div class="plan-row"><span class="plan-k">{k}</span>'
        f'<span class="plan-v">{v}</span></div>' for k, v in rows)

def _series_json():
    def lines(t):
        return {
            'v': {'type': 'money', 'dates': [r['d'] for r in t['rows']],
                  'lines': [
                      {'name': '累计投入', 'data': [r['c'] for r in t['rows']],
                       'color': '#9db2c8', 'dashed': True},
                      {'name': '市值', 'data': [r['v'] for r in t['rows']],
                       'color': '#1f6fb2', 'fill': True}]},
            'r': {'type': 'pct', 'dates': [r['d'] for r in t['rows']], 'zero': True,
                  'lines': [{'name': '收益率', 'data': [r['r'] for r in t['rows']],
                             'colorBySign': True, 'fill': True}]},
        }
    vv, qq = lines(voo), lines(qqqm)
    combo_r = [round((rv['pf'] + rq['pf']) / (rv['c'] + rq['c']), 4)
               for rv, rq in zip(voo['rows'], qqqm['rows'])]
    data = {
        'combo': {'type': 'pct', 'zero': True,
                  'dates': [r['d'] for r in voo['rows']][:len(combo_r)],
                  'lines': [{'name': '组合收益率', 'data': combo_r,
                             'colorBySign': True, 'fill': True}]},
        'voo_v': vv['v'], 'voo_r': vv['r'],
        'qqqm_v': qq['v'], 'qqqm_r': qq['r'],
        'sparks': {'VOO': [r['p'] for r in voo['rows']],
                   'QQQM': [r['p'] for r in qqqm['rows']]},
    }
    return json.dumps(data, ensure_ascii=False)

def _table_index():
    h = [f'<thead><tr><th></th><th>{PREV_FRI.month}\u6708{PREV_FRI.day}\u65e5\u6536\u76d8</th>'
         f'<th>{FRI.month}\u6708{FRI.day}\u65e5\u6536\u76d8</th><th>\u672c\u5468\u6da8\u8dcc\u5e45</th></tr></thead><tbody>']
    for r in index_rows:
        c = 'up' if r['chg'] >= 0 else 'down'
        h.append(f'<tr><td class="lbl">{r["label"]}</td><td>{_m(r["prev"])}</td>'
                 f'<td>{_m(r["curr"])}</td><td class="{c}">{_pct(r["chg"])}</td></tr>')
    return ''.join(h) + '</tbody>'

def _table_buy():
    h = ['<thead><tr><th></th><th>\u65e5\u671f</th><th>\u91d1\u989d</th>'
         '<th>\u4e70\u5165\u4ef7</th><th>\u81f3\u4eca\u6da8\u8dcc</th></tr></thead><tbody>']
    for b in recent_buys:
        t = voo if b['ticker'] == 'VOO' else qqqm
        now = t['rows'][-1]['p']
        chg = now / b['px'] - 1
        c = 'up' if chg >= 0 else 'down'
        m, dd = b['date'][5:].split('-')
        h.append(f'<tr><td class="lbl">{b["ticker"]}</td><td>{int(m)}\u6708{int(dd)}\u65e5</td>'
                 f'<td>{_m(b["cost"])}</td><td>{_m(b["px"])}</td>'
                 f'<td class="{c}">{_pct(chg)}</td></tr>')
    return ''.join(h) + '</tbody>'

def _table_sum():
    tot_c = tot_pf = 0.0
    h = ['<thead><tr><th></th><th>\u5b9a\u6295\u5747\u4ef7</th><th>\u5f53\u524d\u4ef7\u683c</th>'
         '<th>\u5b9a\u6295\u91d1\u989d</th><th>\u7d2f\u8ba1\u6536\u76ca</th><th>\u6536\u76ca\u7387</th></tr></thead><tbody>']
    for t in (voo, qqqm):
        r = t['rows'][-1]
        avg = r['c'] / r['q']
        tot_c += r['c']; tot_pf += r['pf']
        rc = 'up' if r['pf'] >= 0 else 'down'
        h.append(f'<tr><td class="lbl">{t["ticker"]}</td><td>{_m(avg)}</td><td>{_m(r["p"])}</td>'
                 f'<td>{_m(r["c"])}</td><td class="{rc}">{_sgn_dollar(r["pf"])}</td>'
                 f'<td class="{rc}">{_pct(r["r"])}</td></tr>')
    tr = tot_pf / tot_c; tc = 'up' if tot_pf >= 0 else 'down'
    dash = '\u2014'
    h.append(f'<tr class="total"><td class="lbl">\u5168\u90e8</td><td>{dash}</td><td>{dash}</td>'
             f'<td>{_m(tot_c)}</td><td class="{tc}">{_sgn_dollar(tot_pf)}</td>'
             f'<td class="{tc}">{_pct(tr)}</td></tr>')
    return ''.join(h) + '</tbody>'

def _pill(up, txt):
    return f'<span class="pill {"up" if up else "dn"}">{txt}</span>'

def _table_detail(t):
    h = ['<thead><tr><th>\u5468\u516d</th><th>\u672c\u5468\u6295\u5165 $</th><th>\u7d2f\u8ba1\u6295\u5165 $</th>'
         '<th>\u80a1\u6570</th><th>\u6536\u76d8\u4ef7 $</th><th>\u5e02\u503c $</th><th>\u672c\u5468\u6da8\u8dcc</th>'
         '<th>\u5229\u6da6 $</th><th>\u6536\u76ca\u7387</th></tr></thead><tbody>']
    for idx, r in enumerate(t['rows']):
        up = r['wk'] >= 0
        arrow = '\u25B2' if up else '\u25BC'
        if idx == 0:
            wk_cell = '<span style="color:#9aa5b5">\u2014</span>'
        else:
            wk_cell = _pill(up, f'{arrow} {abs(r["wk"]):,.2f}') + ' ' + _pill(up, _pct(r['wkr']))
        pc = 'up' if r['pf'] >= 0 else 'down'
        psign = '+' if r['pf'] >= 0 else '\u2212'
        h.append(f'<tr><td>{r["d"]}</td><td>{_m(r["w"])}</td><td>{_m(r["c"])}</td><td>{r["q"]:.4f}</td>'
                 f'<td>{_m(r["p"])}</td><td>{_m(r["v"])}</td><td>{wk_cell}</td>'
                 f'<td class="{pc}">{psign}{abs(r["pf"]):,.2f}</td><td class="{pc}">{_pct(r["r"])}</td></tr>')
    return ''.join(h) + '</tbody>'

html = html.replace('__PXDATE__', PX_DATE).replace('__SNAP__', SNAPSHOT_DATE)
html = html.replace('__TILES__', _tiles_html())
html = html.replace('__SERIES__', _series_json())
html = html.replace('__PLAN__', _plan_html())
html = html.replace('__POSITIONS__', _positions_html())
html = html.replace('__ALLOC__', _alloc_html())
html = html.replace('__QUOTE__', _quote_html())
html = html.replace('__IDX_RANGE__',
                    f'{PREV_FRI.month}\u6708{PREV_FRI.day}\u65e5\u6536\u76d8 \u2192 '
                    f'{FRI.month}\u6708{FRI.day}\u65e5\u6536\u76d8')
html = html.replace('__TABLE_INDEX__', _table_index())
html = html.replace('__TABLE_BUY__', _table_buy())
html = html.replace('__TABLE_SUM__', _table_sum())
html = html.replace('__TABLE_VOO__', _table_detail(voo))
html = html.replace('__TABLE_QQ__', _table_detail(qqqm))

out = os.path.join(BASE, "index.html")
open(out, "w", encoding="utf-8").write(html)
print("wrote", out, len(html), "bytes")
assert "__IMG" not in html and "__DATA__" not in html and "__LEGEND" not in html \
    and "__PXDATE__" not in html and "__SNAP__" not in html and "__TILES__" not in html \
    and "__POSITIONS__" not in html and "__ALLOC__" not in html \
    and "__SERIES__" not in html and "__PLAN__" not in html \
    and "__QUOTE__" not in html \
    and "__TABLE" not in html and "__IDX_RANGE__" not in html
for t in (voo, qqqm):
    r = t["rows"][-1]
    print(f"{t['ticker']} cost={r['c']:.2f} value={r['v']:.2f} "
          f"profit={r['pf']:.2f} ret={r['r']*100:.2f}% px={r['p']:.2f}")
print("index rows:", [(r["label"], r["prev"], r["curr"], r["chg"]) for r in index_rows])
