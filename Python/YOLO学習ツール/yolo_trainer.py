# -*- coding: utf-8 -*-
"""YOLO 学習ツール (セグメンテーション / 物体検出)

    pip install ultralytics pillow opencv-python
    python yolo_trainer.py
"""
import argparse
import json
import os
import queue
import random
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

import cv2
import numpy as np
from PIL import Image, ImageOps, ImageTk

IMG_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
VIDEO_EXT = {".mp4", ".mov", ".avi", ".mkv", ".m4v"}
COLORS = ["#00ff66", "#ff4081", "#ffd600", "#00e5ff", "#ff6d00", "#b388ff"]
GROUP_SEP = "__"  # ファイル名「元データ名__番号.jpg」


# ---------------------------------------------------------------- データ処理
def write_jpg(path, bgr):
    """日本語パスでも保存できる imwrite"""
    ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, 95])
    if not ok:
        raise IOError(f"画像を変換できません: {path}")
    buf.tofile(str(path))


def unique_prefix(images_dir, stem):
    stem = stem.replace(GROUP_SEP, "_")
    name, n = stem, 2
    while any(p.name.startswith(name + GROUP_SEP) for p in images_dir.iterdir()):
        name, n = f"{stem}_{n}", n + 1
    return name


def extract_frames(video, images_dir, interval_sec, diff_th, progress=None):
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise IOError(f"動画を開けません: {video}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    step = max(1, round(fps * interval_sec))
    prefix = unique_prefix(images_dir, Path(video).stem)
    index = saved = 0
    last = None
    while cap.grab():
        if index % step == 0:
            ok, frame = cap.retrieve()
            if ok:
                small = cv2.cvtColor(cv2.resize(frame, (64, 36)), cv2.COLOR_BGR2GRAY)
                if last is None or float(cv2.absdiff(small, last).mean()) >= diff_th:
                    write_jpg(images_dir / f"{prefix}{GROUP_SEP}{index:06d}.jpg", frame)
                    last = small
                    saved += 1
            if progress:
                progress(index, total, saved)
        index += 1
    cap.release()
    return saved


def find_images(folder, recursive=False):
    items = Path(folder).rglob("*") if recursive else Path(folder).iterdir()
    return sorted(p for p in items if p.is_file() and p.suffix.lower() in IMG_EXT)


def import_images(files, images_dir, progress=None):
    """写真はスマホの回転情報(EXIF)を反映して保存し直す。1枚を1グループにする。

    読めないファイルは飛ばし、(取り込んだ枚数, 失敗したファイル名) を返す。
    """
    count, failed = 0, []
    for i, f in enumerate(files, 1):
        try:
            with Image.open(f) as im:
                rgb = ImageOps.exif_transpose(im).convert("RGB")
            prefix = unique_prefix(images_dir, Path(f).stem)
            rgb.save(images_dir / f"{prefix}{GROUP_SEP}0.jpg", quality=95)
            count += 1
        except (OSError, ValueError, Image.DecompressionBombError):
            failed.append(Path(f).name)
        if progress:
            progress(i, len(files))
    return count, failed


def load_labels(path, w, h):
    shapes = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            v = line.split()
            if len(v) >= 7 and len(v) % 2 == 1:
                pts = [(float(v[i]) * w, float(v[i + 1]) * h) for i in range(1, len(v), 2)]
                shapes.append((int(v[0]), pts))
    return shapes


def save_labels(path, shapes, w, h):
    lines = []
    for cls, pts in shapes:
        xy = " ".join(f"{min(max(x / w, 0), 1):.6f} {min(max(y / h, 0), 1):.6f}" for x, y in pts)
        lines.append(f"{cls} {xy}")
    path.write_text("".join(s + "\n" for s in lines), encoding="utf-8")


def build_dataset(project, classes, val_ratio=0.2, seed=0):
    """ラベルファイルがある画像だけを使う(空ファイル=背景画像)。

    同じ動画のコマは似ているので、動画が複数あれば動画単位で分割する。
    1本の動画に偏っている場合は、その後ろ側を val にする。
    """
    images = sorted(p for p in (project / "images").iterdir() if p.suffix.lower() in IMG_EXT)
    done = [p for p in images if (project / "labels" / (p.stem + ".txt")).exists()]
    positives = [p for p in done if (project / "labels" / (p.stem + ".txt")).stat().st_size > 0]
    if len(done) < 5 or len(positives) < 2:
        raise ValueError("保存済み画像が5枚以上、そのうち輪郭ありが2枚以上必要です。")

    groups = {}
    for p in done:
        groups.setdefault(p.stem.rsplit(GROUP_SEP, 1)[0], []).append(p)
    target = max(1, round(len(done) * val_ratio))
    keys = sorted(groups)
    random.Random(seed).shuffle(keys)
    val, warnings = [], []
    for k in keys:
        # 目標を大きく超えるグループは丸ごと val にしない
        if len(val) < target and len(val) + len(groups[k]) <= max(target * 1.5, target + 1):
            val += groups[k]
    if not val or len(val) == len(done):
        val = done[-target:]
        warnings.append("動画単位で分割できないため、末尾のコマを val にしました。評価は甘めに出ます。")
    val_set = set(val)
    train = [p for p in done if p not in val_set]
    for name, items in (("train", train), ("val", val)):
        if not any(p in positives for p in items):
            warnings.append(f"{name} に輪郭ありの画像がありません。画像を追加するか分割の種を変えてください。")

    out = project / "dataset"
    if out.exists():
        shutil.rmtree(out)
    for split, items in (("train", train), ("val", val)):
        (out / "images" / split).mkdir(parents=True)
        (out / "labels" / split).mkdir(parents=True)
        for p in items:
            shutil.copy2(p, out / "images" / split / p.name)
            shutil.copy2(project / "labels" / (p.stem + ".txt"), out / "labels" / split / (p.stem + ".txt"))
    data = {"path": out.resolve().as_posix(), "train": "images/train", "val": "images/val",
            "names": {i: n for i, n in enumerate(classes)}}
    yaml_path = out / "data.yaml"
    # JSON は YAML としても読める
    yaml_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return yaml_path, len(train), len(val), warnings


def mask_to_polygon(xy):
    pts = np.asarray(xy, dtype=np.float32)
    if len(pts) < 3:
        return None
    eps = 0.002 * cv2.arcLength(pts, True)
    approx = cv2.approxPolyDP(pts, eps, True).reshape(-1, 2)
    return [(float(x), float(y)) for x, y in approx] if len(approx) >= 3 else None


def parse_classes(text):
    names = (s.strip() for s in text.replace("、", ",").split(","))
    return list(dict.fromkeys(n for n in names if n))


def create_project(parent, name, classes):
    """parent の下にプロジェクトフォルダを作る。入力に問題があれば ValueError。"""
    name = name.strip()
    if not name:
        raise ValueError("プロジェクト名を入力してください。")
    if name.endswith(".") or any(c in '\\/:*?"<>|' for c in name):
        raise ValueError('プロジェクト名に \\ / : * ? " < > | は使えません。末尾の . も使えません。')
    if not str(parent).strip() or not Path(parent).is_dir():
        raise ValueError("保存先のフォルダを選んでください。")
    if (Path(parent) / "classes.txt").exists():
        raise ValueError("保存先が既存のプロジェクトフォルダです。別の場所を選んでください。")
    if not classes:
        raise ValueError("クラス名を1つ以上入力してください。")
    project = Path(parent).resolve() / name
    if project.exists() and (not project.is_dir() or any(project.iterdir())):
        raise ValueError(f"同じ名前のファイルか、中身のあるフォルダがあります。\n{project}")
    (project / "images").mkdir(parents=True, exist_ok=True)
    (project / "labels").mkdir(exist_ok=True)
    (project / "classes.txt").write_text("\n".join(classes) + "\n", encoding="utf-8")
    return project


def clean_path(text):
    """「パスのコピー」で付く前後の " を取り除く"""
    return text.strip().strip('"').strip()


def is_yoloe_model(path):
    return "yoloe" in Path(path).name.lower()


def migrate_settings(saved):
    """以前の「下書きモデル」「学習のベースモデル」を base_model にまとめる"""
    if "base_model" not in saved:
        for key in ("draft_model", "train_model"):
            value = clean_path(saved.get(key, ""))
            if value and not is_yoloe_model(value):
                saved["base_model"] = value
                break
    return saved


def load_model(path):
    if "yoloe" in Path(path).name.lower():
        from ultralytics import YOLOE
        return YOLOE(path)
    from ultralytics import YOLO
    return YOLO(path)


def class_report(names, project_classes):
    """モデルのクラス一覧と、プロジェクトのクラスとの違いを文章にする。names は {番号: クラス名}"""
    lines = [f"モデルのクラス: {len(names)} 個", ""]
    for i, n in sorted(names.items()):
        mark = "   ← プロジェクトにも登録あり" if n in project_classes else ""
        lines.append(f"  {i}: {n}{mark}")
    if project_classes:
        model_names = set(names.values())
        missing = [c for c in project_classes if c not in model_names]
        lines += ["", f"プロジェクトのクラス: {', '.join(project_classes)}"]
        if missing:
            lines.append(f"このモデルに無いもの: {', '.join(missing)}")
        else:
            lines.append("プロジェクトのクラスは、すべてこのモデルにあります。")
        lines.append("(クラス名は、大文字・小文字まで同じものを「同じ」としています)")
    return "\n".join(lines)


# ---------------------------------------------------------------- 別プロセス処理
def worker_train(cfg):
    from ultralytics import YOLO
    model = YOLO(cfg.pop("model"))
    model.train(**cfg)
    print(f"\n=== 学習完了 ===\nBEST: {Path(model.trainer.best).resolve()}", flush=True)


def worker_predict(cfg):
    model = load_model(cfg["model"])
    if cfg["prompt"]:
        if not hasattr(model, "set_classes"):
            raise ValueError("検出ワードは YOLOE モデルでのみ使えます。")
        model.set_classes([s.strip() for s in cfg["prompt"].split(",") if s.strip()])
    source = cfg["source"]
    is_image = Path(source).suffix.lower() in IMG_EXT
    if source.isdigit():
        source = int(source)
    window = "predict (q / Esc: quit)"
    for r in model.predict(source, conf=cfg["conf"], imgsz=cfg["imgsz"], stream=True, verbose=False):
        cv2.imshow(window, r.plot())
        print(f"検出数: {len(r.boxes)}", flush=True)
        key = cv2.waitKey(0 if is_image else 1) & 0xFF
        if key in (ord("q"), 27):
            break
    cv2.destroyAllWindows()


# ---------------------------------------------------------------- GUI
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("YOLO 学習ツール")
        self.geometry("1200x800")
        self.project = None
        self.classes = []
        self.images, self.index = [], -1
        self.image, self.photo = None, None
        self.shapes, self.drawing = [], []
        self.selected = None
        self.dirty = False
        self.scale, self.ox, self.oy = 1.0, 0.0, 0.0
        self.drag_start = self.pan_start = None
        self.sam = self.sam_name = None
        self.draft = self.draft_key = None
        self.busy = False
        self.proc = None
        self.msgs = queue.Queue()

        top = ttk.Frame(self, padding=4)
        top.pack(fill="x")
        ttk.Button(top, text="＋ 新規プロジェクト作成", command=self.new_project).pack(side="left")
        ttk.Button(top, text="既存のプロジェクトを開く", command=self.open_project).pack(side="left", padx=6)
        self.project_var = tk.StringVar(value="未選択")
        ttk.Label(top, textvariable=self.project_var).pack(side="left", padx=8)

        self.status = tk.StringVar(value="まず「新規プロジェクト作成」か「既存のプロジェクトを開く」を押してください")
        ttk.Label(self, textvariable=self.status, relief="sunken", anchor="w").pack(side="bottom", fill="x")

        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True)
        self._build_collect()
        self._build_annotate()
        self._build_train()
        self._build_predict()
        self.defaults = {k: v.get() for k, v in self.setting_vars().items()}
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self.poll)

    # ---------- 共通
    def need_project(self):
        if self.project is None:
            messagebox.showwarning("確認", "先にプロジェクトを作成するか、開いてください。")
        return self.project is not None

    def run_thread(self, label, work, done):
        if self.busy:
            self.status.set("別の処理中です。終わるまでお待ちください")
            return
        self.busy = True
        self.status.set(label)

        def target():
            try:
                result = work()
                self.msgs.put(("call", lambda: done(result)))
            except Exception as e:
                text = f"{type(e).__name__}: {e}"
                self.msgs.put(("call", lambda: messagebox.showerror("エラー", text)))
                self.msgs.put(("call", lambda: self.status.set("エラーが発生しました")))
            finally:
                self.msgs.put(("idle", None))

        threading.Thread(target=target, daemon=True).start()

    def poll(self):
        try:
            for _ in range(500):
                kind, value = self.msgs.get_nowait()
                if kind == "call":
                    value()
                elif kind == "idle":
                    self.busy = False
                elif kind == "status":
                    self.status.set(value)
                elif kind == "log":
                    self.add_log(value)
                elif kind == "exit":
                    self.on_proc_exit(value)
        except queue.Empty:
            pass
        finally:
            self.after(100, self.poll)

    def can_switch(self):
        if self.busy or self.proc:
            messagebox.showwarning("確認", "処理の終了後に切り替えてください。")
            return False
        return True

    def new_project(self):
        if not self.can_switch():
            return
        win = tk.Toplevel(self)
        win.title("新規プロジェクト作成")
        win.resizable(False, False)
        win.transient(self)
        f = ttk.Frame(win, padding=16)
        f.pack(fill="both", expand=True)
        name = tk.StringVar()
        parent = tk.StringVar(value=str(self.project.parent) if self.project else "")
        classes = tk.StringVar()
        entries = []
        for row, (text, var) in enumerate(
                [("プロジェクト名", name), ("保存先", parent), ("クラス名 (カンマ区切り)", classes)]):
            ttk.Label(f, text=text).grid(row=row, column=0, sticky="w", pady=4)
            entry = ttk.Entry(f, textvariable=var, width=50)
            entry.grid(row=row, column=1, padx=6)
            entries.append(entry)

        def browse():
            folder = filedialog.askdirectory(title="保存先", parent=win)
            if folder:
                parent.set(folder)

        ttk.Button(f, text="参照", command=browse).grid(row=1, column=2)
        ttk.Label(f, text="保存先の中に、プロジェクト名のフォルダを作ります。\n"
                          "クラス名は学習させたい対象の名前です (英数字推奨。例: train, sticker)").grid(
            row=3, column=0, columnspan=3, sticky="w", pady=8)

        def create(_=None):
            if not self.can_switch():
                return
            try:
                project = create_project(parent.get(), name.get(), parse_classes(classes.get()))
            except (ValueError, OSError) as e:
                messagebox.showerror("作成できません", str(e), parent=win)
                return
            win.destroy()
            self.open_project(project)
            self.tabs.select(0)
            self.status.set("プロジェクトを作成しました。次は画像を集めてください")

        buttons = ttk.Frame(f)
        buttons.grid(row=4, column=0, columnspan=3, sticky="e")
        ttk.Button(buttons, text="作成", command=create).pack(side="left", padx=6)
        ttk.Button(buttons, text="キャンセル", command=win.destroy).pack(side="left")
        win.bind("<Return>", create)
        win.bind("<Escape>", lambda e: win.destroy())
        entries[0].focus_set()
        win.wait_visibility()
        win.grab_set()
        return win, (name, parent, classes), create

    def open_project(self, path=None):
        if not self.can_switch():
            return
        path = path or filedialog.askdirectory(title="既存のプロジェクトフォルダ")
        if not path:
            return
        project = Path(path)
        cf = project / "classes.txt"
        classes = []
        if cf.exists():
            classes = [s.strip() for s in cf.read_text(encoding="utf-8").splitlines() if s.strip()]
        if not classes:
            messagebox.showwarning(
                "プロジェクトではありません",
                "選んだフォルダに、クラス名が入った classes.txt がありません。\n"
                "新しく始めるときは「新規プロジェクト作成」を使ってください。")
            return
        self.save_current()
        self.save_settings()
        self.project = project
        (project / "images").mkdir(exist_ok=True)
        (project / "labels").mkdir(exist_ok=True)
        self.classes = classes
        self.save_classes()
        self.load_settings()
        self.class_box["values"] = self.classes
        self.class_box.current(0)
        self.project_var.set(str(self.project))
        self.index, self.image, self.shapes, self.drawing = -1, None, [], []
        self.refresh_list()
        if self.images:
            self.show_image(0)
        else:
            self.redraw()
        self.status.set(f"画像 {len(self.images)} 枚")

    def setting_vars(self):
        v = {"sam": self.sam_var, "base_model": self.base_model, "draft_prompt": self.draft_prompt,
             "pred_model": self.pred_model, "pred_source": self.pred_source, "pred_conf": self.pred_conf,
             "pred_imgsz": self.pred_imgsz, "pred_prompt": self.pred_prompt}
        v.update({"train_" + k: x for k, x in self.train_vars.items()})
        return v

    def load_settings(self):
        """前のプロジェクトの値が残らないよう、初期値に戻してから読み込む"""
        saved = {}
        path = self.project / "settings.json"
        if path.exists():
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.status.set("settings.json を読めないため、初期設定を使います")
        saved = migrate_settings(saved)
        for k, var in self.setting_vars().items():
            var.set(saved.get(k, self.defaults[k]))

    def save_settings(self):
        if self.project is None:
            return
        data = {k: v.get() for k, v in self.setting_vars().items()}
        try:
            (self.project / "settings.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as e:
            self.status.set(f"設定を保存できません: {e}")

    def save_classes(self):
        (self.project / "classes.txt").write_text("\n".join(self.classes) + "\n", encoding="utf-8")

    # ---------- 1. 画像収集
    def _build_collect(self):
        f = ttk.Frame(self.tabs, padding=16)
        self.tabs.add(f, text="1. 画像を集める")
        box = ttk.LabelFrame(f, text="動画からフレームを切り出す", padding=12)
        box.pack(fill="x")
        self.interval = tk.DoubleVar(value=1.0)
        self.diff_th = tk.DoubleVar(value=3.0)
        ttk.Label(box, text="間隔(秒)").grid(row=0, column=0, sticky="w")
        ttk.Spinbox(box, from_=0.1, to=60, increment=0.1, textvariable=self.interval, width=8).grid(row=0, column=1, padx=6)
        ttk.Label(box, text="似たコマの除外しきい値 (0で除外なし)").grid(row=0, column=2, padx=(16, 0))
        ttk.Spinbox(box, from_=0, to=50, increment=0.5, textvariable=self.diff_th, width=8).grid(row=0, column=3, padx=6)
        ttk.Button(box, text="動画を選んで切り出し", command=self.do_extract).grid(row=1, column=0, columnspan=2, pady=(10, 0), sticky="w")
        box2 = ttk.LabelFrame(f, text="写真を取り込む", padding=12)
        box2.pack(fill="x", pady=12)
        ttk.Label(box2, foreground="#c00000",
                  text="⚠ プロジェクトフォルダと、その中のフォルダは指定できません。"
                       "元の写真はプロジェクトの外に置いてください。").pack(anchor="w", pady=(0, 8))
        row = ttk.Frame(box2)
        row.pack(anchor="w")
        ttk.Button(row, text="フォルダを選んで取り込み", command=self.do_import_folder).pack(side="left")
        ttk.Button(row, text="写真を選んで取り込み", command=self.do_import).pack(side="left", padx=8)
        self.recursive = tk.BooleanVar(value=False)
        ttk.Checkbutton(box2, text="フォルダ取り込みでサブフォルダも含める", variable=self.recursive).pack(anchor="w", pady=(8, 0))

    def do_extract(self):
        if not self.need_project():
            return
        pattern = " ".join("*" + e for e in sorted(VIDEO_EXT))
        videos = filedialog.askopenfilenames(filetypes=[("動画", pattern), ("すべて", "*.*")])
        if not videos:
            return
        out, sec, th = self.project / "images", self.interval.get(), self.diff_th.get()

        def work():
            total_saved = 0
            for v in videos:
                total_saved += extract_frames(
                    v, out, sec, th,
                    lambda i, t, s: self.msgs.put(("status", f"切り出し中 {Path(v).name}: {i}/{t} ({s}枚保存)")))
            return total_saved

        self.run_thread("切り出し中...", work, self.after_add)

    def do_import(self):
        if not self.need_project():
            return
        pattern = " ".join("*" + e for e in sorted(IMG_EXT))
        files = filedialog.askopenfilenames(filetypes=[("画像", pattern), ("すべて", "*.*")])
        if files:
            self.start_import(files)

    def do_import_folder(self):
        if not self.need_project():
            return
        folder = filedialog.askdirectory(title="取り込む画像があるフォルダ")
        if not folder:
            return
        src, root = Path(folder).resolve(), self.project.resolve()
        if src == root or root in src.parents:
            messagebox.showwarning(
                "指定できないフォルダです",
                "プロジェクトフォルダと、その中のフォルダは指定できません。\n"
                "元の写真をプロジェクトの外のフォルダに置いて、そのフォルダを指定してください。\n\n"
                f"現在のプロジェクト:\n{root}")
            return
        try:
            files = find_images(src, self.recursive.get())
        except OSError as e:
            messagebox.showerror("エラー", str(e))
            return
        # サブフォルダ検索でプロジェクト内の画像を拾わないようにする
        files = [f for f in files if root not in f.parents]
        if not files:
            messagebox.showinfo("確認", f"画像が見つかりません。\n対応形式: {' '.join(sorted(IMG_EXT))}")
        elif messagebox.askyesno("確認", f"{len(files)} 枚の画像を取り込みますか?"):
            self.start_import(files)

    def start_import(self, files):
        out = self.project / "images"

        def work():
            return import_images(
                files, out, lambda i, n: self.msgs.put(("status", f"取り込み中... {i}/{n}")))

        def done(result):
            self.after_add(*result)

        self.run_thread("取り込み中...", work, done)

    def after_add(self, count, failed=()):
        self.refresh_list()
        if self.image is None and self.images:
            self.show_image(0)
        total = len(self.images)
        self.status.set(f"{count} 枚追加しました (合計 {total} 枚)")
        text = f"画像の読み込みが完了しました。\n\n追加: {count} 枚 / 合計: {total} 枚"
        if failed:
            names = "\n".join(failed[:10]) + ("\n..." if len(failed) > 10 else "")
            text += f"\n\n{len(failed)} 枚は読み込めず、飛ばしました。\n{names}"
        if count == 0:
            messagebox.showwarning("読み込み結果", text + "\n\n画像は追加されませんでした。")
        elif messagebox.askyesno(
                "読み込み完了",
                text + "\n\n次の手順は「2. アノテーション」です。\n"
                       "画像の対象を囲んで、正解データを作ります。\n"
                       "(画像を追加する場合は「いいえ」を選んでください)\n\n"
                       "アノテーションに進みますか?"):
            self.tabs.select(1)
            self.canvas.focus_set()

    # ---------- 2. アノテーション
    def _build_annotate(self):
        f = ttk.Frame(self.tabs)
        self.tabs.add(f, text="2. アノテーション")
        left = ttk.Frame(f)
        left.pack(side="left", fill="y")
        self.listbox = tk.Listbox(left, width=30, exportselection=False)
        sb = ttk.Scrollbar(left, command=self.listbox.yview)
        self.listbox.config(yscrollcommand=sb.set)
        self.listbox.pack(side="left", fill="y")
        sb.pack(side="left", fill="y")
        self.listbox.bind("<<ListboxSelect>>", self.on_list)

        right = ttk.Frame(f)
        right.pack(side="left", fill="both", expand=True)
        bar = ttk.Frame(right, padding=2)
        bar.pack(fill="x")
        self.mode = tk.StringVar(value="sam")
        ttk.Radiobutton(bar, text="SAM補助 (S)", variable=self.mode, value="sam", command=self.cancel_drawing).pack(side="left")
        ttk.Radiobutton(bar, text="手描き (P)", variable=self.mode, value="poly", command=self.cancel_drawing).pack(side="left", padx=6)
        ttk.Label(bar, text="SAM").pack(side="left")
        self.sam_var = tk.StringVar(value="mobile_sam.pt")
        ttk.Combobox(bar, textvariable=self.sam_var, width=13,
                     values=["sam2.1_t.pt", "sam2.1_s.pt", "sam2.1_b.pt", "mobile_sam.pt"]).pack(side="left", padx=4)
        ttk.Label(bar, text="クラス").pack(side="left", padx=(8, 0))
        self.class_box = ttk.Combobox(bar, state="readonly", width=14)
        self.class_box.pack(side="left", padx=4)
        ttk.Button(bar, text="クラス追加", command=self.add_class).pack(side="left")
        ttk.Button(bar, text="名前変更", command=self.rename_class).pack(side="left", padx=2)
        ttk.Button(bar, text="選択に適用 (C)", command=self.change_shape_class).pack(side="left")

        bar2 = ttk.Frame(right, padding=2)
        bar2.pack(fill="x")
        for text, cmd in [("◀ 前 (A)", lambda: self.step(-1)), ("次 ▶ (D)", lambda: self.step(1)),
                          ("保存 (Ctrl+S)", lambda: self.save_current(force=True)),
                          ("背景として保存 (B)", self.mark_background),
                          ("選択削除 (Del)", self.delete_selected), ("未保存に戻す", self.unmark),
                          ("画像を削除", self.delete_image)]:
            ttk.Button(bar2, text=text, command=cmd).pack(side="left", padx=1)

        bar3 = ttk.Frame(right, padding=2)
        bar3.pack(fill="x")
        ttk.Label(bar3, text="ベースモデル").pack(side="left")
        self.base_model = tk.StringVar(value="yolo11n-seg.pt")
        ttk.Combobox(bar3, textvariable=self.base_model, width=20, values=[  # -seg 付き=輪郭、なし=物体検出
            f"{base}{size}{task}.pt" for base in ("yolo11", "yolo26")
            for task in ("-seg", "") for size in "nsm"] + ["yoloe-26s-seg.pt"]).pack(side="left", padx=4)
        ttk.Button(bar3, text="選択", command=lambda: self.pick_model(self.base_model)).pack(side="left")
        ttk.Button(bar3, text="クラス表示", command=lambda: self.show_model_classes(self.base_model)).pack(
            side="left", padx=4)
        ttk.Label(bar3, text="YOLOEワード(空欄=クラス名)").pack(side="left", padx=(8, 0))
        self.draft_prompt = tk.StringVar(value="")
        ttk.Entry(bar3, textvariable=self.draft_prompt, width=10).pack(side="left", padx=4)
        ttk.Button(bar3, text="自動下書き (G)", command=self.auto_draft).pack(side="left")

        ttk.Label(right, text="SAM: 対象をドラッグで囲む(またはクリック) / 手描き: 左クリックで頂点、右クリックかEnterで確定、"
                              "BackSpaceで1点戻る / ホイール: 拡大縮小、中ドラッグ: 移動、F: 全体表示",
                  wraplength=900).pack(fill="x", padx=4)
        self.canvas = tk.Canvas(right, bg="#202020", highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)
        c = self.canvas
        c.bind("<Configure>", lambda e: self.fit())
        c.bind("<ButtonPress-1>", self.on_press)
        c.bind("<B1-Motion>", self.on_drag)
        c.bind("<ButtonRelease-1>", self.on_release)
        c.bind("<Button-3>", self.on_right)
        c.bind("<ButtonPress-2>", lambda e: setattr(self, "pan_start", (e.x, e.y)))
        c.bind("<B2-Motion>", self.on_pan)
        c.bind("<MouseWheel>", lambda e: self.zoom(e, 1.2 if e.delta > 0 else 1 / 1.2))
        c.bind("<Button-4>", lambda e: self.zoom(e, 1.2))
        c.bind("<Button-5>", lambda e: self.zoom(e, 1 / 1.2))
        keys = {"a": lambda: self.step(-1), "d": lambda: self.step(1), "b": self.mark_background,
                "g": self.auto_draft, "f": self.fit, "c": self.change_shape_class,
                "s": lambda: (self.mode.set("sam"), self.cancel_drawing()),
                "p": lambda: (self.mode.set("poly"), self.cancel_drawing()),
                "<Delete>": self.delete_selected, "<Return>": self.close_polygon,
                "<Escape>": self.cancel_drawing, "<BackSpace>": self.undo_point,
                "<Control-s>": lambda: self.save_current(force=True)}
        for key, fn in keys.items():
            self.bind(key, lambda e, fn=fn: self.on_key(e, fn))

    def on_key(self, event, fn):
        if self.tabs.index("current") != 1:
            return
        if isinstance(event.widget, (tk.Entry, ttk.Entry)):  # Combobox/Spinboxも含む
            return
        fn()

    def label_path(self, image_path):
        return self.project / "labels" / (image_path.stem + ".txt")

    def list_text(self, p):
        lp = self.label_path(p)
        mark = "　" if not lp.exists() else ("✔" if lp.stat().st_size else "背")
        return f"{mark} {p.name}"

    def refresh_list(self):
        current = self.images[self.index] if 0 <= self.index < len(self.images) else None
        self.images = sorted(p for p in (self.project / "images").iterdir() if p.suffix.lower() in IMG_EXT)
        self.index = self.images.index(current) if current in self.images else -1
        self.listbox.delete(0, "end")
        for p in self.images:
            self.listbox.insert("end", self.list_text(p))
        if self.index >= 0:
            self.listbox.selection_set(self.index)

    def update_list_item(self, i):
        self.listbox.delete(i)
        self.listbox.insert(i, self.list_text(self.images[i]))
        if i == self.index:
            self.listbox.selection_set(i)

    def on_list(self, _):
        sel = self.listbox.curselection()
        if sel and sel[0] != self.index:
            self.save_current()
            self.show_image(sel[0])
        self.canvas.focus_set()

    def show_image(self, i):
        try:
            with Image.open(self.images[i]) as im:
                self.image = im.convert("RGB")
        except OSError as e:
            messagebox.showerror("エラー", f"画像を開けません: {e}")
            return
        self.index = i
        self.shapes = load_labels(self.label_path(self.images[i]), *self.image.size)
        self.drawing, self.selected, self.dirty = [], None, False
        self.listbox.selection_clear(0, "end")
        self.listbox.selection_set(i)
        self.listbox.see(i)
        self.fit()
        n_done = sum(self.label_path(p).exists() for p in self.images)
        self.status.set(f"{i + 1}/{len(self.images)}  保存済み {n_done} 枚")

    def step(self, d):
        if self.images and 0 <= self.index + d < len(self.images):
            self.save_current()
            self.show_image(self.index + d)

    def save_current(self, force=False):
        """変更があれば自動保存。force は明示的な保存(輪郭0なら背景扱い)。"""
        if self.image is None or self.index < 0 or not (self.dirty or force):
            return
        if force and self.drawing:
            self.status.set("描きかけの輪郭があります。確定(Enter)か取消(Esc)してください")
            return
        save_labels(self.label_path(self.images[self.index]), self.shapes, *self.image.size)
        self.dirty = False
        self.update_list_item(self.index)
        if force:
            self.status.set(f"保存しました (輪郭 {len(self.shapes)} 個)")

    def mark_background(self):
        if self.image is None:
            return
        if self.shapes and not messagebox.askyesno("確認", "輪郭をすべて消して背景画像にしますか?"):
            return
        self.shapes, self.drawing, self.selected = [], [], None
        self.save_current(force=True)
        self.redraw()

    def unmark(self):
        if self.image is None or not messagebox.askyesno("確認", "この画像の輪郭を削除して未保存に戻しますか?"):
            return
        self.label_path(self.images[self.index]).unlink(missing_ok=True)
        self.shapes, self.drawing, self.selected, self.dirty = [], [], None, False
        self.update_list_item(self.index)
        self.redraw()

    def delete_image(self):
        if self.image is None or not messagebox.askyesno("確認", "この画像とラベルを削除しますか? (元に戻せません)"):
            return
        p, i = self.images[self.index], self.index
        self.label_path(p).unlink(missing_ok=True)
        p.unlink()
        self.image, self.index, self.dirty, self.shapes, self.drawing = None, -1, False, [], []
        self.refresh_list()
        if self.images:
            self.show_image(min(i, len(self.images) - 1))
        else:
            self.redraw()

    def add_class(self):
        if not self.need_project():
            return
        name = simpledialog.askstring("クラス追加", "クラス名 (英数字推奨)")
        name = (name or "").strip()
        if name and name not in self.classes:
            self.classes.append(name)
            self.save_classes()
            self.class_box["values"] = self.classes
            self.class_box.current(len(self.classes) - 1)
        self.canvas.focus_set()

    def rename_class(self):
        if not self.need_project():
            return
        i = max(self.class_box.current(), 0)
        name = simpledialog.askstring("クラス名変更", "新しいクラス名", initialvalue=self.classes[i])
        name = (name or "").strip()
        if name and name not in self.classes:
            self.classes[i] = name
            self.save_classes()
            self.class_box["values"] = self.classes
            self.class_box.current(i)
            self.redraw()
        self.canvas.focus_set()

    def change_shape_class(self):
        if self.selected is None:
            self.status.set("クラスを変える輪郭をクリックで選んでください")
            return
        cls = max(self.class_box.current(), 0)
        self.shapes[self.selected] = (cls, self.shapes[self.selected][1])
        self.dirty = True
        self.redraw()
        self.canvas.focus_set()

    # ---------- 描画と座標
    def to_canvas(self, x, y):
        return x * self.scale + self.ox, y * self.scale + self.oy

    def to_image(self, x, y):
        w, h = self.image.size
        return min(max((x - self.ox) / self.scale, 0), w), min(max((y - self.oy) / self.scale, 0), h)

    def fit(self):
        if self.image is not None:
            cw, ch = max(self.canvas.winfo_width(), 100), max(self.canvas.winfo_height(), 100)
            w, h = self.image.size
            self.scale = min(cw / w, ch / h)
            self.ox, self.oy = (cw - w * self.scale) / 2, (ch - h * self.scale) / 2
        self.redraw()

    def zoom(self, e, factor):
        if self.image is None:
            return
        new = min(max(self.scale * factor, 0.05), 20)
        k = new / self.scale
        self.ox, self.oy = e.x - (e.x - self.ox) * k, e.y - (e.y - self.oy) * k
        self.scale = new
        self.redraw()

    def on_pan(self, e):
        if self.pan_start:
            self.ox += e.x - self.pan_start[0]
            self.oy += e.y - self.pan_start[1]
            self.pan_start = (e.x, e.y)
            self.redraw()

    def redraw(self):
        c = self.canvas
        c.delete("all")
        if self.image is None:
            return
        # 画面に見える範囲だけを拡大する(高倍率でも重くならない)
        w, h = self.image.size
        cw, ch = max(c.winfo_width(), 100), max(c.winfo_height(), 100)
        x1, y1 = self.to_image(0, 0)
        x2, y2 = self.to_image(cw, ch)
        x1, y1, x2, y2 = int(x1), int(y1), min(w, int(x2) + 1), min(h, int(y2) + 1)
        if x2 > x1 and y2 > y1:
            size = (max(1, round((x2 - x1) * self.scale)), max(1, round((y2 - y1) * self.scale)))
            self.photo = ImageTk.PhotoImage(self.image.resize(size, Image.BILINEAR, box=(x1, y1, x2, y2)))
            c.create_image(*self.to_canvas(x1, y1), image=self.photo, anchor="nw")
        for i, (cls, pts) in enumerate(self.shapes):
            flat = [v for p in pts for v in self.to_canvas(*p)]
            color = "#ffffff" if i == self.selected else COLORS[cls % len(COLORS)]
            c.create_polygon(flat, outline=color, fill=color, stipple="gray25", width=4 if i == self.selected else 2)
            name = self.classes[cls] if cls < len(self.classes) else str(cls)
            c.create_text(flat[0], flat[1] - 8, text=name, fill=color, anchor="w")
        if self.drawing:
            pts = [self.to_canvas(*p) for p in self.drawing]
            if len(pts) > 1:
                c.create_line([v for p in pts for v in p], fill="red", width=2)
            for x, y in pts:
                c.create_oval(x - 3, y - 3, x + 3, y + 3, fill="red", outline="")

    # ---------- マウス
    def hit_test(self, x, y):
        for i in range(len(self.shapes) - 1, -1, -1):
            cnt = np.array(self.shapes[i][1], dtype=np.float32)
            if cv2.pointPolygonTest(cnt, (float(x), float(y)), False) >= 0:
                return i
        return None

    def on_press(self, e):
        self.canvas.focus_set()
        if self.image is None:
            return
        self.drag_start = (e.x, e.y)

    def on_drag(self, e):
        if self.drag_start and self.mode.get() == "sam":
            self.canvas.delete("rubber")
            self.canvas.create_rectangle(*self.drag_start, e.x, e.y, outline="yellow", width=2, tags="rubber")

    def on_release(self, e):
        if self.image is None or not self.drag_start:
            return
        sx, sy = self.drag_start
        self.drag_start = None
        self.canvas.delete("rubber")
        dragged = abs(e.x - sx) > 5 and abs(e.y - sy) > 5
        x, y = self.to_image(e.x, e.y)
        if not self.drawing and not dragged:
            # 既存の輪郭の上をクリックしたら選択を優先
            hit = self.hit_test(x, y)
            if hit is not None:
                self.selected = hit
                self.redraw()
                return
        self.selected = None
        if self.mode.get() == "poly":
            self.drawing.append((x, y))
            self.redraw()
        elif dragged:
            x0, y0 = self.to_image(sx, sy)
            self.run_sam(bboxes=[[min(x0, x), min(y0, y), max(x0, x), max(y0, y)]])
        else:
            self.run_sam(points=[[x, y]], labels=[1])

    def on_right(self, _):
        if self.drawing:
            self.close_polygon()

    def close_polygon(self):
        if len(self.drawing) >= 3:
            self.shapes.append((max(self.class_box.current(), 0), self.drawing))
            self.drawing, self.dirty = [], True
            self.redraw()

    def cancel_drawing(self):
        self.drawing, self.selected = [], None
        self.canvas.focus_set()
        self.redraw()

    def undo_point(self):
        if self.drawing:
            self.drawing.pop()
            self.redraw()

    def delete_selected(self):
        if self.selected is not None:
            del self.shapes[self.selected]
            self.selected, self.dirty = None, True
            self.redraw()

    # ---------- SAM / 自動下書き
    def run_sam(self, **prompt):
        name, path = self.sam_var.get(), self.images[self.index]
        cls = max(self.class_box.current(), 0)
        image = self.image.copy()

        def work():
            if self.sam is None or self.sam_name != name:
                from ultralytics import SAM
                self.sam, self.sam_name = SAM(name), name
            r = self.sam.predict(image, verbose=False, **prompt)[0]
            if r.masks is None or not len(r.masks.xy):
                return None
            return mask_to_polygon(max(r.masks.xy, key=len))

        def done(poly):
            if self.index < 0 or self.images[self.index] != path:
                self.status.set("画像が切り替わったため、SAMの結果は破棄しました")
            elif poly is None:
                self.status.set("輪郭を作れませんでした。囲み直してください")
            else:
                self.shapes.append((cls, poly))
                self.dirty = True
                self.redraw()
                self.status.set("輪郭を追加しました (違う場合はクリックして Del)")

        self.run_thread("SAM実行中... (初回はモデルのダウンロードがあります)", work, done)

    def auto_draft(self):
        if self.image is None:
            return
        name = clean_path(self.base_model.get())
        words = [s.strip() for s in self.draft_prompt.get().split(",") if s.strip()]
        words = words or list(self.classes)
        # 検出ワードが空欄ならクラス名で対応づける。指定した場合は選択中のクラスにする
        path, cls = self.images[self.index], max(self.class_box.current(), 0)
        image, classes = self.image.copy(), list(self.classes)
        if self.shapes and not messagebox.askyesno("確認", "今の輪郭を下書き結果で置き換えますか?"):
            return

        def work():
            is_yoloe = is_yoloe_model(name)
            key = (name, tuple(words) if is_yoloe else ())
            if self.draft is None or self.draft_key != key:
                model = load_model(name)
                if is_yoloe and words:
                    model.set_classes(words)
                self.draft, self.draft_key = model, key
            r = self.draft.predict(image, conf=0.2, verbose=False)[0]
            out = []
            if r.boxes is not None:
                if r.masks is not None:
                    outlines = r.masks.xy
                else:  # 物体検出モデルは矩形を輪郭にする
                    outlines = [None] * len(r.boxes)
                for xy, box, c in zip(outlines, r.boxes.xyxy.tolist(), r.boxes.cls.tolist()):
                    if xy is None:
                        x1, y1, x2, y2 = box
                        poly = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
                    else:
                        poly = mask_to_polygon(xy)
                    if poly is None:
                        continue
                    label = r.names[int(c)]
                    if label in classes:       # 同じ名前のクラスはそのまま使う
                        out.append((classes.index(label), poly))
                    elif is_yoloe:             # YOLOEの結果は選択中のクラスにする
                        out.append((cls, poly))
            return out

        def done(result):
            if self.index < 0 or self.images[self.index] != path:
                return
            if not result:
                self.status.set("該当する物体は検出されませんでした (輪郭は変更していません)")
                return
            self.shapes, self.selected, self.drawing = result, None, []
            self.dirty = True
            self.redraw()
            self.status.set(f"下書き {len(result)} 個。必ず目で確認して、誤りは削除してください")

        self.run_thread("自動下書き中... (初回はモデルのダウンロードがあります)", work, done)

    # ---------- 3. 学習
    def _build_train(self):
        f = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(f, text="3. 学習")
        used = ttk.Frame(f)
        used.pack(fill="x", padx=4, pady=(0, 6))
        ttk.Label(used, text="使用するベースモデル (「2. アノテーション」で選択):").pack(side="left")
        ttk.Label(used, textvariable=self.base_model, foreground="#0050a0").pack(side="left", padx=6)
        g = ttk.Frame(f)
        g.pack(fill="x")
        self.train_vars = {
            "epochs": tk.StringVar(value="50"),
            "imgsz": tk.StringVar(value="640"), "batch": tk.StringVar(value="4"),
            "device": tk.StringVar(value="auto"), "workers": tk.StringVar(value="2"),
            "val": tk.StringVar(value="0.2"), "seed": tk.StringVar(value="0")}
        labels = {"epochs": "エポック数", "imgsz": "画像サイズ", "batch": "バッチ",
                  "device": "デバイス (auto / 0 / cpu)", "workers": "workers", "val": "検証用の割合",
                  "seed": "分割の種"}
        for i, (k, v) in enumerate(self.train_vars.items()):
            ttk.Label(g, text=labels[k]).grid(row=i // 2, column=(i % 2) * 2, sticky="w", padx=4, pady=3)
            w = ttk.Entry(g, textvariable=v, width=22)
            w.grid(row=i // 2, column=(i % 2) * 2 + 1, sticky="w", padx=4)
        b = ttk.Frame(f)
        b.pack(fill="x", pady=6)
        self.train_btn = ttk.Button(b, text="データセット作成 → 学習開始", command=self.start_train)
        self.train_btn.pack(side="left")
        ttk.Button(b, text="停止", command=self.stop_proc).pack(side="left", padx=6)
        wrap = ttk.Frame(f)
        wrap.pack(fill="both", expand=True)
        self.log = tk.Text(wrap, bg="#111", fg="#ddd", wrap="none", state="disabled")
        sb = ttk.Scrollbar(wrap, command=self.log.yview)
        self.log.config(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log.pack(fill="both", expand=True)

    def add_log(self, line):
        self.log.config(state="normal")
        self.log.insert("end", line + "\n")
        if int(self.log.index("end-1c").split(".")[0]) > 3000:
            self.log.delete("1.0", "500.0")
        self.log.config(state="disabled")
        self.log.see("end")
        if line.startswith("BEST: "):
            self.pred_model.set(line[6:].strip())  # ベースモデルは勝手に変えない

    def start_train(self):
        if not self.need_project():
            return
        if self.proc or self.busy:
            messagebox.showwarning("確認", "別の処理が実行中です。")
            return
        self.save_current()
        v = {k: s.get().strip() for k, s in self.train_vars.items()}
        base = clean_path(self.base_model.get())
        if not base or is_yoloe_model(base):
            messagebox.showwarning(
                "ベースモデルを確認してください",
                "「2. アノテーション」のベースモデルが、空欄か YOLOE になっています。\n"
                "このツールでは、YOLOE は自動下書き専用です。\n\n"
                "yolo11n-seg.pt などに変更してから、学習を開始してください。")
            return
        try:
            epochs, imgsz, batch, workers = (int(v[k]) for k in ("epochs", "imgsz", "batch", "workers"))
            ratio, seed = float(v["val"]), int(v["seed"])
            if not (0 < ratio < 1 and epochs > 0):
                raise ValueError("検証用の割合は0〜1、エポック数は1以上にしてください。")
            yaml_path, n_train, n_val, warns = build_dataset(self.project, self.classes, ratio, seed)
        except (ValueError, OSError) as e:
            messagebox.showerror("エラー", str(e))
            return
        self.save_settings()
        if warns and not messagebox.askyesno("注意", "\n".join(warns) + "\n\nこのまま学習しますか?"):
            return
        cfg = {"model": base, "data": str(yaml_path.resolve()), "epochs": epochs, "imgsz": imgsz,
               "batch": batch, "workers": workers, "project": str((self.project / "runs").resolve()),
               "name": time.strftime("train_%Y%m%d_%H%M%S")}
        if v["device"] not in ("", "auto"):
            cfg["device"] = v["device"]
        self.add_log(f"train {n_train} 枚 / val {n_val} 枚 / ベースモデル: {base}")
        self.start_proc("train", cfg)

    def start_proc(self, kind, cfg):
        if self.proc:
            messagebox.showwarning("確認", "学習か検出テストが実行中です。")
            return
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            self.proc = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--worker", kind, "--config", json.dumps(cfg)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                errors="replace", env=env, cwd=str(self.project) if self.project else None,
                creationflags=flags, start_new_session=(os.name != "nt"))
        except OSError as e:
            messagebox.showerror("エラー", str(e))
            return
        proc = self.proc

        def reader():
            for line in proc.stdout:  # text モードでは \r も改行扱い
                line = line.rstrip().replace("\x1b[K", "")
                if line:
                    self.msgs.put(("log", line))
            self.msgs.put(("exit", proc.wait()))

        threading.Thread(target=reader, daemon=True).start()
        self.status.set("学習中..." if kind == "train" else "検出テスト中... (映像ウィンドウで q / Esc: 終了)")

    def stop_proc(self):
        if not self.proc or self.proc.poll() is not None:
            return
        if os.name == "nt":  # 子プロセス(データローダ)もまとめて終了
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)], capture_output=True)
        else:
            import signal
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def on_proc_exit(self, code):
        self.proc = None
        msg = "完了しました" if code == 0 else f"終了しました (コード {code})。詳しくは「3. 学習」のログを確認してください"
        self.add_log(msg)
        self.status.set(msg)

    # ---------- 4. 検出テスト
    def _build_predict(self):
        f = ttk.Frame(self.tabs, padding=16)
        self.tabs.add(f, text="4. 検出テスト")
        self.pred_model = tk.StringVar(value="yolo11n-seg.pt")
        self.pred_source = tk.StringVar(value="0")
        self.pred_conf = tk.StringVar(value="0.5")
        self.pred_imgsz = tk.StringVar(value="640")
        self.pred_prompt = tk.StringVar(value="")
        rows = [("モデル", self.pred_model, lambda: self.pick_model(self.pred_model)),
                ("入力 (画像 / 動画 / カメラ番号)", self.pred_source, self.pick_source),
                ("信頼度しきい値", self.pred_conf, None), ("画像サイズ", self.pred_imgsz, None),
                ("YOLOEの検出ワード (任意)", self.pred_prompt, None)]
        for i, (text, var, cmd) in enumerate(rows):
            ttk.Label(f, text=text).grid(row=i, column=0, sticky="w", pady=4)
            ttk.Entry(f, textvariable=var, width=70).grid(row=i, column=1, padx=6)
            if cmd:
                ttk.Button(f, text="参照", command=cmd).grid(row=i, column=2)
            if var is self.pred_model:
                ttk.Button(f, text="クラス表示", command=lambda: self.show_model_classes(self.pred_model)).grid(
                    row=i, column=3, padx=4)
        b = ttk.Frame(f)
        b.grid(row=len(rows), column=0, columnspan=3, sticky="w", pady=10)
        ttk.Button(b, text="検出開始", command=self.start_predict).pack(side="left")
        ttk.Button(b, text="停止", command=self.stop_proc).pack(side="left", padx=6)

    def pick_model(self, var):
        options = {"initialdir": str(self.project)} if self.project else {}
        # ベースモデルは学習にも使うので .pt を選ぶ
        types = [("モデル", "*.pt")] if var is self.base_model else [("モデル", "*.pt *.onnx")]
        p = filedialog.askopenfilename(title="モデルを選択", filetypes=types + [("すべて", "*.*")], **options)
        if p:
            var.set(p)

    def show_model_classes(self, var):
        name = clean_path(var.get())
        if not name:
            messagebox.showwarning("確認", "先にモデルを指定してください。")
            return
        classes = list(self.classes)

        def work():
            names = getattr(load_model(name), "names", None)
            if not names:
                raise ValueError("このモデルから、クラス一覧を取得できません。")
            return dict(names) if isinstance(names, dict) else dict(enumerate(names))

        def done(names):
            self.status.set(f"クラス一覧を表示しました ({len(names)} 個)")
            self.open_text_window("クラス一覧", f"モデル: {name}\n\n{class_report(names, classes)}")

        self.run_thread("モデルのクラスを確認中...", work, done)

    def open_text_window(self, title, text):
        """長い一覧も読めるように、スクロールとコピーができる窓で表示する"""
        win = tk.Toplevel(self)
        win.title(title)
        win.geometry("620x460")
        win.transient(self)
        bottom = ttk.Frame(win, padding=6)
        bottom.pack(side="bottom", fill="x")
        ttk.Button(bottom, text="閉じる", command=win.destroy).pack(side="right")

        def copy():
            self.clipboard_clear()
            self.clipboard_append(text)

        ttk.Button(bottom, text="コピー", command=copy).pack(side="right", padx=6)
        wrap = ttk.Frame(win)
        wrap.pack(fill="both", expand=True)
        box = tk.Text(wrap, wrap="word")
        sb = ttk.Scrollbar(wrap, command=box.yview)
        box.config(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        box.pack(side="left", fill="both", expand=True)
        box.insert("1.0", text)
        box.config(state="disabled")
        win.bind("<Escape>", lambda e: win.destroy())
        return win, box

    def pick_source(self):
        p = filedialog.askopenfilename()
        if p:
            self.pred_source.set(p)

    def start_predict(self):
        try:
            cfg = {"model": self.pred_model.get().strip(), "source": self.pred_source.get().strip(),
                   "conf": float(self.pred_conf.get()), "imgsz": int(self.pred_imgsz.get()),
                   "prompt": self.pred_prompt.get().strip()}
        except ValueError:
            messagebox.showerror("エラー", "信頼度と画像サイズは数値で入力してください。")
            return
        self.save_settings()
        self.start_proc("predict", cfg)

    def on_close(self):
        if self.proc and not messagebox.askyesno("確認", "実行中の処理を停止して終了しますか?"):
            return
        self.stop_proc()
        self.save_current()
        self.save_settings()
        self.destroy()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--worker", choices=["train", "predict"])
    ap.add_argument("--config")
    args = ap.parse_args()
    if args.worker:
        {"train": worker_train, "predict": worker_predict}[args.worker](json.loads(args.config))
    else:
        App().mainloop()


if __name__ == "__main__":
    main()
