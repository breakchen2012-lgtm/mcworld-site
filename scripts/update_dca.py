#!/usr/bin/env python3
"""Rebuild dca/index.html from the confirmed ledger and public daily closes.

Lots, share counts, and booked dividends come only from dca/ledger.json.
Prices come from the Yahoo Finance chart API (regular-session close, not
adjusted). Weeks after the last ledger row stay at a $0 contribution until
someone appends a confirmed buy. SPY is never added.

The page formula, unchanged:

    average cost = invested / shares
    profit       = market value - invested + booked dividends
    return       = profit / invested
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import re
import sys
import time
import urllib.request
from datetime import date, datetime, time as dtime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
LEDGER_PATH = ROOT / "dca" / "ledger.json"
HTML_PATH = ROOT / "dca" / "index.html"

NY = ZoneInfo("America/New_York")
SHANGHAI = ZoneInfo("Asia/Shanghai")
UA = "mcworld-dca-updater/1.0 (+https://github.com/breakchen2012-lgtm/mcworld-site)"
YAHOO_HOSTS = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
# Bump when the HTML template changes. The skip-if-unchanged check hashes this
# with the prices and news, so a template edit is published on the next run.
GENERATOR_VERSION = 2

TWOPL = Decimal("0.01")
FOURPL = Decimal("0.0001")

# NYSE full-day closures, from the NYSE Group 2026–2028 holiday calendar.
# Early closes (13:00 ET) are trading days and are listed separately.
NYSE_CLOSED = {
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3),
    date(2026, 5, 25), date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7),
    date(2026, 11, 26), date(2026, 12, 25),
    date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26),
    date(2027, 5, 31), date(2027, 6, 18), date(2027, 7, 5), date(2027, 9, 6),
    date(2027, 11, 25), date(2027, 12, 24),
    date(2028, 1, 17), date(2028, 2, 21), date(2028, 4, 14), date(2028, 5, 29),
    date(2028, 6, 19), date(2028, 7, 4), date(2028, 9, 4), date(2028, 11, 23),
    date(2028, 12, 25),
}
NYSE_EARLY_CLOSE = {
    date(2026, 11, 27), date(2026, 12, 24),
    date(2027, 11, 26),
    date(2028, 7, 3), date(2028, 11, 24),
}

# Published ex-dates already considered when the book was last confirmed.
# VOO's booked $0.94 is not shares × the published per-share dividend, so the
# generator does not invent cash dividends from the feed. A later ex-date is
# reported and left out of profit until the ledger changes.
DIVIDENDS_SEEN_THROUGH = {"VOO": date(2026, 9, 28), "QQQM": date(2026, 9, 21)}

COLOR_BLUE = "#4472C4"
COLOR_ORANGE = "#ED7D31"
COLOR_GREEN = "#70AD47"
COLOR_NAVY = "#1F4E78"

STALE_NEWS = """
<ul class="newslist">
    <li><b>标普500本周跌2%、纳指本周跌4.5%，周五双双大跌收官</b>：纳指周五跌2.1%，终结四周连胜，创6月以来最差周表现；标普周五跌1.2%，创1月以来最差周；道指周五跌0.3%，但本周涨0.7%连续第二周上涨。</li>
    <li><b>美国9月CPI环比上涨0.6%超预期，加息忧虑升温</b>：PPI同样超预期；周三标普跌1.1%，创7月下旬以来最差单日，终结连续53个交易日"跌幅未超1%"的纪录（2020年1月以来最长平静期）。</li>
    <li><b>AI股领跌：CoreWeave债券跌破80美分敲响信用警钟</b>、股价暴跌15%；芯片股连续六个交易日下跌，累计跌幅近12%；英伟达跌超3%、甲骨文大跌8.8%、戴尔暴跌11%、Palantir周五跌超7%。</li>
    <li><b>美联储主席沃什在曼谷IMF会议上未暗示10月会议是否加息</b>；CME FedWatch显示10月加息概率降至17%（前值28%）、12月加息概率维持89%；10年期美债收益率一度冲上5.33%后回落至5.09%附近。</li>
    <li><b>下周进入财报季关键周</b>：特斯拉、Meta、网飞将于10月20–21日公布财报，Meta的资本开支指引将决定AI算力需求前景；油价周五涨超3%、布伦特突破110美元/桶，中东供应担忧升温；黄金本周跌约0.7%至4165美元/盎司。</li>
</ul>
<div class="newssrc">仍是 2026-10-12 – 2026-10-16 的旧稿，本次没能从公开来源刷新，内容可能已经过时。综合整理自当时的公开市场报道，仅供参考。</div>
""".strip()


def log(message: str) -> None:
    print(message, file=sys.stderr)


def q2(value: Decimal) -> Decimal:
    return value.quantize(TWOPL, rounding=ROUND_HALF_UP)


def q4(value: Decimal) -> Decimal:
    return value.quantize(FOURPL, rounding=ROUND_HALF_UP)


def D(text: str) -> Decimal:
    return Decimal(text)


def money(value: Decimal) -> str:
    return f"{q2(value):.2f}"


def zh_md(day: date) -> str:
    return f"{day.month}月{day.day}日"


def pct_text(ratio: Decimal) -> str:
    pct = q2(ratio * Decimal(100))
    if pct > 0:
        return f"+{pct:.2f}%"
    if pct == 0:
        return "0.00%"
    return f"{pct:.2f}%"


def profit_text(value: Decimal, dollar: bool) -> str:
    if value > 0:
        return f"+${money(value)}" if dollar else f"+{money(value)}"
    if value < 0:
        return f"−${money(abs(value))}" if dollar else f"−{money(abs(value))}"
    return "$0.00" if dollar else "0.00"


def sign_class(value: Decimal) -> str:
    if value > 0:
        return "up"
    if value < 0:
        return "down"
    return ""


def week_saturday(day: date) -> date:
    return day + timedelta(days=(5 - day.weekday()) % 7)


def is_trading_day(day: date) -> bool:
    return day.weekday() < 5 and day not in NYSE_CLOSED


def close_cutoff(day: date) -> dtime:
    if day in NYSE_EARLY_CLOSE:
        return dtime(13, 10)
    return dtime(16, 10)


def expected_session(now_ny: datetime) -> date:
    """Latest regular-session date that should already be published."""
    day = now_ny.date()
    if is_trading_day(day) and now_ny.time() >= close_cutoff(day):
        return day
    day -= timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return day


def week_complete(saturday: date, now_ny: datetime) -> bool:
    friday = saturday - timedelta(days=1)
    if now_ny.date() > friday:
        return True
    if now_ny.date() == friday and now_ny.time() >= close_cutoff(friday):
        return True
    return False


def load_ledger() -> dict:
    return json.loads(LEDGER_PATH.read_text())


def validate_ledger(ledger: dict) -> None:
    tickers = list(ledger["tickers"])
    if tickers != ["VOO", "QQQM"]:
        raise SystemExit(f"账本标的必须是 VOO、QQQM，实际为 {tickers}")
    if "SPY" in ledger["tickers"] or "SPY" not in ledger.get("excluded", []):
        raise SystemExit("SPY 必须排除在账本之外")
    for symbol, spec in ledger["tickers"].items():
        weeks = spec["weeks"]
        if not weeks:
            raise SystemExit(f"{symbol} 没有周记录")
        previous = None
        for row in weeks:
            current = date.fromisoformat(row["week"])
            if current.weekday() != 5:
                raise SystemExit(f"{symbol} {row['week']} 不是周六")
            if previous is not None and current - previous != timedelta(days=7):
                raise SystemExit(f"{symbol} 周记录不连续：{previous} → {current}")
            previous = current
            D(row["buy"])
            D(row["invested"])
            D(row["shares"])
            D(row["published_close"])
        first = weeks[0]
        initial = D(spec["initial"]["cost"])
        if D(first["invested"]) - D(first["buy"]) != initial:
            raise SystemExit(f"{symbol} 首周累计投入与初始本金对不上")
    buys = {(b["ticker"], b["date"]): b for b in ledger["recent_buys"]}
    expected = {
        ("VOO", "2026-09-30"): ("100.97", "0.1417", "712.55", 16),
        ("QQQM", "2026-09-30"): ("100.98", "0.3267", "309.10", 16),
    }
    if set(buys) != set(expected):
        raise SystemExit(f"最近确认买入与约定不符：{sorted(buys)}")
    for key, (cost, qty, px, n) in expected.items():
        got = buys[key]
        if (got["cost"], got["qty"], got["px"], got["n"]) != (cost, qty, px, n):
            raise SystemExit(f"确认买入被改动：{key} {got}")
        symbol, buy_day = key
        saturday = week_saturday(date.fromisoformat(buy_day)).isoformat()
        weeks = ledger["tickers"][symbol]["weeks"]
        match = next(w for w in weeks if w["week"] == saturday)
        previous = weeks[weeks.index(match) - 1]
        if D(match["buy"]) != D(cost):
            raise SystemExit(f"{symbol} {saturday} 的周投入不是确认金额 {cost}")
        if D(match["shares"]) - D(previous["shares"]) != D(qty):
            raise SystemExit(f"{symbol} 确认股数与前后周股数差不一致")
    voo_last = ledger["tickers"]["VOO"]["weeks"][-1]
    qqqm_last = ledger["tickers"]["QQQM"]["weeks"][-1]
    if (voo_last["shares"], voo_last["invested"]) != ("5.3158", "3502.72"):
        raise SystemExit("VOO 期末股数或累计投入与已确认账本不一致")
    if (qqqm_last["shares"], qqqm_last["invested"]) != ("7.2683", "2166.76"):
        raise SystemExit("QQQM 期末股数或累计投入与已确认账本不一致")
    if D(ledger["tickers"]["VOO"]["initial"]["cost"]) != D("1336.22"):
        raise SystemExit("VOO 初始底仓不是 1336.22")
    if ledger["tickers"]["VOO"]["initial"].get("date") != "2026-04-01":
        raise SystemExit("VOO 初始底仓日期不是 2026-04-01")


def position_on(weeks: list[dict], saturday: date) -> tuple[Decimal, Decimal, Decimal, str]:
    prior = [w for w in weeks if date.fromisoformat(w["week"]) <= saturday]
    if not prior:
        raise SystemExit(f"没有 {saturday} 之前的账本记录")
    src = prior[-1]
    buy = D(src["buy"]) if src["week"] == saturday.isoformat() else Decimal("0")
    return buy, D(src["invested"]), D(src["shares"]), src["shares"]


def booked_dividend(schedule: list[dict], saturday: date) -> Decimal:
    total = Decimal("0")
    for item in schedule:
        if date.fromisoformat(item["from_week"]) <= saturday:
            total = D(item["cumulative"])
    return total


def http_get(url: str, attempts: int = 3) -> bytes:
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json,application/xml,text/xml,*/*"})
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.read()
        except Exception as exc:  # noqa: BLE001 — retry any transport or HTTP error
            last = exc
            time.sleep(1.2 * (attempt + 1))
    assert last is not None
    raise last


def yahoo_price(raw: float) -> Decimal:
    rounded = round(raw + 1e-8, 2)
    return D(f"{rounded:.2f}")


def fetch_symbol(symbol: str, start: int, end: int) -> tuple[dict[date, Decimal], list[date]]:
    errors: list[str] = []
    for host in YAHOO_HOSTS:
        url = (
            f"https://{host}/v8/finance/chart/{symbol}"
            f"?period1={start}&period2={end}&interval=1d&events=div&includeAdjustedClose=false"
        )
        try:
            payload = json.loads(http_get(url))
            result = payload["chart"]["result"][0]
            closes: dict[date, Decimal] = {}
            quote = result["indicators"]["quote"][0]
            for ts, close in zip(result["timestamp"], quote["close"]):
                if close is None:
                    continue
                session = datetime.fromtimestamp(ts, NY).date()
                closes[session] = yahoo_price(close)
            dividends: list[date] = []
            for item in (result.get("events") or {}).get("dividends", {}).values():
                dividends.append(datetime.fromtimestamp(item["date"], NY).date())
            if not closes:
                raise RuntimeError("empty chart")
            return closes, dividends
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{host}: {exc}")
    raise SystemExit(f"无法取得 {symbol} 的公开日线：{'; '.join(errors)}")


def fetch_market(now_ny: datetime) -> tuple[dict[str, dict[date, Decimal]], dict[str, list[date]]]:
    start = int(datetime(2026, 5, 1, tzinfo=NY).timestamp())
    end = int((now_ny + timedelta(days=2)).timestamp())
    closes: dict[str, dict[date, Decimal]] = {}
    dividends: dict[str, list[date]] = {}
    for symbol in ("VOO", "QQQM"):
        closes[symbol], dividends[symbol] = fetch_symbol(symbol, start, end)
    return closes, dividends


def fetch_news() -> list[dict[str, str]]:
    url = "https://feeds.finance.yahoo.com/rss/2.0/headline?s=VOO,QQQM&region=US&lang=en-US"
    root = ElementTree.fromstring(http_get(url))
    items = []
    seen: set[str] = set()
    for node in root.findall("./channel/item"):
        title = (node.findtext("title") or "").strip()
        link = (node.findtext("link") or "").strip()
        published = (node.findtext("pubDate") or "").strip()
        if not title or not link.startswith("https://") or title in seen:
            continue
        seen.add(title)
        try:
            stamp = parsedate_to_datetime(published)
            day = stamp.date().isoformat()
        except (TypeError, ValueError, IndexError):
            stamp = datetime.min.replace(tzinfo=NY)
            day = ""
        host = urlparse(link).netloc.removeprefix("www.")
        items.append({"title": title, "link": link, "date": day, "source": host, "stamp": stamp.isoformat()})
    items.sort(key=lambda item: (item["stamp"], item["title"]), reverse=True)
    return items[:5]


def last_session(closes: dict[date, Decimal], start: date, end: date) -> date | None:
    found = [day for day in closes if start <= day <= end]
    return max(found) if found else None


def build_rows(ledger: dict, closes: dict[str, dict[date, Decimal]], now_ny: datetime) -> dict[str, list[dict]]:
    first = date.fromisoformat(ledger["tickers"]["VOO"]["weeks"][0]["week"])
    latest = min(max(closes["VOO"]), max(closes["QQQM"]))
    end = week_saturday(latest)
    rows: dict[str, list[dict]] = {symbol: [] for symbol in ("VOO", "QQQM")}
    saturday = first
    while saturday <= end:
        monday = saturday - timedelta(days=5)
        friday = saturday - timedelta(days=1)
        sessions = {}
        for symbol in ("VOO", "QQQM"):
            sessions[symbol] = last_session(closes[symbol], monday, friday)
        if sessions["VOO"] is None and sessions["QQQM"] is None:
            saturday += timedelta(days=7)
            continue
        if sessions["VOO"] != sessions["QQQM"] or sessions["VOO"] is None:
            raise SystemExit(f"{saturday.isoformat()} 的 VOO / QQQM 最后交易日不一致：{sessions}")
        session = sessions["VOO"]
        complete = week_complete(saturday, now_ny)
        for symbol in ("VOO", "QQQM"):
            spec = ledger["tickers"][symbol]
            buy, invested, shares, shares_text = position_on(spec["weeks"], saturday)
            price = closes[symbol][session]
            dividend = booked_dividend(spec["dividend_schedule"], saturday)
            value = q2(shares * price)
            profit = q2(value - invested + dividend)
            if invested == 0:
                ret = Decimal("0")
            else:
                ret = q4(profit / invested)
            previous = rows[symbol][-1] if rows[symbol] else None
            if previous is None or previous["value"] == 0:
                week_pnl = None
                week_ret = None
            else:
                week_pnl = q2(value - previous["value"] - buy)
                week_ret = q4(week_pnl / previous["value"])
            published = next((w for w in spec["weeks"] if w["week"] == saturday.isoformat()), None)
            if published is not None and D(published["published_close"]) != price:
                log(
                    f"注意：{symbol} {saturday.isoformat()} 账本记录收盘 {published['published_close']}，"
                    f"本次公开行情为 {price}（{session.isoformat()}）"
                )
            rows[symbol].append({
                "week": saturday,
                "session": session,
                "complete": complete,
                "buy": buy,
                "invested": invested,
                "shares": shares,
                "shares_text": shares_text,
                "price": price,
                "dividend": dividend,
                "value": value,
                "profit": profit,
                "ret": ret,
                "week_pnl": week_pnl,
                "week_ret": week_ret,
            })
        saturday += timedelta(days=7)
    if not rows["VOO"]:
        raise SystemExit("没有可展示的周记录")
    return rows


def unbooked_dividends(found: dict[str, list[date]]) -> list[str]:
    notes = []
    for symbol, days in found.items():
        limit = DIVIDENDS_SEEN_THROUGH[symbol]
        fresh = sorted(day for day in days if day > limit)
        for day in fresh:
            notes.append(f"{symbol} {day.isoformat()}")
    return notes


def chart_png(kind: str, rows_a: list[dict]) -> str:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    dates = [row["week"].strftime("%m-%d") for row in rows_a]
    n = len(dates)
    fig, ax = plt.subplots(figsize=(7.68, 3.50), dpi=100)
    fig.patch.set_facecolor("white")
    ax.set_facecolor("white")
    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)
    for spine in ("left", "bottom"):
        ax.spines[spine].set_color("#E0E4EA")
    ax.tick_params(colors="#555555", labelsize=9, length=0)
    ax.yaxis.grid(False)
    xs = list(range(n))

    def draw(values: list[float], color: str, label: str, dy: int) -> None:
        ax.plot(xs, values, color=color, linewidth=2.05, marker="o", markersize=4.6, markerfacecolor=color, markeredgecolor=color)
        ax.annotate(
            label,
            xy=(n - 1, values[-1]),
            xytext=(8, dy),
            textcoords="offset points",
            color=color,
            fontsize=9,
            fontweight="bold",
            bbox={"boxstyle": "round,pad=0.28", "facecolor": "white", "edgecolor": color, "linewidth": 0.8},
            annotation_clip=False,
        )

    if kind == "value":
        invested = [float(row["invested"]) for row in rows_a]
        value = [float(row["value"]) for row in rows_a]
        last_invested = int(q2(rows_a[-1]["invested"]).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        last_value = int(q2(rows_a[-1]["value"]).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        higher_is_value = value[-1] >= invested[-1]
        draw(invested, COLOR_BLUE, f"${last_invested:,}", 10 if not higher_is_value else -16)
        draw(value, COLOR_ORANGE, f"${last_value:,}", 10 if higher_is_value else -16)
        ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda v, _p: f"${v:,.0f}"))
        series = invested + value
    else:
        color = COLOR_NAVY if kind == "combo" else COLOR_GREEN
        ratios = rows_a if kind == "combo" else rows_a
        values = [float(row["ret"] * 100) for row in ratios]
        draw(values, color, pct_text(ratios[-1]["ret"]), 8)
        ax.axhline(0, color="#C5CAD1", linestyle="--", linewidth=1, zorder=0)
        ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda v, _p: f"{v:+.1f}%"))
        series = values + [0.0]

    keep = set(range(0, n, 5))
    keep.add(n - 1)
    ax.set_xticks(xs)
    ax.set_xticklabels([label if i in keep else "" for i, label in enumerate(dates)])
    low, high = min(series), max(series)
    pad = (high - low) * 0.22 or 1
    ax.set_ylim(low - pad, high + pad * 0.55)
    ax.set_xlim(-0.45, n - 1 + 2.15)
    fig.subplots_adjust(left=0.145, right=0.98, top=0.90, bottom=0.16)
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", dpi=100)
    plt.close(fig)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def combo_rows(voo: list[dict], qqqm: list[dict]) -> list[dict]:
    combined = []
    for left, right in zip(voo, qqqm):
        invested = left["invested"] + right["invested"]
        profit = left["profit"] + right["profit"]
        combined.append({"week": left["week"], "ret": q4(profit / invested), "profit": profit, "invested": invested})
    return combined


def json_number(value: Decimal) -> float:
    return json.loads(format(value, "f"))


def build_data(rows: dict[str, list[dict]], ledger: dict, price_asof: date) -> dict:
    def pack(symbol: str) -> dict:
        packed = []
        for row in rows[symbol]:
            packed.append({
                "d": row["week"].isoformat(),
                "w": json_number(row["buy"]),
                "c": json_number(row["invested"]),
                "q": json_number(row["shares"]),
                "p": json_number(row["price"]),
                "v": json_number(row["value"]),
                "div": json_number(row["dividend"]),
                "pf": json_number(row["profit"]),
                "r": json_number(row["ret"]),
                "wk": 0 if row["week_pnl"] is None else json_number(row["week_pnl"]),
                "wkr": 0 if row["week_ret"] is None else json_number(row["week_ret"]),
            })
        return {"ticker": symbol, "rows": packed}

    index = []
    for symbol, label in (("VOO", "标普500"), ("QQQM", "纳斯达克100")):
        done = [row for row in rows[symbol] if row["complete"]]
        prev, curr = done[-2], done[-1]
        index.append({
            "label": label,
            "prev": json_number(prev["price"]),
            "curr": json_number(curr["price"]),
            "chg": json_number(q4((curr["price"] - prev["price"]) / prev["price"])),
            "prev_date": prev["session"].isoformat(),
            "curr_date": curr["session"].isoformat(),
        })
    buys = []
    for buy in ledger["recent_buys"]:
        buys.append({
            "ticker": buy["ticker"],
            "date": buy["date"],
            "cost": json_number(D(buy["cost"])),
            "qty": json_number(D(buy["qty"])),
            "px": json_number(D(buy["px"])),
            "n": buy["n"],
        })
    return {"updated": price_asof.isoformat(), "voo": pack("VOO"), "qqqm": pack("QQQM"), "index": index, "recent_buys": buys}


def render_news(news: list[dict[str, str]] | None, previous: str | None) -> tuple[str, str]:
    if news:
        items = []
        for item in news:
            title = escape(item["title"])
            when = escape(item["date"] or "日期不详")
            source = escape(item["source"] or "Yahoo Finance")
            link = escape(item["link"], quote=True)
            items.append(
                f'<li><b>{title}</b>（{when} · {source}） <a href="{link}" rel="noreferrer">原文</a></li>'
            )
        inner = (
            '<ul class="newslist">' + "".join(items) + "</ul>"
            '<div class="newssrc">标题来自 Yahoo Finance 公开 RSS（VOO / QQQM），原文照录、未改写，仅供参考，不构成投资建议。</div>'
        )
        return "Yahoo Finance · 仅供参考", inner
    if previous:
        return "沿用上次抓到的标题 · 仅供参考", previous
    return "2026-10-12 – 10-16 · 本次未能刷新 · 仅供参考", STALE_NEWS


def escape(text: str, quote: bool = False) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;" if quote else '"')
    )


def week_change_cell(row: dict) -> str:
    if row["week_pnl"] is None or row["week_ret"] is None:
        return '<span style="color:#9aa5b5">—</span>'
    pnl = row["week_pnl"]
    if pnl > 0:
        arrow, klass = "▲", "up"
    elif pnl < 0:
        arrow, klass = "▼", "dn"
    else:
        arrow, klass = "–", ""
    amount = f"{abs(pnl):.2f}"
    return (
        f'<span class="pill {klass}">{arrow} {amount}</span> '
        f'<span class="pill {klass}">{pct_text(row["week_ret"])}</span>'
    )


def detail_table(symbol: str, rows: list[dict]) -> str:
    body = []
    for row in rows:
        pclass = sign_class(row["profit"])
        rclass = sign_class(row["ret"])
        body.append(
            "<tr>"
            f"<td>{row['week'].isoformat()}</td>"
            f"<td>{money(row['buy'])}</td>"
            f"<td>{money(row['invested'])}</td>"
            f"<td>{row['shares_text']}</td>"
            f'<td title="{row["session"].isoformat()} 收盘">{money(row["price"])}</td>'
            f"<td>{money(row['value'])}</td>"
            f"<td>{week_change_cell(row)}</td>"
            f'<td class="{pclass}">{profit_text(row["profit"], dollar=False)}</td>'
            f'<td class="{rclass}">{pct_text(row["ret"])}</td>'
            "</tr>"
        )
    return (
        f'<details id="d-{symbol.lower()}"><summary>{symbol} 每周明细</summary>'
        '<div class="wrap"><table id="tb-' + symbol.lower() + '" class="detail"><thead><tr>'
        "<th>周六</th><th>本周投入 $</th><th>累计投入 $</th><th>股数</th><th>收盘价 $</th>"
        "<th>市值 $</th><th>本周涨跌</th><th>利润 $</th><th>收益率</th>"
        "</tr></thead><tbody>"
        + "".join(body)
        + "</tbody></table></div>"
        f'<div style="margin-top:10px"><button class="btn btn-sm" onclick="dl(\'{symbol.lower()}\')">下载 {symbol} CSV</button></div>'
        "</details>"
    )


def render_page(ledger: dict, rows: dict[str, list[dict]], news_dim: str, news_inner: str, dividend_note: str) -> str:
    voo, qqqm = rows["VOO"], rows["QQQM"]
    latest_voo, latest_qqqm = voo[-1], qqqm[-1]
    price_asof = latest_voo["session"]
    if latest_qqqm["session"] != price_asof:
        raise SystemExit("汇总价格的交易日不一致")
    done = [row for row in voo if row["complete"]]
    if len(done) < 2:
        raise SystemExit("完整交易周不足两周，无法计算指数涨跌")
    prev_week, curr_week = done[-2], done[-1]
    qqqm_by_week = {row["week"]: row for row in qqqm}

    def index_row(label: str, symbol_rows_prev: dict, symbol_rows_curr: dict) -> str:
        change = q4((symbol_rows_curr["price"] - symbol_rows_prev["price"]) / symbol_rows_prev["price"])
        klass = sign_class(change)
        return (
            f'<tr><td class="lbl">{label}</td><td>{money(symbol_rows_prev["price"])}</td>'
            f'<td>{money(symbol_rows_curr["price"])}</td><td class="{klass}">{pct_text(change)}</td></tr>'
        )

    prev_q = qqqm_by_week[prev_week["week"]]
    curr_q = qqqm_by_week[curr_week["week"]]
    index_html = (
        index_row("标普500", prev_week, curr_week)
        + index_row("纳斯达克100", prev_q, curr_q)
    )

    invested = latest_voo["invested"] + latest_qqqm["invested"]
    profit = latest_voo["profit"] + latest_qqqm["profit"]
    total_ret = q4(profit / invested)
    avg_voo = q2(latest_voo["invested"] / latest_voo["shares"])
    avg_qqqm = q2(latest_qqqm["invested"] / latest_qqqm["shares"])

    def summary_row(label: str, avg: Decimal | None, price: Decimal | None, cost: Decimal, pf: Decimal, ret: Decimal, total: bool = False) -> str:
        klass = " class=\"total\"" if total else ""
        avg_text = "—" if avg is None else money(avg)
        px_text = "—" if price is None else money(price)
        return (
            f"<tr{klass}><td class=\"lbl\">{label}</td><td>{avg_text}</td><td>{px_text}</td>"
            f"<td>{money(cost)}</td><td class=\"{sign_class(pf)}\">{profit_text(pf, dollar=True)}</td>"
            f"<td class=\"{sign_class(ret)}\">{pct_text(ret)}</td></tr>"
        )

    latest_px = {symbol: rows[symbol][-1]["price"] for symbol in ("VOO", "QQQM")}
    buy_rows = []
    for buy in ledger["recent_buys"]:
        px = D(buy["px"])
        change = q4((latest_px[buy["ticker"]] - px) / px)
        buy_day = date.fromisoformat(buy["date"])
        buy_rows.append(
            f'<tr><td class="lbl">{buy["ticker"]}</td><td>{zh_md(buy_day)}</td><td>{money(D(buy["cost"]))}</td>'
            f'<td>{money(px)}</td><td>{buy["qty"]}</td><td class="{sign_class(change)}">{pct_text(change)}</td>'
            f'<td>第{buy["n"]}期</td></tr>'
        )

    charts = {
        "combo": chart_png("combo", combo_rows(voo, qqqm)),
        "voo_value": chart_png("value", voo),
        "voo_ret": chart_png("return", voo),
        "qqqm_value": chart_png("value", qqqm),
        "qqqm_ret": chart_png("return", qqqm),
    }
    data = build_data(rows, ledger, price_asof)
    data_json = json.dumps(data, ensure_ascii=False, separators=(", ", ": "))
    if "000000" in data_json:
        raise SystemExit("导出的 JSON 数字出现了二进制小数噪声")
    data_json = data_json.replace("<", "\\u003c")
    state = {
        "version": GENERATOR_VERSION,
        "price_asof": price_asof.isoformat(),
        "rows": data,
        "news_dim": news_dim,
        "news": news_inner,
        "dividend_note": dividend_note,
    }
    state_hash = hashlib.sha256(json.dumps(state, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    in_progress = ""
    if not latest_voo["complete"]:
        in_progress = (
            f'<div class="note">当前价格是 {zh_md(price_asof)} 常规时段收盘。'
            f'指数涨跌仍是最近一个完整交易周（{zh_md(prev_week["session"])} → {zh_md(curr_week["session"])}）。</div>'
        )
    extra_div = f"<br>  · {escape(dividend_note)}" if dividend_note else ""

    page = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>简单致富之百万定投</title>
<!-- DCA-STATE {state_hash} -->
<style>
{CSS}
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
      <div class="sub">VOO / QQQM 定投跟踪 · 每个美股交易日收盘后更新（北京时间周二至周六） · 价格截至 {price_asof.isoformat()} 收盘 · 投入为实际成交记录</div>
    </div>
  </div>
</header>
<section class="quote">
  <div class="qmark">❝</div>
  <div class="qtext">大钱不是靠买卖赚来的，而是靠等待。<span class="en">The big money is not in the buying and selling, but in the waiting.</span></div>
  <div class="qauthor">—— 查理·芒格 Charlie Munger</div>
</section>
<nav class="quick">
  <a href="#idx">指数涨跌</a><a href="#dca">定投总览</a><a href="#news">市场要点</a>
  <a href="#combo">组合收益</a><a href="#voo">VOO</a><a href="#qqqm">QQQM</a>
  <a href="#detail">每周明细</a><a href="#export">导出 CSV</a>
</nav>

<section id="idx">
  <div class="sec-head"><h3>指数本周涨跌</h3><span class="dim">{zh_md(prev_week["session"])}收盘 → {zh_md(curr_week["session"])}收盘</span></div>
  <div class="wrap"><table id="indextab"><thead><tr><th></th><th>{zh_md(prev_week["session"])}收盘</th><th>{zh_md(curr_week["session"])}收盘</th><th>本周涨跌幅</th></tr></thead><tbody>{index_html}</tbody></table></div>
</section>

<section id="buy">
  <div class="sec-head"><h3>最近确认买入</h3><span class="dim">9月30日 · 第16期 · 此后各周 $0，待确认后入账</span></div>
  <div class="wrap"><table id="buytab"><thead><tr><th></th><th>投入日期</th><th>投入金额 $</th><th>买入价格 $</th><th>买入股数</th><th>至今涨跌</th><th>累计期数</th></tr></thead><tbody>{''.join(buy_rows)}</tbody></table></div>
</section>

<section id="dca">
  <div class="sec-head"><h3>定投总览</h3><span class="dim">VOO / QQQM · 价格截至 {price_asof.isoformat()}</span></div>
  <div class="wrap"><table id="sumtab"><thead><tr><th></th><th>定投均价 $</th><th>当前价格 $</th><th>定投金额 $</th><th>累计收益 $</th><th>累计收益率</th></tr></thead><tbody>{summary_row("VOO", avg_voo, latest_voo["price"], latest_voo["invested"], latest_voo["profit"], latest_voo["ret"])}{summary_row("QQQM", avg_qqqm, latest_qqqm["price"], latest_qqqm["invested"], latest_qqqm["profit"], latest_qqqm["ret"])}{summary_row("全部", None, None, invested, profit, total_ret, total=True)}</tbody></table></div>
  {in_progress}
</section>

<section id="news" class="news">
  <div class="sec-head"><h3>📰 公开市场标题</h3><span class="dim">{escape(news_dim)}</span></div>
  <!--NEWS:START-->
  {news_inner}
  <!--NEWS:END-->
</section>

<section id="combo">
  <div class="sec-head"><h3>组合收益率 <span class="dim">VOO + QQQM</span></h3><a class="toplink" href="#top">↑ 顶部</a></div>
  <img src="data:image/png;base64,{charts["combo"]}" class="chart" alt="组合收益率">
</section>

<section id="voo">
  <div class="sec-head"><h3>VOO <span class="dim">标普500</span></h3><a class="toplink" href="#top">↑ 顶部</a></div>
  <h4>累计投入 vs 市值<span class="hsub">（全历史，每周）</span></h4>
  <img src="data:image/png;base64,{charts["voo_value"]}" class="chart" alt="VOO累计投入vs市值">
  <div class="legend"><span><i class="swb" style="background:#4472C4"></i>累计投入 $</span><span><i class="swb" style="background:#ED7D31"></i>市值 $</span></div>
  <h4>收益率<span class="hsub">（全历史，每周）</span></h4>
  <img src="data:image/png;base64,{charts["voo_ret"]}" class="chart" alt="VOO收益率">
</section>

<section id="qqqm">
  <div class="sec-head"><h3>QQQM <span class="dim">纳斯达克100</span></h3><a class="toplink" href="#top">↑ 顶部</a></div>
  <h4>累计投入 vs 市值<span class="hsub">（全历史，每周）</span></h4>
  <img src="data:image/png;base64,{charts["qqqm_value"]}" class="chart" alt="QQQM累计投入vs市值">
  <div class="legend"><span><i class="swb" style="background:#4472C4"></i>累计投入 $</span><span><i class="swb" style="background:#ED7D31"></i>市值 $</span></div>
  <h4>收益率<span class="hsub">（全历史，每周）</span></h4>
  <img src="data:image/png;base64,{charts["qqqm_ret"]}" class="chart" alt="QQQM收益率">
</section>

<section id="detail">
  <div class="sec-head"><h3>每周明细</h3><span class="dim">周六代表该周，收盘价取该周最后一个常规交易日</span></div>
  {detail_table("VOO", voo)}
  {detail_table("QQQM", qqqm)}
</section>

<section id="export"><h3 style="margin-bottom:10px">导出数据</h3>
  <button class="btn" onclick="dl('voo')">下载 VOO 明细 (CSV)</button>
  <button class="btn" onclick="dl('qqqm')">下载 QQQM 明细 (CSV)</button>
  <div class="note">
  <b>口径说明</b><br>
  · 指数涨跌取对应 ETF 跟踪指数的近似值（VOO≈标普500、QQQM≈纳斯达克100）。<br>
  · 定投均价 = 累计投入 ÷ 持有股数；利润 = 市值 − 累计投入 + 累计分红；收益率 = 利润 ÷ 累计投入。<br>
  · 每周一行，日期为周六。收盘价是这一周最后一个美股常规交易日（通常为周五；遇全天休市则为前一交易日）。还没过完的一周用该周已有的最新收盘，不改写更早的周六。<br>
  · 价格取自 Yahoo Finance 公开日线的常规时段收盘（close，不复权）。<br>
  · VOO 含 2026-04-01 手动买入底仓（$1,336.22）；QQQM 无定投前持仓。SPY 不在统计内。<br>
  · 最近一次确认买入为 2026-09-30（VOO $100.97、QQQM $100.98，第 16 期）。此后各周投入为 $0，直到 dca/ledger.json 写入新的确认成交。<br>
  · 累计分红只用已入账金额（VOO 自 2026-10-03 当周起累计 $0.94；QQQM 为 $0）。公开派息不会自动入账。{extra_div}<br>
  · 本页面仅为个人记账，不构成投资建议。
  </div>
</section>
<footer>简单致富之百万定投 · VOO / QQQM DCA</footer>
<script>
const DATA = {data_json};

function dl(which){{
  const t = DATA[which];
  let csv = '日期,本周投入$,累计投入$,股数,收盘价$,市值$,本周涨跌$,本周涨跌幅,累计分红$,利润$,收益率\\n';
  t.rows.forEach(r=>{{ csv += [r.d, r.w.toFixed(2), r.c.toFixed(2), r.q, r.p.toFixed(2), r.v.toFixed(2), r.wk.toFixed(2), (r.wkr*100).toFixed(2)+'%', r.div.toFixed(2), r.pf.toFixed(2), (r.r*100).toFixed(2)+'%'].join(',') + '\\n'; }});
  const blob = new Blob(['\\ufeff' + csv], {{type:'text/csv;charset=utf-8'}});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = t.ticker + '_dca_weekly.csv';
  a.click();
}}
</script>
</body>
</html>
"""
    visible = re.sub(r"data:image/png;base64,[A-Za-z0-9+/=]+", "", page)
    if "ibkr" in visible.lower():
        raise SystemExit("页面出现了不应出现的 IBKR 字样")
    return page


CSS = r"""
*{box-sizing:border-box;margin:0;padding:0}
:root{--ink:#1b2434;--mut:#6b7686;--line:#e8edf3;--blue:#1F4E78;--red:#c62828;--grn:#178a4c}
body{font-family:-apple-system,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  background:linear-gradient(180deg,#edf1f6,#f8fafc);color:var(--ink);padding:14px;max-width:880px;margin:0 auto;
  -webkit-font-smoothing:antialiased}
header.top{background:linear-gradient(135deg,#1F4E78,#2b6aa0);color:#fff;border-radius:16px;
  padding:20px 18px;margin-bottom:12px;box-shadow:0 6px 18px rgba(31,78,120,.28)}
header.top h1{font-size:22px;letter-spacing:1px;font-weight:800}
header.top .sub{color:#cfe0f2;font-size:12.5px;margin-top:8px;letter-spacing:.3px}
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
.newslist a{color:var(--blue)}
.newssrc{font-size:11.5px;color:#9aa5b5;margin-top:10px;line-height:1.6}
section.quote{background:linear-gradient(135deg,#fffdf6,#fff9ea);border:1px solid #f0e2b6;
  border-left:4px solid #e8b93c}
.quote .qmark{font-size:30px;color:#e8b93c;line-height:1;margin-bottom:6px}
.quote .qtext{font-size:15.5px;line-height:1.9;color:#1b2434;font-weight:600}
.quote .qtext .en{display:block;font-weight:400;font-size:13px;color:#6b7686;margin-top:6px;line-height:1.7}
.quote .qauthor{text-align:right;font-size:12.5px;color:#9a8a5a;margin-top:10px;letter-spacing:.5px}
.brand{display:flex;align-items:center;gap:14px}
.logo{flex:0 0 auto;filter:drop-shadow(0 2px 5px rgba(0,0,0,.3))}
a.toplink{color:var(--blue);text-decoration:none;font-size:12.5px;font-weight:700}
footer{text-align:center;color:#9aa5b5;font-size:12px;margin:22px 0 10px;letter-spacing:.5px}
@media(max-width:560px){header.top h1{font-size:19px}tbody td{font-size:13px}}
"""


def previous_news(html: str) -> str | None:
    match = re.search(r"<!--NEWS:START-->(.*)<!--NEWS:END-->", html, re.S)
    if not match:
        return None
    inner = match.group(1).strip()
    return inner or None


def existing_hash(html: str) -> str | None:
    match = re.search(r"<!-- DCA-STATE ([0-9a-f]{64}) -->", html)
    return match.group(1) if match else None


def page_hash(html: str) -> str | None:
    return existing_hash(html)


def fixture_closes(ledger: dict) -> dict[str, dict[date, Decimal]]:
    closes = {"VOO": {}, "QQQM": {}}
    for symbol in ("VOO", "QQQM"):
        for row in ledger["tickers"][symbol]["weeks"]:
            closes[symbol][date.fromisoformat(row["session"])] = D(row["published_close"])
    closes["VOO"][date(2026, 11, 20)] = D("635.54")
    closes["VOO"][date(2026, 11, 27)] = D("669.79")
    closes["QQQM"][date(2026, 11, 20)] = D("251.23")
    closes["QQQM"][date(2026, 11, 27)] = D("268.05")
    return closes


def assert_page(html: str, rows: dict[str, list[dict]]) -> None:
    voo, qqqm = rows["VOO"][-1], rows["QQQM"][-1]
    expectations = {
        "VOO price": (voo["price"], D("669.79")),
        "QQQM price": (qqqm["price"], D("268.05")),
        "VOO value": (voo["value"], D("3560.47")),
        "VOO profit": (voo["profit"], D("58.69")),
        "VOO return": (voo["ret"], D("0.0168")),
        "QQQM value": (qqqm["value"], D("1948.27")),
        "QQQM profit": (qqqm["profit"], D("-218.49")),
        "QQQM return": (qqqm["ret"], D("-0.1008")),
        "VOO shares": (voo["shares"], D("5.3158")),
        "QQQM shares": (qqqm["shares"], D("7.2683")),
        "VOO invested": (voo["invested"], D("3502.72")),
        "QQQM invested": (qqqm["invested"], D("2166.76")),
        "VOO buy": (voo["buy"], D("0")),
        "QQQM buy": (qqqm["buy"], D("0")),
    }
    for name, (got, want) in expectations.items():
        if got != want:
            raise SystemExit(f"自测失败 {name}: {got} != {want}")
    nov14 = next(row for row in rows["VOO"] if row["week"] == date(2026, 11, 14))
    if (nov14["price"], nov14["value"], nov14["profit"], nov14["ret"]) != (D("693.38"), D("3685.87"), D("184.09"), D("0.0526")):
        raise SystemExit(f"2026-11-14 VOO 与已发布收盘不一致：{nov14}")
    nov21 = next(row for row in rows["VOO"] if row["week"] == date(2026, 11, 21))
    if nov21["buy"] != 0 or nov21["price"] != D("635.54") or nov21["shares"] != D("5.3158"):
        raise SystemExit("2026-11-21 不应出现新的买入")
    for symbol, series in rows.items():
        for row in series:
            if row["week"] > date(2026, 10, 3) and row["buy"] != 0:
                raise SystemExit(f"{symbol} {row['week']} 出现了未确认买入 {row['buy']}")
    visible = re.sub(r"data:image/png;base64,[A-Za-z0-9+/=]+", "", html)
    required = [
        "669.79", "268.05", "3560.47", "58.69", "1948.27", "218.49", "159.80",
        "+1.68%", "-10.08%", "-2.82%", "+5.39%", "+6.70%", "-6.00%", "-13.28%",
        "5.3158", "7.2683", "3502.72", "2166.76", "100.97", "100.98", "712.55",
        "309.10", "1,336.22", "2026-11-21", "2026-11-28", "2026-11-14", "693.38",
        "635.54", "251.23", "仅供参考", "不构成投资建议",
    ]
    # initial lot is written as $1,336.22 in the note
    for token in required:
        if token not in visible and token.replace(",", "") not in visible:
            raise SystemExit(f"页面缺少 {token}")
    if "ibkr" in visible.lower():
        raise SystemExit("页面含 IBKR")
    if len(rows["VOO"]) != 28 or len(rows["QQQM"]) != 28:
        raise SystemExit(f"周数不对：{len(rows['VOO'])}")
    log("self-test ok")


def run_self_test(ledger: dict) -> None:
    now = datetime(2026, 11, 30, 12, 0, tzinfo=NY)
    closes = fixture_closes(ledger)
    rows = build_rows(ledger, closes, now)
    news_dim, news_inner = render_news([
        {"title": "Example headline", "link": "https://finance.yahoo.com/example", "date": "2026-11-29", "source": "finance.yahoo.com"},
    ], None)
    html = render_page(ledger, rows, news_dim, news_inner, "")
    assert_page(html, rows)
    if expected_session(datetime(2026, 11, 30, 18, 30, tzinfo=NY)) != date(2026, 11, 30):
        raise SystemExit("周一收盘后的预期交易日不对")
    if expected_session(datetime(2026, 11, 27, 18, 30, tzinfo=NY)) != date(2026, 11, 27):
        raise SystemExit("感恩节次日提前收盘仍应有常规收盘")
    if expected_session(datetime(2026, 11, 26, 18, 30, tzinfo=NY)) != date(2026, 11, 25):
        raise SystemExit("感恩节不应期待当天收盘")


def write_status(path: str | None, changed: bool, message: str) -> None:
    text = f"changed={'true' if changed else 'false'}\n"
    if message:
        text += f"commit_message={message}\n"
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text)
    else:
        print(text, end="")


def main() -> None:
    parser = argparse.ArgumentParser(description="Update the VOO/QQQM DCA page")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--status-file")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--now", help="Override current time, ISO-8601. Naive values are America/New_York.")
    args = parser.parse_args()
    ledger = load_ledger()
    validate_ledger(ledger)
    if args.self_test:
        run_self_test(ledger)
        return

    if args.now:
        parsed = datetime.fromisoformat(args.now)
        now_ny = parsed.replace(tzinfo=NY) if parsed.tzinfo is None else parsed.astimezone(NY)
    else:
        now_ny = datetime.now(NY)
    closes, dividends = fetch_market(now_ny)
    latest = min(max(closes["VOO"]), max(closes["QQQM"]))
    if max(closes["VOO"]) != max(closes["QQQM"]):
        raise SystemExit(f"VOO 最新交易日 {max(closes['VOO'])} 与 QQQM {max(closes['QQQM'])} 不一致")
    expected = expected_session(now_ny)
    if latest < expected:
        raise SystemExit(f"最新公开收盘 {latest.isoformat()} 早于应收的 {expected.isoformat()}，不更新页面")
    fresh = unbooked_dividends(dividends)
    dividend_note = ""
    if fresh:
        dividend_note = "行情源显示有尚未入账的新派息（" + "、".join(fresh) + "），利润仍只用账本里的累计分红。"
        log(dividend_note)
    rows = build_rows(ledger, closes, now_ny)
    previous = previous_news(HTML_PATH.read_text()) if HTML_PATH.exists() else None
    try:
        news = fetch_news()
        if not news:
            raise RuntimeError("RSS 没有标题")
    except Exception as exc:  # noqa: BLE001
        log(f"新闻刷新失败，保留已有标题：{exc}")
        news = None
    news_dim, news_inner = render_news(news, previous)
    html = render_page(ledger, rows, news_dim, news_inner, dividend_note)
    new_hash = page_hash(html)
    old_hash = existing_hash(HTML_PATH.read_text()) if HTML_PATH.exists() else None
    price_asof = rows["VOO"][-1]["session"]
    shanghai = now_ny.astimezone(SHANGHAI).date()
    message = f"每日更新 {shanghai.isoformat()}（价格截至 {price_asof.isoformat()}）"
    summary = (
        f"VOO {rows['VOO'][-1]['price']} / QQQM {rows['QQQM'][-1]['price']} "
        f"截至 {price_asof.isoformat()}，周数 {len(rows['VOO'])}"
    )
    log(summary)
    if new_hash == old_hash and not args.force:
        log("页面没有变化")
        write_status(args.status_file, False, "")
        return
    HTML_PATH.write_text(html)
    log(f"已写入 {HTML_PATH}")
    write_status(args.status_file, True, message)


if __name__ == "__main__":
    main()
