#!/usr/bin/env python3
"""lockchime_editor.py - LockChime Editor, the Tkinter front end for lockchime.py.

WAV/MP3 in, drag-and-drop, per-file cut with waveform + preview playback.
Drag-and-drop needs tkinterdnd2 (pip install tkinterdnd2); MP3 needs
miniaudio (pip install miniaudio) or ffmpeg on PATH.
"""
import os
import sys
import time
import queue
import shutil
import tempfile
import platform
import subprocess
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lockchime as pm  # noqa: E402

try:
    from tkinterdnd2 import TkinterDnD, DND_FILES
    HAS_DND = True
except ImportError:
    HAS_DND = False

SUFFIX = "_pacman"
FILETYPES = [("Audio files", "*.wav *.WAV *.mp3 *.MP3"), ("WAV", "*.wav *.WAV"),
             ("MP3", "*.mp3 *.MP3"), ("All files", "*.*")]

# (key, label, from, to, resolution, help)
SLIDERS = [
    ("gate", "Note length (gate)", 0.3, 1.0, 0.05, "Lower = choppier"),
    ("punch", "Punch (dB)", 0.0, 10.0, 0.5, "Boost at note start"),
    ("attack", "Attack (ms)", 0.5, 50, 0.5, "Higher = softer note start"),
    ("release", "Release (ms)", 2, 60, 1, "Note fade-out time"),
    ("gap_depth", "Gap depth (dB)", -60, 0, 1, "-45 silent · -12 soft · 0 none"),
    ("sensitivity", "Onset sensitivity", 0.3, 3.0, 0.1, "Higher = more notes"),
    ("min_gap", "Min note gap (s)", 0.03, 0.4, 0.01, "Raise if notes get chopped"),
    ("bass", "Bass level", 0.0, 1.5, 0.05, "Pulse bass. 0 = off"),
]


def fmt_t(sec):
    m, s = divmod(max(0.0, sec), 60)
    return f"{int(m)}:{s:05.2f}"


# ---------------------------------------------------------------- playback
class Player:
    """Plays a float array by writing a temp WAV and handing it to the OS."""

    def __init__(self):
        self.proc = None
        self.t0 = None
        self.dur = 0.0
        self.tmpdir = tempfile.mkdtemp(prefix="lockchime_")
        self.sys = platform.system()

    def play(self, y, sr):
        self.stop()
        path = os.path.join(self.tmpdir, f"preview_{int(time.time()*1000)}.wav")
        pm.write_wav(path, sr, y, 16)
        if self.sys == "Windows":
            import winsound
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)
        elif self.sys == "Darwin":
            self.proc = subprocess.Popen(["afplay", path])
        else:
            player = next((p for p in ("paplay", "aplay", "ffplay") if shutil.which(p)), None)
            if not player:
                raise RuntimeError("no audio player found (install pulseaudio-utils, "
                                   "alsa-utils or ffmpeg)")
            args = [player, path] if player != "ffplay" else \
                [player, "-nodisp", "-autoexit", "-loglevel", "quiet", path]
            self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL)
        self.t0 = time.time()
        self.dur = len(y) / sr

    def stop(self):
        if self.sys == "Windows":
            try:
                import winsound
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
        self.proc = None
        self.t0 = None

    def position(self):
        """Seconds played, or None if not playing."""
        if self.t0 is None:
            return None
        el = time.time() - self.t0
        if el > self.dur or (self.proc is not None and self.proc.poll() is not None):
            self.t0 = None
            return None
        return el

    def cleanup(self):
        self.stop()
        shutil.rmtree(self.tmpdir, ignore_errors=True)


# ---------------------------------------------------------------- widgets
class DropZone(tk.Label):
    def __init__(self, master, text, on_files, multiple=True, height=3):
        super().__init__(master, text=text, relief="groove", bd=2, height=height,
                         bg="#f4f4f4", fg="#444", wraplength=480, justify="center")
        self.on_files = on_files
        self.multiple = multiple
        self.bind("<Button-1>", lambda e: self.browse())
        if HAS_DND:
            self.drop_target_register(DND_FILES)
            self.dnd_bind("<<DropEnter>>", lambda e: self._hl(True) or e.action)
            self.dnd_bind("<<DropLeave>>", lambda e: self._hl(False) or e.action)
            self.dnd_bind("<<Drop>>", self._drop)

    def _hl(self, on):
        if str(self.cget("state")) != "disabled":
            self.configure(bg="#dbeafe" if on else "#f4f4f4")

    def _drop(self, event):
        self._hl(False)
        if str(self.cget("state")) == "disabled":
            return event.action
        self._accept(list(self.tk.splitlist(event.data)))
        return event.action

    def browse(self):
        if str(self.cget("state")) == "disabled":
            return
        if self.multiple:
            files = filedialog.askopenfilenames(filetypes=FILETYPES)
        else:
            f = filedialog.askopenfilename(filetypes=FILETYPES)
            files = [f] if f else []
        self._accept(list(files))

    def _accept(self, files):
        files = [f for f in files
                 if f.lower().endswith(pm.SUPPORTED_EXT) and os.path.isfile(f)]
        if not files:
            messagebox.showwarning(pm.APP_NAME, "Please use .wav or .mp3 files.")
            return
        self.on_files(files if self.multiple else files[:1])


class Waveform(tk.Canvas):
    """Waveform overview with cut markers. Click/drag moves the nearest marker."""

    def __init__(self, master, on_marker, height=110):
        super().__init__(master, height=height, bg="#1e1e24", highlightthickness=0)
        self.on_marker = on_marker
        self.peaks = None
        self.dur = 0.0
        self.start = 0.0
        self.end = 0.0
        self.play_t = None
        self.drag = None
        self.bind("<Configure>", lambda e: self.redraw())
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._move)
        self.bind("<ButtonRelease-1>", lambda e: setattr(self, "drag", None))

    def set_audio(self, mono, sr):
        self.dur = len(mono) / sr
        # 2000 min/max columns, rescaled to canvas width on draw
        cols = 2000
        n = len(mono) // cols * cols
        if n == 0:
            self.peaks = np.zeros((1, 2))
        else:
            blk = mono[:n].reshape(cols, -1)
            self.peaks = np.stack([blk.min(1), blk.max(1)], 1)
        self.redraw()

    def clear(self):
        self.peaks = None
        self.dur = 0.0
        self.redraw()

    def set_cut(self, start, end):
        self.start, self.end = start, end
        self.redraw()

    def set_play(self, t):
        self.play_t = t
        self.delete("play")
        if t is not None and self.dur > 0:
            x = t / self.dur * self.winfo_width()
            self.create_line(x, 0, x, self.winfo_height(), fill="#ffd23f", width=2, tags="play")

    def _x_to_t(self, x):
        w = max(1, self.winfo_width())
        return float(np.clip(x / w, 0, 1)) * self.dur

    def _press(self, e):
        if not self.dur:
            return
        t = self._x_to_t(e.x)
        self.drag = "start" if abs(t - self.start) <= abs(t - self.end) else "end"
        self.on_marker(self.drag, t)

    def _move(self, e):
        if self.drag and self.dur:
            self.on_marker(self.drag, self._x_to_t(e.x))

    def redraw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if self.peaks is None or w < 2:
            self.create_text(w / 2, h / 2, text="Select a file to see its waveform",
                             fill="#888")
            return
        mid = h / 2
        # map peaks to pixel columns
        idx = np.linspace(0, len(self.peaks), w + 1).astype(int)
        xs0 = self.start / self.dur * w if self.dur else 0
        xs1 = self.end / self.dur * w if self.dur else w
        self.create_rectangle(xs0, 0, xs1, h, fill="#2b3a55", width=0)
        scale = (h / 2 - 4) / max(1e-6, np.abs(self.peaks).max())
        for x in range(w):
            a, b = idx[x], max(idx[x] + 1, idx[x + 1])
            seg = self.peaks[a:b]
            lo, hi = seg[:, 0].min(), seg[:, 1].max()
            col = "#6ec1ff" if xs0 <= x <= xs1 else "#555a66"
            self.create_line(x, mid - hi * scale, x, mid - lo * scale + 1, fill=col)
        for xm, c in ((xs0, "#3ddc84"), (xs1, "#ff5c5c")):
            self.create_line(xm, 0, xm, h, fill=c, width=2)
        self.create_text(4, 4, anchor="nw", fill="#3ddc84", text=f"start {fmt_t(self.start)}")
        self.create_text(w - 4, 4, anchor="ne", fill="#ff5c5c", text=f"end {fmt_t(self.end)}")
        self.set_play(self.play_t)


# ---------------------------------------------------------------- app
class App:
    def __init__(self, root):
        self.root = root
        root.title(f"{pm.APP_NAME} {pm.__version__}")
        root.minsize(1100, 700)
        self.inputs = []
        self.trims = {}          # path -> [start, end] seconds
        self.cur = None          # selected path
        self.cur_audio = None    # (sr, x) of selected file
        self.ref = None
        self.out_dir = None
        self.last_output = None
        self.q = queue.Queue()
        self.vars = {}
        self.pm_widgets = []
        self.player = Player()
        self._setting_scale = False
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        top = ttk.Frame(root)
        top.pack(fill="both", expand=True, padx=10, pady=6)
        left = ttk.Frame(top)
        left.pack(side="left", fill="both", expand=True)
        ttk.Separator(top, orient="vertical").pack(side="left", fill="y", padx=10)
        right = ttk.Frame(top)
        right.pack(side="left", fill="both")

        self._build_inputs(left)
        self._build_cut(left)
        self._build_settings(right)
        self._build_output(right)
        self._build_run(root)

        self.toggle_pm()
        root.after(100, self.poll)
        root.after(50, self.tick)

    # ---------- layout
    def _h(self, parent, text, pady=(0, 2)):
        ttk.Label(parent, text=text, font=("", 10, "bold")).pack(anchor="w", pady=pady)

    def _build_inputs(self, p):
        self._h(p, "1. Input files (WAV or MP3)")
        hint = "Drop WAV / MP3 files here, or click to browse" if HAS_DND else \
            "Click to browse (pip install tkinterdnd2 for drag-and-drop)"
        DropZone(p, hint, self.add_inputs, height=2).pack(fill="x")
        lf = ttk.Frame(p)
        lf.pack(fill="x", pady=(4, 0))
        self.in_list = tk.Listbox(lf, height=5, selectmode="browse", exportselection=False)
        self.in_list.pack(side="left", fill="x", expand=True)
        self.in_list.bind("<<ListboxSelect>>", lambda e: self.select_current())
        bf = ttk.Frame(lf)
        bf.pack(side="left", padx=(6, 0))
        ttk.Button(bf, text="Remove", command=self.remove_selected).pack(fill="x")
        ttk.Button(bf, text="Clear", command=self.clear_inputs).pack(fill="x", pady=2)

    def _build_cut(self, p):
        self._h(p, "2. Cut (selected file)", pady=(10, 2))
        self.wave = Waveform(p, self.on_marker)
        self.wave.pack(fill="x")
        ttk.Label(p, text="Click or drag on the waveform to move the nearest marker "
                          "(green = start, red = end).", foreground="#777").pack(anchor="w")
        g = ttk.Frame(p)
        g.pack(fill="x", pady=(2, 0))
        self.start_var = tk.DoubleVar(value=0)
        self.end_var = tk.DoubleVar(value=0)
        ttk.Label(g, text="Start", width=6).grid(row=0, column=0, sticky="w")
        self.start_scale = tk.Scale(g, variable=self.start_var, from_=0, to=1, resolution=0.01,
                                    orient="horizontal", showvalue=False,
                                    command=lambda v: self.on_scale("start"))
        self.start_scale.grid(row=0, column=1, sticky="we")
        self.start_lbl = ttk.Label(g, text="0:00.00", width=9)
        self.start_lbl.grid(row=0, column=2)
        ttk.Label(g, text="End", width=6).grid(row=1, column=0, sticky="w")
        self.end_scale = tk.Scale(g, variable=self.end_var, from_=0, to=1, resolution=0.01,
                                  orient="horizontal", showvalue=False,
                                  command=lambda v: self.on_scale("end"))
        self.end_scale.grid(row=1, column=1, sticky="we")
        self.end_lbl = ttk.Label(g, text="0:00.00", width=9)
        self.end_lbl.grid(row=1, column=2)
        g.columnconfigure(1, weight=1)

        # fine nudge buttons
        nf = ttk.Frame(p)
        nf.pack(fill="x")
        for lbl, which, d in (("◀ start", "start", -0.05), ("start ▶", "start", 0.05),
                              ("◀ end", "end", -0.05), ("end ▶", "end", 0.05)):
            ttk.Button(nf, text=lbl, width=8,
                       command=lambda w=which, d=d: self.nudge(w, d)).pack(side="left", padx=1)
        ttk.Label(nf, text="(±50 ms)", foreground="#777").pack(side="left", padx=4)
        ttk.Button(nf, text="Reset cut", command=self.reset_cut).pack(side="right")

        pf = ttk.Frame(p)
        pf.pack(fill="x", pady=(6, 0))
        ttk.Button(pf, text="▶ Play cut", command=self.play_cut).pack(side="left")
        ttk.Button(pf, text="▶ Play first 3 s", command=lambda: self.play_cut(3.0)).pack(side="left", padx=4)
        ttk.Button(pf, text="▶ Play last 3 s", command=lambda: self.play_cut(-3.0)).pack(side="left")
        self.prev_btn = ttk.Button(pf, text="▶ Preview result", command=self.preview_result)
        self.prev_btn.pack(side="left", padx=4)
        ttk.Button(pf, text="■ Stop", command=self.stop_play).pack(side="left")
        self.cut_info = ttk.Label(p, text="", foreground="#335")
        self.cut_info.pack(anchor="w", pady=(4, 0))

    def _build_settings(self, p):
        self.vars["pacmanize"] = tk.BooleanVar(value=True)
        ttk.Checkbutton(p, text="Pacmanize (untick to only cut / convert / shrink)",
                        variable=self.vars["pacmanize"], command=self.toggle_pm).pack(anchor="w")

        self._h(p, "3. Reference (sound to match)", pady=(8, 2))
        rf = ttk.Frame(p)
        rf.pack(fill="x")
        self.ref_zone = DropZone(rf, "", self.set_ref, multiple=False, height=2)
        self.ref_zone.pack(side="left", fill="x", expand=True)
        b = ttk.Button(rf, text="Built-in\nPac-Man", command=lambda: self.set_ref(None))
        b.pack(side="left", padx=(6, 0))
        self.pm_widgets += [self.ref_zone, b]
        self.set_ref(None)

        self._h(p, "4. Settings", pady=(8, 2))
        sf = ttk.Frame(p)
        sf.pack(fill="x")
        for r, (key, label, lo, hi, res, tip) in enumerate(SLIDERS):
            v = tk.DoubleVar(value=pm.DEFAULTS[key])
            self.vars[key] = v
            ttk.Label(sf, text=label, width=17).grid(row=r, column=0, sticky="w")
            sc = tk.Scale(sf, variable=v, from_=lo, to=hi, resolution=res, orient="horizontal",
                          length=200, showvalue=True)
            sc.grid(row=r, column=1, sticky="we")
            self.pm_widgets.append(sc)
            ttk.Label(sf, text=tip, foreground="#777").grid(row=r, column=2, sticky="w", padx=6)
        cf = ttk.Frame(p)
        cf.pack(fill="x", pady=(2, 0))
        for key, label in (("gating", "Staccato gating"), ("eq", "Match EQ")):
            v = tk.BooleanVar(value=pm.DEFAULTS[key])
            self.vars[key] = v
            cb = ttk.Checkbutton(cf, text=label, variable=v)
            cb.pack(side="left", padx=(0, 12))
            self.pm_widgets.append(cb)
        b = ttk.Button(cf, text="Reset defaults", command=self.reset)
        b.pack(side="right")
        self.pm_widgets.append(b)

    def _build_output(self, p):
        self._h(p, "5. Output (always WAV)", pady=(10, 2))
        of = ttk.Frame(p)
        of.pack(fill="x")
        self.out_label = ttk.Label(of, text="Same folder as input")
        self.out_label.pack(side="left")
        ttk.Button(of, text="Same as input", command=self.reset_out).pack(side="right")
        ttk.Button(of, text="Choose folder…", command=self.choose_out).pack(side="right", padx=4)
        ttk.Label(p, text="Named <name>_pacman.wav, or <name>_small.wav when Pacmanize is off",
                  foreground="#777").pack(anchor="w")
        szf = ttk.Frame(p)
        szf.pack(fill="x", pady=(4, 0))
        self.fit_var = tk.BooleanVar(value=True)
        self.size_var = tk.DoubleVar(value=1.0)
        ttk.Checkbutton(szf, text="Fit output under", variable=self.fit_var,
                        command=self.toggle_fit).pack(side="left")
        self.size_spin = ttk.Spinbox(szf, from_=0.1, to=100, increment=0.1, width=6,
                                     textvariable=self.size_var,
                                     command=self.update_cut_info)
        self.size_spin.pack(side="left", padx=4)
        self.size_spin.bind("<KeyRelease>", lambda e: self.update_cut_info())
        ttk.Label(szf, text="MB").pack(side="left")
        ttk.Label(p, text="Lowers sample rate, then mono, then 8-bit as needed",
                  foreground="#777").pack(anchor="w")

    def _build_run(self, root):
        af = ttk.Frame(root)
        af.pack(fill="x", padx=10, pady=(4, 4))
        self.go_btn = ttk.Button(af, text="▶  Pacmanize all", command=self.run)
        self.go_btn.pack(side="left")
        self.play_btn = ttk.Button(af, text="Play last output", command=self.play_last,
                                   state="disabled")
        self.play_btn.pack(side="left", padx=6)
        self.open_btn = ttk.Button(af, text="Open folder", command=self.open_folder,
                                   state="disabled")
        self.open_btn.pack(side="left")
        self.progress = ttk.Progressbar(af, mode="determinate")
        self.progress.pack(side="left", fill="x", expand=True, padx=(10, 0))

        lg = ttk.Frame(root)
        lg.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        self.log = tk.Text(lg, height=9, font=("Courier", 9), wrap="none", state="disabled")
        ys = ttk.Scrollbar(lg, orient="vertical", command=self.log.yview)
        xs = ttk.Scrollbar(lg, orient="horizontal", command=self.log.xview)
        self.log.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.log.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        lg.rowconfigure(0, weight=1)
        lg.columnconfigure(0, weight=1)

    # ---------- inputs
    def add_inputs(self, files):
        first_new = None
        for f in files:
            if f not in self.inputs:
                self.inputs.append(f)
                self.in_list.insert("end", os.path.basename(f) + "   —   " + os.path.dirname(f))
                first_new = first_new if first_new is not None else len(self.inputs) - 1
        if first_new is not None and self.cur is None:
            self.in_list.selection_clear(0, "end")
            self.in_list.selection_set(first_new)
            self.select_current()

    def remove_selected(self):
        sel = self.in_list.curselection()
        if not sel:
            return
        i = sel[0]
        path = self.inputs.pop(i)
        self.trims.pop(path, None)
        self.in_list.delete(i)
        if path == self.cur:
            self.cur = None
            self.cur_audio = None
            self.wave.clear()
            self.cut_info.configure(text="")
            if self.inputs:
                self.in_list.selection_set(min(i, len(self.inputs) - 1))
                self.select_current()

    def clear_inputs(self):
        self.stop_play()
        self.inputs.clear()
        self.trims.clear()
        self.in_list.delete(0, "end")
        self.cur = None
        self.cur_audio = None
        self.wave.clear()
        self.cut_info.configure(text="")

    def select_current(self):
        sel = self.in_list.curselection()
        if not sel:
            return
        path = self.inputs[sel[0]]
        if path == self.cur:
            return
        self.stop_play()
        self.root.configure(cursor="watch")
        self.root.update_idletasks()
        try:
            sr, x = pm.read_audio(path)
        except Exception as e:
            self.root.configure(cursor="")
            messagebox.showerror(pm.APP_NAME, f"Could not read {os.path.basename(path)}:\n{e}")
            return
        self.root.configure(cursor="")
        self.cur = path
        self.cur_audio = (sr, x)
        dur = len(x) / sr
        self.trims.setdefault(path, [0.0, dur])
        self._setting_scale = True
        for sc in (self.start_scale, self.end_scale):
            sc.configure(to=dur)
        self.start_var.set(self.trims[path][0])
        self.end_var.set(self.trims[path][1])
        self._setting_scale = False
        self.wave.set_audio(x.mean(1), sr)
        self.apply_cut()

    # ---------- cut
    def cur_dur(self):
        if not self.cur_audio:
            return 0.0
        sr, x = self.cur_audio
        return len(x) / sr

    def set_marker(self, which, t):
        if not self.cur:
            return
        dur = self.cur_dur()
        s, e = self.trims[self.cur]
        min_len = 0.05
        if which == "start":
            s = float(np.clip(t, 0, e - min_len))
        else:
            e = float(np.clip(t, s + min_len, dur))
        self.trims[self.cur] = [round(s, 3), round(e, 3)]
        self._setting_scale = True
        self.start_var.set(self.trims[self.cur][0])
        self.end_var.set(self.trims[self.cur][1])
        self._setting_scale = False
        self.apply_cut()

    def on_marker(self, which, t):
        self.set_marker(which, t)

    def on_scale(self, which):
        if self._setting_scale or not self.cur:
            return
        v = self.start_var.get() if which == "start" else self.end_var.get()
        self.set_marker(which, v)

    def nudge(self, which, d):
        if not self.cur:
            return
        s, e = self.trims[self.cur]
        self.set_marker(which, (s if which == "start" else e) + d)

    def reset_cut(self):
        if self.cur:
            self.trims[self.cur] = [0.0, self.cur_dur()]
            self._setting_scale = True
            self.start_var.set(0.0)
            self.end_var.set(self.cur_dur())
            self._setting_scale = False
            self.apply_cut()

    def apply_cut(self):
        s, e = self.trims[self.cur]
        self.start_lbl.configure(text=fmt_t(s))
        self.end_lbl.configure(text=fmt_t(e))
        self.wave.set_cut(s, e)
        self.update_cut_info()

    def update_cut_info(self):
        if not self.cur or not self.cur_audio:
            return
        sr, x = self.cur_audio
        s, e = self.trims[self.cur]
        length = e - s
        n = int(length * sr)
        ch = x.shape[1]
        rate, c, bits = sr, ch, 16
        limit_txt = ""
        if self.fit_var.get():
            try:
                mb = float(self.size_var.get())
                plan = pm.plan_fit(n, sr, ch, int(mb * 1e6))
                rate, c, bits = plan if plan else (min(8000, sr), 1, 8)
                limit_txt = "" if plan else "  (too long for the limit!)"
            except (tk.TclError, ValueError):
                pass
        size = pm.wav_bytes(int(length * rate), c, bits) / 1e6
        self.cut_info.configure(
            text=f"Cut length {fmt_t(length)} of {fmt_t(len(x)/sr)}   →   output "
                 f"{rate/1000:g} kHz {'mono' if c == 1 else 'stereo' if c == 2 else f'{c} ch'} "
                 f"{bits}-bit ≈ {size:.2f} MB{limit_txt}")

    def cut_array(self):
        sr, x = self.cur_audio
        s, e = self.trims[self.cur]
        return sr, pm.cut(x, sr, s, e)

    # ---------- playback
    def play_cut(self, part=None):
        if not self.cur:
            return
        sr, x = self.cur_audio
        s, e = self.trims[self.cur]
        if part is not None and part > 0:
            e = min(e, s + part)
        elif part is not None and part < 0:
            s = max(s, e + part)
        y = pm.cut(x, sr, s, e)
        try:
            self.player.play(y, sr)
            self.play_offset = s
            self.play_scale = 1.0
        except Exception as ex:
            messagebox.showerror(pm.APP_NAME, f"Could not play: {ex}")

    def preview_result(self):
        if not self.cur:
            return
        opts = self.collect_opts()
        if opts is None:
            return
        sr, y = self.cut_array()
        s = self.trims[self.cur][0]
        self.prev_btn.configure(state="disabled")
        self.write_log(f"\n--- Preview: {os.path.basename(self.cur)} "
                       f"{fmt_t(s)}–{fmt_t(self.trims[self.cur][1])}")

        def work():
            try:
                out, out_sr, _ = pm.process_array(
                    y, sr, self.ref, log=lambda m: self.q.put(("log", m)), **opts)
                self.q.put(("preview", (out, out_sr, s)))
            except Exception as ex:
                self.q.put(("log", f"Preview failed: {ex}"))
                self.q.put(("preview", None))
        threading.Thread(target=work, daemon=True).start()

    def stop_play(self):
        self.player.stop()
        self.wave.set_play(None)

    def tick(self):
        pos = self.player.position()
        if pos is None:
            if self.wave.play_t is not None:
                self.wave.set_play(None)
        elif getattr(self, "play_offset", None) is not None:
            self.wave.set_play(self.play_offset + pos)
        self.root.after(40, self.tick)

    # ---------- settings
    def set_ref(self, files):
        self.ref = files[0] if files else None
        how = "Drop" if HAS_DND else "Click to choose"
        if self.ref:
            self.ref_zone.configure(text=f"Reference: {os.path.basename(self.ref)}\n"
                                         f"({how} another WAV/MP3 to change)")
        else:
            self.ref_zone.configure(text=f"Reference: built-in Pac-Man profile\n"
                                         f"({how} a WAV/MP3 to match)")

    def reset(self):
        for k, v in self.vars.items():
            if k != "pacmanize":
                v.set(pm.DEFAULTS[k])

    def toggle_pm(self):
        on = self.vars["pacmanize"].get()
        st = "normal" if on else "disabled"
        for w in self.pm_widgets:
            try:
                w.configure(state=st)
                if isinstance(w, tk.Scale):
                    w.configure(fg="#000" if on else "#aaa")
            except tk.TclError:
                pass
        self.go_btn.configure(text="▶  Pacmanize all" if on else "▶  Convert all")

    def toggle_fit(self):
        self.size_spin.configure(state="normal" if self.fit_var.get() else "disabled")
        self.update_cut_info()

    def collect_opts(self):
        opts = {k: v.get() for k, v in self.vars.items()}
        if self.fit_var.get():
            try:
                mb = float(self.size_var.get())
                assert mb > 0
            except (tk.TclError, ValueError, AssertionError):
                messagebox.showerror(pm.APP_NAME, "Size limit must be a number above 0 (MB).")
                return None
            opts["max_bytes"] = int(mb * 1e6)
        else:
            opts["max_bytes"] = None
        return opts

    def choose_out(self):
        d = filedialog.askdirectory()
        if d:
            self.out_dir = d
            self.out_label.configure(text=f"Folder: {d}")

    def reset_out(self):
        self.out_dir = None
        self.out_label.configure(text="Same folder as input")

    def out_path(self, inp, pacmanize=True):
        base, _ = os.path.splitext(os.path.basename(inp))
        folder = self.out_dir or os.path.dirname(inp)
        return os.path.join(folder, base + (SUFFIX if pacmanize else "_small") + ".wav")

    # ---------- batch processing
    def write_log(self, msg):
        self.log.configure(state="normal")
        self.log.insert("end", msg + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def run(self):
        if not self.inputs:
            messagebox.showinfo(pm.APP_NAME, "Add at least one input file first.")
            return
        opts = self.collect_opts()
        if opts is None:
            return
        jobs = []
        for f in self.inputs:
            out = self.out_path(f, opts["pacmanize"])
            if os.path.abspath(out) == os.path.abspath(f):
                messagebox.showerror(pm.APP_NAME, f"Output would overwrite the input:\n{f}")
                return
            tr = self.trims.get(f)
            jobs.append((f, out, tr))
        clash = [o for _, o, _ in jobs if os.path.exists(o)]
        if clash and not messagebox.askyesno(
                pm.APP_NAME, f"{len(clash)} output file(s) already exist. Overwrite?"):
            return
        self.go_btn.configure(state="disabled")
        self.progress.configure(maximum=len(jobs), value=0)
        threading.Thread(target=self.worker, args=(jobs, self.ref, opts), daemon=True).start()

    def worker(self, jobs, ref, opts):
        log = lambda m: self.q.put(("log", m))  # noqa: E731
        ok = 0
        for i, (inp, out, tr) in enumerate(jobs, 1):
            log(f"\n=== [{i}/{len(jobs)}] {os.path.basename(inp)}")
            try:
                start, end = (tr if tr else (None, None))
                if tr and start <= 0.0005:
                    start = None
                pm.process_file(inp, out, ref, log=log, start=start, end=end, **opts)
                ok += 1
                self.q.put(("output", out))
            except Exception as e:  # keep going with the rest of the batch
                log(f"ERROR: {e}")
            self.q.put(("progress", i))
        self.q.put(("done", f"\nDone: {ok}/{len(jobs)} file(s) converted."))

    def poll(self):
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "log":
                    self.write_log(val)
                elif kind == "progress":
                    self.progress.configure(value=val)
                elif kind == "output":
                    self.last_output = val
                    self.play_btn.configure(state="normal")
                    self.open_btn.configure(state="normal")
                elif kind == "done":
                    self.write_log(val)
                    self.go_btn.configure(state="normal")
                elif kind == "preview":
                    self.prev_btn.configure(state="normal")
                    if val is not None:
                        out, out_sr, s = val
                        try:
                            self.player.play(out, out_sr)
                            self.play_offset = s
                            self.write_log("Playing preview…")
                        except Exception as ex:
                            messagebox.showerror(pm.APP_NAME, f"Could not play: {ex}")
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    # ---------- last output
    def play_last(self):
        f = self.last_output
        if not f or not os.path.exists(f):
            return
        try:
            sr, y = pm.read_wav(f)
            self.player.play(y, sr)
            self.play_offset = None  # no playhead: different file
        except Exception as e:
            messagebox.showerror(pm.APP_NAME, f"Could not play: {e}")

    def open_folder(self):
        if not self.last_output:
            return
        d = os.path.dirname(os.path.abspath(self.last_output))
        sysname = platform.system()
        if sysname == "Windows":
            os.startfile(d)
        elif sysname == "Darwin":
            subprocess.Popen(["open", d])
        else:
            subprocess.Popen(["xdg-open", d])

    def on_close(self):
        self.player.cleanup()
        self.root.destroy()


def main():
    root = TkinterDnD.Tk() if HAS_DND else tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
