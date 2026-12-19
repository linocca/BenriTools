"""株の合図ツール

    python kabu.py                 画面を開く(点数の確認・監視の登録)
    python kabu.py --notify        採点して Gmail / LINE に通知(自動実行向け)
    python kabu.py --test-notify   テスト通知を送る

最初に一度だけ:  pip install yfinance pandas
同じフォルダに置くもの: tickers.csv(銘柄一覧)、notify_config.ini(通知する場合)
自動で作られるもの: holdings.csv(監視中の株)、history.csv(成績の記録)、
                    valuation_cache.json(割高・割安の情報の一時保存)
売買の注文はしません。
"""
import configparser
import csv
import io
import json
import math
import os
import queue
import re
import smtplib
import ssl
import sys
import threading
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from datetime import datetime, time, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

import pandas as pd

# ===== 設定 =====
BASE = Path(__file__).resolve().parent
TOP_N = 5            # 表示する上位の数
STOP_LOSS = 0.08     # 買値から8%下落で損切り合図
RISE_LIMIT = 0.20    # 5日間でこれ以上上がったら注意
SPIKE_LIMIT = 3.0    # 出来高がそれまでの平均のこの倍以上になったら注意
SMALL_CAP = 300e8    # 時価総額がこれ未満なら小型株(300億円)
SHITE_TITLE = "⚠仕手株の可能性"
UNIT = 100           # 東証の売買単位(株)
NIKKEI = "^N225"
JST = timezone(timedelta(hours=9))
HOLDINGS = BASE / "holdings.csv"
CONFIG = BASE / "notify_config.ini"
VALUE_CACHE = BASE / "valuation_cache.json"
CACHE_DAYS = 7       # 割高・割安の情報を取り直す間隔(日)


# ===== 監視する株の登録 =====
def load_holdings() -> dict:
    if not HOLDINGS.exists():
        return {}
    with HOLDINGS.open(encoding="utf-8-sig", newline="") as f:
        return {r["code"].strip(): (float(r["price"]), int(float(r.get("shares") or UNIT)))
                for r in csv.DictReader(f) if r.get("code")}


def save_holdings(data: dict) -> None:
    # 途中で失敗しても元のファイルが壊れないように、別名で書いてから置き換える
    tmp = HOLDINGS.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["code", "price", "shares"])
        w.writerows((code, *values) for code, values in data.items())
    tmp.replace(HOLDINGS)


def add_holding(code: str, price: str, shares: int = UNIT) -> None:
    code = code.strip().upper()
    if not (len(code) == 4 and code.isalnum()):
        print("証券コードは4文字で入力してください(例: 6758)")
        return
    try:
        value = float(price.replace(",", ""))
    except ValueError:
        value = 0
    if not (math.isfinite(value) and value > 0):
        print("値段は0より大きい数字で入力してください(例: 3500)")
        return
    if int(shares) < 1:
        print("株数は1以上で入力してください")
        return
    data = load_holdings()
    action = "上書き" if code in data else "追加"
    data[code] = (value, int(shares))
    save_holdings(data)
    print(f"{action}しました: {code} 買値{value:,.1f}円 × {int(shares)}株")


def remove_holding(code: str) -> None:
    code = code.strip().upper()
    data = load_holdings()
    if data.pop(code, None) is None:
        print(f"{code} は登録されていません")
        return
    save_holdings(data)
    print(f"削除しました: {code}")


# ===== 銘柄一覧の読み込みとチェック =====
def check_tickers(path: Path = None) -> tuple:
    """tickers.csv を読み、(使える銘柄 {コード: 名前}, 問題点の一覧) を返す"""
    path = path or BASE / "tickers.csv"
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}, [f"{path.name} がありません"]
    except UnicodeDecodeError:
        return {}, ["文字コードが違います。Excelでは「CSV UTF-8(コンマ区切り)」で保存してください"]
    except OSError as e:
        return {}, [f"{path.name} を開けません: {e}"]

    rows = list(csv.reader(io.StringIO(text, newline="")))
    if not rows or [c.strip() for c in rows[0][:2]] != ["code", "name"]:
        return {}, ["1行目は code,name にしてください"]

    names, first, problems = {}, {}, []
    for no, row in enumerate(rows[1:], start=2):
        cells = [c.strip() for c in row]
        while cells and not cells[-1]:  # Excelが付ける末尾の空欄は無視する
            cells.pop()
        if not cells:
            continue
        if len(cells) != 2 or not cells[0]:
            problems.append(f"{no}行目: 「証券コード,会社名」の形ではありません → {','.join(row)}")
            continue
        code, name = cells[0].upper(), cells[1]
        if not re.fullmatch(r"[0-9][0-9A-Z]{3}", code):
            problems.append(f"{no}行目: 証券コードが正しくありません(半角4文字) → {code}")
            continue
        if code in first:
            problems.append(f"{no}行目: {code} は{first[code]}行目と重複しています")
        else:
            first[code] = no
        names[code] = name
    if not names:
        problems.append("使える銘柄が1社もありません")
    return names, problems


def read_names() -> dict:
    return check_tickers()[0]


# ===== 採点 =====
def rsi(close: pd.Series, period: int = 14) -> float:
    """RSI(単純平均方式)。0〜100"""
    diff = close.diff().tail(period)
    up = diff.clip(lower=0).sum()
    down = -diff.clip(upper=0).sum()
    return 50.0 if up + down == 0 else float(100 * up / (up + down))


def score(df: pd.DataFrame) -> dict:
    """1銘柄の採点。df には Close と Volume が必要(75日以上)"""
    close, vol = df["Close"], df["Volume"]
    last = close.iloc[-1]
    ma25 = close.tail(25).mean()
    ma75 = close.tail(75).mean()
    base_vol = vol.tail(25).mean()
    vol_ratio = vol.tail(5).mean() / base_vol if base_vol > 0 else 0.0
    r = rsi(close)
    # 直近5日と、その前の20日を比べる
    before = vol.iloc[-25:-5].mean()
    spike = vol.tail(5).max() / before if before > 0 else 0.0
    rise = last / close.iloc[-6] - 1

    from_high = float(last / close.tail(250).max() - 1) if len(close) >= 200 else None
    vs_half = float(last / close.iloc[-126] - 1) if len(close) >= 126 else None
    # 長い目でも上向き: 半年前より上で、年高値から15%以内(データが足りなければ不合格)
    long_up = (from_high is not None and vs_half is not None
               and vs_half > 0 and from_high >= -0.15)
    checks = [
        (last > ma25, "25日平均より上"),
        (ma25 > ma75, "25日平均が75日平均より上"),
        (vol_ratio >= 1.5, "出来高が急増"),
        (r < 70, "過熱していない"),
        (long_up, "長い目でも上向き"),
    ]
    return {
        "score": 20 * sum(bool(ok) for ok, _ in checks),
        "reasons": "、".join(text for ok, text in checks if ok),
        "close": float(last),
        "ma25": float(ma25),
        "rsi": r,
        "vol_ratio": float(vol_ratio),
        "rise5": float(rise),
        "spike": float(spike),
        # 参考表示のみ(点数には入れない)。データが足りなければ None
        "from_high": from_high,
        "vs_half": vs_half,
    }


REBOUND_DROP = 0.30   # 年高値からこれ以上下がっていたら「大きく下落」


def rebound_text(from_high, label: str) -> str:
    """下がった株の参考表示(点数には入れない)。企業力は割高・割安の表示で見る"""
    if from_high is None or from_high != from_high or from_high > -REBOUND_DROP:
        return ""
    if label in ("割安", "ふつう"):
        return "反発候補(なぜ下がったか要確認)"
    return f"大きく下落中・{label}(慎重に)"


def trend_text(from_high, vs_half) -> str:
    """長めの期間の参考情報を文字にする"""
    def pct(v):
        return "不明" if v is None or v != v else f"{v * 100:+.0f}%"
    return f"年高値比{pct(from_high)}  半年前比{pct(vs_half)}"


def download(codes: list) -> dict:
    """株価を取得して {コード: DataFrame} を返す"""
    import yfinance as yf

    symbols = [f"{c}.T" for c in codes] + [NIKKEI]
    raw = yf.download(symbols, period="2y", group_by="ticker",
                      auto_adjust=True, progress=False)
    if raw.empty:
        return {}

    now = datetime.now(JST)
    data = {}
    for code, symbol in zip(codes + [NIKKEI], symbols):
        if symbol not in raw.columns.get_level_values(0):
            continue
        df = raw[symbol].dropna(subset=["Open", "Close"])
        # 取引時間中は当日の値が未確定なので除く
        if len(df) and df.index[-1].date() == now.date() and now.time() < time(16, 0):
            df = df.iloc[:-1]
        if len(df):
            data[code] = df
    return data


def data_summary(data: dict, names: dict) -> str:
    """取得できた社数と日付。うまく出ないときの手がかり"""
    last = [data[c].index[-1].date() for c in names if c in data]
    stocks = f"{len(last)}/{len(names)}社、最新 {max(last)}" if last else f"0/{len(names)}社"
    return f"株価の取得: {stocks} / 日経平均の最新 {data[NIKKEI].index[-1].date()}"


def stock_message(data: dict, names: dict) -> str:
    """ランキングから外れた銘柄と、その理由(なければ空文字)"""
    last_days = [data[c].index[-1] for c in names if c in data]
    latest = pd.Series(last_days).mode().max() if last_days else None
    missing = [c for c in names if c not in data]
    stale = [c for c in names if c in data and data[c].index[-1] < latest]
    short = [c for c in names if c in data and c not in stale and len(data[c]) < 75]

    def listed(codes):
        more = f" ほか{len(codes) - 10}社" if len(codes) > 10 else ""
        return "、".join(codes[:10]) + more

    lines = []
    if missing:
        # たくさん失敗するときは、コードの間違いより通信側の原因を疑う
        hint = ("通信の不調や、アクセス制限の可能性があります" if len(missing) > len(names) / 2
                else "証券コードを確認してください")
        lines.append(f"株価が取れなかった銘柄: {listed(missing)}({hint})")
    if stale:
        lines.append(f"最新の株価がない銘柄: {listed(stale)}(上場廃止などを確認してください)")
    if short:
        lines.append(f"データが75日分ない銘柄: {listed(short)}(上場して間もない可能性があります)")
    return "\n".join(lines)


def rank(data: dict, names: dict) -> pd.DataFrame:
    # 日経平均は更新が1日遅れることがあるので、判定日は個別株の多数派に合わせる
    last_days = [data[c].index[-1] for c in names if c in data]
    if not last_days:
        return pd.DataFrame()
    latest = pd.Series(last_days).mode().max()
    rows = []
    for code, name in names.items():
        df = data.get(code)
        # データ不足や、最新日の値がない銘柄は対象外
        if df is None or len(df) < 75 or df.index[-1] != latest:
            continue
        rows.append({"date": latest.date().isoformat(), "code": code,
                     "name": name, **score(df)})
    if not rows:
        return pd.DataFrame()
    # 同点は出来高の増え方が大きい順
    return pd.DataFrame(rows).sort_values(
        ["score", "vol_ratio"], ascending=False).reset_index(drop=True)


def check_holding(df, buy: float) -> dict:
    """持っている株1件の終値・損益・判定。データがなければ None"""
    if df is None or len(df) < 25:
        return None
    last = float(df["Close"].iloc[-1])
    ma25 = df["Close"].tail(25).mean()
    why = []
    if last <= buy * (1 - STOP_LOSS):
        why.append(f"買値から{STOP_LOSS:.0%}以上下落(損切り)")
    if last < ma25:
        why.append("25日平均を下回った")
    close = df["Close"]
    from_high = float(last / close.tail(250).max() - 1) if len(close) >= 200 else None
    vs_half = float(last / close.iloc[-126] - 1) if len(close) >= 126 else None
    # 売り検討ではないが気をつけたい点(25日平均が75日平均より下=中期も下向き)
    note = "中期も下向き" if len(close) >= 75 and ma25 < close.tail(75).mean() else ""
    verdict = "【売り検討】" + "、".join(why) if why else "保有継続"
    if note:
        verdict += f"(注意: {note})" if not why else f" / 注意: {note}"
    return {
        "date": df.index[-1],
        "close": last,
        "diff": last - buy,
        "rate": last / buy - 1,
        "verdict": verdict,
        "trend": trend_text(from_high, vs_half),
    }


def yen(value: float) -> str:
    """損益の表示(+1,234円 / -56.5円 / ±0円)"""
    value = round(value, 1)
    if value == 0:
        return "±0円"
    text = f"{value:+,.1f}"
    return text.removesuffix(".0") + "円"


def price_text(value: float) -> str:
    return f"{value:,.1f}".removesuffix(".0")


def sell_signals(data: dict, names: dict, holdings: pd.DataFrame) -> list:
    out = []
    for row in holdings.itertuples():
        code, buy = str(row.code), float(row.price)
        shares = getattr(row, "shares", UNIT)
        shares = UNIT if pd.isna(shares) else int(shares)
        label = f"{code} {names.get(code, '')}"
        h = check_holding(data.get(code), buy)
        if h is None:
            out.append(f"{label}: データが取れず判定できません")
            continue
        out.append(
            f"{label}: {h['verdict']}\n"
            f"     買値{price_text(buy)}円 → 終値{price_text(h['close'])}円({h['date']:%m/%d})\n"
            f"     1株 {yen(h['diff'])}({h['rate']:+.1%}) / {shares:,}株で {yen(h['diff'] * shares)}\n"
            f"     長い目で見ると: {h['trend']}")
    return out


def save_history(path: Path, top: pd.DataFrame) -> None:
    cols = ["date", "code", "name", "score", "close"]
    new = top[cols]
    if new.empty:
        return
    if path.exists():
        old = pd.read_csv(path, encoding="utf-8-sig", dtype={"code": str})
        # 同じ日に何度実行しても、最初の記録を残す
        if new["date"].iloc[0] in set(old["date"]):
            return
        new = pd.concat([old, new], ignore_index=True)
    new.to_csv(path, index=False, encoding="utf-8-sig")


def review(path: Path, data: dict) -> list:
    """答え合わせ。合図の翌営業日の始値で買い、N営業日後の終値と比べる"""
    if not path.exists():
        return []
    hist = pd.read_csv(path, encoding="utf-8-sig", dtype={"code": str})
    nikkei = data[NIKKEI]
    out = []
    for days in (5, 20):
        results = []
        for row in hist.itertuples():
            df = data.get(row.code)
            if df is None:
                continue
            after = df[df.index > pd.Timestamp(row.date)]
            if len(after) < days:
                continue
            start, end = after.index[0], after.index[days - 1]
            if start not in nikkei.index or end not in nikkei.index:
                continue
            gain = after["Close"].iloc[days - 1] / after["Open"].iloc[0] - 1
            market = nikkei.at[end, "Close"] / nikkei.at[start, "Open"] - 1
            results.append((gain, gain - market))
        if results:
            n = len(results)
            avg = sum(g for g, _ in results) / n
            diff = sum(d for _, d in results) / n
            win = sum(d > 0 for _, d in results) / n
            out.append(f"{days}営業日後: {n}件 平均{avg:+.2%} / "
                       f"日経平均との差{diff:+.2%} / 日経平均に勝った割合{win:.0%}")
        else:
            out.append(f"{days}営業日後: まだ結果が出た記録がありません")
    return out


# ===== 割高・割安 =====
def fetch_valuations(codes: list) -> dict:
    """{コード: (PER, PBR, 1株利益, 純利益, 時価総額)}。取れない値は None"""
    import yfinance as yf

    out = {}
    for code in codes:
        try:
            info = yf.Ticker(f"{code}.T").info
            out[code] = tuple(info.get(k) for k in ("trailingPE", "priceToBook", "trailingEps",
                                                   "netIncomeToCommon", "marketCap"))
        except Exception:
            out[code] = (None, None, None, None, None)
    return out


def get_valuations(codes: list, force: bool = False, failed: list = None) -> dict:
    """保存した値を使い、7日より古いものや未取得のものだけ取り直す(force なら全部)"""
    try:
        cache = json.loads(VALUE_CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    today = datetime.now(JST).date()

    def is_old(code):
        if force or code not in cache or len(cache[code]["values"]) < 5:
            return True
        saved = datetime.fromisoformat(cache[code]["date"]).date()
        return (today - saved).days >= CACHE_DAYS

    old = [c for c in codes if is_old(c)]
    # 20社ごとに保存する(途中で終了しても、取れた分は次回も使える)
    for i in range(0, len(old), 20):
        for code, values in fetch_valuations(old[i:i + 20]).items():
            # 取得に失敗したものは保存しない(前の値があればそれを使う)
            if any(v is not None for v in values):
                cache[code] = {"date": today.isoformat(), "values": list(values)}
            elif failed is not None:
                failed.append(code)
        tmp = VALUE_CACHE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache), encoding="utf-8")
        tmp.replace(VALUE_CACHE)
    return {c: tuple(cache[c]["values"]) if c in cache else (None, None, None, None, None)
            for c in codes}


def failure_message(failed: list, values: dict) -> str:
    """取得に失敗した社があれば、そのお知らせを返す(なければ空文字)"""
    if not failed:
        return ""
    used_old = sum(any(v is not None for v in values[c]) for c in failed)
    if used_old == len(failed):
        note = "前の値を使っています"
    elif used_old:
        note = f"{used_old}社は前の値を使い、残りは「不明」です"
    else:
        note = "前の値がないため「不明」です"
    return (f"割高・割安: {len(failed)}社は取得失敗(アクセス制限の可能性)。{note}。\n"
            "yahooファイナンスから制限がかかった可能性があります。\n"
            "時間をあけてから再度取得してみてください。")


def market_cap(values: dict, code: str):
    v = values.get(code, ())
    return v[4] if len(v) > 4 else None


def positive(x) -> bool:
    return isinstance(x, (int, float)) and math.isfinite(x) and x > 0


def judge_values(values: dict) -> dict:
    """一覧の中で真ん中の会社と比べて、割安・ふつう・割高を決める"""
    pers = [v[0] for v in values.values() if positive(v[0])]
    pbrs = [v[1] for v in values.values() if positive(v[1])]
    enough = min(len(pers), len(pbrs)) >= 10  # 少なすぎると比べられない
    mid_per = pd.Series(pers).median() if enough else None
    mid_pbr = pd.Series(pbrs).median() if enough else None
    labels = {}
    for code, (per, pbr, eps, *rest) in values.items():
        if isinstance(eps, (int, float)) and eps < 0:
            # 1株利益はマイナスなのに純利益は黒字なら、データがおかしいので判定しない
            labels[code] = "不明" if rest and positive(rest[0]) else "赤字"
        elif not (enough and positive(per) and positive(pbr)):
            labels[code] = "不明"
        else:
            ratio = math.sqrt(per / mid_per * pbr / mid_pbr)
            labels[code] = "割高" if ratio >= 1.3 else "割安" if ratio <= 0.77 else "ふつう"
    return labels


def shite_warning(rise: float, spike: float, cap=None) -> str:
    """仕手株のような値動きへの注意。判定ではなく目安"""
    signs = []
    if rise >= RISE_LIMIT:
        signs.append(f"5日で{rise:+.0%}")
    if spike >= SPIKE_LIMIT:
        signs.append(f"出来高{spike:.1f}倍")
    if not signs:  # 小型株というだけでは注意を出さない
        return ""
    if positive(cap) and cap < SMALL_CAP:
        signs.append("小型株")
    title = SHITE_TITLE if len(signs) >= 2 else "⚠急な値動き"
    return f"{title}({'・'.join(signs)})"


# ===== 通知 =====
KEYS = ("GMAIL_ADDRESS", "GMAIL_APP_PASSWORD", "MAIL_TO",
        "LINE_TOKEN", "LINE_USER_ID")


def load_config() -> dict:
    parser = configparser.ConfigParser(interpolation=None)
    if CONFIG.exists():
        parser.read(CONFIG, encoding="utf-8-sig")
    section = parser["notify"] if parser.has_section("notify") else {}
    return {k: (os.environ.get(k) or section.get(k, "")).strip() for k in KEYS}


def send_gmail(cfg: dict, subject: str, text: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg["GMAIL_ADDRESS"]
    msg["To"] = cfg["MAIL_TO"] or cfg["GMAIL_ADDRESS"]
    msg.set_content(text)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30,
                          context=ssl.create_default_context()) as smtp:
        # アプリパスワードは空白入りで表示されるので取り除く
        smtp.login(cfg["GMAIL_ADDRESS"], cfg["GMAIL_APP_PASSWORD"].replace(" ", ""))
        smtp.send_message(msg)


def send_line(cfg: dict, text: str) -> None:
    body = {"to": cfg["LINE_USER_ID"],
            "messages": [{"type": "text", "text": text[:5000]}]}
    req = urllib.request.Request(
        "https://api.line.me/v2/bot/message/push",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {cfg['LINE_TOKEN']}"})
    try:
        urllib.request.urlopen(req, timeout=30).close()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')}") from e


def send_all(subject: str, text: str) -> None:
    """設定がある通知先すべてに送る。片方が失敗しても、もう片方は送る"""
    cfg = load_config()
    targets = []
    if cfg["GMAIL_ADDRESS"] and cfg["GMAIL_APP_PASSWORD"]:
        targets.append(("Gmail", lambda: send_gmail(cfg, subject, text)))
    if cfg["LINE_TOKEN"] and cfg["LINE_USER_ID"]:
        targets.append(("LINE", lambda: send_line(cfg, f"{subject}\n{text}")))
    if not targets:
        print("通知先が未設定です(notify_config.ini を確認してください)")
        return
    for name, send in targets:
        try:
            send()
            print(f"{name}に通知しました")
        except Exception as e:
            print(f"{name}の通知に失敗しました: {e}")


# ===== 画面に出す内容・自動実行 =====
def report() -> None:
    names, problems = check_tickers()
    if problems:
        print("tickers.csv に問題があります:")
        print("\n".join(problems[:10]))
    if not names:
        raise SystemExit("銘柄一覧が読み込めません。")

    holdings = pd.DataFrame(
        [(code, price, shares) for code, (price, shares) in load_holdings().items()],
        columns=["code", "price", "shares"])
    hist_path = BASE / "history.csv"

    codes = list(names)
    codes += [c for c in holdings["code"] if c not in codes]
    if hist_path.exists():
        past = pd.read_csv(hist_path, encoding="utf-8-sig", dtype={"code": str})
        codes += [c for c in past["code"].unique() if c not in codes]

    print("株価を取得しています...")
    data = download(codes)
    if NIKKEI not in data:
        raise SystemExit("日経平均が取得できません。ネット接続を確認して、少し待って再実行してください。")

    ranking = rank(data, names)
    if ranking.empty:
        raise SystemExit("採点できる銘柄がありません。" + data_summary(data, names))

    print(f"\n=== 今日の候補 ({ranking['date'].iloc[0]} の終値で判定 / "
          f"{len(ranking)}/{len(names)}社) ===")
    failed = []
    values = get_valuations([c for c in names if c in data], failed=failed)
    labels = judge_values(values)
    for message in (stock_message(data, names), failure_message(failed, values)):
        if message:
            print(message)
    # 仕手株の可能性がある銘柄は、上位の表示と記録から外して、別に知らせる
    alerts = [shite_warning(r.rise5, r.spike, market_cap(values, r.code))
              for r in ranking.itertuples()]
    risky = pd.Series([a.startswith(SHITE_TITLE) for a in alerts], index=ranking.index)
    excluded = [f"{r.code} {r.name}  点数{r.score}\n     {a}"
                for r, a in zip(ranking.itertuples(), alerts) if a.startswith(SHITE_TITLE)]
    top = ranking[~risky].head(TOP_N)
    for i, r in enumerate(top.itertuples(), 1):
        print(f"{i}位 {r.code} {r.name}  点数{r.score}  終値{r.close:,.0f}円  "
              f"RSI{r.rsi:.0f}  出来高{r.vol_ratio:.1f}倍")
        print(f"     最低購入代金: 約{r.close * UNIT:,.0f}円({UNIT}株)")
        warning = shite_warning(r.rise5, r.spike, market_cap(values, r.code))
        if warning:
            print(f"     {warning}")
        print(f"     株価の水準: {labels.get(r.code, '不明')}")
        print(f"     長い目で見ると: {trend_text(r.from_high, r.vs_half)}")
        rebound = rebound_text(r.from_high, labels.get(r.code, "不明"))
        if rebound:
            print(f"     下落: {rebound}")
        print(f"     理由: {r.reasons}")

    if excluded:
        print(f"\n=== 上位から外した銘柄({len(excluded)}社) ===")
        print("\n".join(excluded))

    if len(holdings):
        print("\n=== 持っている株 ===")
        print("\n".join(sell_signals(data, names, holdings)))

    save_history(hist_path, top)
    print("\n=== 答え合わせ(手数料・税金は含みません) ===")
    print("\n".join(review(hist_path, data)))
    print("\n※点数は「上がる確率」ではありません。")


def run_notify() -> None:
    """report() の表示内容を、画面に出したうえで通知する"""
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            report()
        subject = "株の合図"
    except (Exception, SystemExit) as e:
        # 自動実行で失敗に気づけるように、エラーも通知する
        buf.write(f"\nエラー: {e}")
        subject = "株の合図ツールが失敗しました"
    text = buf.getvalue().strip()
    print(text)
    send_all(subject, text)
    if subject != "株の合図":
        raise SystemExit(1)


# ===== 画面 =====
class App:
    def __init__(self, root):
        self.root = root
        self.names = read_names()
        self.data = {}
        self.queue = queue.Queue()
        root.title("株の合図ツール")
        root.geometry("1700x600")

        top = ttk.Frame(root, padding=6)
        top.pack(fill="x")
        self.button = ttk.Button(top, text="点数を更新", command=self.update)
        self.button.pack(side="left")
        self.refresh_button = ttk.Button(top, text="全部取り直す", command=self.refresh_all)
        self.refresh_button.pack(side="left", padx=4)
        ttk.Button(top, text="CSVチェック", command=self.check_csv).pack(side="left")
        self.status = ttk.Label(top, text="「点数を更新」を押してください")
        self.status.pack(side="left", padx=10)

        book = ttk.Notebook(root)
        book.pack(fill="both", expand=True, padx=6, pady=6)

        page1 = ttk.Frame(book)
        book.add(page1, text="点数ランキング")
        self.rank_view = self.table(page1, [
            ("code", "コード", 60), ("name", "銘柄", 170), ("score", "点数", 50),
            ("warn", "注意", 340), ("value", "割高・割安", 80),
            ("trend", "年高値比・半年前比", 170), ("rebound", "下落からの反発", 230),
            ("close", "終値", 80), ("cost", "100株の金額", 100), ("reasons", "理由", 520)])
        self.rank_view.tag_configure("warn", background="#ffe08a")
        ttk.Button(page1, text="選んだ株を監視に登録",
                   command=self.add_selected).pack(pady=4)

        page2 = ttk.Frame(book)
        book.add(page2, text="監視中の株")
        self.hold_view = self.table(page2, [
            ("code", "コード", 60), ("name", "銘柄", 150), ("price", "買値", 80), ("shares", "株数", 60),
            ("close", "終値(日付)", 110), ("diff", "損益(1株)", 140),
            ("total", "損益(合計)", 100), ("trend", "年高値比・半年前比", 170),
            ("verdict", "判定", 420)])
        # 日本の株の表示に合わせて、プラスは赤、マイナスは青
        self.hold_view.tag_configure("plus", foreground="#c00000")
        self.hold_view.tag_configure("minus", foreground="#0050c0")
        buttons = ttk.Frame(page2)
        buttons.pack(pady=4)
        ttk.Button(buttons, text="コードを入力して登録",
                   command=self.add_manual).pack(side="left", padx=4)
        ttk.Button(buttons, text="選んだ株を削除",
                   command=self.delete).pack(side="left", padx=4)

        ttk.Label(root, text="点数は「上がる確率」ではありません。注意の表示がなくても安全とは限りません。"
                       "注文は証券会社で行ってください。"
                  ).pack(pady=(0, 6))
        self.show_holdings()

    def table(self, parent, columns):
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)
        view = ttk.Treeview(frame, columns=[c[0] for c in columns], show="headings")
        for key, title, width in columns:
            view.heading(key, text=title)
            # 横スクロールを効かせるため、列幅は固定にする
            view.column(key, width=width, stretch=False)
        ybar = ttk.Scrollbar(frame, orient="vertical", command=view.yview)
        xbar = ttk.Scrollbar(frame, orient="horizontal", command=view.xview)
        view.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
        view.grid(row=0, column=0, sticky="nsew")
        ybar.grid(row=0, column=1, sticky="ns")
        xbar.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        return view

    # ---- 株価の取得(画面が固まらないように別スレッドで行う)
    def check_csv(self):
        names, problems = check_tickers()
        if names:
            self.names = names
        if not problems:
            messagebox.showinfo("CSVチェック", f"問題ありません({len(names)}社)")
            return
        text = "\n".join(problems[:15])
        if len(problems) > 15:
            text += f"\n...ほか{len(problems) - 15}件"
        messagebox.showwarning("CSVチェック", f"{len(problems)}件の問題があります\n\n{text}")

    def refresh_all(self):
        if messagebox.askyesno("全部取り直す",
                               "割高・割安の情報も全社分取り直します。\n時間がかかりますが、よろしいですか？"):
            self.update(force=True)

    def update(self, force=False):
        # 毎回読み直すので、CSVを直した後に画面を開き直さなくてよい
        self.names = read_names()
        if not self.names:
            self.check_csv()
            return
        self.button.state(["disabled"])
        self.refresh_button.state(["disabled"])
        self.status.config(text="株価を取得しています(初回や週1回の取り直しは時間がかかります)...")
        codes = list(self.names)
        codes += [c for c in load_holdings() if c not in codes]

        def work():
            try:
                data = download(codes)
                failed = []
                values = get_valuations([c for c in self.names if c in data], force, failed)
                self.queue.put(("ok", (data, values, judge_values(values),
                                       "\n".join(filter(None, [stock_message(data, self.names),
                                                       failure_message(failed, values)])))))
            except Exception as e:
                self.queue.put(("error", e))

        threading.Thread(target=work, daemon=True).start()
        self.root.after(200, self.poll)

    def poll(self):
        try:
            kind, value = self.queue.get_nowait()
        except queue.Empty:
            self.root.after(200, self.poll)
            return
        self.button.state(["!disabled"])
        self.refresh_button.state(["!disabled"])
        values, labels, warning = {}, {}, ""
        if kind == "ok":
            value, values, labels, warning = value
        if kind == "error" or NIKKEI not in value:
            detail = value if kind == "error" else "日経平均が取得できません"
            self.status.config(text=f"取得に失敗しました: {detail}")
            return
        self.data = value
        ranking = rank(value, self.names)
        self.rank_view.delete(*self.rank_view.get_children())
        for r in ranking.itertuples():
            alert = shite_warning(r.rise5, r.spike, market_cap(values, r.code))
            self.rank_view.insert("", "end", iid=r.code, tags=("warn",) if alert else (), values=(
                r.code, r.name, r.score, alert, labels.get(r.code, "不明"),
                trend_text(r.from_high, r.vs_half),
                rebound_text(r.from_high, labels.get(r.code, "不明")), f"{r.close:,.0f}",
                f"約{r.close * UNIT:,.0f}", r.reasons))
        if ranking.empty:
            self.status.config(text="採点できません。" + data_summary(value, self.names))
        else:
            self.status.config(
                text=f"{ranking['date'].iloc[0]} の終値で判定({len(ranking)}社)")
        if warning:
            self.status.config(text=self.status.cget("text") + "\n" + warning)
        self.show_holdings()

    # ---- 監視する株
    def show_holdings(self):
        self.hold_view.delete(*self.hold_view.get_children())
        for code, (price, shares) in load_holdings().items():
            h = check_holding(self.data.get(code), price) if self.data else None
            close = diff = total = trend = "-"
            verdict, tags = "「点数を更新」で表示します", ()
            if h:
                close = f"{price_text(h['close'])} ({h['date']:%m/%d})"
                diff = f"{yen(h['diff'])} ({h['rate']:+.1%})"
                total = yen(h["diff"] * shares)
                verdict = h["verdict"]
                trend = h["trend"]
                tags = ("plus",) if h["diff"] > 0 else ("minus",) if h["diff"] < 0 else ()
            elif self.data:
                verdict = "データが取れず判定できません"
            self.hold_view.insert("", "end", iid=code, tags=tags, values=(
                code, self.names.get(code, ""), price_text(price), f"{shares:,}",
                close, diff, total, trend, verdict))

    def register(self, code, initial=None):
        title = f"{code} {self.names.get(code, '')}"
        # 登録済みなら、今の値を最初から入れておく
        old_price, old_shares = load_holdings().get(code, (initial, UNIT))
        price = simpledialog.askfloat(
            "監視に登録", f"{title}\n実際に買った値段(1株あたり)",
            initialvalue=old_price, minvalue=0.1, parent=self.root)
        if price is None:
            return
        shares = simpledialog.askinteger(
            "監視に登録", f"{title}\n株数",
            initialvalue=old_shares, minvalue=1, parent=self.root)
        if shares is None:
            return
        add_holding(code, str(price), shares)
        self.show_holdings()
        if code in load_holdings():
            messagebox.showinfo("登録", f"{code} を {shares:,}株で登録しました")

    def add_selected(self):
        selected = self.rank_view.selection()
        if not selected:
            messagebox.showwarning("登録", "一覧から株を選んでください")
            return
        self.register(selected[0])

    def add_manual(self):
        code = simpledialog.askstring("監視に登録", "証券コード(例: 6758)", parent=self.root)
        if not code:
            return
        code = code.strip().upper()
        if not (len(code) == 4 and code.isalnum()):
            messagebox.showwarning("登録", "証券コードは4文字で入力してください")
            return
        self.register(code)

    def delete(self):
        selected = self.hold_view.selection()
        if not selected:
            messagebox.showwarning("削除", "一覧から株を選んでください")
            return
        if messagebox.askyesno("削除", f"{'、'.join(selected)} を監視から外しますか？"):
            for code in selected:
                remove_holding(code)
            self.show_holdings()


# ===== 起動 =====
def open_gui() -> None:
    # 通知だけのときは画面の部品を読み込まない
    global tk, ttk, messagebox, simpledialog
    import tkinter as tk
    from tkinter import messagebox, simpledialog, ttk

    # Windowsのタスクバーで、Pythonではなくこのツールのアイコンを出すための指定
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("kabu.signal")

    root = tk.Tk()
    try:
        root.iconbitmap(default=str(BASE / "kabu.ico"))
    except tk.TclError:
        pass  # アイコンがない・使えない環境でも起動する
    App(root)
    root.mainloop()


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        open_gui()
    elif args == ["--notify"]:
        run_notify()
    elif args == ["--test-notify"]:
        send_all("テスト通知", "株の合図ツールからのテストです。")
    else:
        print(__doc__)
