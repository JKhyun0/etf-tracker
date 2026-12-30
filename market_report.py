# -*- coding: utf-8 -*-
"""
아침 시장 리포트: 수집(collect) → 리포트 생성 → 텔레그램 요약(notify)

  1. 국내 거래대금 급증 종목     (KRX 정보데이터시스템, pykrx)
  2. 미국 섹터 ETF 성과          (Yahoo Finance)
  3. 국내 섹터 ETF 성과          (네이버 금융, KRX가 예비 / 30분봉은 Yahoo Finance)
  4. 미국 52주 신고가, 장중 고가 (Yahoo Finance, 종목 목록은 Nasdaq이 예비)
  5. 국내 52주 신고가, 종가      (KRX)

화~금 아침은 일간, 토요일 아침은 주간 종합입니다.
필요 Secrets: KRX_ID, KRX_PW, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
"""
import datetime as dt
import glob
import html
import json
import os
import re
import sys
import time
import traceback

# ── 바꿔도 되는 기준값 ───────────────────────────────
PAGE_URL = "https://claude.ai/artifact/Aw44dy3XdBWxdgxbCacC47"      # '이유'까지 채워진 리포트 페이지
SURGE_MIN = 500e8              # 거래대금 급증: 하루 최소 거래대금(원)
SURGE_X = 3.0                  # 거래대금 급증: 직전 20거래일 평균 대비 배수
SURGE_MAX = 15                 # 표에 보여줄 최대 종목 수
KR_MIN_CAP = 2000e8            # 국내 신고가: 최소 시가총액(원)
US_MIN_CAP = 10e9              # 미국 신고가: 최소 시가총액(달러)
CARDS = {"daily": 6, "weekly": 9}   # 주목 종목 카드 수(시총 순)
COLLECT_AT, NOTIFY_AT = (6, 20), (8, 5)   # 한국시간
# ─────────────────────────────────────────────────────

BASE = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(BASE, "data", "market")
KR_DIR = os.path.join(DIR, "kr")
REPORT = os.path.join(DIR, "report.json")
KST = dt.timezone(dt.timedelta(hours=9))
ETFS = [("XLC", "커뮤니케이션"), ("XLE", "에너지"), ("XLI", "산업재"), ("XLF", "금융"),
        ("XLRE", "부동산"), ("XLV", "헬스케어"), ("XLU", "유틸리티"), ("XLB", "소재"),
        ("XLY", "경기소비재"), ("XLP", "필수소비재"), ("XLK", "기술")]
# 국내 섹터 ETF: (종목코드, 섹터, ETF 이름). 줄을 더하거나 빼면 리포트에 그대로 반영됩니다.
KR_ETFS = [("091160", "반도체", "KODEX 반도체"), ("305720", "2차전지", "KODEX 2차전지산업"),
           ("091180", "자동차", "KODEX 자동차"), ("466920", "조선", "SOL 조선TOP3플러스"),
           ("449450", "방산", "PLUS K방산"), ("421320", "우주항공", "PLUS 우주항공"),
           ("434730", "원자력", "HANARO 원자력iSelect"),
           ("487240", "전력기기", "KODEX AI전력핵심설비"), ("445290", "로봇", "KODEX 로봇액티브"),
           ("244580", "바이오", "KODEX 바이오"), ("091170", "은행", "KODEX 은행"),
           ("102970", "증권", "KODEX 증권"), ("140700", "보험", "KODEX 보험"),
           ("117700", "건설", "KODEX 건설"), ("117680", "철강", "KODEX 철강"),
           ("117460", "에너지화학", "KODEX 에너지화학"), ("228790", "화장품", "TIGER 화장품"),
           ("157490", "소프트웨어", "TIGER 소프트웨어"), ("300950", "게임", "KODEX 게임산업"),
           ("266360", "K콘텐츠", "KODEX K콘텐츠"), ("266410", "필수소비재", "KODEX 필수소비재")]
US_SECTOR = {"Technology": "기술", "Finance": "금융", "Health Care": "헬스케어",
             "Consumer Discretionary": "경기소비재", "Consumer Staples": "필수소비재",
             "Industrials": "산업재", "Energy": "에너지", "Utilities": "유틸리티",
             "Real Estate": "부동산", "Basic Materials": "소재",
             "Telecommunications": "통신", "Miscellaneous": "기타"}

YAHOO_SECTOR = {"Technology": "기술", "Financial Services": "금융", "Healthcare": "헬스케어",
                "Consumer Cyclical": "경기소비재", "Consumer Defensive": "필수소비재",
                "Industrials": "산업재", "Energy": "에너지", "Utilities": "유틸리티",
                "Real Estate": "부동산", "Basic Materials": "소재", "Communication Services": "커뮤니케이션"}


def now():
    return dt.datetime.now(KST)


def load(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def wait_until(hm):
    n = now()
    left = (n.replace(hour=hm[0], minute=hm[1], second=0) - n).total_seconds()
    if left > 0:
        print(f"[대기] 한국시간 {hm[0]:02d}:{hm[1]:02d}까지 {left/60:.0f}분", flush=True)
        time.sleep(left)


# ── 실행 여부 ────────────────────────────────────────
def gate_decision(n, event, done_date):
    """(실행 여부, 대기 필요 여부)"""
    if event == "workflow_dispatch":
        return True, False
    if n.weekday() not in (1, 2, 3, 4, 5) or done_date == n.date().isoformat():
        return False, False
    t = (n.hour, n.minute)
    if t < (1, 30) or t >= (14, 0):
        return False, False
    return True, t < COLLECT_AT


def gate():
    n = now()
    go, wait = gate_decision(n, os.getenv("GITHUB_EVENT_NAME", "workflow_dispatch"),
                             (load(REPORT) or {}).get("run_date"))
    print(f"[확인] 한국시간 {n:%m/%d %H:%M} → {'실행' if go else '건너뜀'}")
    if go and wait:
        wait_until(COLLECT_AT)
    out = os.getenv("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"go={'yes' if go else 'no'}\n")


# ── 국내 ─────────────────────────────────────────────
def kr_update():
    """전 종목 일별 종가·거래대금을 날짜별 파일로 저장(첫 실행은 약 14개월 소급)."""
    from pykrx import stock
    os.makedirs(KR_DIR, exist_ok=True)
    hol_path = os.path.join(DIR, "kr_holidays.json")
    hol = set(load(hol_path, []))
    n = now()
    end = n.date() if n.hour >= 18 else n.date() - dt.timedelta(days=1)
    have = {os.path.basename(p)[:8] for p in glob.glob(KR_DIR + "/*.csv.gz")}
    days = [end - dt.timedelta(days=i) for i in range(400, -1, -1)]
    todo = [d.strftime("%Y%m%d") for d in days if d.weekday() < 5]
    todo = [d for d in todo if d not in have and d not in hol]
    print(f"[국내] 새로 받을 날짜 {len(todo)}일", flush=True)
    empty, errors = [], []
    for i, d in enumerate(todo):
        df = None
        for k in range(3):
            try:
                df = stock.get_market_ohlcv_by_ticker(d, market="ALL")
                break
            except Exception as e:
                err = e
                time.sleep(3 * (k + 1))
        else:
            errors.append(f"{d}: {err}")
            if len(errors) >= 5 and i < 10:
                break
            continue
        if df is None or df.empty or not (df["거래대금"] > 0).any():
            empty.append(d)
        else:
            df = df[df["종가"] > 0][["종가", "거래대금", "등락률"]].round({"등락률": 2})
            df.index.name = "code"
            df.columns = ["close", "value", "chg"]
            df.to_csv(os.path.join(KR_DIR, f"{d}.csv.gz"),
                      compression={"method": "gzip", "mtime": 0})
            have.add(d)
        if i % 25 == 0:
            print(f"  {d} ({i+1}/{len(todo)})", flush=True)
        time.sleep(0.7)
    if errors:
        print("[경고] KRX 수집 실패:", errors[:3])
    if have:   # 이후 거래일 데이터가 있는데 비어 있으면 휴장일로 확정
        hol |= {d for d in empty if d < max(have)}
        save(hol_path, sorted(hol))
    if len(have) < 60:
        raise RuntimeError("KRX 데이터를 받지 못했습니다. KRX_ID / KRX_PW와 비밀번호 만료 여부를 확인하세요.")


def kr_frames():
    import pandas as pd
    files = sorted(glob.glob(KR_DIR + "/*.csv.gz"))[-271:]
    parts = {}
    for p in files:
        parts[os.path.basename(p)[:8]] = pd.read_csv(p, dtype={"code": str}).set_index("code")
    f = {c: pd.DataFrame({d: x[c] for d, x in parts.items()}).T.sort_index()
         for c in ("close", "value", "chg")}
    return adjust(f["close"], f["chg"]), f["value"].fillna(0), f["chg"]


def adjust(close, chg):
    """액면분할·증자 등으로 끊긴 과거 종가를 보정. KRX 등락률은 조정된 기준가로 계산된다."""
    prev = close.ffill().shift(1)
    ratio = close / (1 + chg / 100) / prev
    ratio = ratio.where((ratio - 1).abs() > 0.03, 1.0).fillna(1.0)
    after = ratio.iloc[::-1].cumprod().iloc[::-1].shift(-1).fillna(1.0)
    return close * after


def kr_info(day):
    from pykrx import stock
    info = {}
    for m, label in (("KOSPI", "코스피"), ("KOSDAQ", "코스닥")):
        df = stock.get_market_sector_classifications(day, m)
        for code, r in (df.set_index("종목코드") if "종목코드" in df.columns else df).iterrows():
            code, name = str(code), str(r["종목명"])
            if code.endswith("0") and "스팩" not in name:   # 우선주·스팩 제외
                info[code] = {"name": name, "market": label, "sector": str(r["업종명"]),
                              "cap": float(r["시가총액"])}
    if len(info) < 1000:
        raise RuntimeError(f"KRX 업종 정보가 부족합니다({len(info)}종목).")
    return info


def size_label(cap):
    return "대형주" if cap >= 10e12 else "중형주" if cap >= 2e12 else "소형주"


def kr_surge(close, value, chg, info, week):
    codes = [c for c in close.columns if c in info]
    value, close = value[codes], close[codes]
    listed = close.notna().cumsum().shift(1).fillna(0)
    avg = value.where(close.notna()).rolling(20, min_periods=5).mean().shift(1)
    rows = {}
    for d in week:
        v = value.loc[d]
        new = (listed.loc[d] == 0) & (close.index.get_loc(d) > 20)
        hit = (v >= SURGE_MIN) & ((v >= SURGE_X * avg.loc[d]) | new)
        for c in v.index[hit]:
            r = rows.setdefault(c, {"code": c, "days": [], "x": None, "ipo": False})
            r["days"].append(d)
            r["ipo"] |= bool(new[c])
            if not new[c]:
                r["x"] = max(r["x"] or 0, round(float(v[c] / avg.loc[d, c]), 1))
    out, last = [], week[-1]
    for c, r in rows.items():
        i = info[c]
        first = close.at[r["days"][0], c]
        r.update(name=i["name"], market=i["market"], sector=i["sector"], size=size_label(i["cap"]),
                 value=float(value.loc[week, c].sum()), price=float(close[c].ffill().at[last]),
                 chg=float(chg.at[last, c]) if len(week) == 1 else
                 round((close[c].ffill().at[last] / first - 1) * 100, 1))
        out.append(r)
    out.sort(key=lambda r: -r["value"])
    return out


def thin(vals, n=90):
    vals = [float(v) for v in vals if v == v]
    if len(vals) > n:
        step = (len(vals) - 1) / (n - 1)
        vals = [vals[round(i * step)] for i in range(n)]
    return [float(f"{v:.5g}") for v in vals]


def period_chg(s, week):
    """주간은 직전 주 마지막 종가 대비, 일간은 전일 대비(%)."""
    s = s.dropna()
    before = s[s.index < week[0]]
    base = before.iloc[-1] if len(before) else s.iloc[0]
    return round(float(s.iloc[-1] / base - 1) * 100, 2)


def sector_summary(rows):
    g = {}
    for r in rows:
        g.setdefault(r["sector"], []).append(r["name"] if "market" in r else r["code"])
    return [{"name": k, "count": len(v), "names": v}
            for k, v in sorted(g.items(), key=lambda x: -len(x[1]))]


def kr_highs(close, value, info, week, mode):
    from pykrx import stock
    codes = [c for c in close.columns if c in info and info[c]["cap"] >= KR_MIN_CAP]
    close = close[codes]
    prior = close.shift(1).rolling(250, min_periods=20).max()
    high = (close > prior) & (value[codes] > 0)
    out = []
    for c in codes:
        if not high.loc[week, c].any():
            continue
        s, i = close[c].dropna(), info[c]
        out.append({"code": c, "name": i["name"], "market": i["market"], "sector": i["sector"],
                    "cap": i["cap"], "price": float(s.iloc[-1]), "chg": period_chg(s, week),
                    "hits": int(high.loc[week, c].sum()), "short": len(s) < 240,
                    "line": thin(s.iloc[-250:])})
    out.sort(key=lambda r: -r["cap"])
    for r in out[:CARDS[mode]]:      # 카드 종목만 상장 이후 전체 기록과 비교
        try:
            h = stock.get_market_ohlcv_by_date("19900101", week[-1], r["code"])["종가"]
            r["ath"] = len(h) > 0 and float(h.loc[h.index >= week[0]].max()) >= float(h.max())
        except Exception as e:
            print(f"[경고] {r['name']} 전체 기간 시세 확인 실패: {e}")
        time.sleep(0.5)
    return out


# ── 미국 ─────────────────────────────────────────────
def yahoo_rows():
    """Yahoo 종목 검색으로 시총 기준 이상 미국 상장 종목을 섹터별로 받는다."""
    import yfinance as yf
    Q = yf.EquityQuery
    rows = []
    for sector in YAHOO_SECTOR:
        q = Q("and", [Q("eq", ["region", "us"]),
                      Q("is-in", ["exchange", "NMS", "NYQ", "NGM", "NCM", "ASE"]),
                      Q("eq", ["sector", sector]),
                      Q("gte", ["intradaymarketcap", US_MIN_CAP])])
        off, total = 0, 1
        while off < total:
            for k in range(3):
                try:
                    r = yf.screen(q, offset=off, size=250, sortField="intradaymarketcap", sortAsc=False)
                    break
                except Exception:
                    if k == 2:
                        raise
                    time.sleep(10 * (k + 1))
            quotes, total = r.get("quotes") or [], int(r.get("total") or 0)
            for x in quotes:
                sym = x.get("symbol") or ""
                if x.get("quoteType", "EQUITY") == "EQUITY" and not re.search(r"-(P[A-Z]?|W[ST]?|UN?|RI?)$", sym):
                    rows.append({"symbol": sym, "name": x.get("longName") or x.get("shortName") or sym,
                                 "marketCap": x.get("marketCap"), "sector": sector})
            if not quotes:
                break
            off += len(quotes)
            time.sleep(1)
    return rows


def nasdaq_rows():
    import requests
    ua = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
          "Accept": "application/json, text/plain, */*"}
    r = requests.get("https://api.nasdaq.com/api/screener/stocks"
                     "?tableonly=true&limit=25&download=true", headers=ua, timeout=30)
    r.raise_for_status()
    return r.json()["data"]["rows"]


def us_universe():
    """종목 목록: Yahoo → Nasdaq → 마지막으로 성공한 목록 순으로 시도."""
    path = os.path.join(DIR, "us_universe.json")
    fails = []
    for name, get in (("Yahoo", yahoo_rows), ("Nasdaq", nasdaq_rows)):
        try:
            uni = parse_universe(get())
            if len(uni) < 300:
                raise RuntimeError(f"종목 수 부족: {len(uni)}")
            save(path, {"date": now().date().isoformat(), "source": name, "rows": uni})
            print(f"[미국] 종목 목록 {len(uni)}개 ({name})")
            return uni
        except Exception as e:
            print(f"[경고] {name} 종목 목록 실패: {e}", flush=True)
            fails.append(f"{name}: {str(e)[:80]}")
    old = load(path)
    if not old:
        raise RuntimeError("종목 목록을 받지 못함 (" + " / ".join(fails) + ")")
    print(f"[경고] {old['date']} 목록 사용")
    return old["rows"]


def parse_universe(rows):
    skip = ("Preferred", "Warrant", "Notes", "Unit", "Right", "Debenture", "% ")
    out, seen = {}, set()
    for x in sorted(rows, key=lambda x: -float(x.get("marketCap") or 0)):
        cap = float(x.get("marketCap") or 0)
        sym, name = x["symbol"].strip(), x["name"].strip()
        if cap < US_MIN_CAP or "^" in sym or any(k in name for k in skip):
            continue
        short = name
        for cut in (" Class ", " Common ", " Ordinary ", " American Depositary", " Capital Stock"):
            short = short.split(cut)[0]
        if short in seen:            # 같은 회사의 다른 클래스는 하나만
            continue
        seen.add(short)
        out[sym.replace("/", "-").replace(".", "-")] = {
            "name": short.strip(" ,"), "cap": cap,
            "sector": {**US_SECTOR, **YAHOO_SECTOR}.get((x.get("sector") or "").strip(), "기타")}
    return out


def yf_get(tickers, **kw):
    """시세 다운로드. 빠진 종목은 천천히 다시 받는다."""
    import pandas as pd
    import yfinance as yf
    parts, missing = [], list(tickers)
    for rnd in range(3):
        size = 100 if rnd == 0 else 25
        for i in range(0, len(missing), size):
            try:
                df = yf.download(missing[i:i + size], auto_adjust=False, progress=False,
                                 group_by="column", threads=rnd == 0, **kw)
            except Exception as e:
                print(f"[경고] Yahoo 다운로드 오류: {e}")
                df = None
            if df is not None and len(df):
                ok = [t for t in df["Close"].columns if df["Close"][t].notna().any()]
                if ok:
                    parts.append(df.loc[:, [(f, t) for f in ("High", "Close") for t in ok]])
            time.sleep(1)
        got = {t for d in parts for t in d["Close"].columns}
        missing = [t for t in tickers if t not in got]
        if not missing:
            break
        print(f"[안내] Yahoo 시세 누락 {len(missing)}종목 재시도: {missing[:8]}", flush=True)
        time.sleep(20 * (rnd + 1))
    if not parts:
        raise RuntimeError("Yahoo Finance에서 시세를 받지 못했습니다.")
    return pd.concat(parts, axis=1).sort_index()


def ymd_index(df):
    df = df.copy()
    df.index = [x.strftime("%Y%m%d") for x in df.index]
    return df


def us_highs(high, close, uni, week, mode):
    prior = high.shift(1).rolling(251, min_periods=10).max()
    hit = high > prior
    out = []
    for t in high.columns:
        if t not in uni or not hit.loc[week, t].any():
            continue
        s, u = close[t].dropna(), uni[t]
        if s.empty or s.index[-1] < week[-1]:
            continue
        out.append({"code": t, "name": u["name"], "sector": u["sector"], "cap": u["cap"],
                    "price": round(float(s.iloc[-1]), 2), "chg": period_chg(s, week),
                    "hits": int(hit.loc[week, t].sum()), "short": len(s) < 240,
                    "line": thin(s.iloc[-251:])})
    out.sort(key=lambda r: -r["cap"])
    top = [r["code"] for r in out[:CARDS[mode]]]
    if top:
        try:
            m = yf_get(top, period="max", interval="1mo")["High"]
            for r in out[:len(top)]:
                r["ath"] = bool(high.loc[week, r["code"]].max() >= float(m[r["code"]].max()) * 0.9999)
        except Exception as e:
            print(f"[경고] 사상 최고가 확인 실패: {e}")
    return out


def etf_rows(close, intra, week, etfs=ETFS):
    rows = []
    for t, name in etfs:
        if t not in close or close[t].dropna().empty:
            continue
        s = close[t].dropna()
        last = s.index[-1]
        d = dt.datetime.strptime(last, "%Y%m%d").date()

        def back(date):
            b = s[s.index <= date.strftime("%Y%m%d")]
            return round(float(s.iloc[-1] / b.iloc[-1] - 1) * 100, 1) if len(b) else None

        def months(n):
            y, m = divmod(d.year * 12 + d.month - 1 - n, 12)
            day = d.day
            while True:
                try:
                    return dt.date(y, m + 1, day)
                except ValueError:
                    day -= 1
        base = back(d - dt.timedelta(days=7)) if len(week) == 1 else round(period_chg(s, week), 1)
        x = intra[t].dropna() if intra is not None and t in intra else s.iloc[-5:]
        x = x[[i[:8] <= last for i in x.index]]
        if x.empty or x.index[-1][:8] != last:   # 30분봉이 덜 왔으면 일봉으로 대체
            x = s.iloc[-5:]
        days = sorted({i[:8] for i in x.index})[-5:]
        x = x[[i[:8] in days for i in x.index]]
        prev = s[s.index < days[0]]
        rows.append({"code": t, "name": name, "d1": round(float(s.iloc[-1] / s.iloc[-2] - 1) * 100, 1),
                     "w1": base, "m1": back(months(1)), "m3": back(months(3)),
                     "ytd": back(dt.date(d.year - 1, 12, 31)),
                     "week": thin(x), "base": float(prev.iloc[-1]) if len(prev) else None,
                     "m3line": thin(s[s.index >= months(3).strftime("%Y%m%d")])})
    rows.sort(key=lambda r: -r["w1"])
    return rows


def kr_etf(week, mode):
    """국내 섹터 ETF. 수정주가 기준 일봉, 분배금 재투자는 반영하지 않는다."""
    import pandas as pd
    from pykrx import stock
    start = (dt.datetime.strptime(week[-1], "%Y%m%d") - dt.timedelta(days=430)).strftime("%Y%m%d")
    cols, lost = {}, []
    for code, sector, name in KR_ETFS:
        for get in (stock.get_market_ohlcv_by_date, stock.get_etf_ohlcv_by_date):
            try:
                c = get(start, week[-1], code)["종가"]
                c = c[c > 0].astype(float)
                if len(c) and c.index[-1].strftime("%Y%m%d") == week[-1]:
                    c.index = [x.strftime("%Y%m%d") for x in c.index]
                    cols[code] = c
                    break
            except Exception as e:
                print(f"[경고] {name} 시세 실패: {e}")
            time.sleep(0.5)
        else:
            lost.append(name)
        time.sleep(0.3)
    if not cols:
        raise RuntimeError("시세를 받지 못했습니다.")
    try:
        intra = yf_get([c + ".KS" for c in cols], period="5d", interval="30m")["Close"]
        intra.columns = [c[:-3] for c in intra.columns]
        intra.index = [x.strftime("%Y%m%d%H%M") for x in intra.index.tz_convert("Asia/Seoul")]
    except Exception as e:
        print(f"[경고] 국내 ETF 30분봉 실패, 일봉으로 대체: {e}")
        intra = None
    rows = etf_rows(pd.DataFrame(cols).sort_index(), intra, week, [(c, n) for c, n, _ in KR_ETFS])
    full = {c: n for c, _, n in KR_ETFS}
    for x in rows:
        x["etf"] = full[x["code"]]
    return rows, (["국내 섹터 ETF 시세 누락: " + ", ".join(lost)] if lost else [])


# ── 수집 ─────────────────────────────────────────────
def pick_week(index, mode):
    last = index[-1]
    if mode == "daily":
        return [last]
    iso = dt.datetime.strptime(last, "%Y%m%d").isocalendar()[:2]
    return [d for d in index[-7:] if dt.datetime.strptime(d, "%Y%m%d").isocalendar()[:2] == iso]


def us_collect(n, mode):
    warn = []
    start = (n.date() - dt.timedelta(days=430)).isoformat()
    names = [t for t, _ in ETFS]
    from zoneinfo import ZoneInfo
    ny = n.astimezone(ZoneInfo("America/New_York"))
    # 미국장 마감 전에 실행하면 아직 끝나지 않은 당일 봉은 뺀다
    cut = (ny.date() if (ny.hour, ny.minute) >= (16, 5) else ny.date() - dt.timedelta(days=1)).strftime("%Y%m%d")
    etf = ymd_index(yf_get(names, start=start)["Close"]).dropna(how="all")
    etf = etf[etf.index <= cut]
    week = pick_week(list(etf.index), mode)
    try:
        intra = yf_get(names, period="5d", interval="30m")["Close"]
        intra.index = [x.strftime("%Y%m%d%H%M") for x in intra.index.tz_convert("America/New_York")]
    except Exception as e:
        print(f"[경고] 30분봉 실패, 일봉으로 대체: {e}")
        intra = None
    us = {"days": week, "etf": etf_rows(etf, intra, week)}
    lost = [name for t, name in ETFS if t not in {r["code"] for r in us["etf"]}]
    if lost:
        warn.append("섹터 ETF 시세 누락: " + ", ".join(lost))
    try:
        uni = us_universe()
        px = yf_get(list(uni), start=start)
        high, close = ymd_index(px["High"]), ymd_index(px["Close"])
        high, close = high.loc[high.index.isin(etf.index)], close.loc[close.index.isin(etf.index)]
        got = int(close.loc[week[-1]].notna().sum())
        if got < len(uni) * 0.9:
            warn.append(f"미국 종목 시세 일부 누락: {len(uni)}종목 중 {got}종목만 확인")
        rows = us_highs(high, close, uni, week, mode)
        us["high"] = {"count": len(rows), "universe": got, "sectors": sector_summary(rows),
                      "cards": rows[:CARDS[mode]]}
        print(f"[미국] {week[-1]} 신고가 {len(rows)} / {got}종목")
    except Exception as e:
        traceback.print_exc()
        warn.append(f"미국 신고가 수집 실패: {e}")
    return us, warn


def collect():
    n = now()
    mode = os.getenv("MODE", "auto")
    if mode not in CARDS:
        mode = "weekly" if n.weekday() in (5, 6) else "daily"
    rep = {"run_date": n.date().isoformat(), "generated": n.strftime("%Y-%m-%d %H:%M"),
           "mode": mode, "errors": [],
           "rules": {"surge_min": SURGE_MIN, "surge_x": SURGE_X, "kr_cap": KR_MIN_CAP, "us_cap": US_MIN_CAP}}
    try:
        kr_update()
        close, value, chg = kr_frames()
        week = pick_week(list(close.index), mode)
        info = kr_info(week[-1])
        surge = kr_surge(close, value, chg, info, week)
        highs = kr_highs(close, value, info, week, mode)
        rep["kr"] = {"days": week,
                     "surge": {"count": len(surge), "sectors": sector_summary(surge), "rows": surge[:SURGE_MAX]},
                     "high": {"count": len(highs), "sectors": sector_summary(highs), "cards": highs[:CARDS[mode]]}}
        print(f"[국내] {week[-1]} 급증 {len(surge)} · 신고가 {len(highs)}")
        try:
            rep["kr"]["etf"], warn = kr_etf(week, mode)
            rep["errors"] += warn
            print(f"[국내] 섹터 ETF {len(rep['kr']['etf'])}개")
        except Exception as e:
            traceback.print_exc()
            rep["errors"].append(f"국내 섹터 ETF 수집 실패: {e}")
    except Exception as e:
        rep["errors"].append(f"국내 데이터 수집 실패: {e}")
    for k in range(3):
        try:
            rep["us"], warn = us_collect(n, mode)
            rep["errors"] += warn
            break
        except Exception as e:
            traceback.print_exc()
            if k == 2:
                rep["errors"].append(f"미국 데이터 수집 실패: {e}")
            else:
                time.sleep(120)
    for e in rep["errors"]:
        print("[오류]", e)
    if "kr" not in rep and "us" not in rep:
        sys.exit(1)
    # 일간: 전날 거래가 없었으면(휴장·미집계) 직전 거래일 자료임을 표시
    yday = (n.date() - dt.timedelta(days=1)).strftime("%Y%m%d")
    for k in ("kr", "us"):
        if k in rep:
            rep[k]["stale"] = mode == "daily" and rep[k]["days"][-1] < yday
    save(REPORT, rep)
    with open(os.path.join(BASE, "market_template.html"), encoding="utf-8") as f:
        page = f.read()
    if (load(os.path.join(DIR, "us_universe.json")) or {}).get("source") != "Nasdaq":
        page = re.sub(r', 미국 종목·시총·섹터 Nasdaq <a href="[^"]+">Stock Screener</a>', "", page)
    data = json.dumps(rep, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    with open(os.path.join(DIR, "report.html"), "w", encoding="utf-8") as f:
        f.write(page.replace('id="data">null<', f'id="data">{data}<', 1))


# ── 텔레그램 ─────────────────────────────────────────
def won(v):
    return f"{v/1e12:.1f}조" if v >= 1e12 else f"{v/1e8:,.0f}억"


def pct(v):
    return "-" if v is None else f"{v:+.1f}%"


def md(d):
    return f"{int(d[4:6])}/{int(d[6:])}"


def message(rep):
    e = html.escape
    wk = rep["mode"] == "weekly"
    L = [f"📊 <b>{'주간 시장 종합' if wk else '아침 시장 리포트'}</b> · {rep['run_date']}"]
    kr, us = rep.get("kr"), rep.get("us")
    for d, label in ((kr, "국내"), (us, "미국")):
        if d and d.get("stale"):
            L.append(f"ℹ️ {label} 시장은 새 거래일 자료가 없어 {md(d['days'][-1])} 기준입니다.")

    def span(d):
        return md(d[0]) + (f"~{md(d[-1])}" if len(d) > 1 else "")

    def sect(s):
        return " · ".join(f"{e(x['name'])} {x['count']}" for x in s[:5])
    if kr:
        s = kr["surge"]
        L += ["", f"<b>1. 거래대금 급증</b> ({span(kr['days'])}) {s['count']}종목"]
        if s["count"]:
            L.append(sect(s["sectors"]))
        for r in s["rows"][:6]:
            tag = "신규상장" if r["ipo"] else f"평소 {r['x']:g}배"
            L.append(f"  {e(r['name'])} {pct(r['chg'])} · {won(r['value'])} · {tag}")
    for no, title, d in ((2, "미국 섹터 ETF", us), (3, "국내 섹터 ETF", kr)):
        if d and d.get("etf"):
            k, m = ("w1" if wk else "d1"), (3 if no == 2 else 5)
            rows = sorted(d["etf"], key=lambda r: -r[k])
            L += ["", f"<b>{no}. {title}</b> ({span(d['days'])}, {'주간' if wk else '일간'})"]
            L.append("  강세 " + " · ".join(f"{r['name']} {pct(r[k])}" for r in rows[:m]))
            L.append("  약세 " + " · ".join(f"{r['name']} {pct(r[k])}" for r in rows[::-1][:m]))
    for no, title, d, key in ((4, "미국 52주 신고가", us, "code"), (5, "국내 52주 신고가", kr, "name")):
        if d and d.get("high"):
            h = d["high"]
            L += ["", f"<b>{no}. {title}</b> ({span(d['days'])}) {h['count']}종목"]
            if h["count"]:
                L.append(sect(h["sectors"]))
                L.append("  " + " · ".join(f"{e(r[key])} {pct(r['chg'])}" for r in h["cards"]))
    for x in rep["errors"]:
        L.append("\n⚠️ " + e(x)[:200])
    if PAGE_URL.startswith("http"):
        L += ["", f'👉 <a href="{PAGE_URL}">이유·그래프까지 보기</a>']
    L.append("<i>출처: KRX, 네이버 금융, Yahoo Finance</i>")
    return "\n".join(L)


def notify():
    import requests
    rep = load(REPORT)
    if not rep or rep["run_date"] != now().date().isoformat():
        print("[안내] 오늘 리포트가 없어 전송하지 않습니다.")
        return
    if os.getenv("GITHUB_EVENT_NAME") == "schedule":
        wait_until(NOTIFY_AT)
    r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage",
                      json={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": message(rep),
                            "parse_mode": "HTML", "disable_web_page_preview": True}, timeout=30)
    j = r.json()
    if not j.get("ok"):
        sys.exit("[오류] 텔레그램 전송 실패: " + str(j.get("description")))
    print("[성공] 텔레그램 전송 완료")


if __name__ == "__main__":
    {"gate": gate, "collect": collect, "notify": notify}[sys.argv[1]]()
