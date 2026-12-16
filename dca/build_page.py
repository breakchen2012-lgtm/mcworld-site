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
    rows = []
    cq, cc, cdiv, prev_v = bq, bc, 0.0, 0.0
    for sat in sats:
        fri = sat - datetime.timedelta(days=1)
        wq, wc = weekly[sat]
        cq += wq; cc += wc
        dd, amt = DIV.get(ticker, (None, 0))
        if dd and sat >= dd + datetime.timedelta(days=3):
            cdiv = amt
        p = LATEST[ticker] if sat == sats[-1] else fri_close(ticker, fri)
        val = cq * p
        profit = val - cc + cdiv
        wk_chg = val - prev_v - wc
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

# ---------------- charts (ASCII only inside images) ----------------
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import io, base64
from PIL import Image
plt.rcParams['font.family'] = 'DejaVu Sans'
DPI, FS = 140, (5.5, 2.5)

def _png(fig):
    fig.tight_layout(pad=0.7)
    buf = io.BytesIO()
    fig.savefig(buf, format='png', bbox_inches='tight')
    plt.close(fig)
    buf.seek(0)
    # palette-quantize: flat-color charts shrink ~80% with no visible loss
    im = Image.open(buf).convert('P', palette=Image.ADAPTIVE, colors=256)
    out = io.BytesIO()
    im.save(out, format='PNG', optimize=True)
    return 'data:image/png;base64,' + base64.b64encode(out.getvalue()).decode()

def _axes(n):
    fig, ax = plt.subplots(figsize=FS, dpi=DPI)
    ax.grid(True, axis='y', color='#eef1f5', linewidth=0.7)
    for sp in ax.spines.values():
        sp.set_visible(False)
    ax.tick_params(labelsize=9, colors='#777')
    return fig, ax

def png_history(dates, series, colors, yfmt, labelfmt=None, label_pos=None, zero_line=False):
    """Full-history weekly line chart. Big markers on every point, bold fonts."""
    labelfmt = labelfmt or yfmt
    label_pos = label_pos or ['above'] * len(series)
    fig, ax = _axes(len(dates))
    xs = list(range(len(dates)))
    step = max(1, (len(dates) - 1) // 5)
    ax.set_xticks(xs[::step])
    ax.set_xticklabels([d[5:] for d in dates[::step]], fontsize=10, color='#333',
                       fontweight='bold')
    for ys, col, pos in zip(series, colors, label_pos):
        ax.plot(xs, ys, color=col, linewidth=2.8, marker='o', markersize=6,
                markerfacecolor=col, markeredgecolor='white', markeredgewidth=1.5,
                solid_capstyle='round', solid_joinstyle='round', zorder=3)
        va, dy = ('bottom', 10) if pos == 'above' else ('top', -12)
        ax.annotate(labelfmt(ys[-1]), (xs[-1], ys[-1]), fontsize=11, color=col,
                    fontweight='bold', ha='right', va=va, xytext=(-5, dy),
                    textcoords='offset points',
                    bbox=dict(boxstyle='round,pad=0.35', fc='white', ec='#cfd6de',
                              alpha=0.95))
    if zero_line:
        ax.axhline(0, color='#999', linewidth=1, linestyle='--')
    ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda v, _: yfmt(v)))
    for label in ax.get_yticklabels():
        label.set_fontsize(10)
        label.set_fontweight('bold')
        label.set_color('#333')
    return _png(fig)
    if zero_line:
        ax.axhline(0, color='#999', linewidth=1, linestyle='--')
    ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda v, _: yfmt(v)))
    return _png(fig)

def money_fmt(v):
    a = abs(v)
    s = f'${a:,.0f}' if a >= 1000 else f'${a:.0f}'
    return ('-' if v < 0 else '') + s

def pct_fmt(v):
    return f'{v*100:+.1f}%'

vr, qr = voo['rows'][-1], qqqm['rows'][-1]
charts = {}
for key, t in (('voo', voo), ('qqqm', qqqm)):
    dates = [r['d'] for r in t['rows']]
    charts[key + '_v'] = png_history(
        dates, [[r['c'] for r in t['rows']], [r['v'] for r in t['rows']]],
        ['#4472C4', '#ED7D31'], money_fmt,
        labelfmt=lambda v: f'${v:,.0f}', label_pos=['below', 'above'])
    charts[key + '_r'] = png_history(
        dates, [[r['r'] for r in t['rows']]],
        ['#70AD47'], pct_fmt, labelfmt=lambda v: f'{v*100:+.2f}%',
        zero_line=True)
# combined portfolio return: (voo_pf + qqqm_pf) / (voo_c + qqqm_c)
combo_dates = [r['d'] for r in voo['rows']]
combo_r = [round((rv['pf'] + rq['pf']) / (rv['c'] + rq['c']), 4)
           for rv, rq in zip(voo['rows'], qqqm['rows'])]
charts['combo'] = png_history(
    combo_dates, [combo_r], ['#1F4E78'], pct_fmt,
    labelfmt=lambda v: f'{v*100:+.2f}%', zero_line=True)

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
:root{--ink:#1b2434;--mut:#6b7686;--line:#e8edf3;--blue:#1F4E78;--red:#c62828;--grn:#178a4c}
body{font-family:-apple-system,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  background:linear-gradient(180deg,#edf1f6,#f8fafc);color:var(--ink);padding:14px;max-width:880px;margin:0 auto;
  -webkit-font-smoothing:antialiased}
header.top{background:linear-gradient(135deg,#1F4E78,#2b6aa0);color:#fff;border-radius:16px;
  padding:20px 18px;margin-bottom:12px;box-shadow:0 6px 18px rgba(31,78,120,.28)}
header.top h1{font-size:22px;letter-spacing:1px;font-weight:800}
header.top .sub{color:#cfe0f2;font-size:12.5px;margin-top:8px;letter-spacing:.3px}
.upd-row{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:12px}
.upd-btn{display:inline-block;background:#FFD76A;color:#173f63;border-radius:999px;padding:8px 18px;font-size:13.5px;font-weight:800;text-decoration:none;box-shadow:0 2px 8px rgba(0,0,0,.25)}
.upd-hint{color:#cfe0f2;font-size:12px}
nav.quick{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 12px}
nav.quick a{background:#fff;border:1px solid var(--line);border-radius:999px;padding:8px 15px;font-size:13px;
  color:var(--blue);text-decoration:none;box-shadow:0 1px 3px rgba(0,0,0,.05);font-weight:600}
section{background:#fff;border-radius:16px;padding:18px 15px;margin-bottom:14px;
  box-shadow:0 3px 10px rgba(20,40,70,.08)}
.sec-head{display:flex;justify-content:space-between;align-items:baseline;
  border-bottom:2px solid #f0f3f7;padding-bottom:10px;margin-bottom:12px}
.sec-head h3{font-size:18px;letter-spacing:.5px}
.sec-head .dim{color:var(--mut);font-size:12.5px}
section h4{font-size:14px;color:#33415c;font-weight:700;margin:16px 0 8px;
  padding-left:9px;border-left:3px solid var(--blue);letter-spacing:.3px}
.hsub{font-weight:400;color:var(--mut);font-size:12px}
.wrap{overflow-x:auto;border:1px solid var(--line);border-radius:12px;box-shadow:inset 0 1px 3px rgba(0,0,0,.03)}
table{width:100%;border-collapse:separate;border-spacing:0;font-size:13.5px;min-width:620px}
thead th{background:linear-gradient(180deg,#27597f,#1F4E78);color:#fff;font-weight:700;
  padding:11px 10px;font-size:12.5px;white-space:nowrap;letter-spacing:.4px;border-bottom:2px solid #163c5c}
thead th:first-child{border-top-left-radius:11px}
thead th:last-child{border-top-right-radius:11px}
tbody td{padding:11px 10px;border-bottom:1px solid #eef1f5;text-align:right;white-space:nowrap;
  font-variant-numeric:tabular-nums;color:#2a3547;font-size:14px}
#indextab th,#indextab td,#sumtab th,#sumtab td,#buytab th,#buytab td{text-align:center}
table.detail thead th{text-align:right}
table.detail thead th:first-child{text-align:center}
tbody td.lbl,tbody th:first-child{text-align:center}
tbody td.lbl{font-weight:700;color:#33415c}
tbody tr:nth-child(even){background:#f7fafd}
tbody tr.total td{background:#e9f6ec;font-weight:800;border-bottom:none;font-size:15px}
tbody tr.total td:first-child{border-bottom-left-radius:11px;color:var(--red)}
tbody tr.total td:last-child{border-bottom-right-radius:11px}
.up{color:var(--red);font-weight:700}.down{color:var(--grn);font-weight:700}
img.chart{width:100%;height:auto;display:block;border:1px solid var(--line);border-radius:12px;
  background:#fff;margin-top:12px}
.legend{display:flex;gap:16px;justify-content:center;font-size:12.5px;color:#5a6577;margin:8px 0 2px}
.legend .swb{display:inline-block;width:11px;height:11px;border-radius:3px;margin-right:6px;vertical-align:baseline}
details{margin-top:4px}
summary{cursor:pointer;color:var(--blue);font-size:14.5px;font-weight:700;padding:10px 2px;list-style:none}
summary::-webkit-details-marker{display:none}
summary:before{content:"▸ ";font-size:12px;color:#9aa5b5}
details[open] summary:before{content:"▾ "}
table.detail{min-width:780px;font-size:12.5px}
table.detail tbody td{padding:9px 8px;font-size:12.5px}
table.detail tbody tr:last-child td{font-weight:800;background:#fff7e0;border-bottom:none}
table.detail tbody tr:last-child td:first-child{border-bottom-left-radius:11px}
table.detail tbody tr:last-child td:last-child{border-bottom-right-radius:11px}
.pill{display:inline-block;padding:3px 10px;border-radius:999px;font-size:12px;font-weight:700;white-space:nowrap}
.pill.up{color:var(--red);background:#fdecea}
.pill.dn{color:var(--grn);background:#e4f5ea}
.btn{display:inline-block;background:linear-gradient(180deg,#2b6aa0,#1F4E78);color:#fff;border:none;
  border-radius:10px;padding:11px 20px;font-size:14px;margin:4px 8px 4px 0;cursor:pointer;font-weight:600;
  box-shadow:0 2px 6px rgba(31,78,120,.25)}
.btn-sm{padding:9px 16px;font-size:13px}
.note{font-size:12px;color:var(--mut);line-height:1.9;margin-top:14px}
.note b{color:var(--ink)}
section.news{border-left:4px solid #f0ad4e}
.newslist{list-style:none}
.newslist li{font-size:13.5px;line-height:1.75;padding:10px 2px 10px 24px;position:relative;
  border-bottom:1px dashed var(--line);color:#2a3547}
.newslist li:last-child{border-bottom:none}
.newslist li:before{content:"▸";position:absolute;left:7px;color:#e8962e;font-weight:800}
.newslist li b{color:#1b2434}
.newssrc{font-size:11.5px;color:#9aa5b5;margin-top:10px;line-height:1.6}
section.quote{background:linear-gradient(135deg,#fffdf6,#fff9ea);border:1px solid #f0e2b6;
  border-left:4px solid #e8b93c}
.quote .qmark{font-size:30px;color:#e8b93c;line-height:1;margin-bottom:6px}
.quote .qtext{font-size:15.5px;line-height:1.9;color:#1b2434;font-weight:600}
.quote .qtext .en{display:block;font-weight:400;font-size:13px;color:#6b7686;margin-top:6px;line-height:1.7}
.quote .qauthor{text-align:right;font-size:12.5px;color:#9a8a5a;margin-top:10px;letter-spacing:.5px}
.brand{display:flex;align-items:center;gap:14px}
.logo{flex:0 0 auto;filter:drop-shadow(0 2px 5px rgba(0,0,0,.3))}
footer{text-align:center;color:#9aa5b5;font-size:12px;margin:22px 0 10px;letter-spacing:.5px}
@media(max-width:560px){header.top h1{font-size:19px}tbody td{font-size:13px}}
</style>
</head>
<body id="top">
<header class="top">
  <div class="brand">
    <svg class="logo" viewBox="0 0 48 48" width="46" height="46" aria-hidden="true">
      <defs><linearGradient id="lg" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0" stop-color="#3a7ab5"/><stop offset="1" stop-color="#173f63"/>
      </linearGradient></defs>
      <rect x="1.5" y="1.5" width="45" height="45" rx="13" fill="url(#lg)"/>
      <path d="M10 33 L19 25 L24 29 L37 15" stroke="#ffffff" stroke-width="3.6" fill="none"
            stroke-linecap="round" stroke-linejoin="round"/>
      <path d="M29.5 15 h7.5 v7.5" stroke="#FFD76A" stroke-width="3.6" fill="none"
            stroke-linecap="round" stroke-linejoin="round"/>
      <circle cx="10" cy="33" r="2.8" fill="#FFD76A"/>
    </svg>
    <div>
      <h1>简单致富之百万定投</h1>
      <div class="sub">VOO / QQQM 定投跟踪 · 每周六自动更新 · 价格截至 __PXDATE__ 收盘 · 投入快照截至 __SNAP__</div>
      <div class="upd-row"><a class="upd-btn" target="_blank" rel="noopener" href="https://github.com/breakchen2012-lgtm/mcworld-site/actions/workflows/update-dca.yml">↻ 立即更新</a><span class="upd-hint">点开后点绿色 Run workflow，约 1 分钟后刷新本页</span></div>
    </div>
  </div>
</header>
<section class="quote">
  <div class="qmark">❝</div>
__QUOTE__
</section>
<nav class="quick">
  <a href="#idx">指数涨跌</a><a href="#dca">定投总览</a>
  <a href="#combo">组合收益</a><a href="#voo">VOO</a><a href="#qqqm">QQQM</a>
  <a href="#detail">每周明细</a><a href="#export">导出 CSV</a>
</nav>

<section id="idx">
  <div class="sec-head"><h3>指数本周涨跌</h3><span class="dim">__IDX_RANGE__</span></div>
  <div class="wrap"><table id="indextab">__TABLE_INDEX__</table></div>
</section>

<section id="buy">
  <div class="sec-head"><h3>本周投入</h3><span class="dim">最近确认买入 · 持仓快照截至 __SNAP__，之后买入暂未计入</span></div>
  <div class="wrap"><table id="buytab">__TABLE_BUY__</table></div>
</section>

<section id="dca">
  <div class="sec-head"><h3>定投总览</h3><span class="dim">VOO / QQQM</span></div>
  <div class="wrap"><table id="sumtab">__TABLE_SUM__</table></div>
</section>


<section id="combo">
  <div class="sec-head"><h3>组合收益率 <span class="dim">VOO + QQQM</span></h3><a class="toplink" href="#top">↑ 顶部</a></div>
  <img src="__IMG_COMBO__" class="chart" alt="组合收益率">
</section>

<section id="voo">
  <div class="sec-head"><h3>VOO <span class="dim">标普500</span></h3><a class="toplink" href="#top">↑ 顶部</a></div>
  <h4>累计投入 vs 市值<span class="hsub">（全历史，每周）</span></h4>
  <img src="__IMG_VOO_V__" class="chart" alt="VOO累计投入vs市值">
  __LEGEND_V__
  <h4>收益率<span class="hsub">（全历史，每周）</span></h4>
  <img src="__IMG_VOO_R__" class="chart" alt="VOO收益率">
</section>

<section id="qqqm">
  <div class="sec-head"><h3>QQQM <span class="dim">纳斯达克100</span></h3><a class="toplink" href="#top">↑ 顶部</a></div>
  <h4>累计投入 vs 市值<span class="hsub">（全历史，每周）</span></h4>
  <img src="__IMG_QQQM_V__" class="chart" alt="QQQM累计投入vs市值">
  __LEGEND_V__
  <h4>收益率<span class="hsub">（全历史，每周）</span></h4>
  <img src="__IMG_QQQM_R__" class="chart" alt="QQQM收益率">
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

<section id="export"><h3 style="margin-bottom:10px">导出数据</h3>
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
<footer>简单致富之百万定投 · VOO / QQQM DCA</footer>
<script>
const DATA = __DATA__;

function dl(which){
  const t = DATA[which];
  let csv = '日期,本周投入$,累计投入$,股数,收盘价$,市值$,本周涨跌$,本周涨跌幅,累计分红$,利润$,收益率\\n';
  t.rows.forEach(r=>{ csv += [r.d, r.w.toFixed(2), r.c.toFixed(2), r.q, r.p.toFixed(2), r.v.toFixed(2), r.wk.toFixed(2), (r.wkr*100).toFixed(2)+'%', r.div.toFixed(2), r.pf.toFixed(2), (r.r*100).toFixed(2)+'%'].join(',') + '\\n'; });
  const blob = new Blob(['\\ufeff' + csv], {type:'text/csv;charset=utf-8'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = t.ticker + '_dca_weekly.csv';
  a.click();
}
</script>
</body>
</html>'''

html = html.replace('__DATA__', data_json)
for k in ('voo', 'qqqm'):
    for suffix in ('v', 'r'):
        html = html.replace(f'__IMG_{k.upper()}_{suffix.upper()}__', charts[f'{k}_{suffix}'])
html = html.replace('__LEGEND_V__', legend([('#4472C4', '累计投入 $'), ('#ED7D31', '市值 $')]))
html = html.replace('__IMG_COMBO__', charts['combo'])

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

def _table_index():
    h = [f'<thead><tr><th></th><th>{PREV_FRI.month}\u6708{PREV_FRI.day}\u65e5\u6536\u76d8</th>'
         f'<th>{FRI.month}\u6708{FRI.day}\u65e5\u6536\u76d8</th><th>\u672c\u5468\u6da8\u8dcc\u5e45</th></tr></thead><tbody>']
    for r in index_rows:
        c = 'up' if r['chg'] >= 0 else 'down'
        h.append(f'<tr><td class="lbl">{r["label"]}</td><td>{r["prev"]:.2f}</td>'
                 f'<td>{r["curr"]:.2f}</td><td class="{c}">{_pct(r["chg"])}</td></tr>')
    return ''.join(h) + '</tbody>'

def _table_buy():
    h = ['<thead><tr><th></th><th>\u6295\u5165\u65e5\u671f</th><th>\u6295\u5165\u91d1\u989d $</th>'
         '<th>\u4e70\u5165\u4ef7\u683c $</th><th>\u4e70\u5165\u80a1\u6570</th><th>\u81f3\u4eca\u6da8\u8dcc</th>'
         '<th>\u7d2f\u8ba1\u671f\u6570</th></tr></thead><tbody>']
    for b in recent_buys:
        t = voo if b['ticker'] == 'VOO' else qqqm
        now = t['rows'][-1]['p']
        chg = now / b['px'] - 1
        c = 'up' if chg >= 0 else 'down'
        m, dd = b['date'][5:].split('-')
        h.append(f'<tr><td class="lbl">{b["ticker"]}</td><td>{int(m)}\u6708{int(dd)}\u65e5</td>'
                 f'<td>{b["cost"]:.2f}</td><td>{b["px"]:.2f}</td><td>{b["qty"]:g}</td>'
                 f'<td class="{c}">{_pct(chg)}</td><td>\u7b2c{b["n"]}\u671f</td></tr>')
    return ''.join(h) + '</tbody>'

def _table_sum():
    tot_c = tot_pf = 0.0
    h = ['<thead><tr><th></th><th>\u5b9a\u6295\u5747\u4ef7 $</th><th>\u5f53\u524d\u4ef7\u683c $</th>'
         '<th>\u5b9a\u6295\u91d1\u989d $</th><th>\u7d2f\u8ba1\u6536\u76ca $</th><th>\u7d2f\u8ba1\u6536\u76ca\u7387</th></tr></thead><tbody>']
    for t in (voo, qqqm):
        r = t['rows'][-1]
        avg = r['c'] / r['q']
        tot_c += r['c']; tot_pf += r['pf']
        rc = 'up' if r['pf'] >= 0 else 'down'
        h.append(f'<tr><td class="lbl">{t["ticker"]}</td><td>{avg:.2f}</td><td>{r["p"]:.2f}</td>'
                 f'<td>{r["c"]:.2f}</td><td class="{rc}">{_sgn_dollar(r["pf"])}</td>'
                 f'<td class="{rc}">{_pct(r["r"])}</td></tr>')
    tr = tot_pf / tot_c; tc = 'up' if tot_pf >= 0 else 'down'
    dash = '\u2014'
    h.append(f'<tr class="total"><td class="lbl">\u5168\u90e8</td><td>{dash}</td><td>{dash}</td>'
             f'<td>{tot_c:.2f}</td><td class="{tc}">{_sgn_dollar(tot_pf)}</td>'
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
            wk_cell = _pill(up, f'{arrow} {abs(r["wk"]):.2f}') + ' ' + _pill(up, _pct(r['wkr']))
        pc = 'up' if r['pf'] >= 0 else 'down'
        psign = '+' if r['pf'] >= 0 else '\u2212'
        h.append(f'<tr><td>{r["d"]}</td><td>{r["w"]:.2f}</td><td>{r["c"]:.2f}</td><td>{r["q"]:g}</td>'
                 f'<td>{r["p"]:.2f}</td><td>{r["v"]:.2f}</td><td>{wk_cell}</td>'
                 f'<td class="{pc}">{psign}{abs(r["pf"]):.2f}</td><td class="{pc}">{_pct(r["r"])}</td></tr>')
    return ''.join(h) + '</tbody>'

html = html.replace('__PXDATE__', PX_DATE).replace('__SNAP__', SNAPSHOT_DATE)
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
print("wrote", out, len(html), "bytes; imgs:", html.count("data:image/png"))
assert "__IMG" not in html and "__DATA__" not in html and "__LEGEND" not in html \
    and "__PXDATE__" not in html and "__SNAP__" not in html and "__QUOTE__" not in html \
    and "__TABLE" not in html and "__IDX_RANGE__" not in html
for t in (voo, qqqm):
    r = t["rows"][-1]
    print(f"{t['ticker']} cost={r['c']:.2f} value={r['v']:.2f} "
          f"profit={r['pf']:.2f} ret={r['r']*100:.2f}% px={r['p']:.2f}")
print("index rows:", [(r["label"], r["prev"], r["curr"], r["chg"]) for r in index_rows])
