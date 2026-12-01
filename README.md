# LockChime Editor

LockChime Editor cuts, shapes and shrinks WAV or MP3 audio. Its **Pacmanize** effect makes any WAV or MP3 sound punchy like the Pac-Man intro: short notes with silent gaps between them, notes that start instantly, a buzzy pulse-wave bass, Pac-Man's tonal balance, and the same volume. You can cut out the part you want and preview it before saving. It can also shrink the output WAV to fit a size limit (for example under 1 MB), with or without the Pac-Man processing.

## Requirements

Python 3.8+ with Tkinter, `numpy`, `scipy`. Optional: `tkinterdnd2` for drag-and-drop in the GUI, and `miniaudio` for MP3 input (or have `ffmpeg` on your PATH instead).

```bash
pip install -r requirements.txt
```

Tkinter comes with Python on Windows and macOS. On Debian, Ubuntu or Raspberry Pi OS: `sudo apt install python3-tk`.

## Files

| File | Purpose |
|---|---|
| `lockchime.py` | Processing engine and command-line tool |
| `lockchime_editor.py` | Tkinter GUI (imports `lockchime.py`, so keep both in the same folder) |

## GUI

```bash
python lockchime_editor.py
```

The window has two columns: files and cutting on the left, sound settings and output on the right.

1. **Input files:** drag WAV or MP3 files onto the top box, or click it to browse. Several files can be processed in one go. Click a file in the list to load it into the cut section.
2. **Cut:** each file keeps its own cut.
   - **Waveform:** the green line is the start and the red line is the end. Click or drag on the waveform to move the nearest line. The highlighted part is what you keep.
   - **Start / End sliders** set the same points, and the **◀ ▶** buttons move them by 50 ms for fine-tuning. **Reset cut** goes back to the whole file.
   - **▶ Play cut** plays the original audio of the cut. **Play first 3 s** and **Play last 3 s** let you check the cut points. **▶ Preview result** runs the current settings (Pacmanize, reference, size limit) on the cut and plays it; nothing is saved. A yellow line shows the playback position. **■ Stop** stops playback.
   - The line under the buttons shows the cut length and the expected output format and size.
3. **Pacmanize** tick box: untick it to only cut, convert or shrink, with no sound changes. The reference and settings grey out, and the button changes to **Convert all**.
4. **Reference:** drop the WAV or MP3 you want to match. **Built-in Pac-Man** switches back to the built-in profile.
5. **Settings:** sliders for the options in the Options table below. **Reset defaults** restores them.
6. **Output:** always WAV. Saved next to each input as `<name>_pacman.wav` (or `<name>_small.wav` when Pacmanize is off), or in a folder you choose. The GUI asks before overwriting and never overwrites the input. **Fit output under N MB** is on at 1.0 MB by default (see Size limit below).
7. Press **Pacmanize all** to process every file in the list. **Play last output** plays the last saved file, and **Open folder** shows it in your file manager.

Each cut ends with a 5 ms fade to avoid clicks. Playback uses winsound on Windows, afplay on macOS, and paplay, aplay or ffplay on Linux. Without `tkinterdnd2` the drop boxes become click-to-browse.

## Command line

```bash
# match a reference file (recommended)
python lockchime.py input.wav output.wav --ref Pacman_Intro.wav

# no reference: uses the built-in Pac-Man profile (RMS -13.8 dBFS, peak -0.3 dBFS)
python lockchime.py input.wav output.wav
```

The tool prints the levels and band balance before and after, so you can check how close the output gets to the target.

## What it does

| Stage | Purpose |
|---|---|
| Onset detection (spectral flux) | Finds note starts even in legato music where the volume barely changes |
| Staccato gate + transient boost | Each note starts over `--attack` ms (default 2), plays for `--gate` × the gap to the next note, then fades over `--release` ms down to `--gap-depth` dB (default -45, near silence), with a `--punch` dB boost in the first ~35 ms |
| Bass voice | A 25% pulse wave plays the lowest note of each segment, dropped into the 80–160 Hz range and gated the same way |
| Match EQ | A 9-band FIR filter (cut only, up to about 9 dB per band) so the band balance follows the reference |
| Loudness match | Sets RMS to the reference level, then a look-ahead peak limiter holds the reference peak (repeated until RMS is within 0.1 dB) |

## Options

| Option | Default | Meaning |
|---|---|---|
| `--ref FILE` | built-in | Reference WAV or MP3 to match |
| `--start SEC` | 0 | Cut: start time in seconds |
| `--end SEC` | file end | Cut: end time in seconds |
| `--gate` | 0.7 | Note length as a fraction of the gap to the next note. Lower = choppier |
| `--punch` | 4.0 | Transient boost at note start, in dB |
| `--attack` | 2 | Note attack time, in ms. Higher = softer note start |
| `--release` | 12 | Note release time, in ms |
| `--gap-depth` | -45 | Level of the gaps between notes, in dB. -45 = near silence, -24 = faint tail, -12 = soft tail, 0 = no gap |
| `--sensitivity` | 1.0 | Onset detection sensitivity. Higher = more notes found |
| `--min-gap` | 0.08 | Minimum seconds between detected notes. Raise it if notes get chopped too finely |
| `--bass` | 0.5 | Bass voice level (0 turns it off) |
| `--no-eq` | | Skip the match EQ |
| `--no-gate` | | Skip gating (only EQ, bass and loudness) |
| `--no-pacmanize` | | Skip all sound processing (use with `--max-size` to only shrink) |
| `--max-size MB` | off | Keep the output WAV under this many MB |

## Size limit

1 MB here means 1,000,000 bytes, so the file also fits limits that use 1 MiB (1,048,576 bytes). WAV size is fixed by duration × sample rate × channels × bit depth, so the tool picks the best-quality format that fits, trying in this order:

1. The original format, if it already fits (the file is not touched)
2. Lower sample rates: 44100 → 32000 → 22050 → 16000 → 11025 → 8000 Hz. At each rate it tries the original channels first, then mono
3. 8 kHz mono 8-bit as a last resort

Rough maximum length under 1 MB: 44.1 kHz mono 16-bit is about 11 s; 22 kHz mono is about 22 s; 8 kHz mono 16-bit is about 62 s; 8 kHz 8-bit is about 2 min. If a clip is too long even for 8-bit, the tool writes it at 8 kHz 8-bit anyway and logs a warning.

Resampling uses an anti-aliasing filter. After resampling the peak is limited again, so the level stays where it was. 8 kHz removes everything above 4 kHz; that suits chiptune (Pac-Man has only about 1% of its energy there) but dulls cymbals and speech.

```bash
# Pac-Man sound, under 1 MB
python lockchime.py in.wav out.wav --ref Pacman_Intro.wav --max-size 1
# MP3 in, keep 12.5 s to 20 s, Pac-Man sound, under 1 MB
python lockchime.py song.mp3 out.wav --start 12.5 --end 20 --max-size 1
# only shrink, no sound changes
python lockchime.py in.wav out.wav --no-pacmanize --max-size 1
```

## Tuning the staccato

| Want | Change |
|---|---|
| Choppier, more Pac-Man | Note length 0.4–0.5, Release 2–5 ms |
| Notes still punch but don't sound cut off | Gap depth -12 to -20 dB, so a soft tail of each note remains in the gap |
| Softer, less clicky note starts | Attack 5–15 ms. Above ~20 ms the punch fades away |
| Smooth / legato | Note length 0.9–1.0, or Gap depth 0, or untick Staccato gating |

Cut a few seconds, press **▶ Preview result**, adjust, and preview again.

## Tips

- Too choppy, or a single note cut in two: raise `--min-gap` (try 0.15) or lower `--sensitivity`.
- Not punchy enough: lower `--gate` to 0.5 and raise `--punch` to 6.
- The bass guesses the lowest pitch of each note. Busy or noisy sources can give odd bass notes, so use `--bass 0` there.
- Volume is matched by RMS and sample peak, not LUFS. Material with very different content can still sound slightly louder or quieter.
- Output is always 16-bit WAV with the input's sample rate and channel count.

## Using it from Python

```python
import lockchime as pm
pm.process_file("in.mp3", "out.wav", ref_path="Pacman_Intro.wav", start=2.0, end=9.5, gate=0.6, bass=0.3)

# or on arrays: returns (audio, sample_rate, bits)
sr, x = pm.read_audio("in.mp3")
y, out_sr, bits = pm.process_array(pm.cut(x, sr, 2.0, 9.5), sr, max_bytes=1_000_000)
```

The keyword options are the same as the GUI settings (see `pm.DEFAULTS`), plus `pacmanize=False` and `max_bytes=1_000_000`. Pass `log=` to redirect the report output, which is `print` by default.
