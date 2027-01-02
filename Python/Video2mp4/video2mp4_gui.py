"""動画 (rm, wmv, mpeg, flv など) → MP4 変換ツール (tkinter版)。ffmpeg が必要。"""
import ctypes
import os
import queue
import re
import shutil
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

try:  # ドラッグ&ドロップ用 (pip install tkinterdnd2)
    from tkinterdnd2 import DND_FILES, TkinterDnD
    BaseTk = TkinterDnD.Tk
except ImportError:
    DND_FILES, BaseTk = None, tk.Tk

EXTS = {".rm", ".rmvb", ".wmv", ".mpg", ".mpeg", ".mpe", ".m1v", ".m2v", ".vob", ".flv"}
QUALITY = {"高画質 (CRF 18)": 18, "標準 (CRF 23)": 23, "軽量 (CRF 28)": 28}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ICON_PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAARIklEQVR42tWbeZRdVZXGf/uce++b"
    "akqqkkACmRCIIcYhIGDQogFpEGUQS7GhlYVLxRFQFrQtdAxDgwsFFO0lare4Gmkk4gAC7bQkKmMC"
    "cSINQkIIgcyp6dV79e695+z+4756VZWJCiQxOWvdemvde/epu7+zz97f3uccy5jbAtPZebx94YXj"
    "gcXKPtnq33j+8bB4bN8oY+k0+13oh+7Mm3druCldXnIFY/YFtW3V+9JhbZXlixbGw3dV6Hq/YdEi"
    "9+oB6OqyQx3MOPrSuTg9DfFvF9VDFD8esPvGyItHpFuQlah5SCz3rXjsq0+M0MEDugsAqNQf6bS3"
    "XnKMVa5Q9BRjIgse9W5H/f09QUCMBTGoiwHzS6/231ctvWHxCJ10DADUX1ywwMy8v3w16OVijPUu"
    "RlVTQQRRyWRlH1Fesz8qqqiKEBibQ9WjKl8rDKy+bPnyRXE2nYen8vYAEFAOOuZz+cjxQ2Oj97i0"
    "oigeEcv+1BQHKjYsGufj34iLzl75xJd76zo3LMGOUr6ry7D8KToOGPyxBLn3+LSSgBhEDPtbEwwi"
    "oj5JjM29TomP7igedeeWE6cpy5ezLQB1hzd93puusWH+Iy6tJIKEgIgI1hqMkf3mGh5msd4nSRAW"
    "DklDN77n1//1c7q6LMuX6/AUqCs/86iLjwR5TNUpYAAxRqjVUirVGiKyf1i/KoV8RD4f4r0OTYlU"
    "gjCQ1J+w4ombfjukcwDA7NkK4PFXWRMZTVOHiBgjDFRqTD94Ah8481jaxzWjmUmAKmYEDfCqoAr1"
    "Z4hg6oApivr6s+wL94isqmJE6Okb4K6fPcqzK9dSKuaGQBBR8OKuBt7OXXd5RJAhzzjzyM/PUXHL"
    "UGchU75ajZl16BTu+NZnmDShZb9yAT29Fc771Dd58k8rKQ6BoOrFhkbUvW3Fkq89QleXDTo7MYsX"
    "41XSM4zNBS6ppiIEgpA6x+cufDeTJrSwdkM/C2+4i42b+/GqHDy5nasufz9iDIWc5Z5fPMltdz5I"
    "S1OR/oEqnzj/nZz0jjnUYs9gLeaK6+5k016SPeG4I2hrLXLZp0/nnI/ePDJYemMC4517L/BI54bZ"
    "EixejK+H/7ejHqnbmvOepmKeaVM7UFXKAxXu//UykiTFeaW1tcS/fPZM2lpLRKFlybLn+M3v/soB"
    "E9pYu7GbY+YdyrtOfCNehQ0bKzywl2WrNc/UKRNobSlRHYyxVkBF1DtQmQ+wePFCZ2ChnzfvYyHo"
    "IeoddZLToBfeKSJCGATkohCvilclH4UEgW0E1EIh15iTglAoRENTljDc+7Ii1Of+CPInalAH6mdM"
    "mP3JJkADgE1poWQCHVdniqNcvTGCV+joaOU7N32c3r4KqkpHezPNTQW899QSz4c/0Mkbj5hGGFjS"
    "1DHvjYdQiz3eezraW8Yu6xzz5r422cHYYY1l26CVOUoMLW0tudaNUA4AXMEYkzqz8/QAjn/brFG3"
    "KoMOESF1ykEHtjPj4PbGs8HY47w2QueuyMYpJKlrKLCrsnGcEuR2yhLFpxm5C3bFs5YrCVq3KBEa"
    "4UiAOEkZrGVmagSKxYhKJcFaM2bZkVYnIiAWfEK54ndRduw67RLFNcZgramzwtGiIoIxhkIuYOFX"
    "fsSjS56luRTinEfHIDv0zFozTLiSMuSiTNawa7J7AoCxMLAoNDz3/DrOvuCr/PSBJ2guhVB3YGNu"
    "3kNkcb+9Bv/gjZCzEITg093OF3Z7kqNAUzGPc54LL/su1339Hgr5gNAanPPbEfCZYt7Vf1PwCZBC"
    "PEB63+dxd3wI7VsNxVz2nuq+CwCAcx5rDa1NBW74xj185OJbqVQHaSqFpKkfjVYYZooVo/pvDopF"
    "MAFEJaTYjn/mAdLvnoJftih7zwYZELuhBeyhpqp4n4Wte3/xBKtWb+CbX76A2YdNYaDqEDyEAfri"
    "UnT1IxAWMmsYIgCBRdc9lTnCfDMM9uHu/ji64kHsyQuhpQMG3b4LwFBLU8/4cU08/ezLnH3BTXxl"
    "wXmc2PkGXOKQIESf/SXuf78Ipfa66Q/VZRSiIkQFcEk26kEbftkP0BeXYE+9FpnRCWp4LZWpvVLo"
    "SBJHa2uR7p4yH/v8d3hu5VqiKEQVNCxB8wRomghNk+rXRGieBEF+eL6rZmbfNAnd9AzpDz6IvrwM"
    "AjtsOfuiBQCEoaW7e4ADD2jj5ms+zGGHTCaOYyS0SFKB8kbwupWXVwiLEET1dLc+Vv3rkMlvwp52"
    "PTLlSEjd8LN9DQCRLHZv2tLPsfMO5RvXX8CMqR0MVFPEBJAoMus0bOtkCHIjfICHIMQvuxNd9RDk"
    "WyEug0swx34Ce+IVkG+CWgqvsUizxwAwRlBgS3eZc8+ez/VX/hP5XETfQEJQZ4ekHpk8F5k6dyse"
    "kE1OXfMkuvJ3UO1G2qZiTr0WM/tUqHkYjMHYfdMJWmuIY0fVxiy8rItPf+RkqjVHZTAdVn6IyyYJ"
    "xFvFde+gFEGtHwZ7MMdciD35S5mvqMSZyZvdU6Te7QAI0F+u0lTK8583f5yT3jGHciXJKKvZjrmK"
    "2U5xXkAtFNuxZ30LM/+jEAPVeLcpvkcAEBHixDP3iGl86bIu3jxn6miTH3NHBmKHPf4KKOSgWneO"
    "ZvcvTewSAM774fqCgB2RmAwRn2pN+cJFZxGFlv4Ryo+iwTuQ3SYbtCFUY1yjRqNjkt1jADQXw23y"
    "8qEQnYsCghEDVEu0kQoDWVI0RtkkhTh1iCoYS3Pe7pJsLU73BADKvb/6Iz09ZVRh4oQWOt92BN4r"
    "YWBZsWo9jy79G2EUkCYp849+PQdNbs+4v+yKrGP+0bNek+yUA8ePOV96RQCGChwbN/dy0b9+j/5y"
    "Fe+VSRPaePCnCyg1FYhC4fYf/Z4bbvkZEye0sX5TD9d+4YNc+sl3oSqs27D3ZQdjv3sAMPUFhzT1"
    "pKmrFySUJHU47xsOPI6TEQsaMsoM3d9BVlXHlCLsEABrDL39FZ57fh1zZk2hpblI1+nHsmlzX1af"
    "n9JOsRCRJCk1A8cdPYvVazbRVMozUKlx9FteRy12xLGjtbWwV2WrgymFfMDKF9bT3VuhqZQb5Si3"
    "WR4/6JhLxoepe07EjFP1OrQmODiYMH3qRG7/j08zfUThcX9o6zb08s+f+iZPPbOGYiEaAmBo/a1q"
    "CA5fsfTGF4MdV6WUfD5k5QvrOevDX+G9734r7eObG10M1QiHUPSqmdmNrBGKNKKm936b+uLullXN"
    "wmB3T5kf37+ENS9voVSMdjj6r+gDvFeKhYjNPWVuvvX+/coCisXcKyo/tihQDzfjxzXtVwB4r6+o"
    "/Jh5gKrinI6i6qOf7zgd3tF7O8tixxLDx/oNeyQXiFNhKMooEAW63epwnEhjyd8IBFYbz5J6H1sr"
    "ZQRC60HAe9mh8qkThti1CIRW9x4AB7TFmTJ1jr6xL2SktWU1TeWA9jhzVaIkiWHzQPbvAqNMak22"
    "CdOqUK4ZNvVFIEpT3m0DgggkTmgpOFoKKarZ2uWm/vBVWcEuAZB5WeW2jz7LIQcMktQMQclxxR3T"
    "+f7vJzKulJGQLeWAS059mUvPfJG4PyAqev64oomubxwOwIFtMfd9bjmFMKuEaX0R16tQjg1/XVvg"
    "278+kN8900JzPsXXgR4a+ea84+7PPs3U9hoAG3pDTvvqbPoHLYHVXQLiVRXTCqGSjxylSClYz/nz"
    "N5KPPKpC6oVxTY4PHbuJPNCUU/KhpxCM9iGlMLtfDB2lUkqpOaF5XI0DO2q8c243P7z4//jHud30"
    "D1psfX+jFaVcM1x5+hoOn9FPQZRClPWxV6vCTkG9ICjULG+YXua4Q/upxIZKzXLynB6mTq5AYhol"
    "Pqfb6UOV2Bku/v5M3nfjbC689TD+9mKRpGYxwOXveokoUDxCYJXuSsDpb97COZ3r6d+So5IYFHBq"
    "9i4AUq9ZDMSGl3ojiDznHruR1AuhVc47diMIrOmJGEwFMbq9HZmZgwQeXtHM4mdauP2hCVx9z0GE"
    "kUdjw7TxNQ5sTUicEKfCxJaEq963GhS+fN8U+qoWsfqa9qu+euhEqaaG/3msHWqGd76hm4PH15g9"
    "pcIxh/eRVix3PNoxgnDv3LcM+YLIDu/q0Hp91IoyULNcefoaDj6kzB0PTuJHj3fQWnDgeU3t1ZfE"
    "vNCSd/zyL+N499weZr2+lzPnbaG9KUFaY5Yuaef3f2vhstNeAi87HYGTjujl5clVJrYkfOqktSQ1"
    "S5hzrFhTZGNfwEDNcsZbtnDOCetYu6rENfceREvBjdqubU2Wtr8qAEwwqKThLmMZBsqmcsDdS8fz"
    "xUP7+MTx6wiMIrHhzsc7GBi0O7cxFQKjXHfu89lGbgMkAgZqNcN1P59CpWaZPqHGVe9bzWBs+Mxt"
    "M3l6bYE5U6q4OrCq0DMQUE3MNsDsYA6rSKINAJq2TByoFnp6EWkf3rE4lhohFCPP3UvbueSUl+lo"
    "TsEoW9YXuHfZeI6YUqnb8M776dkc4bzggd6a5a8vFfn2bw7gTy+WUODsIzcz5eABnvjTOPKR54J3"
    "bKC1mGbkxwu5QDn9qM28uCnHslVNBEZ3AIIiYvBKvw1zvXUAFpjlyxfG04+6aKUxdqambsxeRVUo"
    "RJ4/vlDiF38Zx1nHbQBRfrJ4Ei9tiXjztIGdHysQJXGGc79zKM9vzJMLlPKgoWcgIAyUlkJKJY4o"
    "Rg5SYd70AW6/+OmsTxUYtOCE1oLjlk8+w2NPjOc9N81uEKTt/EOPWIumLzzz8A1lQBobJcXzENac"
    "BGMspYxwYJFVbvvDRI6YViZNDXc80kEh8owhF0GBnkrA5nJIIfQISlspU8B5wQgM1Cz95ZDaQIAp"
    "B9mWG4G2QopIZon9G/Os643Y6SEeVRVjEU0fAZTOBUFjo6QX+zNx8ZXIKx+D8Tr6KuY8f15d4pTr"
    "5zQmUD70jefotsnKSPnAKKHNLu9pzG1UaMmn/PfDE7l7SQdDW4ZjJ0xqSfjpZ56mVErZ3B9y9i2z"
    "6B6wFCPXYI7b87nqU1T9TwCYuFyzExQLFpgXlt64TNU/aGxOssMGO2GCkcfkPPmcbyQ7Q4mOSBa2"
    "FLACJld/d4SPFTLfYXKeQs43LEl12xkjAtVY2NgfsHmgfvUH9FZs9h15RyH0bC4H9FWDHXsvxYmN"
    "xPt06aoZ6/4AKsO7xZcvFwCxLFDVE+qWqVtH8ExZ4aLbZ1KKPKmHtd0RYZCN3PDoZo7p2fV5zv36"
    "LIxAb9USmEy9zf0BH/zW4VhRnMKGvpDQ7njKGAE7gkrbSCnXLOd9+1ACq9QSyfZVBX4neYCqiIhB"
    "/o1Fixxd77cswg0rWN8/P+Ooi262Nn9ROnxgYptWiQ3eZ6luIXLbjb8CpF6oJgY0i9OFaHi0K7Ft"
    "IFyM3C6vcjf60GwffDHn2fHga2KDYujTyvefX3rL+dBlITsNJ6O+uavLzH5qtq0W+x4wQXiCT6sJ"
    "2wHBiDY+2O2E5AhZ9jgUMUaOsDU6Ipy+OjJr6hRb65nkjpXPh+qSJU1t9h/+/KumKixs0M3tUXSd"
    "Oe/yVjXJj60NT3BJJVueEfbDQ1NgwrxVlzymxp3x/GNfX7/1ybHtKLXAdK+9dnBy28l3JkFlvJjg"
    "aGOsUXWqihNEsx3lss9pDOJV1QuI2MgYGxjv3fcqNXPOmidv7h7LsblhjlrfOj7jyItPEmO+iHK8"
    "mABVB+pQdN85OykgZHuLxVjUp4A8rKrXPb/kxp8PDezWyr9SnpYdo6sfnZ15zKXz1fkzwM9H/Qyg"
    "lX3o5KQi/YKsQswjRvSeFY/f9NsRim91cGBsAIyMDqPO3s7uXNCU1PpaXeKsSPB3twMTqFef9j/3"
    "+C192/n23bOllK4u29m5IGDfm/yjBrSzc0FAV9eYHfb/Az6HpNfV3us8AAAAAElFTkSuQmCC"
)
TIME_RE = re.compile(r"(\d+):(\d+):(\d+(?:\.\d+)?)")


def to_seconds(text):
    m = TIME_RE.search(text)
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0.0


def unique_path(path, src):
    """既存ファイルを上書きしないよう連番を付ける。"""
    candidate, n = path, 1
    while candidate.exists() or candidate == src:
        candidate = path.with_name(f"{path.stem}_{n}{path.suffix}")
        n += 1
    return candidate


GPU_ENCODERS = {"h264_nvenc": "NVIDIA", "h264_qsv": "Intel", "h264_amf": "AMD"}


def video_args(encoder, crf, fast=False):
    """エンコーダごとの画質指定。数値の意味は少しずつ違う。"""
    q = str(crf)
    if encoder == "h264_nvenc":
        return ["-c:v", encoder, "-preset", "p2" if fast else "p5", "-rc", "vbr", "-cq", q, "-b:v", "0"]
    if encoder == "h264_qsv":
        return ["-c:v", encoder, "-preset", "veryfast" if fast else "medium", "-global_quality", q]
    if encoder == "h264_amf":
        return ["-c:v", encoder, "-quality", "speed" if fast else "quality", "-rc", "cqp", "-qp_i", q, "-qp_p", q]
    return ["-c:v", "libx264", "-preset", "veryfast" if fast else "medium", "-crf", q]


def detect_gpu(ffmpeg):
    """短いテスト映像を実際にエンコードして、使えるGPUエンコーダを探す。"""
    for encoder in GPU_ENCODERS:
        cmd = [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error",
               "-f", "lavfi", "-i", "color=s=320x240:d=0.2", "-pix_fmt", "yuv420p",
               *video_args(encoder, 23), "-f", "null", "-"]
        try:
            if subprocess.run(cmd, capture_output=True, timeout=20,
                              creationflags=NO_WINDOW).returncode == 0:
                return encoder
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def build_command(ffmpeg, src, dst, crf, fix_sync, encoder="libx264", fast=False,
                  light_seek=True):
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-n", "-i", str(src),
           *video_args(encoder, crf, fast),
           "-fpsmax", "60",  # 古い動画の異常なフレームレート対策
           "-vf", "yadif=deint=interlaced,scale=trunc(iw/2)*2:trunc(ih/2)*2", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]
    if light_seek:
        cmd += ["-g", "30"]  # キーフレームを細かくしてシークを軽くする
    if fix_sync:
        cmd += ["-fps_mode", "cfr", "-af", "aresample=async=1"]
    return cmd + ["-progress", "pipe:1", "-nostats", str(dst)]


class App(BaseTk):
    def __init__(self):
        if os.name == "nt":  # タスクバーにも専用アイコンを出す
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("video2mp4.gui")
        super().__init__()
        self.icon = tk.PhotoImage(data=ICON_PNG)
        self.iconphoto(True, self.icon)
        self.title("動画 → MP4 変換ツール")
        self.geometry("680x615")
        self.files = []
        self.proc = None
        self.worker = None
        self.cancel = threading.Event()
        self.events = queue.Queue()
        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self.poll)
        if DND_FILES:
            self.drop_target_register(DND_FILES)
            self.dnd_bind("<<Drop>>", self.on_drop)
        else:
            self.write_log("ドラッグ&ドロップを使うには: python -m pip install tkinterdnd2")

    def _build_ui(self):
        top = ttk.Frame(self, padding=8)
        top.pack(fill="x")
        self.edit_buttons = []
        for text, cmd in (("ファイル追加", self.add_files), ("フォルダ追加", self.add_folder),
                          ("選択を削除", self.remove_selected), ("全部クリア", self.clear)):
            b = ttk.Button(top, text=text, command=cmd)
            b.pack(side="left", padx=(0, 4))
            self.edit_buttons.append(b)

        self.listbox = tk.Listbox(self, selectmode="extended", height=10)
        self.listbox.pack(fill="both", expand=True, padx=8)

        opt = ttk.Frame(self, padding=8)
        opt.pack(fill="x")
        opt.columnconfigure(1, weight=1)
        ttk.Label(opt, text="出力先").grid(row=0, column=0, sticky="w")
        self.outdir = tk.StringVar()
        ttk.Entry(opt, textvariable=self.outdir).grid(row=0, column=1, sticky="ew", padx=4)
        ttk.Button(opt, text="参照", command=self.pick_outdir).grid(row=0, column=2)
        ttk.Label(opt, text="(空欄なら元ファイルと同じ場所)").grid(row=1, column=1, sticky="w", padx=4)
        ttk.Label(opt, text="画質").grid(row=2, column=0, sticky="w")
        self.quality = tk.StringVar(value="高画質 (CRF 18)")
        ttk.Combobox(opt, textvariable=self.quality, values=list(QUALITY),
                     state="readonly", width=18).grid(row=2, column=1, sticky="w", padx=4)
        self.fix_sync = tk.BooleanVar()
        ttk.Checkbutton(opt, text="音ズレ対策をする", variable=self.fix_sync).grid(
            row=3, column=1, sticky="w", padx=4)

        self.use_gpu = tk.BooleanVar(value=True)
        ttk.Checkbutton(opt, text="GPUがあれば使う", variable=self.use_gpu).grid(
            row=4, column=1, sticky="w", padx=4)

        self.fast = tk.BooleanVar(value=True)
        ttk.Checkbutton(opt, text="速度優先", variable=self.fast).grid(
            row=5, column=1, sticky="w", padx=4)

        self.light_seek = tk.BooleanVar(value=False)
        ttk.Checkbutton(opt, text="シークを軽くする", variable=self.light_seek).grid(
            row=6, column=1, sticky="w", padx=4)

        bar = ttk.Frame(self, padding=(8, 0))
        bar.pack(fill="x")
        self.start_btn = ttk.Button(bar, text="変換開始", command=self.start)
        self.start_btn.pack(side="left")
        self.stop_btn = ttk.Button(bar, text="中止", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=4)
        self.status = tk.StringVar(value="待機中")
        ttk.Label(bar, textvariable=self.status).pack(side="left", padx=8)
        self.progress = ttk.Progressbar(self, maximum=100)
        self.progress.pack(fill="x", padx=8, pady=6)
        self.log = tk.Text(self, height=7, state="disabled", wrap="word")
        self.log.pack(fill="both", padx=8, pady=(0, 8))

    # --- ファイル操作 ---
    def add(self, paths):
        for p in map(Path, paths):
            if p not in self.files:
                self.files.append(p)
                self.listbox.insert("end", str(p))

    def add_files(self):
        self.add(filedialog.askopenfilenames(
            filetypes=[("動画 (rm, wmv, mpeg, flv など)", " ".join(f"*{e}" for e in sorted(EXTS))), ("すべて", "*.*")]))

    def add_folder(self):
        folder = filedialog.askdirectory()
        if folder:
            self.scan_folder(folder)

    def scan_folder(self, folder):
        found = sorted(p for p in Path(folder).rglob("*")
                       if p.is_file() and p.suffix.lower() in EXTS)
        self.add(found)
        self.write_log(f"{len(found)} 件見つかりました: {folder}")

    def on_drop(self, event):
        if self.worker and self.worker.is_alive():
            self.write_log("変換中は追加できません。")
            return event.action
        for p in map(Path, self.tk.splitlist(event.data)):
            if p.is_dir():
                self.scan_folder(p)
            elif p.suffix.lower() in EXTS:
                self.add([p])
            else:
                self.write_log(f"対象外の形式です: {p.name}")
        return event.action

    def remove_selected(self):
        for i in reversed(self.listbox.curselection()):
            self.listbox.delete(i)
            del self.files[i]

    def clear(self):
        self.listbox.delete(0, "end")
        self.files.clear()

    def pick_outdir(self):
        folder = filedialog.askdirectory()
        if folder:
            self.outdir.set(folder)

    # --- 変換 ---
    def start(self):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            messagebox.showerror("エラー", "ffmpeg が見つかりません。PATH を確認してください。")
            return
        if not self.files:
            messagebox.showinfo("確認", "変換するファイルを追加してください。")
            return
        outdir = self.outdir.get().strip()
        if outdir and not Path(outdir).is_dir():
            messagebox.showerror("エラー", "出力先フォルダがありません。")
            return
        self.cancel.clear()
        self.set_running(True)
        args = (ffmpeg, list(self.files), outdir,
                QUALITY[self.quality.get()], self.fix_sync.get(), self.use_gpu.get(), self.fast.get(),
                self.light_seek.get())
        self.worker = threading.Thread(target=self.convert_all, args=args, daemon=True)
        self.worker.start()

    def convert_all(self, ffmpeg, files, outdir, crf, fix_sync, use_gpu, fast, light_seek):
        """別スレッドで実行。画面の更新は events 経由で行う。"""
        ok = 0
        gpu = None
        if use_gpu:
            self.events.put(("status", "GPUを確認中..."))
            gpu = detect_gpu(ffmpeg)
        name = f"GPU ({GPU_ENCODERS[gpu]})" if gpu else "CPU"
        self.events.put(("log", f"エンコード: {name}"))
        for i, src in enumerate(files):
            if self.cancel.is_set():
                break
            self.label = f"{i + 1}/{len(files)}: {src.name}"
            self.events.put(("status", self.label))
            try:
                folder = Path(outdir) if outdir else src.parent
                dst = unique_path(folder / f"{src.stem}.mp4", src)
                existed = dst.exists()
                code, tail = self.run_ffmpeg(
                    build_command(ffmpeg, src, dst, crf, fix_sync, gpu or "libx264", fast,
                                  light_seek),
                    i, len(files))
                if code != 0 and gpu and not self.cancel.is_set():
                    self.events.put(("log", f"GPUで失敗したのでCPUで再試行: {src.name}"))
                    if not existed:
                        dst.unlink(missing_ok=True)
                    code, tail = self.run_ffmpeg(
                        build_command(ffmpeg, src, dst, crf, fix_sync, fast=fast,
                                      light_seek=light_seek),
                        i, len(files))
                if code == 0 and not self.cancel.is_set():
                    ok += 1
                    self.events.put(("log", f"完了: {dst}"))
                else:
                    if not existed:
                        dst.unlink(missing_ok=True)  # 作りかけを削除
                    if not self.cancel.is_set():
                        self.events.put(("log", f"失敗: {src.name}\n" + "\n".join(tail)))
            except OSError as e:
                self.events.put(("log", f"失敗: {src.name}: {e}"))
        word = "中止しました" if self.cancel.is_set() else "終了"
        self.events.put(("done", f"{word} (成功 {ok}/{len(files)})"))

    def run_ffmpeg(self, cmd, index, total):
        duration, tail = 0.0, []
        self.proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        if self.cancel.is_set():
            self.proc.kill()
        for line in self.proc.stdout:
            line = line.strip()
            if line.startswith("Duration:"):
                duration = to_seconds(line)
            elif line.startswith("speed=") and line != "speed=N/A":
                self.events.put(("status", f"{self.label}  (速度 {line[6:].strip()})"))
            elif line.startswith("out_time="):
                if duration:
                    ratio = min(to_seconds(line) / duration, 1.0)
                    self.events.put(("progress", (index + ratio) / total * 100))
            elif line and not re.match(r"^[a-z_0-9]+=", line):
                tail = (tail + [line])[-6:]
        return self.proc.wait(), tail

    def stop(self):
        self.cancel.set()
        if self.proc and self.proc.poll() is None:
            self.proc.kill()

    # --- 画面更新 ---
    def poll(self):
        while not self.events.empty():
            kind, value = self.events.get()
            if kind == "status":
                self.status.set(value)
            elif kind == "progress":
                self.progress["value"] = value
            elif kind == "log":
                self.write_log(value)
            elif kind == "done":
                self.status.set(value)
                if not self.cancel.is_set():
                    self.progress["value"] = 100
                self.set_running(False)
        self.after(100, self.poll)

    def set_running(self, running):
        state = "disabled" if running else "normal"
        for b in [self.start_btn, *self.edit_buttons]:
            b["state"] = state
        self.stop_btn["state"] = "normal" if running else "disabled"
        if running:
            self.progress["value"] = 0

    def write_log(self, text):
        self.log["state"] = "normal"
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log["state"] = "disabled"

    def on_close(self):
        if self.worker and self.worker.is_alive():
            if not messagebox.askokcancel("確認", "変換中です。中止して終了しますか？"):
                return
            self.stop()
            self.worker.join(timeout=5)
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
