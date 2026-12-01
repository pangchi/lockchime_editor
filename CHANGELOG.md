# Changelog

## [1.5.0] - 2026-12-01
### Changed
- Renamed the tool from **pacmanize** to **LockChime Editor**. The window title and dialog titles now read "LockChime Editor".
- `pacmanize.py` → `lockchime.py` (engine and CLI), `pacmanize_gui.py` → `lockchime_editor.py` (GUI). Python users: `import lockchime`.
- The audio effect keeps the name **Pacmanize**: the "Pacmanize" tick box, the "Pacmanize all" button, `--no-pacmanize`, and the `_pacman.wav` output suffix are unchanged.
- Processing is unchanged; output is byte-identical to 1.4.0.

Entries below refer to the old file names.

## [1.4.0] - 2026-12-01
### Added
- **Attack** setting (`--attack`, GUI slider, 0.5–50 ms, default 2): how fast each note starts.
- **Gap depth** setting (`--gap-depth`, GUI slider, -60 to 0 dB, default -45): how quiet the gaps between notes get. Higher values leave a soft tail instead of silence.
- A "Tuning the staccato" section in the README.

### Changed
- With the new settings at their defaults, output is byte-identical to 1.3.0.

## [1.3.0] - 2026-11-29
### Added
- MP3 input, for both the files to process and the reference. Decoded with `miniaudio`, or the `ffmpeg` CLI if `miniaudio` isn't installed. Output stays WAV.
- Cutting: `--start` / `--end` on the CLI. In the GUI, a cut section with a waveform you can click or drag, Start/End sliders, ±50 ms nudge buttons, Reset cut, and an estimate of output format and size. Each file keeps its own cut. Cuts end with a 5 ms anti-click fade.
- Preview in the GUI: Play cut, Play first 3 s, Play last 3 s, Preview result (runs current settings on the cut without saving), and Stop, with a playhead on the waveform.
- `read_audio()`, `cut()` and `process_array()` in the engine for use from Python.
- `requirements.txt`.

### Changed
- The GUI now uses a two-column layout. The batch button reads "Pacmanize all" / "Convert all".
- The GUI refuses to write over an input file.
- With no cut and no size limit, output is byte-identical to 1.2.0.

## [1.2.0] - 2026-11-29
### Added
- Size limit: `--max-size MB` (CLI) and "Fit output under N MB" (GUI, on at 1.0 MB by default). Picks the best format that fits, lowering sample rate first, then switching to mono, with 8 kHz 8-bit as the last resort. Resampling is anti-aliased and the peak is limited again afterwards.
- Pacmanize on/off: `--no-pacmanize` (CLI) and a "Pacmanize" tick box (GUI). When it's off, the GUI greys out the reference and settings, the button reads "Convert", and outputs are named `_small.wav`.
- 8-bit WAV output with dither. The log now shows the input format and the output file size.

### Changed
- Default output with no size limit is byte-identical to 1.1.0.

## [1.1.0] - 2026-11-29
### Added
- `pacmanize_gui.py`: Tkinter GUI with drag-and-drop for inputs and reference (via `tkinterdnd2`, falls back to click-to-browse), batch processing, sliders for all settings, choice of output folder, overwrite prompt, progress bar, log, and Play / Open folder buttons. Processing runs in a background thread so the window stays responsive.
- `process_file()` and `DEFAULTS` in `pacmanize.py` for use from other Python code.

### Changed
- The CLI now calls `process_file()`. Output is byte-identical to 1.0.0.

## [1.0.0] - 2026-11-29
### Added
- First version: spectral-flux onset detection, staccato gate with transient boost, pulse-wave bass voice, 9-band match EQ, RMS loudness match with look-ahead peak limiter.
- `--ref` to match any reference WAV, and a built-in Pac-Man intro profile as the default.
- Before/after level and band-balance report.
