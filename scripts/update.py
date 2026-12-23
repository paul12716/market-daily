#!/usr/bin/env python3
"""每日市場資料更新腳本(只使用 Python 標準函式庫,不需安裝任何套件)。

資料來源:
  台股指數:證交所 TWSE「每日市場成交資訊」FMTQIK(官方)
  台股個股:證交所 OpenAPI STOCK_DAY_ALL(官方)
  美股:    Yahoo Finance 圖表介面(非官方),失敗時改用 Stooq 免費 CSV

輸出:專案根目錄的 data.js(網頁讀取用)。
任何一段抓取失敗時,會保留上一次的資料並把原因記在 errors。
"""
import csv
import io
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_FILE = os.path.join(ROOT, "data.js")
RESEARCH_FILE = os.path.join(ROOT, "research.js")
WATCH_FILE = os.path.join(ROOT, "watchlist.json")
TPE = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (compatible; market-daily/1.0)"}
PREFIX = "window.MARKET_DATA = "

US_INDICES = [
    ("^DJI", "道瓊工業"),
    ("^GSPC", "標普 500"),
    ("^IXIC", "那斯達克"),
    ("^SOX", "費城半導體"),
]
STOOQ_MAP = {"^DJI": "^dji", "^GSPC": "^spx", "^IXIC": "^ndq", "^SOX": "^sox"}


# ---------- 共用工具 ----------
def http_get(url, retries=3, timeout=30):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"{url} -> {last}")


def num(s):
    if s is None:
        return None
    s = str(s).replace(",", "").replace("+", "").strip()
    if s in ("", "--", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def make_quote(close, prev, date):
    return {
        "date": date,
        "close": round(close, 2),
        "change": round(close - prev, 2),
        "pct": round((close - prev) / prev * 100, 2) if prev else None,
    }


# ---------- 台股 ----------
def roc_to_iso(s):
    y, m, d = s.strip().split("/")
    return f"{int(y) + 1911:04d}-{int(m):02d}-{int(d):02d}"


def parse_fmtqik(rows):
    """rows: [日期, 成交股數, 成交金額, 成交筆數, 加權指數, 漲跌點數]"""
    last = rows[-1]
    close, change = num(last[4]), num(last[5])
    if close is None or change is None:
        raise RuntimeError("FMTQIK 欄位無法解析")
    prev = close - change
    return {
        "date": roc_to_iso(last[0]),
        "close": round(close, 2),
        "change": round(change, 2),
        "pct": round(change / prev * 100, 2) if prev else None,
        "turnover": num(last[2]),  # 單位:元
    }


def fmtqik_rows(first_day):
    d = first_day.strftime("%Y%m%d")
    urls = [
        f"https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?date={d}&response=json",
        f"https://www.twse.com.tw/exchangeReport/FMTQIK?response=json&date={d}",
    ]
    for u in urls:
        try:
            j = json.loads(http_get(u))
            if j.get("stat") == "OK" and j.get("data"):
                return j["data"]
        except Exception as e:  # noqa: BLE001
            print("  warn:", e)
    return []


def fetch_tw_index():
    today = datetime.now(TPE).date()
    first = today.replace(day=1)
    prev_first = (first - timedelta(days=1)).replace(day=1)
    rows = fmtqik_rows(first)
    if not rows:  # 月初尚無資料
        rows = fmtqik_rows(prev_first)
    if not rows:
        raise RuntimeError("TWSE FMTQIK 沒有資料")
    return parse_fmtqik(rows)


def parse_tw_stocks(raw, codes):
    items = {}
    pool = []
    for r in raw:
        close = num(r.get("ClosingPrice"))
        chg = num(r.get("Change"))
        if close is None:
            continue
        prev = close - chg if chg is not None else None
        pct = round(chg / prev * 100, 2) if prev and prev > 0 else None
        it = {
            "code": r.get("Code"),
            "name": r.get("Name"),
            "close": close,
            "change": chg,
            "pct": pct,
            "value": num(r.get("TradeValue")) or 0,
        }
        items[it["code"]] = it
        code = it["code"] or ""
        if len(code) == 4 and code.isdigit():
            pool.append(it)
    watch = [items[c] for c in codes if c in items]
    top = sorted(pool, key=lambda x: x["value"], reverse=True)[:5]
    strip = lambda L: [{k: v for k, v in x.items() if k != "value"} for x in L]  # noqa: E731
    return strip(watch), strip(top)


STOCK_DATE = [None]  # 證交所個股資料的實際日期(個股資料常比大盤晚更新)


def roc_date(s):
    s = str(s or "").strip()
    if len(s) == 7 and s.isdigit():
        return f"{int(s[:3]) + 1911}-{s[3:5]}-{s[5:]}"
    return None


def fetch_tw_stocks(codes):
    raw = json.loads(http_get("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"))
    if raw:
        STOCK_DATE[0] = roc_date(raw[0].get("Date")) or STOCK_DATE[0]
    return parse_tw_stocks(raw, codes)


def kline_quote(rows):
    """由日 K 最後兩根算收盤、漲跌、漲跌幅。"""
    if not rows or len(rows) < 2:
        return None
    (_, _, _, _, c1, *_), (_, _, _, _, c0, *_) = rows[-2], rows[-1]
    return {"close": c0, "change": round(c0 - c1, 2), "pct": round((c0 - c1) / c1 * 100, 2)}


def find_key(row, *subs):
    for k in row:
        if all(s in k for s in subs):
            return k
    return None


def roc_ym(s):
    """'11511' -> '2026/11'"""
    s = str(s or "").strip()
    if len(s) < 4 or not s.isdigit():
        return s
    return f"{int(s[:-2]) + 1911}/{s[-2:]}"


def parse_revenue(raw, codes):
    """證交所 t187ap05_L 月營收。欄位名稱以關鍵字比對,避免全形或括號差異。"""
    out = {}
    for r in raw:
        code = r.get("公司代號")
        if code not in codes:
            continue
        kr = find_key(r, "當月營收")
        ky = find_key(r, "去年同月增減")
        out[code] = {
            "revenue_month": roc_ym(r.get("資料年月")),
            "revenue": num(r.get(kr)) if kr else None,  # 單位:仟元
            "revenue_yoy": num(r.get(ky)) if ky else None,
        }
    return out


def parse_eps(raw, codes):
    """證交所 t187ap14_L 綜合損益表(最近一季)。"""
    out = {}
    for r in raw:
        code = r.get("公司代號")
        if code not in codes:
            continue
        ke = find_key(r, "基本每股盈餘")
        if not ke:
            continue
        ky_, kq_ = find_key(r, "年度") or find_key(r, "Year"), find_key(r, "季")
        y, q = r.get(ky_) if ky_ else None, r.get(kq_) if kq_ else None
        period = f"{int(y) + 1911}Q{q}" if str(y).isdigit() and q else None
        out[code] = {"eps": num(r.get(ke)), "eps_period": period}
    return out


def fetch_tw_fundamentals(codes):
    base = "https://openapi.twse.com.tw/v1/opendata/"
    res = {c: {} for c in codes}
    errs = []
    for name, parser in (("t187ap05_L", parse_revenue), ("t187ap14_L", parse_eps)):
        try:
            raw = json.loads(http_get(base + name))
            for c, v in parser(raw, set(codes)).items():
                res[c].update(v)
        except Exception as e:  # noqa: BLE001
            errs.append(f"{name}: {e}")
    # 證交所沒有的(上櫃股票)改用櫃買中心 OpenAPI 補
    miss_rev = [c for c in codes if "revenue_month" not in res[c]]
    miss_eps = [c for c in codes if "eps" not in res[c]]
    if miss_rev or miss_eps:
        t, terrs = fetch_tpex_fundamentals(miss_rev, miss_eps)
        for c, v in t.items():
            res[c].update(v)
        errs += terrs
        # 櫃買資料沒標示季別時,沿用證交所資料的期別(同一個申報期)
        from collections import Counter
        per = Counter(v["eps_period"] for v in res.values() if v.get("eps_period"))
        if per:
            top = per.most_common(1)[0][0]
            for v in res.values():
                if v.get("eps") is not None and not v.get("eps_period"):
                    v["eps_period"] = top
    return res, errs


TPEX_BASE = "https://www.tpex.org.tw/openapi/v1/"
# 櫃買中心端點名稱依序嘗試(第一個有資料者為準)
TPEX_REV = ("mopsfin_t187ap05_O", "mopsfin_187ap05_O")
TPEX_EPS = ("mopsfin_t187ap06_O", "mopsfin_t187ap14_O", "mopsfin_187ap14_O")


def _tpex_rows(names):
    last = None
    for n in names:
        try:
            raw = json.loads(http_get(TPEX_BASE + n))
            if isinstance(raw, list) and raw:
                return raw, n, None
        except Exception as e:  # noqa: BLE001
            last = f"{n}: {e}"
    return None, None, last or "no data"


def _norm_code(rows):
    """櫃買資料的代號欄位名稱不固定,統一成『公司代號』。"""
    out = []
    for r in rows:
        k = r.get("公司代號") or r.get("SecuritiesCompanyCode") or r.get("Code")
        if k is None:
            kk = find_key(r, "代號") or find_key(r, "Code")
            k = r.get(kk) if kk else None
        r2 = dict(r)
        r2["公司代號"] = str(k).strip() if k is not None else None
        out.append(r2)
    return out


def fetch_tpex_fundamentals(rev_codes, eps_codes):
    res, errs = {}, []
    if rev_codes:
        raw, name, err = _tpex_rows(TPEX_REV)
        if raw is None:
            errs.append(f"TPEx 月營收: {err}")
        else:
            got = parse_revenue(_norm_code(raw), set(rev_codes))
            for c, v in got.items():
                res.setdefault(c, {}).update(v)
            if not got:
                errs.append(f"TPEx {name}: 找不到 {rev_codes}")
    if eps_codes:
        raw, name, err = _tpex_rows(TPEX_EPS)
        if raw is None:
            errs.append(f"TPEx EPS: {err}")
        else:
            got = parse_eps(_norm_code(raw), set(eps_codes))
            for c, v in got.items():
                res.setdefault(c, {}).update(v)
            if not got:
                errs.append(f"TPEx {name}: 找不到 {eps_codes}")
    return res, errs


# ---------- 估值篩選用資料 ----------
def yahoo_year(sym):
    """近一年收盤、52 週高點(Yahoo 非官方介面)。"""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(sym)}?range=1y&interval=1d"
    res = json.loads(http_get(url))["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    closes = [c for c in q["close"] if c is not None]
    highs = [h for h in q["high"] if h is not None]
    if not closes or not highs:
        raise RuntimeError("Yahoo 無資料")
    off = res["meta"].get("gmtoffset", 0)
    date = datetime.fromtimestamp(res["timestamp"][-1] + off, timezone.utc).strftime("%Y-%m-%d")
    return {"close": round(closes[-1], 2), "high52": round(max(highs), 2), "date": date}


def tw_price_year(code):
    last = None
    for suffix in (".TW", ".TWO"):  # 上市 .TW、上櫃 .TWO
        try:
            return yahoo_year(code + suffix)
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"{code}: {last}")


def pick(row, *names):
    for n in names:
        if n in row:
            return row[n]
    return None


def parse_bwibbu(raw, codes):
    """證交所 BWIBBU_ALL:本益比、殖利率、股價淨值比(僅上市股票)。"""
    out = {}
    for r in raw:
        code = pick(r, "Code", "證券代號", "股票代號")
        if code not in codes:
            continue
        out[code] = {
            "pe": num(pick(r, "PEratio", "本益比")),
            "pb": num(pick(r, "PBratio", "股價淨值比")),
            "dy": num(pick(r, "DividendYield", "殖利率(%)")),
        }
    return out


def fetch_screen(codes):
    res = {c: {} for c in codes}
    errs = []
    for c in codes:
        try:
            res[c].update(tw_price_year(c))
        except Exception as e:  # noqa: BLE001
            errs.append(f"篩選 {e}")
    try:
        raw = json.loads(http_get("https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL"))
        for c, v in parse_bwibbu(raw, set(codes)).items():
            res[c].update(v)
    except Exception as e:  # noqa: BLE001
        errs.append(f"BWIBBU_ALL: {e}")
    return res, errs


# ---------- 加權指數近兩年歷史(K 線與成交值) ----------
def yahoo_ohlc(sym="^TWII", rng="2y"):
    """Yahoo 日 K(開高低收,非官方)。"""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(sym)}?range={rng}&interval=1d"
    res = json.loads(http_get(url))["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    off = res["meta"].get("gmtoffset", 0)
    out = []
    for t, o, h, l, c in zip(res["timestamp"], q["open"], q["high"], q["low"], q["close"]):
        if c is None:
            continue
        o, h, l = (c if o is None else o), (c if h is None else h), (c if l is None else l)
        d = datetime.fromtimestamp(t + off, timezone.utc).strftime("%Y-%m-%d")
        out.append([d, round(o, 2), round(h, 2), round(l, 2), round(c, 2)])
    if len(out) < 20:
        raise RuntimeError("Yahoo 加權指數資料不足")
    return out


def merge_rows(old, new, keep=600):
    """依日期合併日 K:新資料蓋掉同日舊資料,但絕不丟掉舊資料裡較新的日期。"""
    m = {r[0]: r for r in (old or [])}
    for r in new or []:
        m[r[0]] = r
    return [m[d] for d in sorted(m)][-keep:]


def yahoo_ohlcv(sym, rng="2y"):
    """個股日 K + 成交量(股)。回傳 [[日期,開,高,低,收,量]]。"""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(sym)}?range={rng}&interval=1d"
    res = json.loads(http_get(url))["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    off = res["meta"].get("gmtoffset", 0)
    out = []
    for t, o, h, l, c, v in zip(res["timestamp"], q["open"], q["high"], q["low"], q["close"], q["volume"]):
        if c is None:
            continue
        o, h, l = (c if o is None else o), (c if h is None else h), (c if l is None else l)
        d = datetime.fromtimestamp(t + off, timezone.utc).strftime("%Y-%m-%d")
        out.append([d, round(o, 2), round(h, 2), round(l, 2), round(c, 2), int(v or 0)])
    if len(out) < 20:
        raise RuntimeError("資料不足")
    return out


def fetch_kline(codes, old):
    """科技研究個股近兩年日 K。失敗的股票保留舊資料。"""
    res = dict(old or {})
    errs = []
    for c in codes:
        last = None
        for suffix in (".TW", ".TWO"):
            try:
                res[c] = merge_rows(res.get(c), yahoo_ohlcv(c + suffix))
                last = None
                break
            except Exception as e:  # noqa: BLE001
                last = e
        if last is not None:
            errs.append(f"K線 {c}: {last}")
        time.sleep(0.3)
    return res, errs


# ---------- 候選觀察名單(自動篩選) ----------
TECH_IND = {"24": "半導體", "25": "電腦週邊", "26": "光電", "27": "通信網路",
            "28": "電子零組件", "29": "電子通路", "30": "資訊服務", "31": "其他電子"}


def tech_industry(r):
    """回傳科技類產業名稱;不是科技業回傳 None。"""
    k = find_key(r, "產業別") or find_key(r, "Industry")
    v = str(r.get(k) or "").strip() if k else ""
    if v in TECH_IND:
        return TECH_IND[v]
    for name in TECH_IND.values():
        if name in v:
            return name
    if v in ("光電業", "半導體業"):
        return v[:-1]
    return None


def cand_rows(raw, mkt):
    out = []
    for r in _norm_code(raw):
        code = r.get("公司代號")
        if not code or not (len(code) == 4 and code.isdigit()):
            continue
        ind = tech_industry(r)
        if not ind:
            continue
        km, ky = find_key(r, "當月營收"), find_key(r, "去年同月增減")
        kc, kcy = find_key(r, "累計", "當月累計營收"), find_key(r, "累計", "前期比較增減")
        kn = find_key(r, "公司名稱") or find_key(r, "公司簡稱")
        out.append({
            "code": code, "name": (r.get(kn) or "").strip() if kn else code, "ind": ind, "mkt": mkt,
            "rev": num(r.get(km)) if km else None, "rev_yoy": num(r.get(ky)) if ky else None,
            "cum_yoy": num(r.get(kcy)) if kcy else None, "month": roc_ym(r.get("資料年月")),
        })
    return out


def kline_stats(rows):
    """由日 K 算:收盤、單日漲跌、20 日漲幅、距 60 日高點、20 日均成交值(億元)。"""
    if len(rows) < 25:
        return None
    c = [r[4] for r in rows]
    last = rows[-60:]
    hi60 = max(r[2] for r in last)
    v20 = sum(r[4] * r[5] for r in rows[-20:]) / 20 / 1e8
    return {
        "close": c[-1], "pct": round((c[-1] / c[-2] - 1) * 100, 2),
        "ret20": round((c[-1] / c[-21] - 1) * 100, 1), "off_hi": round((c[-1] / hi60 - 1) * 100, 1),
        "val20": round(v20, 2), "date": rows[-1][0],
    }


# ---------- 價量訊號(自動篩選,純技術面) ----------
def pv_signals(rows):
    """由日 K 算價量訊號。rows=[[日期,開,高,低,收,量]];資料不足回傳 None。"""
    if len(rows) < 61:
        return None
    c = [r[4] for r in rows]
    h = [r[2] for r in rows]
    lo = [r[3] for r in rows]
    v = [r[5] for r in rows]
    ma20 = sum(c[-20:]) / 20
    ma60 = sum(c[-60:]) / 60
    v20 = sum(v[-21:-1]) / 20            # 不含今日的 20 日均量
    if v20 <= 0:
        return None
    val20 = sum(r[4] * r[5] for r in rows[-20:]) / 20 / 1e8
    prior_hi = max(h[-21:-1])
    prior_lo = min(lo[-21:-1])
    rng = (prior_hi - prior_lo) / c[-1] * 100          # 前 20 日(不含今日)振幅 %
    v5 = sum(v[-5:]) / 5
    sig = {
        "close": c[-1], "pct": round((c[-1] / c[-2] - 1) * 100, 2), "date": rows[-1][0],
        "ret5": round((c[-1] / c[-6] - 1) * 100, 1), "ret20": round((c[-1] / c[-21] - 1) * 100, 1),
        "bias20": round((c[-1] / ma20 - 1) * 100, 1), "off_hi": round((c[-1] / max(h[-60:]) - 1) * 100, 1),
        "vr1": round(v[-1] / v20, 2), "vr5": round(v5 / v20, 2), "rng20": round(rng, 1),
        "val20": round(val20, 2), "above20": c[-1] > ma20, "above60": c[-1] > ma60,
        "ma20_up": ma20 > sum(c[-21:-1]) / 20,
    }
    tags = []
    breakout = c[-1] > prior_hi and sig["pct"] > 0 and sig["vr1"] >= 1.5
    if breakout:
        tags.append("放量突破20日高")
    if rng <= 25 and sig["above20"] and sig["ma20_up"] and sig["vr5"] >= 1.3 and sig["ret20"] <= 20 and sig["pct"] > -2 and not breakout:
        tags.append("盤整後量增轉強")
    sig["tags"] = tags
    # 已經漲很多的,標成追高風險而不是起漲
    sig["extended"] = sig["ret20"] > 40 or sig["bias20"] > 15
    return sig


def fetch_pv(klines, exclude_codes, max_new=350, min_val=1.0):
    """價量訊號:先用已經有的 K 線,再補科技類月營收 ≥1 億元的公司(依營收大到小,最多 max_new 檔)。"""
    errs = []
    names = {}
    pool = []
    try:
        rows = []
        try:
            rows += cand_rows(json.loads(http_get("https://openapi.twse.com.tw/v1/opendata/t187ap05_L")), "市")
        except Exception as e:  # noqa: BLE001
            errs.append(f"價量訊號(上市名單): {e}")
        raw, _n, err = _tpex_rows(TPEX_REV)
        if raw is None:
            errs.append(f"價量訊號(上櫃名單): {err}")
        else:
            rows += cand_rows(raw, "櫃")
        for r in rows:
            names[r["code"]] = r
        pool = sorted([r for r in rows if r["rev"] and r["rev"] >= 100000], key=lambda r: r["rev"], reverse=True)
    except Exception as e:  # noqa: BLE001
        errs.append(f"價量訊號名單: {e}")
    out = {}
    kl = {}
    for src in klines:
        for c, rr in (src or {}).items():
            if rr and c not in kl:
                kl[c] = rr
    n_new = 0
    for r in pool:
        if r["code"] in kl or n_new >= max_new:
            continue
        for suf in ((".TWO", ".TW") if r["mkt"] == "櫃" else (".TW", ".TWO")):
            try:
                kl[r["code"]] = yahoo_ohlcv(r["code"] + suf, "1y")
                break
            except Exception:  # noqa: BLE001
                continue
        n_new += 1
        time.sleep(0.2)
    for c, rr in kl.items():
        try:
            sg = pv_signals(rr)
        except Exception:  # noqa: BLE001
            continue
        if not sg or sg["val20"] < min_val:
            continue
        meta = names.get(c, {})
        sg["name"] = meta.get("name") or c
        sg["ind"] = meta.get("ind") or ""
        sg["mkt"] = meta.get("mkt") or ""
        out[c] = sg
    hit = [dict(code=c, **v) for c, v in out.items() if v["tags"]]
    early = sorted([x for x in hit if not x["extended"]], key=lambda x: (len(x["tags"]), x["vr5"]), reverse=True)[:25]
    ext = sorted([x for x in hit if x["extended"]], key=lambda x: x["ret20"], reverse=True)[:15]
    idx_dates = sorted({v["date"] for v in out.values()})
    res = {
        "asof": idx_dates[-1] if idx_dates else "", "n": len(out), "early": early, "extended": ext,
        "criteria": "全部是價量條件,不看基本面與新聞。放量突破:收盤創近 20 日新高(不含當日)、當日上漲、成交量 ≥ 前 20 日均量 1.5 倍。"
                    "盤整後量增轉強:前 20 日振幅 ≤25%、收盤在 20 日線上且 20 日線上彎、近 5 日均量 ≥ 前 20 日均量 1.3 倍、20 日漲幅 ≤20%。"
                    "20 日漲幅 >40% 或距 20 日線 >15% 者歸入「已大漲」。範圍:科技類且月營收 ≥1 億元、20 日均成交值 ≥1 億元,加上研究清單與候選名單。",
    }
    return res, errs



def fetch_candidates(exclude, top_n=60, min_rev=100000, min_val=0.8):
    """用官方月營收資料找出科技股中營收成長快、但不在研究清單內的公司。"""
    errs = []
    rows = []
    try:
        rows += cand_rows(json.loads(http_get("https://openapi.twse.com.tw/v1/opendata/t187ap05_L")), "市")
    except Exception as e:  # noqa: BLE001
        errs.append(f"候選名單(上市月營收): {e}")
    raw, name, err = _tpex_rows(TPEX_REV)
    if raw is None:
        errs.append(f"候選名單(上櫃月營收): {err}")
    else:
        rows += cand_rows(raw, "櫃")
    if not rows:
        errs.append("候選名單: 沒有取得任何科技業月營收資料(產業別欄位或端點可能有變)")
        return None, {}, errs
    pool = [r for r in rows if r["code"] not in exclude and r["rev_yoy"] is not None
            and r["cum_yoy"] is not None and r["rev"] and r["rev"] >= min_rev
            and r["rev_yoy"] >= 30 and r["cum_yoy"] >= 15]
    for r in pool:
        r["score"] = round(0.5 * min(r["rev_yoy"], 300) + 0.5 * min(r["cum_yoy"], 200), 1)
    pool.sort(key=lambda r: r["score"], reverse=True)
    short = pool[:top_n]
    kl = {}
    got = []
    for r in short:
        order = (".TWO", ".TW") if r["mkt"] == "櫃" else (".TW", ".TWO")
        for suf in order:
            try:
                rows_k = yahoo_ohlcv(r["code"] + suf, "1y")
                st = kline_stats(rows_k)
                if st:
                    r.update(st)
                    kl[r["code"]] = rows_k[-250:]
                    got.append(r)
                break
            except Exception:  # noqa: BLE001
                continue
        time.sleep(0.25)
    got = [r for r in got if r["val20"] >= min_val]
    try:
        funds, ferrs = fetch_tw_fundamentals([r["code"] for r in got])
    except Exception as e:  # noqa: BLE001
        funds, ferrs = {}, [str(e)]
    for r in got:
        f = funds.get(r["code"], {})
        eps, per = f.get("eps"), f.get("eps_period") or ""
        r["eps"], r["eps_period"] = eps, per
        q = int(per[-1]) if per[-5:-1] == "Q" or per[-2:-1] == "Q" else None
        if eps and eps > 0 and q:
            r["pe"] = round(r["close"] / (eps * 4 / q), 1)
        else:
            r["pe"] = None
    growth = sorted(got, key=lambda r: r["score"], reverse=True)[:15]
    early = [r for r in sorted(got, key=lambda r: r["score"], reverse=True)
             if r["ret20"] <= 15 and r["off_hi"] >= -25][:10]
    keep = {r["code"] for r in growth} | {r["code"] for r in early}
    res = {
        "asof": datetime.now(TPE).strftime("%Y-%m-%d"), "pool": len(pool),
        "criteria": "科技類股(半導體、電腦週邊、光電、通信網路、電子零組件、電子通路、資訊服務、其他電子);"
                    "最新月營收年增 ≥30%、累計營收年增 ≥15%、月營收 ≥1 億元、20 日均成交值 ≥0.8 億元;"
                    "排除已在科技研究與估值篩選內的股票。",
        "growth": [{k: v for k, v in r.items() if k not in ("score",)} for r in growth],
        "early": [{k: v for k, v in r.items() if k not in ("score",)} for r in early],
    }
    return res, {c: kl[c] for c in keep if c in kl}, errs + ferrs


# ---------- 族群強弱(用成交資料自動算,不看新聞) ----------
IND_NAMES = {"01": "水泥", "02": "食品", "03": "塑膠", "04": "紡織", "05": "電機機械", "06": "電器電纜",
             "08": "玻璃陶瓷", "09": "造紙", "10": "鋼鐵", "11": "橡膠", "12": "汽車", "14": "建材營造",
             "15": "航運", "16": "觀光餐旅", "17": "金融保險", "18": "貿易百貨", "20": "其他", "21": "化學",
             "22": "生技醫療", "23": "油電燃氣", "24": "半導體", "25": "電腦週邊", "26": "光電",
             "27": "通信網路", "28": "電子零組件", "29": "電子通路", "30": "資訊服務", "31": "其他電子",
             "35": "綜合", "36": "運動休閒", "37": "居家生活"}


def ind_name(v):
    v = str(v or "").strip()
    if v in IND_NAMES:
        return IND_NAMES[v]
    return v[:-1] if v.endswith("業") and len(v) > 2 else (v or "其他")


def fetch_all_quotes(date_iso):
    """證交所某日全部上市個股收盤(MI_INDEX)。回傳 {代號: {name,close,pct,value(元)}}。"""
    d = date_iso.replace("-", "")
    urls = [f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={d}&type=ALLBUT0999&response=json",
            f"https://www.twse.com.tw/exchangeReport/MI_INDEX?response=json&date={d}&type=ALLBUT0999"]
    last = None
    for u in urls:
        try:
            j = json.loads(http_get(u))
            tables = j.get("tables") or ([{"fields": j.get("fields9"), "data": j.get("data9")}] if j.get("data9") else [])
            for t in tables:
                f = t.get("fields") or []
                if "證券代號" in f and "收盤價" in f and "成交金額" in f:
                    ix = {n: f.index(n) for n in f}
                    out = {}
                    for r in t.get("data") or []:
                        code = str(r[ix["證券代號"]]).strip()
                        if not (len(code) == 4 and code.isdigit()):
                            continue
                        close = num(r[ix["收盤價"]])
                        diff = num(r[ix["漲跌價差"]]) if "漲跌價差" in ix else None
                        sg = str(r[ix["漲跌(+/-)"]]) if "漲跌(+/-)" in ix else ""
                        if diff is None or close is None or not close:
                            continue
                        if "-" in sg or "green" in sg:
                            diff = -abs(diff)
                        else:
                            diff = abs(diff)
                        prev = close - diff
                        if prev <= 0:
                            continue
                        out[code] = {"name": str(r[ix["證券名稱"]]).strip(), "close": close,
                                     "pct": round(diff / prev * 100, 2), "value": num(r[ix["成交金額"]]) or 0}
                    if out:
                        return out
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"MI_INDEX {d}: {last}")


def industry_map():
    raw = json.loads(http_get("https://openapi.twse.com.tw/v1/opendata/t187ap05_L"))
    m = {}
    for r in raw:
        code = str(r.get("公司代號") or "").strip()
        k = find_key(r, "產業別")
        if code and k:
            m[code] = ind_name(r.get(k))
    return m


def group_strength(kline, groups):
    """我的研究主題:用日 K 算 1/5/20 日平均報酬、量比、站上月線家數。"""
    out = []
    for g in groups:
        rows = []
        for st in g.get("stocks", []):
            k = kline.get(st["code"])
            if not k or len(k) < 22:
                continue
            c = [r[4] for r in k]
            v = [r[5] for r in k]
            ma20 = sum(c[-20:]) / 20
            rows.append({"code": st["code"], "name": st["name"], "r1": (c[-1] / c[-2] - 1) * 100,
                         "r5": (c[-1] / c[-6] - 1) * 100, "r20": (c[-1] / c[-21] - 1) * 100,
                         "vr": (sum(v[-5:]) / 5) / max(sum(v[-20:]) / 20, 1), "above": c[-1] > ma20})
        if rows:
            n = len(rows)
            out.append({"id": g["id"], "name": g["name"], "n": n,
                        "r1": round(sum(x["r1"] for x in rows) / n, 2), "r5": round(sum(x["r5"] for x in rows) / n, 1),
                        "r20": round(sum(x["r20"] for x in rows) / n, 1),
                        "vr": round(sum(x["vr"] for x in rows) / n, 2), "above": sum(1 for x in rows if x["above"]),
                        "stocks": [{"code": x["code"], "name": x["name"], "r1": round(x["r1"], 2)} for x in rows]})
    out.sort(key=lambda g: g["r5"], reverse=True)
    for g in out:
        g["asof"] = max((kline[x["code"]][-1][0] for x in g["stocks"] if x["code"] in kline), default=None)
    return out


def fetch_strength(date_iso, old):
    """依證交所當日全部上市個股成交資料,算各產業強弱與強勢個股。"""
    quotes = fetch_all_quotes(date_iso)
    imap = industry_map()
    total_val = sum(q["value"] for q in quotes.values()) or 1
    inds = {}
    for code, q in quotes.items():
        inds.setdefault(imap.get(code, "其他"), []).append((code, q))
    rows = []
    for name, items in inds.items():
        n = len(items)
        if n < 5:
            continue
        val = sum(q["value"] for _, q in items)
        avg = sum(q["pct"] for _, q in items) / n
        wavg = sum(q["pct"] * q["value"] for _, q in items) / val if val else 0
        top = sorted(items, key=lambda x: x[1]["value"], reverse=True)[:3]
        rows.append({"name": name, "n": n, "avg": round(avg, 2), "wavg": round(wavg, 2),
                     "up": sum(1 for _, q in items if q["pct"] > 0), "limit": sum(1 for _, q in items if q["pct"] >= 9.5),
                     "value": round(val / 1e8, 1), "share": round(val / total_val * 100, 1),
                     "top": [{"code": c, "name": q["name"], "pct": q["pct"]} for c, q in top]})
    hist = dict((old or {}).get("hist") or {})
    hist[date_iso] = {r["name"]: r["avg"] for r in rows}
    for d in sorted(hist)[:-30]:
        hist.pop(d, None)
    days = sorted(hist)[-5:]
    for r in rows:
        r["r5"] = round(sum(hist[d].get(r["name"], 0) for d in days), 1)
        r["days5"] = len(days)
    rows.sort(key=lambda r: r["wavg"], reverse=True)
    hot = sorted(((c, q) for c, q in quotes.items() if q["value"] >= 1e8 and q["pct"] >= 5),
                 key=lambda x: x[1]["pct"], reverse=True)[:30]
    hot_rows = [{"code": c, "name": q["name"], "ind": imap.get(c, "其他"), "close": q["close"], "pct": q["pct"],
                 "value": round(q["value"] / 1e8, 1)} for c, q in hot]
    return {"date": date_iso, "n": len(quotes), "up": sum(1 for q in quotes.values() if q["pct"] > 0),
            "down": sum(1 for q in quotes.values() if q["pct"] < 0),
            "limit": sum(1 for q in quotes.values() if q["pct"] >= 9.5), "industries": rows, "hot": hot_rows,
            "hist": hist}


def month_firsts(n, today=None):
    today = today or datetime.now(TPE).date()
    cur = today.replace(day=1)
    out = []
    for _ in range(n):
        out.append(cur)
        cur = (cur - timedelta(days=1)).replace(day=1)
    return list(reversed(out))


def parse_fmtqik_month(rows):
    """FMTQIK 一個月的資料 -> {日期: (成交金額, 收盤指數)}"""
    out = {}
    for r in rows:
        try:
            out[roc_to_iso(r[0])] = (num(r[2]), num(r[4]))
        except Exception:  # noqa: BLE001
            continue
    return out


def fetch_history(old, months=25):
    """成交值、收盤來自證交所 FMTQIK(每月一次請求,只補缺的月份);K 線來自 Yahoo。"""
    errs = []
    turn = {d: v for d, v in (old or {}).get("turnover", [])}
    close = {d: v for d, v in (old or {}).get("close", [])}
    firsts = month_firsts(months)
    recent = {f.strftime("%Y-%m") for f in firsts[-2:]}
    for f in firsts:
        key = f.strftime("%Y-%m")
        have = sum(1 for d in turn if d.startswith(key))
        if key not in recent and have >= 10:
            continue
        rows = fmtqik_rows(f)
        if not rows:
            errs.append(f"成交值 {key} 無資料")
            continue
        for d, (v, c) in parse_fmtqik_month(rows).items():
            if v is not None:
                turn[d] = v
            if c is not None:
                close[d] = c
        time.sleep(1.2)  # 避免被證交所限流
    ohlc = (old or {}).get("ohlc", [])
    try:
        ohlc = merge_rows(ohlc, yahoo_ohlc())
    except Exception as e:  # noqa: BLE001
        errs.append(f"K 線(Yahoo): {e}")
    cutoff = firsts[0].isoformat()
    hist = {
        "ohlc": [r for r in ohlc if r[0] >= cutoff],
        "turnover": sorted([d, v] for d, v in turn.items() if d >= cutoff),
        "close": sorted([d, v] for d, v in close.items() if d >= cutoff),
    }
    return hist, errs


# ---------- 美股 ----------
def yahoo_quote(sym):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(sym)}?range=10d&interval=1d"
    res = json.loads(http_get(url))["chart"]["result"][0]
    pts = [
        (t, c)
        for t, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"])
        if c is not None
    ]
    if len(pts) < 2:
        raise RuntimeError("Yahoo 資料不足")
    off = res["meta"].get("gmtoffset", 0)
    (_, c0), (t1, c1) = pts[-2], pts[-1]
    date = datetime.fromtimestamp(t1 + off, timezone.utc).strftime("%Y-%m-%d")
    return make_quote(c1, c0, date)


def stooq_quote(sym):
    s = STOOQ_MAP.get(sym, sym.lower() + ".us")
    text = http_get(f"https://stooq.com/q/d/l/?s={quote(s)}&i=d")
    rows = [r for r in csv.DictReader(io.StringIO(text)) if num(r.get("Close")) is not None]
    if len(rows) < 2:
        raise RuntimeError("Stooq 資料不足")
    return make_quote(num(rows[-1]["Close"]), num(rows[-2]["Close"]), rows[-1]["Date"])


def us_quote(sym):
    try:
        return yahoo_quote(sym)
    except Exception as e:  # noqa: BLE001
        print(f"  {sym}: Yahoo 失敗({e}),改用 Stooq")
        return stooq_quote(sym)


def fetch_us(symbols):
    indices, stocks, errs = [], [], []
    for sym, name in US_INDICES:
        try:
            q = us_quote(sym)
            q.update(symbol=sym, name=name)
            indices.append(q)
        except Exception as e:  # noqa: BLE001
            errs.append(f"{sym}: {e}")
    for sym in symbols:
        try:
            q = us_quote(sym)
            q.update(symbol=sym, name=sym)
            stocks.append(q)
        except Exception as e:  # noqa: BLE001
            errs.append(f"{sym}: {e}")
    return indices, stocks, errs


# ---------- 主程式 ----------
def load_old():
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            text = f.read().strip()
        return json.loads(text[len(PREFIX):].rstrip(";"))
    except Exception:  # noqa: BLE001
        return {}


def main():
    with open(WATCH_FILE, encoding="utf-8") as f:
        watch = json.load(f)
    data = load_old()
    data.setdefault("tw", {})
    data.setdefault("us", {})
    errors = []

    print("台股指數…")
    try:
        data["tw"]["index"] = fetch_tw_index()
    except Exception as e:  # noqa: BLE001
        errors.append(f"台股指數: {e}")

    print("台股個股…")
    try:
        watchlist, top = fetch_tw_stocks(watch.get("tw", []))
        data["tw"]["stocks"], data["tw"]["top"] = watchlist, top
        data["tw"]["stocks_date"] = STOCK_DATE[0]
    except Exception as e:  # noqa: BLE001
        errors.append(f"台股個股: {e}")

    print("科技研究標的(股價、月營收、EPS)…")
    rcodes = watch.get("research", [])
    if rcodes:
        try:
            quotes, _ = fetch_tw_stocks(rcodes)
            res = {q["code"]: {k: q[k] for k in ("close", "change", "pct")} for q in quotes}
            funds, ferrs = fetch_tw_fundamentals(rcodes)
            for c, v in funds.items():
                res.setdefault(c, {}).update(v)
            # 上櫃股票不在證交所資料內,改用 Yahoo 補收盤價
            for c in rcodes:
                if c in res and res[c].get("close") is not None:
                    continue
                for suffix in (".TWO", ".TW"):
                    try:
                        q = yahoo_quote(c + suffix)
                        res.setdefault(c, {}).update({k: q[k] for k in ("close", "change", "pct")})
                        break
                    except Exception as e:  # noqa: BLE001
                        last = e
                else:
                    errors.append(f"研究標的 {c} 股價: {last}")
            data["tw"]["research"] = res
            errors += ferrs
        except Exception as e:  # noqa: BLE001
            errors.append(f"科技研究標的: {e}")

    print("加權指數歷史…")
    try:
        data["history"], herrs = fetch_history(data.get("history"))
        errors += herrs
    except Exception as e:  # noqa: BLE001
        errors.append(f"加權指數歷史: {e}")

    kcodes = sorted(set(watch.get("research", [])) | set(watch.get("screen", [])) | set(watch.get("tw", [])))
    if kcodes:
        print("個股 K 線…")
        try:
            data["kline"], kerrs = fetch_kline(kcodes, data.get("kline"))
            errors += kerrs
        except Exception as e:  # noqa: BLE001
            errors.append(f"個股K線: {e}")

    # 證交所個股資料常比大盤晚更新:K 線(Yahoo)有較新的一根時,以 K 線為準
    idx_date = (data["tw"].get("index") or {}).get("date")
    kl = data.get("kline") or {}
    sd = STOCK_DATE[0] or data["tw"].get("stocks_date")
    ldates = sorted({r[-1][0] for r in kl.values() if r})
    if idx_date and ldates and ldates[-1] < idx_date:
        errors.append(f"個股 K 線最新只到 {ldates[-1]},大盤已到 {idx_date}(Yahoo 尚未提供,下次更新會補上)")
    for c, rows in kl.items():
        q = kline_quote(rows)
        if not q:
            continue
        if sd is None or rows[-1][0] > sd or rows[-1][0] == idx_date:
            data["tw"].setdefault("research", {}).setdefault(c, {}).update(q)
            for it in data["tw"].get("stocks", []):
                if it.get("code") == c:
                    it.update(q)

    print("候選觀察名單…")
    try:
        excl = set(watch.get("research", [])) | set(watch.get("screen", [])) | set(watch.get("tw", []))
        cres, ckl, cerrs = fetch_candidates(excl)
        errors += cerrs
        if cres:
            data["candidates"], data["cand_kline"] = cres, ckl
    except Exception as e:  # noqa: BLE001
        errors.append(f"候選名單: {e}")

    print("價量訊號…")
    try:
        pvres, pverrs = fetch_pv([data.get("kline"), data.get("cand_kline")], None)
        errors += pverrs
        if pvres and pvres["n"]:
            data["pv"] = pvres
    except Exception as e:  # noqa: BLE001
        errors.append(f"價量訊號: {e}")

    print("族群強弱…")
    try:
        if idx_date:
            st = fetch_strength(idx_date, data.get("strength"))
            try:
                rj = open(RESEARCH_FILE, encoding="utf-8").read()
                groups = json.loads(rj[rj.index("{"):rj.rindex("}") + 1]).get("groups", [])
            except Exception:  # noqa: BLE001
                groups = []
            st["groups"] = group_strength(data.get("kline") or {}, groups)
            data["strength"] = st
    except Exception as e:  # noqa: BLE001
        errors.append(f"族群強弱: {e}")

    scodes = watch.get("screen", [])
    if scodes:
        print("預收款×估值篩選標的…")
        try:
            sres, serrs = fetch_screen(scodes)
            data["screen"] = sres
            errors += serrs
        except Exception as e:  # noqa: BLE001
            errors.append(f"篩選標的: {e}")

    print("美股…")
    indices, stocks, errs = fetch_us(watch.get("us", []))
    if indices:
        data["us"]["indices"] = indices
        data["us"]["date"] = max(q["date"] for q in indices)
    if stocks:
        data["us"]["stocks"] = stocks
    errors += errs

    data["errors"] = errors
    data["updated"] = datetime.now(TPE).isoformat(timespec="seconds")
    data["seed"] = False

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        f.write(PREFIX + json.dumps(data, ensure_ascii=False, indent=2) + ";\n")
    print("完成。錯誤:", errors or "無")
    # 全部失敗才讓排程標示為失敗,方便你收到通知
    if not data["tw"].get("index") and not data["us"].get("indices"):
        sys.exit(1)


if __name__ == "__main__":
    main()
