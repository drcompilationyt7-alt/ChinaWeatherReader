"""
Full-screen ranking entries (owner 2026-12-25: "make the edit rank more immersive, the kpop one does full screen ... without
losing any info"). 1080x1920 instead of the 1080x1440 list card with a 608 px clip band (ranking_compilation.render_entry).

Per shot of the section: where the subject is (matte.py anime segmentation), then the narrowest window that still holds it:
one character = the 9:16 crop, a pair = a wider crop, a picture that needs its full width stays whole. Words burned into the
edit (lyrics, the editor's own name: OCR) are never cut off: the window opens until they fit. A window wider than 9:16 sits on
a soft, blurred extension of the same shot, so the screen is always filled. The list stays small in the top-left corner, the
entry that plays is yellow and is announced big for BIG_S seconds.

    render_entry(src, win, title, names, shown, cur, out, fade_in) -> stats for the result file
    next_look(ledger)                                              -> 'full' / 'classic' (RANKING_LOOK = ab | full | classic)

CPU only: ~1 min of analysis + ~1 min of rendering per section on a 4-core runner.
"""
import os
import subprocess
import sys
import time

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

W, H, FPS = 1080, 1920, 30
AN_W = 640                            # analysis width
WIDTHS = ((0.0, 0.60), (0.42, 0.62), (0.56, 0.55), (0.70, 0.0))   # (window width, share of the subject it must hold); 0 = 9:16
TEXT_MIN_W = 0.50                     # a shot with burned-in words: at least this wide, so a low line stays above the Shorts UI
TEXT_WHOLE = 0.80                     # words that need more than this: the whole picture
TEXT_MIN_H = 0.028                    # smaller 'text' is scenery / OCR noise
BIG_S = 2.6
BIG_Y, BIG_Y_ALT, BIG_LOW = 1300, 590, 1430     # the big '#4 NAME': see _big_spot
YELLOW, WHITE = (255, 214, 64, 255), (255, 255, 255, 255)


def next_look(led):
    """Every second ranking is full screen (A/B: compare the views per look); the ledger holds the looks already posted."""
    m = (os.environ.get('RANKING_LOOK') or 'ab').strip().lower()
    if m in ('full', 'classic'):
        return m
    last = (led.get('ranking_looks') or ['classic'])[-1]
    return 'classic' if last == 'full' else 'full'


# ------------------------------------------------------------------ frames

def _size(src):
    r = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                        'stream=width,height,sample_aspect_ratio:stream_side_data=rotation', '-of', 'json', src],
                       capture_output=True, text=True, timeout=60)
    import json
    st = json.loads(r.stdout)['streams'][0]
    w, h = int(st['width']), int(st['height'])
    sar = str(st.get('sample_aspect_ratio') or '1:1').split(':')
    if len(sar) == 2 and sar[0].isdigit() and sar[1].isdigit() and int(sar[0]) and int(sar[1]):
        w = int(round(w * int(sar[0]) / int(sar[1])))
    if any(abs(int(float(d.get('rotation') or 0))) in (90, 270) for d in st.get('side_data_list') or []):
        w, h = h, w
    return w, h


def _frames(src, s, dur, w, h, threads):
    """BGR frames at FPS; the analysis and the render use the same filter, so frame k is the same picture in both."""
    p = subprocess.Popen(['ffmpeg', '-v', 'error', '-threads', str(threads), '-ss', f'{s:.3f}', '-t', f'{dur:.3f}', '-i', src,
                          '-map', '0:v:0', '-vf', f'fps={FPS},scale={w}:{h}:flags=bicubic,setsar=1', '-f', 'rawvideo',
                          '-pix_fmt', 'bgr24', '-'], stdout=subprocess.PIPE)
    n = w * h * 3
    try:
        while True:
            b = p.stdout.read(n)
            if len(b) < n:
                break
            yield np.frombuffer(b, np.uint8).reshape(h, w, 3)
    finally:
        p.stdout.close()
        p.kill()
        p.wait()


def _cuts(F):
    """Shot starts. A flash is not a cut: the picture after it is the picture before it."""
    g = [cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (96, 54), interpolation=cv2.INTER_AREA).astype(np.float32) for f in F]
    n = len(g)
    df = np.array([0.0] + [float(np.abs(g[i] - g[i - 1]).mean()) for i in range(1, n)])
    out = [0]
    for i in range(1, n):
        med = float(np.median(df[max(0, i - 9):i + 10]))
        if not (df[i] > 14 and df[i] > 3.2 * med + 4) or i - out[-1] < 5 or n - i < 5:
            continue
        a, b = g[max(0, i - 6):i], g[i:i + 7]
        if min(float(np.abs(x - y).mean()) for x in a for y in b) < 7:
            continue
        out.append(i)
    return out + [n]


# ------------------------------------------------------------------ where to look

def _subject(img):
    """(108, 192) weight map of the subject; without a clear subject: the busy part of the picture."""
    import matte
    m = matte.segment(img, 'anime', 640, 0)
    if m is not None:
        m = cv2.resize(m, (192, 108), interpolation=cv2.INTER_AREA)
        return np.where(m > 0.4, m, 0.0), True
    e = np.abs(cv2.Laplacian(cv2.GaussianBlur(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (0, 0), 1.5), cv2.CV_32F))
    e = cv2.resize(e, (192, 108), interpolation=cv2.INTER_AREA)
    return e * (0.6 + 0.4 * np.hanning(194)[1:-1])[None], False


def _best(col, w):
    """centre + share of the best window of width w (0..1) over a column profile"""
    n = min(192, max(1, int(round(w * 192))))
    c = np.r_[0, np.cumsum(col)]
    s = c[n:] - c[:-n]
    if s.max() <= 1e-6:
        return 0.5, 1.0
    j = np.where(s >= s.max() * 0.985)[0]
    return (j[len(j) // 2] + n / 2) / 192, float(s.max() / col.sum())


def _words(img):
    """boxes (x0, y0, x1, y1 in 0..1) of words burned into the picture"""
    import ranking_compilation as RC
    return [b for t, b in RC.ocr(np.ascontiguousarray(img)) if b[3] - b[1] >= TEXT_MIN_H and sum(ch.isalnum() for ch in t) >= 3]


def _bars(F):
    """(y0, y1) of the picture without letterbox bars, in 0..1"""
    m = np.max([f.max(2).mean(1) for f in F], 0)
    r = np.where(m > 14)[0]
    h = len(m)
    if len(r) < 0.5 * h:
        return 0.0, 1.0
    a, b = r[0] / h, (r[-1] + 1) / h
    pad = 0.006
    return (a + pad if a > 0.015 else 0.0), (b - pad if b < 0.985 else 1.0)


def _shot_bars(F, y0, y1):
    """Bars that only this shot has (an edit that changes its format): even at top and bottom, black, with a hard edge."""
    m = np.max([f.max(2).mean(1) for f in F], 0)
    h = len(m)
    r = np.where(m > 18)[0]
    if len(r) < 0.55 * h:
        return y0, y1
    a, b = r[0], h - 1 - r[-1]
    if min(a, b) < 0.03 * h or abs(a - b) > 0.025 * h or min(m[min(h - 1, a + 3)], m[max(0, h - b - 4)]) < 30:
        return y0, y1
    return max(y0, a / h + 0.008), min(y1, 1 - b / h - 0.008)


def plan(F, aspect, budget_s=240.0):
    """[{a, b, w, ks, cx, y0, y1, words}] per shot; aspect = w / h of the source."""
    t0 = time.time()
    cuts = _cuts(F)
    # bars of the whole section: a dark shot has no bars of its own
    Y0, Y1 = _bars([F[k] for k in np.linspace(0, len(F) - 1, min(40, len(F))).astype(int)])
    shots, last = [], None
    for a, b in zip(cuts[:-1], cuts[1:]):
        rich = time.time() - t0 < budget_s                 # over budget: one look per shot, no OCR
        nk = int(np.clip((b - a) // 16 + 1, 2, 6)) if rich else 1
        ks = np.unique(np.linspace(a + 1, max(a + 1, b - 2), nk).astype(int)) if nk > 1 else np.array([(a + b) // 2])
        ks = np.clip(ks, a, b - 1)
        y0, y1 = _shot_bars([F[k] for k in np.linspace(a, b - 1, 5).astype(int)], Y0, Y1)
        wmin = min(1.0, (y1 - y0) / aspect * W / H)
        r0, r1 = int(y0 * 108), max(int(y0 * 108) + 1, int(np.ceil(y1 * 108)))
        cols, sure = [], False
        for k in ks:
            q, ok = _subject(F[k])
            sure |= ok
            cols.append(q[r0:r1].sum(0) + 1e-6)
        for w_, need in WIDTHS:
            w = max(wmin, w_)
            z = [_best(c, w) for c in cols]
            if min(s for _, s in z) >= need or (not sure and w_ == 0.42):
                break
        cx = np.array([c for c, _ in z])
        # the tail of a lyric (fading, or a quick cut inside its line): keep the width of the shot before for a short shot
        if last and last['words'] and b - a < 20:
            w = max(w, last['w'])
            cx = np.array([c for c, _ in (_best(q, w) for q in cols)])
        words = []
        if rich and wmin < 0.95:
            nt = int(np.clip((b - a) // 15, 1, 6))               # every 0.5 s: moving words travel further than one look shows
            for k in np.unique(np.linspace(a, b - 1, nt + 2)[1:-1].astype(int)):
                words += _words(F[k])
        if words:
            l, r = max(0.0, min(x[0] for x in words) - 0.015), min(1.0, max(x[2] for x in words) + 0.015)
            # the window opens around the subject until the words fit too; it never slides off the subject for them
            w = max(w, TEXT_MIN_W, r - l, max(max(r, c + w / 2) - min(l, c - w / 2) for c in cx))
            if w > TEXT_WHOLE:
                w = 1.0
            cx = np.clip([c for c, _ in (_best(q, w) for q in cols)], r - w / 2, l + w / 2)      # every word stays inside
        cx = np.clip(cx, w / 2, 1 - w / 2) if w < 1 else np.full(len(ks), 0.5)
        if len(cx) > 2:                                                   # a calm camera: no jitter between the looks
            cx = np.convolve(np.r_[cx[0], cx, cx[-1]], [0.25, 0.5, 0.25], 'valid')
        if np.ptp(cx) < 0.035:
            cx = np.full(len(cx), float(np.median(cx)))
        # the same framing as the shot before when it is nearly the same: no small jump on every cut
        if last and abs(last['w'] - w) < 0.02 and np.ptp(cx) == 0 and abs(last['cx'][-1] - cx[0]) < 0.03 and not words:
            cx = np.full(len(cx), last['cx'][-1])
        last = {'a': int(a), 'b': int(b), 'w': float(w), 'ks': [int(k) for k in ks], 'cx': [float(x) for x in cx],
                'y0': y0, 'y1': y1, 'wmin': wmin, 'words': [[round(float(v), 3) for v in x] for x in words]}
        shots.append(last)
    return shots


# ------------------------------------------------------------------ drawing

def _fit(font, s, size, max_w, low):
    f = font(size, 800)
    while f.getlength(s) > max_w and size > low:
        size -= 2
        f = font(size, 800)
    return f


def overlay(title, names, shown, cur, big_y=None):
    """RGBA list overlay; `shown` 0-based filled slots, `cur` the slot that plays, big_y = where the big name goes (None: no)"""
    import ranking_compilation as RC
    from PIL import Image, ImageDraw
    im = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    def put(xy, s, f, fill, anchor='la', sw=5):
        d.text(xy, s, font=f, fill=fill, anchor=anchor, stroke_width=sw, stroke_fill=(10, 8, 16, 235))
    one = ' '.join(x for x in title if x)
    f = _fit(RC.font, one, 62, 950, 50)
    if f.getlength(one) <= 950:
        put((W // 2, 150), one, f, WHITE, 'ma')
        y = 250
    else:
        for k, t in enumerate(title):
            put((W // 2, 132 + 68 * k), t, _fit(RC.font, t, 60, 950, 30), WHITE, 'ma')
        y = 290
    for i in range(len(names)):
        c = YELLOW if i == cur else WHITE
        put((70, y), f'{i + 1}.', RC.font(44, 800), c, sw=4)
        if i in shown and names[i]:
            put((130, y + 3), names[i], _fit(RC.font, names[i], 39, 620, 24), c, sw=4)
        y += 56
    if big_y is not None:
        put((W // 2, big_y), f'#{cur + 1}', RC.font(84, 800), YELLOW, 'ma', 7)
        put((W // 2, big_y + 100), names[cur], _fit(RC.font, names[cur], 76, 900, 34), WHITE, 'ma', 7)
    a = np.asarray(im, np.float32)
    al = a[..., 3:] / 255.0
    return a[..., 2::-1] * al, 1.0 - al


def _grab(f, cx, w, y0, y1, ow):
    fh, fw = f.shape[:2]
    s = ow / (w * fw)
    hh = int(round((y1 - y0) * fh * s))
    M = np.array([[s, 0, -(cx - w / 2) * fw * s], [0, s, -y0 * fh * s]], np.float32)
    return cv2.warpAffine(f, M, (ow, hh), flags=cv2.INTER_CUBIC if s > 1 else cv2.INTER_AREA, borderMode=cv2.BORDER_REPLICATE)


def _compose(f, sh, cx):
    """one frame of a shot, H x W x 3 float"""
    w, y0, y1, wmin = sh['w'], sh['y0'], sh['y1'], sh['wmin']
    p = _grab(f, cx, w, y0, y1, W)
    h = p.shape[0]
    if h >= H - 6:
        return (cv2.resize(p, (W, H)) if h < H else p[(h - H) // 2:(h - H) // 2 + H]).astype(np.float32)
    bw = min(w, wmin)
    bg = _grab(f, min(max(cx, bw / 2), 1 - bw / 2), bw, y0, y1, 90)
    bg = cv2.GaussianBlur(cv2.resize(bg, (90, 160), interpolation=cv2.INTER_AREA), (0, 0), 4.5)
    o = cv2.resize(bg, (W, H), interpolation=cv2.INTER_CUBIC).astype(np.float32) * 0.86
    top, fe = (H - h) // 2, min(150, h // 5)
    if sh['words']:                                         # soft edges never fade a word at the rim of the picture
        lo = min(x[1] for x in sh['words'])
        hi = max(x[3] for x in sh['words'])
        room = min(lo - y0, y1 - hi) / (y1 - y0) * h
        fe = int(np.clip(room, 24, fe))
    r = np.arange(h)
    m = np.clip(np.minimum(r + 1, h - r) / fe, 0, 1)
    m = (m * m * (3 - 2 * m))[:, None, None].astype(np.float32)
    o[top:top + h] = o[top:top + h] * (1 - m) + p * m
    return o


def _shade():
    """darker behind the title / list and a little behind the big name"""
    r = np.arange(H)
    top = np.clip(1 - r / 620.0, 0, 1) ** 1.2 * 0.55
    low = np.clip((r - 1150) / 500.0, 0, 1) * 0.30
    return (1 - np.maximum(top, low))[:, None, None].astype(np.float32)


def _big_spot(shots):
    """The big name's place in the first seconds: under the picture when there is room above the Shorts UI, else low on the
    picture, else (burned-in words are there) under the list."""
    first = [sh for sh in shots if sh['a'] / FPS < BIG_S]
    hs = [min(H, H * sh['wmin'] / sh['w']) for sh in first]
    low = (H + max(hs)) / 2
    if low + 10 <= BIG_LOW:
        return int(max(BIG_Y - 40, low + 10))
    y = BIG_Y
    for a, b in sorted(tuple((H - h) / 2 + (v - sh['y0']) / (sh['y1'] - sh['y0']) * h for v in (x[1], x[3]))
                       for sh, h in zip(first, hs) for x in sh['words']):
        if b > y - 20 and a < y + 210:
            y = int(b + 20)                                 # under those words
    return y if y <= BIG_LOW + 40 else BIG_Y_ALT


def render_entry(src, win, title, names, shown, cur, out, fade_in=0.2, threads=4):
    """One section, same sound chain and timing as ranking_compilation.render_entry. -> stats"""
    t0 = time.time()
    os.environ.setdefault('EDIT_MATTE_THREADS', str(min(4, os.cpu_count() or 2)))
    s, dur = float(win['s']), float(win['e']) - float(win['s'])
    sw, sh_ = _size(src)
    aspect = sw / sh_
    F = [f.copy() for f in _frames(src, s, dur, AN_W, int(round(AN_W / aspect / 2)) * 2, threads)]
    if len(F) < FPS:
        raise RuntimeError(f'only {len(F)} frames')
    shots = plan(F, aspect)
    n = len(F)
    del F
    t1 = time.time()
    k_ = min(1.0, 1080 / min(sw, sh_))                     # 4K sources: 1080 lines are enough
    rw, rh = int(round(sw * k_ / 2)) * 2, int(round(sh_ * k_ / 2)) * 2
    spot = _big_spot(shots)
    ov = {b: overlay(title, names, shown, cur, spot if b else None) for b in (True, False)}
    shade = _shade()
    fin = f'fade=t=in:st=0:d={fade_in},' if fade_in else ''
    enc = subprocess.Popen(
        ['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', f'{W}x{H}', '-r', str(FPS), '-i', '-',
         '-ss', f'{s:.3f}', '-t', f'{dur:.3f}', '-i', src, '-filter_complex',
         f'[0:v]{fin}fade=t=out:st={dur - 0.15:.3f}:d=0.15,format=yuv420p[v];'
         f'[1:a]aresample=48000,afade=t=in:d=0.04,afade=t=out:st={dur - 0.12:.3f}:d=0.12,loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]',
         '-map', '[v]', '-map', '[a]', '-c:v', 'libx264', '-preset', 'medium', '-crf', '18', '-threads', str(threads),
         '-r', str(FPS), '-c:a', 'aac', '-b:a', '192k', '-ar', '48000', '-t', f'{dur:.3f}', out], stdin=subprocess.PIPE)
    j, k = 0, 0
    try:
        for k, f in enumerate(_frames(src, s, dur, rw, rh, threads)):
            while j < len(shots) - 1 and k >= shots[j]['b']:
                j += 1
            c = shots[j]
            o = _compose(f, c, float(np.interp(k, c['ks'], c['cx'])))
            rgb, inv = ov[k / FPS < BIG_S]
            enc.stdin.write(np.clip(o * shade * inv + rgb, 0, 255).astype(np.uint8).tobytes())
        enc.stdin.close()
    except (BrokenPipeError, OSError) as ex:
        enc.kill()
        raise RuntimeError(f'encoder stopped: {ex}') from ex
    if enc.wait() != 0 or not os.path.exists(out):
        raise RuntimeError('encode failed')
    tot = lambda t: round(sum(c['b'] - c['a'] for c in shots if t(c)) / n, 2)
    return {'shots': len(shots), 'full': tot(lambda c: c['w'] <= c['wmin'] + 0.01), 'whole': tot(lambda c: c['w'] >= 0.99),
            'words': tot(lambda c: c['words']), 'plan_s': round(t1 - t0, 1), 'render_s': round(time.time() - t1, 1)}
