#!/usr/bin/env python3
"""lockchime.py - LockChime Editor engine: cut, "pacmanize" and shrink WAV/MP3 audio.

The Pacmanize effect makes audio punch like the Pac-Man intro.

Pipeline:
  0. Decode + cut (optional)           -> WAV/MP3 in, --start/--end trim
  1. Onset detection (spectral flux)  -> find note starts, even in legato audio
  2. Staccato gate + transient boost   -> instant attack, short note, silent gap
  3. Bass voice (optional)             -> pulse-wave bass that follows each note
  4. Tonal match EQ                    -> band balance like the reference
  5. Loudness match + peak limiter     -> same RMS and peak as the reference
  6. Size fit (optional)               -> lower rate / mono / 8-bit to fit --max-size

Usage:
  python lockchime.py input.(wav|mp3) output.wav [--ref Pacman_Intro.wav] [options]
"""
import argparse
import os
import numpy as np
from scipy.io import wavfile
from scipy import signal

__version__ = "1.5.0"
APP_NAME = "LockChime Editor"

# 9 analysis bands (Hz)
BAND_EDGES = [0, 80, 150, 300, 500, 1000, 2000, 4000, 8000, None]

# Built-in profile measured from Pacman_Intro.wav (used when --ref is not given)
BUILTIN_PROFILE = {
    "rms_db": -13.8,
    "peak_db": -0.3,
    "bands": [0.02539, 0.10309, 0.17313, 0.07079, 0.48497,
              0.12884, 0.00803, 0.00484, 0.00093],
}


# ---------------------------------------------------------------- I/O
def read_wav(path):
    sr, x = wavfile.read(path)
    if x.dtype == np.int16:
        x = x.astype(np.float64) / 32768.0
    elif x.dtype == np.int32:
        x = x.astype(np.float64) / 2147483648.0
    elif x.dtype == np.uint8:
        x = (x.astype(np.float64) - 128.0) / 128.0
    else:
        x = x.astype(np.float64)
    if x.ndim == 1:
        x = x[:, None]
    return sr, x


SUPPORTED_EXT = (".wav", ".mp3")


def read_mp3(path):
    """Decode MP3 with miniaudio (pip install miniaudio), else the ffmpeg CLI."""
    try:
        import miniaudio
        d = miniaudio.decode_file(path, output_format=miniaudio.SampleFormat.SIGNED16)
        x = np.frombuffer(d.samples, dtype=np.int16).astype(np.float64) / 32768.0
        return d.sample_rate, x.reshape(-1, d.nchannels)
    except ImportError:
        pass
    import shutil
    import subprocess
    import tempfile
    if not shutil.which("ffmpeg"):
        raise RuntimeError("MP3 needs 'pip install miniaudio' (or ffmpeg on PATH)")
    with tempfile.TemporaryDirectory() as td:
        tmp = os.path.join(td, "dec.wav")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", path, "-c:a", "pcm_s16le", tmp],
                       check=True)
        return read_wav(tmp)


def read_audio(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".mp3":
        return read_mp3(path)
    return read_wav(path)


def cut(x, sr, start=None, end=None, fade_ms=5):
    """Trim to [start, end] seconds with a short fade at each cut to avoid clicks."""
    n = len(x)
    a = 0 if start is None else int(np.clip(start, 0, n / sr) * sr)
    b = n if end is None else int(np.clip(end, 0, n / sr) * sr)
    if b - a < int(0.05 * sr):
        raise ValueError("cut is shorter than 50 ms")
    y = x[a:b].copy()
    f = min(int(fade_ms * sr / 1000), len(y) // 4)
    if f > 0:
        if a > 0:
            y[:f] *= np.linspace(0, 1, f)[:, None]
        if b < n:
            y[-f:] *= np.linspace(1, 0, f)[:, None]
    return y


def write_wav(path, sr, x, bits=16):
    y = np.clip(x, -1.0, 1.0)
    if bits == 8:
        # light TPDF dither, then unsigned 8-bit
        y = y + (np.random.rand(*y.shape) - np.random.rand(*y.shape)) / 128.0
        y = np.clip((y * 127.0 + 128.0).round(), 0, 255).astype(np.uint8)
    else:
        y = (y * 32767.0).round().astype(np.int16)
    wavfile.write(path, sr, y[:, 0] if y.shape[1] == 1 else y)


WAV_HEADER = 44
FIT_RATES = [44100, 32000, 22050, 16000, 11025, 8000]


def wav_bytes(n_frames, ch, bits):
    return WAV_HEADER + n_frames * ch * bits // 8


def plan_fit(n_frames, sr, ch, max_bytes):
    """Pick the best (rate, channels, bits) whose WAV fits max_bytes.
    Order: keep 16-bit; lower rate first, at each rate try original channels
    then mono; 8-bit mono at 8 kHz as last resort. Returns None if nothing fits."""
    dur = n_frames / sr
    cands = []
    for r in [r for r in FIT_RATES if r <= sr] or [sr]:
        cands.append((r, ch, 16))
        if ch > 1:
            cands.append((r, 1, 16))
    cands.append((min(8000, sr), 1, 8))
    if sr not in FIT_RATES:
        cands.insert(0, (sr, ch, 16))
    for r, c, b in cands:
        if wav_bytes(int(np.ceil(dur * r)), c, b) <= max_bytes:
            return r, c, b
    return None


def convert_format(x, sr, rate, ch, ceiling_db=-0.3):
    """Resample (anti-aliased) and/or downmix, then re-limit the peak."""
    from math import gcd
    y = x
    if ch == 1 and y.shape[1] > 1:
        y = y.mean(1, keepdims=True)
    if rate != sr:
        g = gcd(rate, sr)
        y = signal.resample_poly(y, rate // g, sr // g, axis=0)
    if np.abs(y).max() > 10 ** (ceiling_db / 20):
        y = limiter(y, rate, ceiling_db=ceiling_db)
    return y


# ---------------------------------------------------------------- analysis
def db(v):
    return 20 * np.log10(max(v, 1e-12))


def band_fractions(mono, sr):
    X = np.abs(np.fft.rfft(mono * np.hanning(len(mono)))) ** 2
    fr = np.fft.rfftfreq(len(mono), 1 / sr)
    edges = [e if e is not None else sr / 2 + 1 for e in BAND_EDGES]
    tot = X.sum() + 1e-20
    return np.array([X[(fr >= a) & (fr < b)].sum() / tot
                     for a, b in zip(edges, edges[1:])])


def profile(x, sr):
    mono = x.mean(1)
    return {
        "rms_db": db(np.sqrt((x ** 2).mean())),
        "peak_db": db(np.abs(x).max()),
        "bands": band_fractions(mono, sr),
    }


def detect_onsets(mono, sr, min_gap=0.08, sensitivity=1.0):
    """Spectral-flux onsets (works on legato chiptune where level barely moves)."""
    n_fft, hop = 2048, 256
    f, t, Z = signal.stft(mono, sr, nperseg=n_fft, noverlap=n_fft - hop,
                          boundary=None, padded=False)
    S = np.log1p(100 * np.abs(Z))
    flux = np.maximum(0, np.diff(S, axis=1)).sum(0)
    flux = np.concatenate([[0], flux])
    flux /= flux.max() + 1e-12
    # adaptive threshold: local median + delta
    w = max(3, int(0.25 * sr / hop) | 1)
    thr = signal.medfilt(flux, w) + 0.08 / sensitivity
    peaks, _ = signal.find_peaks(flux, height=thr, distance=max(1, int(min_gap * sr / hop)))
    on = (t[peaks] * sr).astype(int) - n_fft // 2 + hop
    on = np.clip(on, 0, len(mono) - 1)
    # always start at first sound
    act = np.where(np.abs(mono) > 0.01 * np.abs(mono).max())[0]
    first = act[0] if len(act) else 0
    on = np.unique(np.concatenate([[first], on[on > first + int(min_gap * sr)]]))
    return on


# ---------------------------------------------------------------- processing
def gate_envelope(n, sr, onsets, gate=0.7, attack_ms=2, release_ms=12,
                  floor_db=-45, punch_db=4.0, punch_ms=35):
    """Per-note envelope: instant attack, hold gate*IOI, fast release to floor,
    plus a decaying transient boost at each note start."""
    floor = 10 ** (floor_db / 20)
    env = np.full(n, floor)
    a = max(1, int(attack_ms * sr / 1000))
    r = max(1, int(release_ms * sr / 1000))
    p = max(1, int(punch_ms * sr / 1000))
    boost = 10 ** (punch_db / 20) - 1
    ends = list(onsets[1:]) + [n]
    for s, e in zip(onsets, ends):
        L = e - s
        hold = max(int(0.03 * sr), int(gate * L))
        hold = min(hold, L)
        seg = np.ones(hold)
        seg[:min(a, hold)] = np.linspace(floor, 1, min(a, hold))
        rel_n = min(r, hold)
        seg[hold - rel_n:] *= np.linspace(1, floor, rel_n)
        k = min(p, hold)
        seg[:k] *= 1 + boost * np.exp(-np.arange(k) / (k / 4))
        env[s:s + hold] = np.maximum(env[s:s + hold], seg)
    return env


def lowest_pitch(seg, sr, fmin=60, fmax=1200):
    if len(seg) < 1024:
        return None
    w = seg[:min(len(seg), 8192)] * np.hanning(min(len(seg), 8192))
    nfft = 1 << 15
    X = np.abs(np.fft.rfft(w, nfft))
    fr = np.fft.rfftfreq(nfft, 1 / sr)
    m = (fr >= fmin) & (fr <= fmax)
    Xm, fm = X[m], fr[m]
    if Xm.max() <= 0:
        return None
    pk, _ = signal.find_peaks(Xm, height=Xm.max() * 0.25)
    return float(fm[pk[0]]) if len(pk) else None


def bass_voice(mono, sr, onsets, env, target_max=160, duty=0.25):
    """Pulse-wave bass that plays the lowest note of each segment, dropped
    into the 80-160 Hz range. Naive pulse = gritty chip-style harmonics."""
    n = len(mono)
    out = np.zeros(n)
    ends = list(onsets[1:]) + [n]
    phase = 0.0
    for s, e in zip(onsets, ends):
        f = lowest_pitch(mono[s:e], sr)
        if f is None:
            continue
        while f > target_max:
            f /= 2
        t = np.arange(e - s)
        ph = (phase + f * t / sr) % 1.0
        out[s:e] = np.where(ph < duty, 1.0, -1.0) * 0.5
        phase = (phase + f * (e - s) / sr) % 1.0
    out = signal.sosfilt(signal.butter(2, 3500, 'low', fs=sr, output='sos'), out)
    return out * env


def match_eq(x, sr, target_bands, max_db=9.0, numtaps=4097):
    cur = band_fractions(x.mean(1), sr)
    g_db = 10 * np.log10((np.asarray(target_bands) + 1e-6) / (cur + 1e-6))
    g_db = np.clip(g_db, -max_db, max_db)
    g_db -= g_db.max()  # cut only; loudness stage restores level
    edges = [e if e is not None else sr / 2 for e in BAND_EDGES]
    centers = [np.sqrt(max(a, 20) * b) for a, b in zip(edges, edges[1:])]
    freqs = np.concatenate([[0], centers, [sr / 2]]) / (sr / 2)
    gains = 10 ** (np.concatenate([[g_db[0]], g_db, [g_db[-1]]]) / 20)
    fir = signal.firwin2(numtaps, freqs, gains)
    return np.stack([signal.fftconvolve(x[:, c], fir, mode='same')
                     for c in range(x.shape[1])], 1), g_db


def limiter(x, sr, ceiling_db=-0.3, lookahead_ms=3, release_ms=60):
    ceil = 10 ** (ceiling_db / 20)
    la = max(1, int(lookahead_ms * sr / 1000))
    peak = np.abs(x).max(1)
    # look-ahead max
    from numpy.lib.stride_tricks import sliding_window_view
    padded = np.concatenate([peak, np.zeros(la)])
    pk = sliding_window_view(padded, la + 1).max(1)[:len(peak)]
    need = np.minimum(1.0, ceil / np.maximum(pk, 1e-12))
    rel = np.exp(-1 / (release_ms * sr / 1000))
    g = np.empty_like(need)
    cur = 1.0
    for i, v in enumerate(need):
        cur = v if v < cur else v + (cur - v) * rel
        g[i] = cur
    y = x * g[:, None]
    return np.clip(y, -ceil, ceil)


def match_loudness(x, sr, rms_db, peak_db, iters=6):
    y = x
    gain = 10 ** ((rms_db - db(np.sqrt((x ** 2).mean()))) / 20)
    for _ in range(iters):
        y = limiter(x * gain, sr, ceiling_db=peak_db)
        err = rms_db - db(np.sqrt((y ** 2).mean()))
        if abs(err) < 0.1:
            break
        gain *= 10 ** (err / 20)
    return y


# ---------------------------------------------------------------- main
def report(name, p, log=print):
    b = p["bands"]
    log(f"  {name:<8} peak {p['peak_db']:6.1f} dBFS  RMS {p['rms_db']:6.1f} dBFS  "
        f"<150Hz {100*(b[0]+b[1]):4.1f}%  150-500 {100*(b[2]+b[3]):4.1f}%  "
        f"500-2k {100*(b[4]+b[5]):4.1f}%  >2k {100*b[6:].sum():4.1f}%")


DEFAULTS = dict(gate=0.7, punch=4.0, release=12.0, attack=2.0, gap_depth=-45.0,
                sensitivity=1.0,
                min_gap=0.08, bass=0.5, eq=True, gating=True,
                pacmanize=True, max_bytes=None)


def load_target(ref_path=None):
    if ref_path:
        rsr, r = read_audio(ref_path)
        return profile(r, rsr)
    return dict(BUILTIN_PROFILE, bands=np.array(BUILTIN_PROFILE["bands"]))


def process_array(x, sr, ref_path=None, log=print, target=None, **opts):
    """Run the pipeline on an array (frames x channels, float -1..1).
    Returns (y, out_sr, bits). opts: see DEFAULTS."""
    o = dict(DEFAULTS, **opts)

    if o["pacmanize"]:
        tgt = target or load_target(ref_path)
        log("Before:")
        report("input", profile(x, sr), log)
        report("target", tgt, log)

        mono = x.mean(1)
        onsets = detect_onsets(mono, sr, o["min_gap"], o["sensitivity"])
        ioi = np.diff(onsets) / sr * 1000
        log(f"\nNotes detected: {len(onsets)}"
            + (f" (median spacing {np.median(ioi):.0f} ms)" if len(ioi) else ""))

        n = len(x)
        if o["gating"]:
            env = gate_envelope(n, sr, onsets, gate=o["gate"], attack_ms=o["attack"],
                                release_ms=o["release"], floor_db=o["gap_depth"],
                                punch_db=o["punch"])
        else:
            env = np.ones(n)
        y = x * env[:, None]

        if o["bass"] > 0:
            bv = bass_voice(mono, sr, onsets, env)
            lvl = np.sqrt((y ** 2).mean()) / (np.sqrt((bv ** 2).mean()) + 1e-12)
            y = y + (o["bass"] * lvl * bv)[:, None]

        if o["eq"]:
            y, g = match_eq(y, sr, tgt["bands"])
            log("EQ band gains (dB): " + " ".join(f"{v:+.1f}" for v in g))

        y = match_loudness(y, sr, tgt["rms_db"], tgt["peak_db"])
        ceiling = tgt["peak_db"]
    else:
        log("Pacmanize: off (format conversion only)")
        y = x
        ceiling = min(-0.3, db(np.abs(x).max()))

    out_sr, bits = sr, 16
    if o["max_bytes"]:
        plan = plan_fit(len(y), sr, y.shape[1], o["max_bytes"])
        if plan is None:
            log(f"WARNING: cannot fit {o['max_bytes']/1e6:.2f} MB even at 8 kHz mono 8-bit; "
                "using that anyway.")
            plan = (min(8000, sr), 1, 8)
        out_sr, ch, bits = plan
        if (out_sr, ch) != (sr, y.shape[1]):
            y = convert_format(y, sr, out_sr, ch, ceiling)
        log(f"Size limit {o['max_bytes']/1e6:.2f} MB -> {out_sr} Hz, "
            f"{'mono' if ch == 1 else f'{ch} ch'}, {bits}-bit")
    elif not o["pacmanize"] and np.abs(y).max() > 1.0:
        y = limiter(y, sr, ceiling_db=-0.3)
    return y, out_sr, bits


def process_file(in_path, out_path, ref_path=None, log=print, start=None, end=None, **opts):
    """Full pipeline on files (WAV or MP3 in, WAV out). start/end cut in seconds.
    opts: see DEFAULTS (pacmanize, max_bytes, gate, ...). Returns output profile."""
    sr, x = read_audio(in_path)
    log(f"Input: {sr} Hz, {x.shape[1]} ch, {len(x)/sr:.2f} s, "
        f"{os.path.getsize(in_path)/1e6:.2f} MB")
    if start is not None or end is not None:
        s0 = start or 0.0
        e0 = end if end is not None else len(x) / sr
        x = cut(x, sr, start, end)
        log(f"Cut: {s0:.2f} s -> {e0:.2f} s ({len(x)/sr:.2f} s)")

    y, out_sr, bits = process_array(x, sr, ref_path, log, **opts)
    write_wav(out_path, out_sr, y, bits)

    out = profile(y, out_sr)
    log("\nAfter:")
    report("output", out, log)
    log(f"\nWrote {out_path} ({os.path.getsize(out_path)/1e6:.3f} MB)")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--ref", help="reference WAV to match (default: built-in Pac-Man profile)")
    ap.add_argument("--gate", type=float, default=0.7,
                    help="note length as fraction of gap to next note (0.3-1.0, default 0.7)")
    ap.add_argument("--punch", type=float, default=4.0, help="transient boost dB (default 4)")
    ap.add_argument("--release", type=float, default=12, help="note release ms (default 12)")
    ap.add_argument("--attack", type=float, default=2.0,
                    help="note attack ms; higher = softer start (default 2)")
    ap.add_argument("--gap-depth", type=float, default=-45.0, metavar="DB",
                    help="level of the gaps between notes in dB; -45 = near silence, "
                         "-12 = soft tail, 0 = no gap (default -45)")
    ap.add_argument("--sensitivity", type=float, default=1.0,
                    help="onset sensitivity; >1 finds more notes (default 1)")
    ap.add_argument("--min-gap", type=float, default=0.08,
                    help="minimum seconds between notes (default 0.08)")
    ap.add_argument("--bass", type=float, default=0.5,
                    help="bass voice level 0-1, 0 disables (default 0.5)")
    ap.add_argument("--no-eq", action="store_true", help="skip tonal match EQ")
    ap.add_argument("--no-gate", action="store_true", help="skip staccato gating")
    ap.add_argument("--start", type=float, metavar="SEC", help="cut: start time in seconds")
    ap.add_argument("--end", type=float, metavar="SEC", help="cut: end time in seconds")
    ap.add_argument("--no-pacmanize", action="store_true",
                    help="skip all sound processing (use with --max-size to only shrink)")
    ap.add_argument("--max-size", type=float, metavar="MB",
                    help="keep output WAV under this size in MB (1 MB = 1,000,000 bytes), "
                         "e.g. 1 -> lowers sample rate / mono / 8-bit as needed")
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args()
    process_file(a.input, a.output, a.ref, start=a.start, end=a.end, gate=a.gate, punch=a.punch,
                 release=a.release, attack=a.attack, gap_depth=a.gap_depth,
                 sensitivity=a.sensitivity, min_gap=a.min_gap,
                 bass=a.bass, eq=not a.no_eq, gating=not a.no_gate,
                 pacmanize=not a.no_pacmanize,
                 max_bytes=int(a.max_size * 1e6) if a.max_size else None)


if __name__ == "__main__":
    main()
