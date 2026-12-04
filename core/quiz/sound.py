"""
Audio for the quiz shorts, all synthesised here (no third-party music, so no
Content ID claims): timer ticks, reveal ding, whoosh, pop, outro chime and a
light 4-bar backing loop. Voice lines come from edge-tts and are mixed in
with the music ducked underneath.
"""
import asyncio
import math
import os
import re
import subprocess
import sys
import tempfile

import numpy as np

SR = 44100


def _t(dur):
    return np.arange(int(SR * dur)) / SR


def _env(n, attack=0.004, decay=None):
    t = np.arange(n) / SR
    a = np.clip(t / max(attack, 1e-4), 0, 1)
    if decay:
        a = a * np.exp(-t / decay)
    return a


def tick(high=False):
    t = _t(0.05)
    f = 2600 if high else 1900
    s = np.sin(2 * np.pi * f * t) * np.exp(-t / 0.012)
    s += 0.35 * np.random.default_rng(1).standard_normal(len(t)) * np.exp(-t / 0.004)
    return 0.55 * s


def ding():
    t = _t(0.9)
    s = np.sin(2 * np.pi * 1318.5 * t) * np.exp(-t / 0.28)
    s += 0.6 * np.sin(2 * np.pi * 1975.5 * t) * np.exp(-t / 0.18)
    s += 0.25 * np.sin(2 * np.pi * 2637 * t) * np.exp(-t / 0.10)
    return 0.45 * s * _env(len(t), 0.002)


def whoosh(dur=0.32):
    n = int(SR * dur)
    noise = np.random.default_rng(2).standard_normal(n)
    # crude band-pass sweep: moving-average lowpass of varying width
    out = np.zeros(n)
    t = np.arange(n) / n
    k = (3 + 30 * (1 - t) ** 2).astype(int)
    c = np.cumsum(np.concatenate([[0], noise]))
    for i in range(n):
        lo = max(0, i - k[i])
        out[i] = (c[i + 1] - c[lo]) / (i + 1 - lo)
    env = np.sin(np.pi * t) ** 1.5
    return 0.9 * out * env


def pop():
    t = _t(0.09)
    f = 700 * np.exp(-t / 0.03) + 180
    ph = 2 * np.pi * np.cumsum(f) / SR
    return 0.5 * np.sin(ph) * np.exp(-t / 0.03)


def chime():
    out = np.zeros(int(SR * 1.2))
    for i, f in enumerate([523.25, 659.25, 783.99, 1046.5]):
        t = _t(0.7)
        s = (np.sin(2 * np.pi * f * t) + 0.3 * np.sin(4 * np.pi * f * t)) * np.exp(-t / 0.25)
        start = int(SR * 0.09 * i)
        out[start:start + len(s)] += 0.28 * s
    return out


def _note(f, dur, kind='pluck'):
    t = _t(dur)
    if kind == 'bass':
        tri = 2 * np.abs(2 * ((f * t) % 1) - 1) - 1
        return tri * np.exp(-t / 0.35) * _env(len(t), 0.01)
    if kind == 'pad':
        s = sum(np.sin(2 * np.pi * f * m * t) / m for m in (1, 2, 3))
        return s * np.minimum(1, t / 0.08) * np.exp(-t / 0.6)
    s = np.sin(2 * np.pi * f * t) + 0.5 * np.sin(4 * np.pi * f * t) + 0.2 * np.sin(6 * np.pi * f * t)
    return s * np.exp(-t / 0.16) * _env(len(t), 0.003)


def _kick():
    t = _t(0.3)
    f = 110 * np.exp(-t / 0.05) + 45
    return np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t / 0.12)


def _hat(seed):
    t = _t(0.05)
    n = np.random.default_rng(seed).standard_normal(len(t))
    n = n - np.convolve(n, np.ones(4) / 4, mode='same')  # high-pass-ish
    return n * np.exp(-t / 0.012)


def _midi(m):
    return 440.0 * 2 ** ((m - 69) / 12)


PROGRESSIONS = [
    # (root, chord intervals) per bar; keys chosen per seed
    [(0, (0, 4, 7)), (7, (0, 4, 7)), (9, (0, 3, 7)), (5, (0, 4, 7))],   # I V vi IV
    [(9, (0, 3, 7)), (5, (0, 4, 7)), (0, (0, 4, 7)), (7, (0, 4, 7))],   # vi IV I V
    [(0, (0, 4, 7)), (9, (0, 3, 7)), (5, (0, 4, 7)), (7, (0, 4, 7))],   # I vi IV V
]


MOODS = {   # themed editions (themes.json "music"): progression, tempo, extra layer
    'summer': {'prog': [(0, (0, 4, 7)), (7, (0, 4, 7)), (9, (0, 3, 7)), (5, (0, 4, 7))], 'bpm': 122, 'arp': (0, 4, 7, 12, 7, 4, 7, 12)},
    'festival': {'prog': [(0, (0, 4, 7)), (5, (0, 4, 7)), (9, (0, 3, 7)), (7, (0, 4, 7))], 'bpm': 112, 'arp': (0, 2, 4, 7, 9, 7, 4, 2)},
    'spooky': {'prog': [(0, (0, 3, 7)), (8, (0, 4, 7)), (3, (0, 4, 7)), (10, (0, 4, 7))], 'bpm': 96, 'arp': (0, 3, 7, 3, 0, 3, 6, 3)},
    'winter': {'prog': [(0, (0, 4, 7)), (9, (0, 3, 7)), (5, (0, 4, 7)), (7, (0, 4, 7))], 'bpm': 108, 'arp': (12, 7, 4, 7, 12, 16, 12, 7)},
    'sports': {'prog': [(0, (0, 4, 7)), (10, (0, 4, 7)), (5, (0, 4, 7)), (7, (0, 4, 7))], 'bpm': 128, 'arp': None},
}


def music(duration, seed=0, bpm=112, mood=None):
    """Light upbeat loop: kick, hats, bass, plucked chords (+ a mood's progression, tempo and bright arpeggio)."""
    if mood:   # themed editions have their own procedural bed (music_beds.py); the regular bed below is unchanged
        try:
            import music_beds
            b = music_beds.bed(mood, duration, seed)
            if b is not None:
                return b
        except Exception as e:  # noqa: BLE001  (missing scipy etc.: fall back to the regular bed, never fail the render)
            print(f'theme bed unavailable ({str(e)[:60]}), using the regular bed', file=sys.stderr)
    rng = np.random.default_rng(seed)
    key = int(rng.integers(0, 7))
    prog = PROGRESSIONS[int(rng.integers(0, len(PROGRESSIONS)))]
    md = MOODS.get(mood) if mood else None
    if md:
        prog, bpm = md['prog'], md['bpm']
    beat = 60.0 / bpm
    bar = beat * 4
    n = int(SR * (duration + 1))
    out = np.zeros(n)

    def put(sig, at, gain):
        i = int(at * SR)
        if i >= n:
            return
        j = min(n, i + len(sig))
        out[i:j] += gain * sig[:j - i]

    kick = _kick()
    hats = [_hat(s) for s in range(4)]
    t = 0.0
    b = 0
    while t < duration + bar:
        root, chord = prog[b % 4]
        base = 48 + key + root
        for q in range(4):
            bt = t + q * beat
            if q in (0, 2):
                put(kick, bt, 0.55)
            put(_note(_midi(base - 12), beat * 0.9, 'bass'), bt, 0.30)
            for h in range(2):
                put(hats[(q * 2 + h) % 4], bt + h * beat / 2, 0.10 if h else 0.06)
            # plucked chord on the off-beat
            for k, iv in enumerate(chord):
                put(_note(_midi(base + 12 + iv), beat * 0.8), bt + beat / 2 + 0.008 * k, 0.07)
            if md and md.get('arp'):   # mood layer: a bright eighth-note arpeggio, an octave up
                for h in range(2):
                    put(_note(_midi(base + 24 + md['arp'][(q * 2 + h) % 8]), beat * 0.45), bt + h * beat / 2, 0.045)
        put(_note(_midi(base + 12), bar, 'pad'), t, 0.05)
        t += bar
        b += 1
    return out[:int(SR * duration)]


def decode_audio(path):
    """Any audio file -> mono float32 at SR via ffmpeg."""
    r = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-ac', '1', '-ar', str(SR), '-f', 's16le', '-'],
                       capture_output=True, check=True)
    return np.frombuffer(r.stdout, dtype=np.int16).astype(np.float64) / 32768.0


DEFAULT_VOICES = ['en-US-AndrewNeural', 'en-US-GuyNeural', 'en-US-ChristopherNeural']
KOKORO_URL = 'https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/'
_kokoro = None


def _kokoro_model():
    """Kokoro-82M (Apache-2.0) via kokoro-onnx; model files are downloaded once to KOKORO_DIR."""
    global _kokoro
    if _kokoro is None:
        from kokoro_onnx import Kokoro
        import urllib.request
        d = os.environ.get('KOKORO_DIR') or os.path.join(os.path.expanduser('~'), '.cache', 'kokoro')
        os.makedirs(d, exist_ok=True)
        for f in ('kokoro-v1.0.onnx', 'voices-v1.0.bin'):
            p = os.path.join(d, f)
            if not os.path.exists(p) or os.path.getsize(p) < 1_000_000:
                urllib.request.urlretrieve(KOKORO_URL + f, p)
        _kokoro = Kokoro(os.path.join(d, 'kokoro-v1.0.onnx'), os.path.join(d, 'voices-v1.0.bin'))
    return _kokoro


def kokoro_lines(lines, voice=None, speed=None, pitch=None):
    """Natural-sounding narration with Kokoro. KOKORO_PITCH (semitones) deepens the voice."""
    k = _kokoro_model()
    voice = voice or os.environ.get('KOKORO_VOICE', 'am_onyx')
    speed = float(speed or os.environ.get('KOKORO_SPEED', '1.0'))
    semis = float(pitch if pitch is not None else os.environ.get('KOKORO_PITCH', '0'))
    lang = 'en-gb' if voice.startswith('b') else 'en-us'   # English phonemes only (owner 12-04)
    out = []
    for text in lines:
        try:
            a, sr = k.create(text, voice=voice, speed=speed, lang=lang)
            a = np.asarray(a, dtype=np.float64)
            f = 2 ** (semis / 12.0)
            # resample to SR and apply the pitch shift in one go, then restore the tempo
            n_out = int(len(a) * SR / sr / f)
            a = np.interp(np.linspace(0, len(a) - 1, n_out), np.arange(len(a)), a)
            if abs(f - 1) > 1e-3:
                a = _stretch(a, f)
            nz = np.where(np.abs(a) > 0.01)[0]
            out.append(a[max(0, nz[0] - 400):nz[-1] + 1600] if len(nz) else a)
        except Exception:
            out.append(None)
    return out


_chatterbox = None
VOICE_REF = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets', 'voice', 'narrator-ref.wav')


def chatterbox_lines(lines):
    """
    Most natural narration: Chatterbox (Resemble AI, MIT) on CPU, voiced after
    assets/voice/narrator-ref.wav (a synthetic Kokoro voice, not a real person).
    CHATTERBOX_EXAGGERATION / CHATTERBOX_CFG tune the delivery: 0.3 / 0.6 is calm and cool;
    0.7 / 0.3 ("hype") sounds menacing and garbles short lines.
    """
    global _chatterbox
    import torch
    from chatterbox.tts import ChatterboxTTS
    torch.set_num_threads(max(1, os.cpu_count() or 1))
    if _chatterbox is None:
        _chatterbox = ChatterboxTTS.from_pretrained(device='cpu')
    ref = os.environ.get('CHATTERBOX_REF') or VOICE_REF
    exag = float(os.environ.get('CHATTERBOX_EXAGGERATION', '0.3'))
    cfg = float(os.environ.get('CHATTERBOX_CFG', '0.6'))
    out = []
    for text in lines:
        if not text:
            out.append(None)
            continue
        got = None
        best = None
        for attempt in range(1 + int(os.environ.get('CHATTERBOX_RETRIES', '2'))):
            try:
                with torch.inference_mode():
                    wav = _chatterbox.generate(text, audio_prompt_path=ref, exaggeration=exag, cfg_weight=cfg)
                a = wav.squeeze().cpu().numpy().astype(np.float64)
                sr = _chatterbox.sr
                a = np.interp(np.linspace(0, len(a) - 1, int(len(a) * SR / sr)), np.arange(len(a)), a)
                nz = np.where(np.abs(a) > 0.01)[0]
                a = a[max(0, nz[0] - 400):nz[-1] + 1600] if len(nz) else a
            except Exception as e:
                print(f'chatterbox line failed: {str(e)[:80]}', file=sys.stderr)
                continue
            why = speech_problem(a, text)
            if not why:
                # owner 2026-12-02 (aEFCIVT9rQw: "the voice is laggy and scary, very robotic ... it might be passing"): the intro
                # "Guess these festive anime silhouettes" was heard as "Guests these festive anime solo wets" (3/5 words = the
                # old 60 % bar) and posted. A take is now graded (words heard x Whisper's confidence); a clean take is kept at
                # once, otherwise the best take of all attempts must still reach QUIZ_TTS_GOOD, else Kokoro voices the line.
                q = _quality(a, text)
                if q is None or q >= float(os.environ.get('QUIZ_TTS_ACCEPT', '0.85')):
                    got = a
                    break
                if best is None or q > best[0]:
                    best = (q, a)
                print(f'chatterbox take {attempt + 1} of {text!r}: quality {q:.2f}, trying again', file=sys.stderr)
                continue
            print(f'chatterbox take {attempt + 1} of {text!r} rejected: {why}', file=sys.stderr)
        if got is None and best is not None and best[0] >= float(os.environ.get('QUIZ_TTS_GOOD', '0.7')):
            got = best[1]
        elif got is None and best is not None:
            print(f'chatterbox: best take of {text!r} only {best[0]:.2f}: Kokoro voices it', file=sys.stderr)
        # owner 2026-11-25 ("the 2nd one sometimes doesn't read out correctly, it gets interrupted"): Chatterbox garbles / cuts
        # short lines ("Nepal!", "TT!") and nothing checked its output, so a round could go near-silent. A line that fails every
        # take is left None and tts_lines voices it with Kokoro instead.
        out.append(got)
    return out


def _heard(a, text):
    """Word overlap between `text` and what Whisper (tiny, CPU; core/quiz/media.py) hears in the line: 1.0 = every word heard,
    None = no checker installed. Catches garbled / glitched takes whose length looks fine."""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import media as _M
        with _M._whisper_lock:
            m = _M._whisper_model()
    except Exception:  # noqa: BLE001
        return None
    x = np.asarray(a, dtype=np.float32)
    x16 = np.interp(np.linspace(0, len(x) - 1, int(len(x) * 16000 / SR)), np.arange(len(x)), x).astype(np.float32)
    with _M._whisper_lock:
        segs, _ = m.transcribe(x16, language='en', beam_size=1, condition_on_previous_text=False, without_timestamps=True,
                               vad_filter=False)
        got = ' '.join(s_.text for s_ in segs)
    want = [w for w in re.findall(r"[a-z0-9']+", str(text).lower()) if len(w) > 1]
    have = set(re.findall(r"[a-z0-9']+", got.lower()))
    if not want:
        return None
    return sum(1 for w in want if w in have) / len(want)


def _quality(a, text):
    """0..1 grade of a synthesised line: the share of its words Whisper hears x Whisper's mean word confidence (a garbled /
    robotic take is misheard or heard with low confidence). None = no checker, or a line too short to grade."""
    # names (capitalised words after the first: "Frieren", "Uchiha") are left out: Whisper mishears them on clean takes too
    toks = re.findall(r"[A-Za-z0-9']+", str(text))
    want = [w.lower() for i, w in enumerate(toks) if len(w) > 1 and (i == 0 or not w[0].isupper())]
    if len(want) < 2:
        return None
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import media as _M
        with _M._whisper_lock:
            m = _M._whisper_model()
    except Exception:  # noqa: BLE001
        return None
    x = np.asarray(a, dtype=np.float32)
    x16 = np.interp(np.linspace(0, len(x) - 1, int(len(x) * 16000 / SR)), np.arange(len(x)), x).astype(np.float32)
    with _M._whisper_lock:
        segs, _ = m.transcribe(x16, language='en', beam_size=1, condition_on_previous_text=False, word_timestamps=True,
                               vad_filter=False)
        words = [w for s_ in segs for w in (s_.words or [])]
    have = {re.sub(r"[^a-z0-9']", '', w.word.lower()) for w in words}
    heard = sum(1 for w in want if w in have) / len(want)
    conf = float(np.mean([w.probability for w in words])) if words else 0.0
    # pacing (owner 2026-12-02 "laggy ... pacing"): a word dragged far past its letters, or a long pause inside the line
    pace = 1.0
    for i, w in enumerate(words):
        n = max(1, len(re.sub(r"[^A-Za-z0-9]", '', w.word)))
        if (w.end - w.start) > 0.3 + 0.12 * n:
            pace -= 0.25
        if i and (w.start - words[i - 1].end) > float(os.environ.get('QUIZ_TTS_MAX_PAUSE', '0.45')):
            pace -= 0.25
    pace = max(0.0, pace)
    return round(heard * (0.5 + 0.5 * conf) * pace, 3)


def speech_problem(a, text):
    """Why a synthesised line is not usable (None = fine): the active speech must last about as long as the words need, neither
    cut off (Chatterbox stops early on short lines) nor dragged out / babbling, no static under the words, and (when Whisper is
    installed) the words must be heard. Owner 2026-11-28 (wFJ2vtC9ie0): "the voice is very static and slow and glitchy like
    the intro" - the old bound let ~6 letters/s through and nothing checked noise or the words."""
    if a is None or not len(a):
        return 'empty'
    letters = len(re.sub(r'[^A-Za-z0-9]', '', str(text)))
    k = int(0.02 * SR)
    env = np.sqrt(np.convolve(a ** 2, np.ones(k) / k, mode='same'))
    peak = float(env.max()) if len(env) else 0.0
    if peak < 0.02:
        return f'near-silent (peak {peak:.3f})'
    active = float((env > 0.12 * peak).sum()) / SR
    lo = max(0.30, 0.045 * letters)          # ~22 letters a second is already fast speech
    hi = 0.8 + float(os.environ.get('QUIZ_TTS_SLOW_S_PER_LETTER', '0.095')) * letters   # slower than ~10.5 letters/s = dragged out
    if active < lo:
        return f'cut short ({active:.2f} s of speech for {letters} letters, need >= {lo:.2f} s)'
    if active > hi:
        return f'too slow / runs on ({active:.2f} s for {letters} letters, max {hi:.2f} s)'
    floor = float(np.percentile(env, 15)) / peak
    if floor > float(os.environ.get('QUIZ_TTS_NOISE_FLOOR', '0.07')):
        return f'static / noise under the words (floor {floor:.2f} of peak)'
    if letters >= 6 and os.environ.get('QUIZ_TTS_WORD_CHECK', '1') != '0':
        h = _heard(a, text)
        if h is not None and h < float(os.environ.get('QUIZ_TTS_MIN_HEARD', '0.75')):
            return f'words not heard ({h:.0%} of the words)'
    return None


def _stretch(a, rate):
    """Overlap-add time stretch (keeps pitch): rate > 1 lengthens."""
    win = int(0.04 * SR)
    hop_out = win // 2
    hop_in = hop_out / rate
    w = np.hanning(win)
    n = int((len(a) - win) / hop_in)
    out = np.zeros(n * hop_out + win)
    norm = np.zeros_like(out)
    for i in range(max(0, n)):
        s = int(i * hop_in)
        out[i * hop_out:i * hop_out + win] += a[s:s + win] * w
        norm[i * hop_out:i * hop_out + win] += w
    return out / np.maximum(norm, 1e-3)


LAST_ENGINE = None  # which engine voiced the last tts_lines() call (logged by the renderers)


def english_only(text):
    """owner 12-04 'make sure it is all english': the narrator speaks English only. Non-Latin script (Hangul, kana, CJK)
    is romanised (unidecode, e.g. Korean names -> Latin) or dropped; accents are kept (Kokoro reads them in English)."""
    import unicodedata
    if all(ord(c) < 0x250 or not unicodedata.category(c).startswith('L') for c in text):
        return text
    try:
        from unidecode import unidecode
        # Hangul romanises well (Korean names); kanji / kana would come out as Chinese pinyin, so those are dropped
        out = ''.join(c if ord(c) < 0x250 else unidecode(c) if 0xAC00 <= ord(c) <= 0xD7A3 or 0x1100 <= ord(c) <= 0x11FF
                      else ' ' if unicodedata.category(c).startswith('L') else c for c in text)
    except Exception:
        out = ''.join(c for c in text if ord(c) < 0x250 or not unicodedata.category(c).startswith('L'))
    out = re.sub(r'\s+([!?.,])', lambda m: m.group(1), re.sub(r'\s+', ' ', out)).strip()
    if not re.search(r'[A-Za-z]{2}', out):
        out = ''
    print(f'english_only: {text!r} -> {out!r}', file=sys.stderr)
    return out or None


def tts_lines(lines, voices=None, rate='+8%', workdir=None):
    """Synthesise each line: TTS_ENGINE=chatterbox | kokoro | edge (default), falling back in that order."""
    global LAST_ENGINE
    if os.environ.get('POP_PRONOUNCE') == '1':   # phonetic respelling of names for the narrator only (pronounce.py); screen text is untouched
        import pronounce
        lines = [pronounce.respell(l) if isinstance(l, str) else l for l in lines]
    lines = [english_only(l) if isinstance(l, str) else l for l in lines]
    engine = os.environ.get('TTS_ENGINE', 'edge').lower()
    if engine == 'chatterbox':
        try:
            got = chatterbox_lines(lines)
            LAST_ENGINE = 'chatterbox'
            if all(g is not None for g in got):
                return got
            # patch the lines Chatterbox missed with Kokoro so the voice stays close
            try:
                fill = kokoro_lines([l for l, g in zip(lines, got) if g is None])
                LAST_ENGINE = 'chatterbox+kokoro'
                it = iter(fill)
                return [g if g is not None else next(it) for g in got]
            except Exception:
                if any(g is not None for g in got):
                    return got
        except Exception as e:
            print(f'chatterbox unavailable ({str(e)[:80]}), trying kokoro', file=sys.stderr)
        engine = 'kokoro'
    if engine == 'kokoro':
        try:
            got = kokoro_lines(lines)
            LAST_ENGINE = 'kokoro'
            if any(g is not None for g in got):
                return got
        except Exception as e:
            print(f'kokoro unavailable ({str(e)[:80]}), using edge-tts', file=sys.stderr)
    voices = [v for v in (voices or []) if v] + DEFAULT_VOICES
    LAST_ENGINE = 'edge'
    try:
        import edge_tts
    except Exception:
        return [None] * len(lines)
    workdir = workdir or tempfile.mkdtemp(prefix='quiz-tts-')

    async def one(i, text):
        p = os.path.join(workdir, f'line{i}.mp3')
        for attempt in range(4):
            voice = voices[min(attempt // 2, len(voices) - 1)]
            try:
                await edge_tts.Communicate(text, voice, rate=rate).save(p)
                if os.path.getsize(p) > 1000:
                    return p
            except Exception:
                await asyncio.sleep(1.5 * (attempt + 1))
        return None

    async def run():
        return await asyncio.gather(*[one(i, t) for i, t in enumerate(lines)])

    if sys.platform == 'win32':  # avoids "Event loop is closed" noise from the proactor loop
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        paths = asyncio.run(run())
    except Exception:
        return [None] * len(lines)
    out = []
    for p in paths:
        try:
            a = decode_audio(p) if p else None
            if a is not None:
                # trim leading/trailing silence edge-tts adds
                nz = np.where(np.abs(a) > 0.01)[0]
                a = a[max(0, nz[0] - 400):nz[-1] + 1600] if len(nz) else a
            out.append(a)
        except Exception:
            out.append(None)
    return out


def _k_weight_gain(n, sr=SR):
    """|H(f)| of the ITU-R BS.1770 K-weighting (high shelf + high pass) at the rfft bins of an n-sample signal."""
    f = np.fft.rfftfreq(n, 1 / sr)
    z = np.exp(-2j * np.pi * f / sr)

    def biquad(b, a):
        return np.abs((b[0] + b[1] * z + b[2] * z ** 2) / (a[0] + a[1] * z + a[2] * z ** 2))
    # stage 1: high shelf (+4 dB above ~1.7 kHz)
    A, w0, q = 10 ** (3.999843853973347 / 40), 2 * np.pi * 1681.974450955533 / sr, 0.7071752369554196
    al, c = np.sin(w0) / (2 * q), np.cos(w0)
    shelf = biquad((A * ((A + 1) + (A - 1) * c + 2 * np.sqrt(A) * al), -2 * A * ((A - 1) + (A + 1) * c),
                    A * ((A + 1) + (A - 1) * c - 2 * np.sqrt(A) * al)),
                   ((A + 1) - (A - 1) * c + 2 * np.sqrt(A) * al, 2 * ((A - 1) - (A + 1) * c), (A + 1) - (A - 1) * c - 2 * np.sqrt(A) * al))
    # stage 2: high pass at ~38 Hz
    w0, q = 2 * np.pi * 38.13547087602444 / sr, 0.5003270373238773
    al, c = np.sin(w0) / (2 * q), np.cos(w0)
    hp = biquad(((1 + c) / 2, -(1 + c), (1 + c) / 2), (1 + al, -2 * c, 1 - al))
    return shelf * hp


def lufs(x, sr=SR):
    """Integrated loudness of a mono signal (BS.1770: K-weighting, 400 ms blocks, -70 LUFS and -10 LU gates)."""
    x = np.asarray(x, dtype=np.float64)
    if len(x) < int(0.4 * sr):
        return -70.0
    y = np.fft.irfft(np.fft.rfft(x) * _k_weight_gain(len(x), sr), n=len(x))  # zero-phase: loudness only needs power
    blk, hop = int(0.4 * sr), int(0.1 * sr)
    c = np.concatenate([[0.0], np.cumsum(y ** 2)])
    ms = (c[blk::hop][:(len(y) - blk) // hop + 1] - c[:-blk:hop][:(len(y) - blk) // hop + 1]) / blk
    ld = -0.691 + 10 * np.log10(np.maximum(ms, 1e-12))
    ms = ms[ld > -70]
    if not len(ms):
        return -70.0
    rel = -0.691 + 10 * np.log10(ms.mean()) - 10
    ms = ms[-0.691 + 10 * np.log10(ms) > rel]
    return float(-0.691 + 10 * np.log10(ms.mean()))


def _soft_limit(x, peak, knee=0.6):
    """Leaves everything under knee * peak alone and bends the rest smoothly towards `peak`."""
    t = peak * knee
    a = np.abs(x)
    over = a > t
    y = x.copy()
    y[over] = np.sign(x[over]) * (t + (peak - t) * np.tanh((a[over] - t) / (peak - t)))
    return y


def _true_peak_gain(y, ceiling, over=4):
    """Per-sample gain that keeps the 4x-oversampled (inter-sample) peaks under `ceiling`: bright
    transients (ticks, hats) overshoot their sample peaks, and AAC adds a little more."""
    n = len(y)
    up = np.fft.irfft(np.fft.rfft(y), n=n * over) * over
    env = np.abs(up).reshape(n, over).max(axis=1)
    g = np.minimum(1.0, ceiling / np.maximum(env, 1e-9))
    w = int(0.004 * SR)  # 4 ms: hold the lowest gain around each peak, then smooth the edges
    pad = np.pad(g, (w, w), mode='edge')
    held = np.min(np.lib.stride_tricks.sliding_window_view(pad, 2 * w + 1), axis=1)
    c = np.concatenate([[0.0], np.cumsum(np.pad(held, (w, w), mode='edge'))])
    return (c[2 * w + 1:] - c[:-(2 * w + 1)]) / (2 * w + 1)


def true_peak_db(y, over=4):
    up = np.fft.irfft(np.fft.rfft(y), n=len(y) * over) * over
    return 20 * np.log10(np.abs(up).max() or 1e-9)


def measure_file(path):
    """(integrated LUFS, true peak dBTP) of an encoded file, as ffmpeg's EBU R128 meter reports them."""
    import re
    r = subprocess.run(['ffmpeg', '-hide_banner', '-nostats', '-i', path, '-af', 'ebur128=peak=true', '-f', 'null', '-'],
                       capture_output=True, text=True)
    s = (r.stderr or '')[(r.stderr or '').rfind('Summary:'):]
    i, tp = re.search(r'I:\s+(-?[\d.]+) LUFS', s), re.search(r'Peak:\s+(-?[\d.]+) dBFS', s)
    return (float(i.group(1)) if i else None), (float(tp.group(1)) if tp else None)


def master(out, target=-14.0, peak=0.84, tp_ceiling=-3.0):
    """Loudness to `target` LUFS through a soft limiter, with the true (inter-sample) peak held under
    `tp_ceiling` dBTP, which leaves room for AAC so the upload stays under -1 dBTP."""
    ceil = 10 ** (tp_ceiling / 20)
    g = 10 ** ((target - lufs(out)) / 20)
    y = out
    for _ in range(5):
        y = _soft_limit(out * g, peak)
        y = y * _true_peak_gain(y, ceil)
        now = lufs(y)
        if abs(now - target) < 0.15:
            break
        g *= 10 ** ((target - now) / 20)
    return y


def span_gain(n, spans, attack=0.08, release=0.3):
    """Gain curve over n samples: 1 outside the spans, `g` inside each (start_sec, end_sec, g), reached
    `attack` seconds before the start and released over `release` seconds after the end."""
    env = np.ones(n)
    for s, e, g in spans:
        i0, i1 = max(0, int((s - attack) * SR)), min(n, int((e + release) * SR))
        if i1 <= i0:
            continue
        x = np.arange(i0, i1) / SR
        env[i0:i1] = np.minimum(env[i0:i1], np.interp(x, [s - attack, s, e, e + release], [1.0, g, g, 1.0]))
    return env


MUSIC_TRIM_DB = float(os.environ.get('POP_MUSIC_TRIM_DB', '-3'))   # owner 2026-10-11: music 3 dB lower, the voice level unchanged


def mix(duration, events, voice, music_track=None, music_gain=0.55, target_lufs=None, clip_track=None, clip_env=None, music_env=None, music_trim_db=MUSIC_TRIM_DB):
    """
    events: [(time_sec, samples, gain)] sound effects
    voice:  [(time_sec, samples)] speech; music ducks under it
    clip_track: full-length array of media audio (songs, openings, character voices), on the same
                scale as the raw voice lines; clip_env / music_env: gain curves (span_gain) for it and
                for the music, e.g. the clip pulled down hard while the narrator talks over a reveal
    target_lufs: master to this loudness (EBU R128) instead of the older RMS heuristic
    """
    n = int(SR * duration)
    fx = np.zeros(n)
    vo = np.zeros(n)
    for at, sig, gain in events:
        i = int(at * SR)
        if sig is None or i >= n:
            continue
        j = min(n, i + len(sig))
        fx[i:j] += gain * sig[:j - i]
    for at, sig in voice:
        i = int(at * SR)
        if sig is None or i >= n:
            continue
        j = min(n, i + len(sig))
        vo[i:j] += sig[:j - i]
    # voice level: peak-normalise speech to a consistent loudness (the clips keep their level relative to it)
    g_v = 0.9 / np.abs(vo).max() if np.abs(vo).max() > 0 else 1.0
    vo *= g_v
    out = fx + vo
    if clip_track is not None:
        c = np.zeros(n)
        c[:min(n, len(clip_track))] = clip_track[:n]
        out += g_v * c * (clip_env[:n] if clip_env is not None else 1.0)
    if music_track is not None:
        m = np.zeros(n)
        m[:min(n, len(music_track))] = music_track[:n]
        # sidechain-style duck: smooth envelope of the voice
        env = np.abs(vo)
        win = int(SR * 0.12)
        env = np.convolve(env, np.ones(win) / win, mode='same')
        duck = 1 - 0.6 * np.clip(env / 0.08, 0, 1)
        fade = np.ones(n)
        f = int(SR * 0.6)
        fade[-f:] = np.linspace(1, 0.2, f)
        mus = music_gain * m * duck * fade * (music_env[:n] if music_env is not None else 1.0)
        out_full = out + mus
        out = out + mus * 10 ** (music_trim_db / 20.0)
    else:
        out_full = None
    if target_lufs is not None:
        if out_full is not None and music_trim_db:
            # master the mix as before (same gain for the voice), then apply that gain to the quieter-music mix:
            # the voice stays exactly where it was, only the music drops
            y = master(out_full, target_lufs)
            g = float(np.dot(y, out_full) / max(1e-12, np.dot(out_full, out_full)))
            res = g * out
            pk = float(np.abs(res).max())
            return res * (0.89 / pk) if pk > 0.89 else res
        return master(out, target_lufs)
    # gentle limiter + loudness target (about -14 LUFS for dense speech+music)
    rms = math.sqrt(float(np.mean(out ** 2))) or 1.0
    out *= 0.2 / rms
    out = np.tanh(out * 1.1) / math.tanh(1.1)
    peak = np.abs(out).max() or 1.0
    if peak > 0.89:  # keeps true peak under -1 dBTP after AAC encoding
        out *= 0.89 / peak
    return out


def write_wav(path, samples):
    import wave
    data = (np.clip(samples, -1, 1) * 32767).astype(np.int16)
    with wave.open(path, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(data.tobytes())
