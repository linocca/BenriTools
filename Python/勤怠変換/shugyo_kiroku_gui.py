# -*- coding: utf-8 -*-
"""
勤務実績CSV → 【原紙】就業記録表.xlsx「就業記録表」シート 書き込みツール

必要: Python 3.8+ / openpyxl   (pip install openpyxl)
GUI : 標準ライブラリ tkinter のみ

書き込むセル（原紙の網掛け入力セット）
  B3  = 年 / D3 = 月
  C13:C43 = 祝日（CSVの曜日が「祝」の日に「祝」）
  D13:D43 = 開始時刻 / E13:E43 = 終了時刻 / F13:F43 = 休憩時間
  J13:J43 = 備考（オプション：CSVの控除事由・特記事項）
※ 行 = 12 + 日 （1日→13行目 … 31日→43行目）
※ 数式セル(A,B,G,H列)は触らない。ただし原紙でG/H列の数式が抜けている行は
  13行目の数式を展開して補完する。

予測チェック（勤怠予測Excel と 勤務実績CSV の突き合わせ。ファイルは読むだけ）
  シート名 = YYYYMM / 3行目=1日 / E=開始 F=終了 G=休憩 H34=総勤務時間
  ・日ごとの開始・終了・休憩の違いを一覧表示
  ・着地見込み（CSVの実績＋今日以降の予定）が 140h～180h に入るかを判定
"""
import calendar
import csv
import os
import re
import sys
import webbrowser
from collections import Counter
from datetime import date, datetime, time, timedelta

import openpyxl
from openpyxl.formula.translate import Translator

SHEET_NAME = "就業記録表"
RITSUAN_URL = "https://app.ritsuan.com/user/closing"
FIRST_ROW = 13          # 1日
LAST_ROW = 43           # 31日
MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
     "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}
MIN_HOURS = 140         # 月の下限
MAX_HOURS = 180         # 月の上限
YOTEI_FIRST_ROW = 3     # 勤怠予測の1日の行


# ----------------------------------------------------------------------
# CSV 読み込み
# ----------------------------------------------------------------------
def _read_csv_rows(path):
    for enc in ("utf-8-sig", "cp932"):
        try:
            with open(path, encoding=enc, newline="") as f:
                return list(csv.reader(f))
        except UnicodeDecodeError:
            continue
    raise ValueError("CSVの文字コードを判定できませんでした")


def _norm(s):
    return re.sub(r"\s+", "", s or "")


def _parse_date(s):
    """'01-Sep-26' → (2026, 9, 1)。失敗したら None"""
    m = re.fullmatch(r"(\d{1,2})-([A-Za-z]{3})-(\d{2,4})", (s or "").strip())
    if not m or m.group(2).title() not in MONTHS:
        return None
    y = int(m.group(3))
    if y < 100:
        y += 2000
    return y, MONTHS[m.group(2).title()], int(m.group(1))


def _parse_hm(s):
    """'9:30' → time / '30:00' → timedelta / 空 → None"""
    s = (s or "").strip()
    if not s:
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", s)
    if not m:
        raise ValueError(f"時刻の形式が不正です: {s!r}")
    h, mi, sec = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
    if h >= 24:
        return timedelta(hours=h, minutes=mi, seconds=sec)
    return time(h, mi, sec)


def parse_csv(path):
    """勤務実績CSVを読み、日ごとのdictのリストを返す"""
    rows = _read_csv_rows(path)

    header_idx = None
    for i, r in enumerate(rows):
        if "日付" in [_norm(c) for c in r] and "始業時間" in [_norm(c) for c in r]:
            header_idx = i
            break
    if header_idx is None:
        raise ValueError("ヘッダ行（日付・始業時間…）が見つかりません。勤務実績CSVですか？")

    col = {}
    for j, c in enumerate(rows[header_idx]):
        col.setdefault(_norm(c), j)      # 同名列は左側を優先
    need = ["曜日", "始業時間", "終業時間", "休憩時間"]
    for n in need:
        if n not in col:
            raise ValueError(f"CSVに列「{n}」がありません")

    def get(r, name):
        j = col.get(name)
        return r[j] if j is not None and j < len(r) else ""

    days = []
    for r in rows[header_idx + 1:]:
        if not r:
            continue
        d = _parse_date(r[0])               # 先頭列が日付（例 01-Sep-26）
        if d is None:
            continue
        y, m, dd = d
        days.append({
            "year": y, "month": m, "day": dd,
            "youbi": _norm(get(r, "曜日")),
            "start": _parse_hm(get(r, "始業時間")),
            "end": _parse_hm(get(r, "終業時間")),
            "brk": _parse_hm(get(r, "休憩時間")),
            "reason": (get(r, "控除事由") or "").strip(),
            "note": (get(r, "特記事項") or "").strip(),
        })
    if not days:
        raise ValueError("CSVから日付行を読み取れませんでした")
    return days


def detect_year_month(days):
    """CSV内で最も多い (年, 月)"""
    (y, m), _ = Counter((d["year"], d["month"]) for d in days).most_common(1)[0]
    return y, m


def detect_from_filename(path):
    """ファイル名中の YYYYMM（例: 勤務実績_202609_…csv）→ (年, 月)。無ければ None"""
    name = os.path.basename(path)
    m = re.search(r"(?<!\d)(20\d{2})(0[1-9]|1[0-2])(?!\d)", name)
    return (int(m.group(1)), int(m.group(2))) if m else None


def check_period(path, days):
    """
    CSVのファイル名から読み取れる年月と、中身の年月を比較する。
    食い違いの内容を文字列のリストで返す（空なら問題なし。ファイル名に年月が無ければ比較しない）。
    """
    problems = []
    from_body = detect_year_month(days)
    from_name = detect_from_filename(path)
    if from_name is not None and from_name != from_body:
        problems.append("CSVのファイル名と中身の年月が一致しません。")
        problems.append(f"ファイル名: {from_name[0]}年{from_name[1]}月")
        problems.append(f"中身　　　: {from_body[0]}年{from_body[1]}月")
    return problems


# ----------------------------------------------------------------------
# Excel 書き込み
# ----------------------------------------------------------------------
def fill_workbook(days, template_path, out_path, year, month, use_remarks=False):
    """
    戻り値: dict(written=書き込んだ日数, warnings=[...])
    """
    targets = [d for d in days if d["year"] == year and d["month"] == month]
    if not targets:
        raise ValueError(f"CSVに {year}年{month}月 のデータがありません")

    wb = openpyxl.load_workbook(template_path)
    if SHEET_NAME not in wb.sheetnames:
        raise ValueError(f"テンプレートにシート「{SHEET_NAME}」がありません")
    ws = wb[SHEET_NAME]
    warnings = []

    ws["B3"] = year
    ws["D3"] = month

    # 入力セットを一度クリア（前月の残りを防ぐ）
    for r in range(FIRST_ROW, LAST_ROW + 1):
        for c in ("C", "D", "E", "F"):
            ws[f"{c}{r}"] = None
        if use_remarks:
            ws[f"J{r}"] = None

    # G/H列の数式が抜けている行は13行目から展開
    for c in ("G", "H"):
        base = ws[f"{c}{FIRST_ROW}"].value
        if not (isinstance(base, str) and base.startswith("=")):
            warnings.append(f"{c}{FIRST_ROW} に数式がありません。{c}列の補完はスキップしました")
            continue
        for r in range(FIRST_ROW + 1, LAST_ROW + 1):
            cur = ws[f"{c}{r}"].value
            if cur is None or cur == "":
                ws[f"{c}{r}"] = Translator(base, origin=f"{c}{FIRST_ROW}") \
                    .translate_formula(f"{c}{r}")

    written = 0
    for d in targets:
        r = 12 + d["day"]
        if not (FIRST_ROW <= r <= LAST_ROW):
            warnings.append(f"{d['day']}日: 行範囲外のためスキップ")
            continue
        if d["youbi"] == "祝":
            ws[f"C{r}"] = "祝"
        if d["start"] is not None and d["end"] is not None:
            ws[f"D{r}"] = d["start"]
            ws[f"E{r}"] = d["end"]
            ws[f"F{r}"] = d["brk"] if d["brk"] is not None else time(0, 0)
            written += 1
        elif d["start"] is not None or d["end"] is not None:
            warnings.append(f"{month}月{d['day']}日: 始業/終業の片方だけ入力されています（未転記）")
        if use_remarks:
            txt = " / ".join(x for x in (d["reason"], d["note"]) if x)
            if txt:
                ws[f"J{r}"] = txt

    wb.save(out_path)
    return {"written": written, "warnings": warnings}


# ----------------------------------------------------------------------
# 勤怠予測チェック
# ----------------------------------------------------------------------
def _to_min(v):
    """time / timedelta / datetime / Excelのシリアル値 → 分。空なら None"""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, str):
        v = _parse_hm(v)
    if isinstance(v, timedelta):
        return round(v.total_seconds() / 60)
    if isinstance(v, (time, datetime)):
        return v.hour * 60 + v.minute
    if isinstance(v, (int, float)):
        return round(v * 24 * 60)
    raise ValueError(f"時刻として読めない値です: {v!r}")


def _hm(minutes):
    if minutes is None:
        return "--:--"
    sign = "-" if minutes < 0 else ""
    h, m = divmod(abs(minutes), 60)
    return f"{sign}{h}:{m:02d}"


def _work_min(start, end, brk):
    if start is None or end is None:
        return 0
    return end - start - (brk or 0)


def _span(start, end, brk):
    if start is None and end is None:
        return "入力なし"
    return f"{_hm(start)}-{_hm(end)} 休{_hm(brk or 0)}"


def read_forecast(path, year, month):
    """
    勤怠予測の YYYYMM シートを読む。
    戻り値: ({日: (開始, 終了, 休憩)}, H34の保存値)  ※単位は分
    """
    name = f"{year}{month:02d}"
    wb = openpyxl.load_workbook(path, data_only=True)
    if name not in wb.sheetnames:
        raise ValueError(f"勤怠予測にシート「{name}」がありません")
    ws = wb[name]
    header = [_norm(str(ws[f"{c}2"].value or "")) for c in "EFG"]
    if header != ["開始", "終了", "休憩"]:
        raise ValueError(f"シート「{name}」のE2:G2が「開始・終了・休憩」ではありません")
    first = ws[f"B{YOTEI_FIRST_ROW}"].value
    if isinstance(first, datetime) and (first.year, first.month, first.day) != (year, month, 1):
        raise ValueError(f"シート「{name}」のB3が {year}/{month}/1 ではありません")

    plan = {}
    for day in range(1, calendar.monthrange(year, month)[1] + 1):
        r = YOTEI_FIRST_ROW + day - 1
        plan[day] = tuple(_to_min(ws[f"{c}{r}"].value) for c in "EFG")
    total = ws["H34"].value
    return plan, None if total is None else _to_min(total)


def check_forecast(days, forecast_path, year, month, today=None):
    """
    予測(Excel)と入力値(CSV)を突き合わせる。
    ・CSVに開始/終了がある日          → 予測と比較
    ・CSVが空で予測がある日（過去）    → 入力漏れとして報告
    ・今日以降で入力が揃っていない日   → 予定どおりと仮定して見込みに加算
    戻り値の時間はすべて分。
    """
    today = today or date.today()
    plan, sheet_total = read_forecast(forecast_path, year, month)
    actual = {d["day"]: d for d in days if d["year"] == year and d["month"] == month}

    diffs = []
    entered = remaining = forecast_total = entered_days = 0
    for day, (ps, pe, pb) in plan.items():
        this = date(year, month, day)
        d = actual.get(day, {})
        s, e, b = (_to_min(d.get(k)) for k in ("start", "end", "brk"))
        label = f"{month}/{day}({'月火水木金土日'[this.weekday()]})"
        planned = _work_min(ps, pe, pb)
        forecast_total += planned

        if (ps is None) != (pe is None):
            diffs.append(f"{label}: 予測の開始/終了が片方だけです")

        complete = s is not None and e is not None
        if not complete and this >= today:
            remaining += planned            # まだ入力前の日
            continue
        if complete:
            entered += _work_min(s, e, b)
            entered_days += 1
            same = (s, e, b or 0) == (ps, pe, pb or 0)
        else:
            same = (s, e, ps, pe) == (None, None, None, None)
        if not same:
            diffs.append(f"{label}: 予測 {_span(ps, pe, pb)} / CSV {_span(s, e, b)}")

    expected = entered + remaining
    if expected < MIN_HOURS * 60:
        judge = f"NG: {MIN_HOURS}h に {_hm(MIN_HOURS * 60 - expected)} 足りません"
    elif expected > MAX_HOURS * 60:
        judge = f"NG: {MAX_HOURS}h を {_hm(expected - MAX_HOURS * 60)} 超えています"
    else:
        judge = (f"OK: {MIN_HOURS}hまで余裕 {_hm(expected - MIN_HOURS * 60)} / "
                 f"{MAX_HOURS}hまで残り {_hm(MAX_HOURS * 60 - expected)}")

    warnings = []
    if sheet_total is not None and sheet_total != forecast_total:
        warnings.append(f"予測ExcelのH34（{_hm(sheet_total)}）と日ごとの合計"
                        f"（{_hm(forecast_total)}）が違います。数式や再計算を確認してください")

    return {"diffs": diffs, "warnings": warnings, "entered": entered,
            "entered_days": entered_days, "remaining": remaining,
            "expected": expected, "forecast_total": forecast_total, "judge": judge}


def format_report(res, year, month):
    lines = [f"―― 予測チェック {year}年{month}月 ――",
             f"予測の合計　　: {_hm(res['forecast_total'])}",
             f"CSVの実績　　 : {_hm(res['entered'])}（{res['entered_days']}日分）",
             f"今後の予定　　: {_hm(res['remaining'])}",
             f"着地見込み　　: {_hm(res['expected'])}",
             f"判定　{res['judge']}"]
    if res["diffs"]:
        lines.append(f"予測と違う日: {len(res['diffs'])}件")
        lines += ["  " + x for x in res["diffs"]]
    else:
        lines.append("予測と違う日: なし")
    lines += ["注意: " + w for w in res["warnings"]]
    return lines


# ----------------------------------------------------------------------
# GUI
# ----------------------------------------------------------------------
def run_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    class Tooltip:
        """ウィジェットにカーソルを置くと吹き出しを表示する"""
        def __init__(self, widget, text, delay=300):
            self.widget, self.text, self.delay = widget, text, delay
            self.tip = None
            self.job = None
            widget.bind("<Enter>", self._schedule, add="+")
            widget.bind("<Leave>", self._hide, add="+")
            widget.bind("<ButtonPress>", self._hide, add="+")

        def _schedule(self, event):
            self._hide()
            self.job = self.widget.after(self.delay, lambda: self._show(event))

        def _show(self, event):
            if self.tip:
                return
            self.tip = tk.Toplevel(self.widget)
            self.tip.wm_overrideredirect(True)
            self.tip.wm_geometry(f"+{event.x_root + 12}+{event.y_root + 18}")
            tk.Label(self.tip, text=self.text, background="#ffffe0",
                     relief="solid", borderwidth=1, padx=6, pady=3).pack()

        def _hide(self, event=None):
            if self.job:
                self.widget.after_cancel(self.job)
                self.job = None
            if self.tip:
                self.tip.destroy()
                self.tip = None

    CSV_HINT = "NJK勤怠をエクスポートでCSV(UTF-8)としてダウンロードしてください"

    root = tk.Tk()
    root.title("勤務実績CSV → 就業記録表")
    root.geometry("640x640")

    csv_var = tk.StringVar()
    tpl_var = tk.StringVar()
    yotei_var = tk.StringVar()
    ym_var = tk.StringVar(value="（CSVを選ぶと自動で判定します）")
    remark_var = tk.BooleanVar(value=False)
    state = {"days": None, "ym": None}

    pad = {"padx": 8, "pady": 5}
    frm = ttk.Frame(root)
    frm.pack(fill="both", expand=True, padx=8, pady=8)
    frm.columnconfigure(1, weight=1)

    def log(msg):
        txt.configure(state="normal")
        txt.insert("end", msg + "\n")
        txt.see("end")
        txt.configure(state="disabled")

    def pick_csv():
        p = filedialog.askopenfilename(
            title="勤務実績CSVを選択",
            filetypes=[("CSV", "*.csv"), ("すべて", "*.*")])
        if not p:
            return
        csv_var.set(p)
        try:
            days = parse_csv(p)
            problems = check_period(p, days)
            if problems:
                state["days"], state["ym"] = None, None
                ym_var.set("（判定できません）")
                log("エラー: " + " / ".join(problems))
                messagebox.showerror("年月の不一致", "\n".join(problems) + "\n\nCSVを確認してください。")
                return
            y, m = detect_year_month(days)
            state["days"], state["ym"] = days, (y, m)
            ym_var.set(f"{y}年{m}月　（CSVから自動判定）")
            log(f"CSV読込OK: {len(days)}日分 / 対象 {y}年{m}月")
            # 同じフォルダに原紙・勤怠予測があれば自動選択
            folder = os.path.dirname(p)
            for var, key in ((tpl_var, "就業記録表"), (yotei_var, "勤怠予測")):
                if var.get():
                    continue
                for f in os.listdir(folder):
                    if f.lower().endswith(".xlsx") and key in f and not f.startswith("~$"):
                        var.set(os.path.join(folder, f))
                        break
        except Exception as e:
            state["days"], state["ym"] = None, None
            ym_var.set("（判定できません）")
            messagebox.showerror("CSVエラー", str(e))

    def pick_tpl():
        p = filedialog.askopenfilename(
            title="就業記録表（原紙）を選択",
            filetypes=[("Excel", "*.xlsx"), ("すべて", "*.*")])
        if p:
            tpl_var.set(p)

    def pick_yotei():
        p = filedialog.askopenfilename(
            title="勤怠予測を選択",
            filetypes=[("Excel", "*.xlsx"), ("すべて", "*.*")])
        if p:
            yotei_var.set(p)

    def run_check():
        try:
            if not csv_var.get() or state["days"] is None:
                raise ValueError("CSVを選択してください")
            if not yotei_var.get():
                raise ValueError("勤怠予測を選択してください")
            y, m = state["ym"]
            # CSVを取り直した場合に備えて読み直す
            days = parse_csv(csv_var.get())
            problems = check_period(csv_var.get(), days)
            if problems:
                raise ValueError("\n".join(problems))
            res = check_forecast(days, yotei_var.get(), y, m)
            for line in format_report(res, y, m):
                log(line)
            summary = f"着地見込み {_hm(res['expected'])}\n{res['judge']}\n\n" \
                      f"予測と違う日: {len(res['diffs'])}件（詳細は下の欄）"
            ng = res["judge"].startswith("NG") or res["diffs"] or res["warnings"]
            (messagebox.showwarning if ng else messagebox.showinfo)("予測チェック", summary)
        except PermissionError:
            messagebox.showerror("エラー", "ファイルを読めません。Excelを閉じてから再実行してください。")
        except Exception as e:
            messagebox.showerror("エラー", str(e))
            log("エラー: " + str(e))

    def execute():
        try:
            if not csv_var.get() or state["days"] is None:
                raise ValueError("CSVを選択してください")
            if not tpl_var.get():
                raise ValueError("就業記録表（原紙）を選択してください")
            y, m = state["ym"]

            default = f"就業記録表_{y}{m:02d}.xlsx"
            out = filedialog.asksaveasfilename(
                title="保存先", defaultextension=".xlsx", initialfile=default,
                initialdir=os.path.dirname(tpl_var.get()),
                filetypes=[("Excel", "*.xlsx")])
            if not out:
                return
            res = fill_workbook(state["days"], tpl_var.get(), out, y, m,
                                use_remarks=remark_var.get())
            log(f"完了: {y}年{m}月 {res['written']}日分を書き込みました → {out}")
            for w in res["warnings"]:
                log("注意: " + w)
            messagebox.showinfo("完了", f"{res['written']}日分を書き込みました。\n{out}")
        except PermissionError:
            messagebox.showerror("エラー", "保存先のExcelが開かれています。閉じてから再実行してください。")
        except Exception as e:
            messagebox.showerror("エラー", str(e))
            log("エラー: " + str(e))

    csv_label = ttk.Label(frm, text="勤務実績CSV")
    csv_label.grid(row=0, column=0, sticky="w", **pad)
    csv_entry = ttk.Entry(frm, textvariable=csv_var)
    csv_entry.grid(row=0, column=1, sticky="ew", **pad)
    csv_btn = ttk.Button(frm, text="参照…", command=pick_csv)
    csv_btn.grid(row=0, column=2, **pad)
    for w in (csv_label, csv_entry, csv_btn):
        Tooltip(w, CSV_HINT)

    ttk.Label(frm, text="就業記録表（原紙）").grid(row=1, column=0, sticky="w", **pad)
    ttk.Entry(frm, textvariable=tpl_var).grid(row=1, column=1, sticky="ew", **pad)
    ttk.Button(frm, text="参照…", command=pick_tpl).grid(row=1, column=2, **pad)

    ttk.Label(frm, text="勤怠予測（チェック用）").grid(row=2, column=0, sticky="w", **pad)
    ttk.Entry(frm, textvariable=yotei_var).grid(row=2, column=1, sticky="ew", **pad)
    ttk.Button(frm, text="参照…", command=pick_yotei).grid(row=2, column=2, **pad)

    ym = ttk.Frame(frm)
    ym.grid(row=3, column=0, columnspan=3, sticky="w", **pad)
    ttk.Label(ym, text="対象年月").pack(side="left")
    ttk.Label(ym, textvariable=ym_var, font=("", 10, "bold")).pack(side="left", padx=(12, 0))

    ttk.Checkbutton(frm, text="CSVの控除事由・特記事項を「備考」欄(J列)にも転記する",
                    variable=remark_var).grid(row=4, column=0, columnspan=3, sticky="w", **pad)

    btns = ttk.Frame(frm)
    btns.grid(row=5, column=0, columnspan=3, **pad)
    ttk.Button(btns, text="予測チェック", command=run_check).pack(side="left", padx=6)
    ttk.Button(btns, text="書き込み実行", command=execute).pack(side="left", padx=6)
    ttk.Button(btns, text="リツアンSTC提出",
               command=lambda: webbrowser.open(RITSUAN_URL)).pack(side="left", padx=6)

    txt = tk.Text(frm, height=10, state="disabled")
    txt.grid(row=6, column=0, columnspan=3, sticky="nsew", **pad)
    scroll = ttk.Scrollbar(frm, command=txt.yview)
    scroll.grid(row=6, column=3, sticky="ns", pady=5)
    txt.configure(yscrollcommand=scroll.set)
    frm.rowconfigure(6, weight=1)

    root.mainloop()


if __name__ == "__main__":
    run_gui()
