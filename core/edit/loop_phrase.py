"""Whole-phrase, loop-friendly song windows for the sound and slow-mo Shorts (owner 2026-12-02).

Owner: "keep the whole part like the chorus, and when it loops back it sounds like the song continues ... for both sound
edit and slow edit we don't cut mid chorus or part". A Short replays from its first frame, so the window should
  * start on a phrase start (the pool's section start: a chorus / hook entry on a downbeat),
  * last a whole number of 4-bar phrases (8 / 16 bars preferred: a full chorus), never ending mid-phrase,
  * end where the song would go on into something that sounds like the window's own start (a chorus that repeats), so the
    jump back to the start sounds like the song continuing.
loop_sim() measures the last point: the chroma (harmony) and loudness of the bar right AFTER the window end against the
window's first bar. 1.0 = the song really does repeat that bar there.

  sim = loop_sim(y, sr, start, end)          # y mono float, seconds
  n_bars = pick_bars(y, sr, start, bar_s, lo_s, hi_s, want_s)
"""
import numpy as np


def _chroma(y, sr, t, dur):
    import librosa
    a, b = int(max(0.0, t) * sr), int(max(0.0, t + dur) * sr)
    seg = y[a:b]
    if len(seg) < int(0.5 * sr):
        return None, 0.0
    c = librosa.feature.chroma_stft(y=seg, sr=sr, hop_length=512).mean(axis=1)
    rms = float(np.sqrt(np.mean(seg.astype(np.float64) ** 2)) + 1e-9)
    return c / (np.linalg.norm(c) + 1e-9), rms


def loop_sim(y, sr, start, end, dur=None, bar_s=2.0):
    """How much the song right after `end` sounds like the window's start: chroma cosine of one bar each, x a loudness
    match (a loop from a loud chorus end into a quiet verse start is a jump). 0..1; 0 when the song ends there."""
    dur = float(dur or bar_s)
    c0, r0 = _chroma(y, sr, start, dur)
    c1, r1 = _chroma(y, sr, end, dur)
    if c0 is None or c1 is None:
        return 0.0
    cos = float(np.clip(np.dot(c0, c1), 0.0, 1.0))
    loud = float(np.clip(1.0 - abs(20 * np.log10(r1 / r0)) / 12.0, 0.0, 1.0))
    return round(0.75 * cos + 0.25 * loud, 4)


def bar_options(bar_s, lo_s, hi_s, song_left_s=None, step=4):
    """Whole-phrase bar counts (multiples of `step`) whose length fits [lo_s, hi_s] (and the song left after the start)."""
    out = []
    for n in range(step, 65, step):
        L = n * bar_s
        if lo_s - 0.25 <= L <= hi_s + 0.3 and (song_left_s is None or L <= song_left_s - 0.5):
            out.append(n)
    return out


def pick_bars(y, sr, start, bar_s, lo_s, hi_s, want_s, song_dur=None, ok=None, log=None):
    """The bar count for a window at `start`: whole 4-bar phrases inside [lo_s, hi_s], scored on how well the loop joins
    (loop_sim, weight 1), closeness to want_s (-0.12 per bar away) and a full 8-bar chorus (+0.15). ok(n) -> bool can veto
    (e.g. a drum break inside). None when no whole phrase fits (the caller keeps its own length)."""
    left = None if song_dur is None else song_dur - start
    opts = [n for n in bar_options(bar_s, lo_s, hi_s, left) if ok is None or ok(n)]
    if not opts:
        opts = [n for n in bar_options(bar_s, lo_s, hi_s, left, step=2) if ok is None or ok(n)]
    if not opts:
        return None
    rows = []
    for n in opts:
        sim = loop_sim(y, sr, start, start + n * bar_s, bar_s=bar_s)
        sc = sim - 0.12 * abs(n * bar_s - want_s) / bar_s + (0.15 if n % 8 == 0 else 0.0)
        rows.append((sc, n, sim))
    rows.sort(reverse=True)
    if log:
        log('loop phrase: ' + ', '.join(f'{n} bars {n * bar_s:.1f} s loop {sim:.2f} -> {sc:.2f}' for sc, n, sim in rows[:4]))
    return rows[0][1]
