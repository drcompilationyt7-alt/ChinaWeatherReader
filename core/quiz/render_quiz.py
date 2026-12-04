#!/usr/bin/env python3
"""
Render one World Quiz short: 1080x1920, 30 fps, ~25 s, original graphics only.

    python core/quiz/render_quiz.py --format flag --out quiz.mp4 [--seed N]
        [--theme world|asia|europe|africa|americas] [--avoid JP,FR,...] [--rounds 3|4|5]
        [--no-voice] [--no-music] [--voice en-US-AndrewNeural]

The last stdout line is JSON: {"ok": true, "path": ..., "duration": ..., "plan": {...}}

Frames are drawn with Pillow and piped to ffmpeg; audio (voice, SFX, music)
is mixed in numpy (see sound.py). Layout keeps everything important inside
the Shorts safe area (top ~180 px and bottom ~420 px carry YouTube's UI).
"""
import argparse
import json
import math
import os
import random
import subprocess
import sys
import tempfile
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import geo  # noqa: E402
import plan as planner  # noqa: E402
import sound  # noqa: E402

ASSETS = os.path.join(HERE, 'assets')
FONT_PATH = os.path.join(ASSETS, 'fonts', 'LilitaOne-Regular.ttf')
W, H, FPS = 1080, 1920, 30

NAVY = (11, 21, 51)
WHITE = (255, 255, 255)
ACCENT = {'flag': (255, 200, 61), 'shape': (61, 220, 151), 'capital': (255, 120, 110),
          'bigger': (79, 195, 247), 'crowd': (190, 150, 255)}
LEVEL_COLOR = {'easy': (61, 220, 132), 'medium': (255, 197, 61), 'hard': (255, 128, 64), 'insane': (255, 64, 96)}
# background gradients (top, bottom) per format, so formats look distinct in the feed
BG = {'flag': ((10, 22, 58), (28, 52, 120)), 'shape': ((6, 36, 44), (14, 88, 92)),
      'capital': ((44, 12, 40), (104, 34, 78)), 'bigger': ((8, 26, 60), (20, 78, 130)),
      'crowd': ((30, 14, 64), (70, 40, 140))}
TITLE = {'flag': ('GUESS THE FLAG', 'EASY TO IMPOSSIBLE'), 'shape': ('GUESS THE COUNTRY', 'FROM ITS SHAPE'),
         'capital': ('NAME THE CAPITAL', 'EASY TO IMPOSSIBLE'), 'bigger': ('WHICH IS BIGGER?', 'REAL SIZE, NOT THE MAP'),
         'crowd': ('MORE PEOPLE?', 'WHICH COUNTRY HAS MORE')}
THEME_TAG = {'asia': 'ASIA EDITION', 'europe': 'EUROPE EDITION', 'africa': 'AFRICA EDITION', 'americas': 'AMERICAS EDITION'}
INTRO_LINE = {'flag': 'Guess the flag in three seconds!', 'shape': 'Guess the country by its shape!',
              'capital': 'Name the capital city!', 'bigger': 'Which country is actually bigger?',
              'crowd': 'Which country has more people?'}

Q_TIME = {'single': 3.0, 'pair': 3.3}
REVEAL_MIN = {'single': 1.45, 'pair': 2.2}
OUTRO = 2.7

# ── POP_HOOK_V2=1 (default off): retention cut ──
# No outro card: the hook line is on screen from frame 0 and the narrator starts at once; the "comment your score" line plays
# over the last reveal; the last V2_LOOP seconds crossfade (picture and sound) toward frame 0, so a replay flows on
# seamlessly. Each video draws one of V2_VARIANTS header / CTA styles (no single identical template).
V2_START = 0.02     # the first narrator line starts here (was 0.15)
V2_LOOP = 0.5       # crossfade toward frame 0 over the last half second
V2_TAIL = 0.55      # after the CTA line ends, before the video ends (the crossfade runs inside it)
V2_CTA_MIN = 1.0    # the last answer is on screen alone at least this long before the CTA
V2_VARIANTS = 3
# owner 2026-11-13: a CHALLENGE line from the very first frame ("ONLY TRUE FANS GET 3/3"); 'NO CHEATING. GO!' is not one
V2_HOOKS = ['ONLY TRUE FANS GET {N}/{N}', 'CAN YOU GET {N}/{N}?', 'MOST PEOPLE MISS #{N}', 'ONLY TRUE FANS GET {N}/{N}']
V2_GEO_HOOKS = ['ONLY MAP NERDS GET {N}/{N}', 'CAN YOU GET {N}/{N}?', 'MOST PEOPLE MISS #{N}']
V2_PLAIN_HOOKS = ['CAN YOU GET {N}/{N}?', 'MOST PEOPLE MISS #{N}', 'ONLY A FEW GET {N}/{N}']
# owner 2026-11-13: a score-tier line with the end CTA ("0 = casual, 3 = true otaku"), worded for the video's topic
TIER_TOP = {'anime': 'TRUE OTAKU', 'kpop': 'TRUE K-POP STAN', 'kpop song': 'TRUE K-POP STAN', 'mixed': 'TRUE K-POP STAN',
            'vtubers': 'TRUE VTUBER FAN', 'food': 'TRUE FOODIE', 'cdrama': 'TRUE C-DRAMA FAN', 'geo': 'MAP GENIUS'}


def tier_text(topic, n, fmt=''):
    """'0 = CASUAL  ·  3/3 = TRUE OTAKU' (None for formats without a score: would you rather, duel)."""
    if fmt in ('wyr', 'duel'):
        return None
    geo = fmt in ('flag', 'shape', 'capital', 'bigger', 'crowd', 'city', 'cityphoto', 'nightcity') or topic in ('cities', 'asia', 'world')
    top = TIER_TOP['geo'] if geo else TIER_TOP['food'] if fmt == 'cuisine' else TIER_TOP.get(str(topic or '').lower(), 'TRUE FAN')
    return f'0 = CASUAL  ·  {n}/{n} = {top}'
# one action line per video, after round 2's answer (QuizRenderer.mid_cta); 'comment' is the end CTA's job
MID_CTA_QUIZ = ['DOUBLE TAP IF YOU GOT IT', 'LIKE IF YOU GOT 2/2 SO FAR', 'SUBSCRIBE FOR A NEW QUIZ DAILY']
MID_CTA_PICK = ['LIKE IF YOU AGREE', "DOUBLE TAP IF YOU'D PICK IT TOO", 'SUBSCRIBE FOR A NEW ONE DAILY']
MID_CTA_LEN, MID_CTA_Y = 2.2, 1530   # s on screen; above the Shorts title overlay, under the answer line (1440)
# 2026-11-03 owner ("the 2nd answer is bugging", food trivia G8uG86JKTQM): the line ran 0.4 s into round 3's empty build and sat
# on the watermark -> round 2's reveal holds the whole line (build_timeline) and the watermark steps aside (cta_avoid)
MID_CTA_DELAY, MID_CTA_TAIL = 0.6, 0.15
V2_OUTRO_POOL = ['Comment your score!', 'How many did you get? Comment below!', 'Drop your score in the comments!']
V2_GOLD = (255, 214, 0)


def hook_v2():
    """The retention cut (POP_HOOK_V2=1); read at call time so a test can flip it."""
    return os.environ.get('POP_HOOK_V2') == '1'


_fonts = {}


def font(size):
    size = int(size)
    if size not in _fonts:
        _fonts[size] = ImageFont.truetype(FONT_PATH, size)
    return _fonts[size]


def clamp(x, a=0.0, b=1.0):
    return max(a, min(b, x))


def ease_out_cubic(x):
    x = clamp(x)
    return 1 - (1 - x) ** 3


def ease_out_back(x, s=1.6):
    x = clamp(x)
    return 1 + (s + 1) * (x - 1) ** 3 + s * (x - 1) ** 2


def fmt_num(n):
    if n is None:
        return '?'
    if n >= 1e9:
        return f'{n / 1e9:.2f}B'.replace('.00B', 'B')
    if n >= 1e6:
        v = n / 1e6
        return f'{v:.0f}M' if v >= 100 else f'{v:.1f}M'.replace('.0M', 'M')
    if n >= 1e3:
        return f'{n / 1e3:.0f}K'
    return str(int(n))


def fmt_area(km2):
    if km2 >= 1e6:
        return f'{km2 / 1e6:.1f}M km²'.replace('.0M', 'M')
    return f'{int(round(km2, -3)):,} km²' if km2 >= 10000 else f'{int(km2):,} km²'


# ─── drawing helpers ─────────────────────────────────────────────────────────

def text_layer(text, size, fill=WHITE, stroke=0, stroke_fill=NAVY, max_w=None, min_size=30):
    """Tight RGBA image of a single line of text, shrunk to fit max_w."""
    while True:
        f = font(size)
        bbox = f.getbbox(text, stroke_width=stroke)
        tw = bbox[2] - bbox[0]
        if not max_w or tw <= max_w or size <= min_size:
            break
        size = max(min_size, int(size * max_w / tw) - 1)
    pad = stroke + 6
    img = Image.new('RGBA', (bbox[2] - bbox[0] + 2 * pad, bbox[3] - bbox[1] + 2 * pad), (0, 0, 0, 0))
    ImageDraw.Draw(img).text((pad - bbox[0], pad - bbox[1]), text, font=f, fill=fill,
                             stroke_width=stroke, stroke_fill=stroke_fill)
    return img


def pill(text, size, bg, fg=NAVY, pad_x=34, pad_y=16, max_w=None, radius=None, min_w=0):
    t = text_layer(text, size, fill=fg, max_w=(max_w - 2 * pad_x) if max_w else None)
    w, h = max(min_w, t.size[0] + 2 * pad_x), t.size[1] + 2 * pad_y
    img = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle([0, 0, w - 1, h - 1], radius=radius or h // 2, fill=bg)
    img.alpha_composite(t, ((w - t.size[0]) // 2, (h - t.size[1]) // 2))
    return img


def with_shadow(img, blur=18, offset=(0, 14), alpha=150, spread=0):
    pad = blur * 2 + max(abs(offset[0]), abs(offset[1])) + spread
    out = Image.new('RGBA', (img.size[0] + 2 * pad, img.size[1] + 2 * pad), (0, 0, 0, 0))
    a = img.split()[3]
    if spread:
        a = a.filter(ImageFilter.MaxFilter(spread * 2 + 1))
    sh = Image.new('RGBA', img.size, (0, 0, 0, 255))
    sh.putalpha(a.point(lambda v: v * alpha // 255))
    out.alpha_composite(sh, (pad + offset[0], pad + offset[1]))
    out = out.filter(ImageFilter.GaussianBlur(blur))
    out.alpha_composite(img, (pad, pad))
    return out


def load_flag(iso2):
    return Image.open(os.path.join(ASSETS, 'flags', iso2.lower() + '.png')).convert('RGBA')


def flag_card(iso2, max_w, max_h, border=12, radius=22):
    flag = load_flag(iso2)
    s = min((max_w - 2 * border) / flag.size[0], (max_h - 2 * border) / flag.size[1])
    flag = flag.resize((max(1, int(flag.size[0] * s)), max(1, int(flag.size[1] * s))), Image.LANCZOS)
    w, h = flag.size[0] + 2 * border, flag.size[1] + 2 * border
    card = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(card).rounded_rectangle([0, 0, w - 1, h - 1], radius=radius, fill=WHITE)
    m = Image.new('L', flag.size, 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, flag.size[0] - 1, flag.size[1] - 1], radius=max(4, radius - border), fill=255)
    fa = flag.split()[3]
    flag.putalpha(Image.fromarray(np.minimum(np.array(fa), np.array(m))))
    card.alpha_composite(flag, (border, border))
    return with_shadow(card)


def silhouette(mask, fill, outline=WHITE, outline_px=6, texture=None):
    """Coloured (or flag-textured) country shape with a white outline."""
    pad = outline_px + 2
    m = Image.new('L', (mask.size[0] + 2 * pad, mask.size[1] + 2 * pad), 0)
    m.paste(mask, (pad, pad))
    grown = m.filter(ImageFilter.MaxFilter(outline_px * 2 + 1)) if outline_px else m
    img = Image.new('RGBA', m.size, outline + (0,))
    img.putalpha(grown)
    if texture is not None:
        tx = texture.copy()
        s = max(m.size[0] / tx.size[0], m.size[1] / tx.size[1])
        tx = tx.resize((int(tx.size[0] * s) + 1, int(tx.size[1] * s) + 1), Image.LANCZOS)
        tx = tx.crop(((tx.size[0] - m.size[0]) // 2, (tx.size[1] - m.size[1]) // 2,
                      (tx.size[0] - m.size[0]) // 2 + m.size[0], (tx.size[1] - m.size[1]) // 2 + m.size[1]))
        tx.putalpha(m)
        img.alpha_composite(tx)
    else:
        body = Image.new('RGBA', m.size, fill + (255,))
        body.putalpha(m)
        img.alpha_composite(body)
    return with_shadow(img, blur=14, offset=(0, 12), alpha=140)


def ring(size, frac, color, width=16, bg=(255, 255, 255, 60)):
    ss = 3
    big = Image.new('RGBA', (size * ss, size * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    box = [width * ss // 2, width * ss // 2, size * ss - width * ss // 2, size * ss - width * ss // 2]
    d.ellipse(box, fill=(11, 21, 51, 170))
    d.arc(box, 0, 360, fill=bg, width=width * ss)
    if frac > 0:
        d.arc(box, -90, -90 + 360 * frac, fill=color + (255,), width=width * ss)
    return big.resize((size, size), Image.LANCZOS)


def scaled(img, s):
    if abs(s - 1) < 1e-3:
        return img
    return img.resize((max(1, int(img.size[0] * s)), max(1, int(img.size[1] * s))), Image.BILINEAR)


def faded(img, a):
    if a >= 0.999:
        return img
    out = img.copy()
    out.putalpha(img.split()[3].point(lambda v: int(v * a)))
    return out


def put(frame, img, cx, cy, s=1.0, a=1.0):
    if img is None or a <= 0.01 or s <= 0.01:
        return
    _put_clipped(frame, faded(scaled(img, s), a), cx, cy)


def _put_clipped(frame, im, cx, cy):
    x, y = int(cx - im.size[0] / 2), int(cy - im.size[1] / 2)
    sx, sy = max(0, -x), max(0, -y)
    ex, ey = min(im.size[0], W - x), min(im.size[1], H - y)
    if ex <= sx or ey <= sy:
        return
    frame.alpha_composite(im.crop((sx, sy, ex, ey)), (x + sx, y + sy))


_wm = {}


WM_SPOTS = [(540, 150), (330, 1600), (540, 1560)]   # safe spots: top band under the Shorts bar, bottom band left of the like column / above the caption
WM_HOLD, WM_FADE = 9.0, 0.9                           # seconds on one spot, soft fade between spots
WM_ALPHA = 0.40


def draw_watermark(frame, t=0.0, avoid=None):
    """Channel handle (env WATERMARK, e.g. @asianpopquiz), small and translucent.  POP_WATERMARK=1 (owner request, pending approval):
    always on (default text @asianpopquiz), 40 % opacity, moves between 3 safe spots every ~9 s with a soft fade, plus a very faint
    second mark (logo dot + handle initial) that sits elsewhere so cropping one corner never removes both.  Without the flag: the
    old static mark at the top (only when WATERMARK is set)."""
    on = os.environ.get('POP_WATERMARK') == '1'
    text = os.environ.get('WATERMARK', '').strip() or ('@asianpopquiz' if on else '')
    if not text:
        return
    if not on:
        if text not in _wm:
            _wm[text] = text_layer(text, 40, fill=(255, 255, 255, 150), stroke=3, stroke_fill=(0, 0, 0, 90))
        put(frame, _wm[text], W / 2, 150)
        return
    if ('on', text) not in _wm:
        _wm[('on', text)] = text_layer(text, 38, fill=(255, 255, 255, 255), stroke=3, stroke_fill=(0, 0, 0, 120))
        dot = Image.new('RGBA', (30, 30), (0, 0, 0, 0))
        d = ImageDraw.Draw(dot)
        d.ellipse([2, 2, 27, 27], outline=(255, 255, 255, 255), width=3)
        d.ellipse([10, 10, 19, 19], fill=(255, 255, 255, 255))
        _wm['dot'] = dot
    k = int(t // WM_HOLD)
    ph = t - k * WM_HOLD
    a = min(1.0, ph / WM_FADE, (WM_HOLD - ph) / WM_FADE)   # fade in at the start of a hold, out at its end
    x, y = WM_SPOTS[k % len(WM_SPOTS)]
    if avoid and abs(y - avoid[0]) < 140:   # avoid = (y, alpha) of an overlay (the mid-video action line): fade out under it
        a *= 1.0 - avoid[1]
    put(frame, _wm[('on', text)], x, y, a=WM_ALPHA * max(0.0, a))
    top = y < 800   # faint second mark on the other band, away from the main one
    put(frame, _wm['dot'], 880 if not top else 780, 150 if not top else 1600, a=0.16)


def check_mark(size, color):
    ss = 3
    img = Image.new('RGBA', (size * ss, size * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse([0, 0, size * ss - 1, size * ss - 1], fill=color + (255,))
    pts = [(0.27, 0.53), (0.44, 0.69), (0.74, 0.35)]
    d.line([(x * size * ss, y * size * ss) for x, y in pts], fill=WHITE + (255,), width=int(size * ss * 0.12), joint='curve')
    return img.resize((size, size), Image.LANCZOS)


# ─── background ──────────────────────────────────────────────────────────────

def build_background(fmt, rng):
    top, bot = BG[fmt]
    grad = np.zeros((H, 1, 3), dtype=np.float32)
    for c in range(3):
        grad[:, 0, c] = np.linspace(top[c], bot[c], H)
    map_w = 2160
    dots = geo.dot_world(map_w, 1080, spacing=20, radius=3)
    tint = ACCENT[fmt]
    strip = np.repeat(grad, map_w * 2, axis=1)
    d = np.array(dots, dtype=np.float32) / 255.0 * 0.13
    y0 = 520
    for k in range(2):
        region = strip[y0:y0 + 1080, k * map_w:(k + 1) * map_w]
        for c in range(3):
            region[:, :, c] = region[:, :, c] * (1 - d) + tint[c] * d
    # soft spotlight behind the main card
    yy, xx = np.mgrid[0:H, 0:1]
    spot = np.exp(-((yy - 880) / 520.0) ** 2) * 0.10
    strip = strip * (1 - spot[..., None]) + 255 * spot[..., None]
    return Image.fromarray(np.clip(strip, 0, 255).astype(np.uint8), 'RGB').convert('RGBA'), map_w


# ─── the renderer ────────────────────────────────────────────────────────────

class QuizRenderer:
    def __init__(self, plan, voice=True, music=True, voice_name=None, workdir=None):
        self.plan = plan
        self.fmt = plan['format']
        self.kind = 'pair' if self.fmt in ('bigger', 'crowd') else 'single'
        self.rng = random.Random(plan.get('seed'))
        self.accent = ACCENT[self.fmt]
        self.use_voice = voice
        self.use_music = music
        self.voice_name = voice_name
        self.workdir = workdir or tempfile.mkdtemp(prefix='quiz-')
        self.pop_offset = 0.0
        self.v2 = hook_v2()
        self.v2_cta_at = float('inf')
        self._v2_first = None
        # own RNG (seeded from the plan): the variant draw never shifts the narrator-line picks of the plain cut
        self.v2_rng = random.Random(f"hook-v2-{plan.get('seed')}")
        self.v2_variant = self.v2_rng.randrange(V2_VARIANTS)

    # ── POP_HOOK_V2 helpers (shared with render_pop.PopRenderer) ──
    def v2_hook_text(self, pool=None):
        n = len(self.plan['rounds'])
        return self.v2_rng.choice(pool or V2_HOOKS).replace('{N}', str(n))

    def v2_head(self, title, sub, title_size=112, edition=False):
        """(title layer, subtitle layer) in this video's variant: 0 plain title + hook pill, 1 plain title + gold hook text,
        2 title in a dark pill + hook text in the accent. An edition label (HALLOWEEN EDITION ...) keeps the plain style."""
        v = self.v2_variant
        if v == 2:
            t = with_shadow(pill(title, int(title_size * 0.78), NAVY, fg=WHITE, max_w=980, pad_y=14), blur=8, offset=(0, 6))
        else:
            t = text_layer(title, title_size, stroke=10, max_w=980)
        if edition:
            s = text_layer(sub, 46, fill=self.accent, stroke=6, max_w=900)
        elif v == 0:
            s = pill(sub, 50, self.accent, max_w=900, pad_y=8)
        elif v == 1:
            s = text_layer(sub, 60, fill=V2_GOLD, stroke=8, max_w=900)
        else:
            s = text_layer(sub, 60, fill=self.accent, stroke=8, max_w=900)
        return t, s

    def v2_prepare_cta(self, l1='HOW MANY DID YOU GET?', cta=None):
        n = len(self.plan['rounds'])
        col = V2_GOLD if self.v2_variant == 1 else self.accent
        arrow = None
        try:
            import quiz_emoji
            arrow = quiz_emoji.image('\U0001F447', 92)
        except Exception:  # noqa: BLE001  (no emoji picture: the pill alone)
            arrow = None
        tier = tier_text(self.plan.get('topic'), n, getattr(self, 'fmt', '')) if cta is None else None
        self.v2_cta = {'tier': text_layer(tier, 44, fill=WHITE, stroke=6, max_w=960) if tier else None,
                       'l1': text_layer(l1, 74, stroke=8, max_w=980),
                       'pill': with_shadow(pill(cta or f'COMMENT YOUR SCORE  ?/{n}', 56, col, max_w=860, pad_y=14), blur=8, offset=(0, 6)),
                       'arrow': arrow}

    def v2_title_alpha(self, t):
        """The title / hook fade out just BEFORE the CTA takes the top band (they never overlap)."""
        return 1.0 if not self.v2 else 1 - clamp((t - (self.v2_cta_at - 0.25)) / 0.22)

    def v2_draw_cta(self, frame, ct):
        c = self.v2_cta
        put(frame, c['l1'], W / 2, 238, s=max(0.01, ease_out_back(ct / 0.3)))
        bob = 6 * math.sin(ct * 2 * math.pi * 1.5)
        put(frame, c['pill'], W / 2, 336, s=max(0.01, ease_out_back((ct - 0.08) / 0.3)))
        if c['arrow'] is not None:
            px = W / 2 + c['pill'].size[0] / 2 + c['arrow'].size[0] / 2 - 6
            put(frame, c['arrow'], min(W - c['arrow'].size[0] / 2 - 6, px), 344 + bob, s=max(0.01, ease_out_back((ct - 0.2) / 0.3)))
        if c.get('tier') is not None:
            put(frame, c['tier'], W / 2, 426, a=clamp((ct - 0.3) / 0.3))

    def v2_finish_audio(self, audio):
        """Fade the last V2_LOOP seconds down so the replay's first narrator line starts on a clean bed."""
        k = min(len(audio), int(V2_LOOP * sound.SR))
        if k > 0:
            audio = np.array(audio, dtype=np.float64, copy=True)
            audio[-k:] *= np.linspace(1.0, 0.0, k) ** 1.5
        return audio

    def mid_cta(self):
        """Owner 2026-11-01: ONE action line per video ('double tap', 'like', 'subscribe'; 'comment' stays the end CTA), not
        spam: it slides in once ~0.8 s after round 2's answer, ~2 s, with a soft pop, and may run into round 3's question
        (it sits low, clear of the picture / timer; the hook v2 reveals are under 2 s). None for a video under 3 rounds.
        QUIZ_MID_CTA=0 turns it off."""
        if not hasattr(self, '_mid_cta'):
            self._mid_cta = None
            segs = getattr(self, 'segs', None) or []
            if os.environ.get('QUIZ_MID_CTA', '1') != '0' and len(segs) >= 3:
                fmt = getattr(self, 'fmt', None) or self.kind
                pool = MID_CTA_PICK if fmt in ('wyr', 'duel') else MID_CTA_QUIZ
                text = random.Random(f"{self.plan.get('seed')}-cta-{fmt}").choice(pool)
                self._mid_cta = {'t': segs[1]['reveal'] + MID_CTA_DELAY, 'text': text,
                                 'layer': with_shadow(pill(text, 44, WHITE, fg=NAVY, max_w=900), blur=8, offset=(0, 5))}
        return self._mid_cta

    def cta_avoid(self, t):
        """(y, alpha) of the mid-video action line while it is on screen (+-0.3 s), for the watermark to step aside; None
        before the timeline exists (mid_cta() caches its answer)"""
        m = self.mid_cta() if getattr(self, 'segs', None) else None
        if not m:
            return None
        ct = t - m['t']
        if not -0.3 <= ct < MID_CTA_LEN + 0.3:
            return None
        return getattr(self, 'mid_cta_y', MID_CTA_Y), min(clamp((ct + 0.3) / 0.3), clamp((MID_CTA_LEN + 0.3 - ct) / 0.3))

    def final_frame(self, t):
        """frame_at plus the overlays: the one mid-video action line; under V2 the CTA over the last reveal, then the
        crossfade toward frame 0 (the loop)."""
        frame = self.frame_at(t)
        m = self.mid_cta()
        if m and 0 <= t - m['t'] < MID_CTA_LEN:
            ct = t - m['t']
            a = min(clamp(ct / 0.25), clamp((MID_CTA_LEN - ct) / 0.3))          # fade in, hold, fade out
            put(frame, m['layer'], W / 2, getattr(self, 'mid_cta_y', MID_CTA_Y) + 36 * (1 - ease_out_cubic(clamp(ct / 0.35))), a=a,
                s=1.0 + 0.035 * math.sin(clamp((ct - 0.35) / 0.5) * math.pi))  # one gentle pulse after it lands
        if not self.v2:
            return frame
        if t >= self.v2_cta_at:
            self.v2_draw_cta(frame, t - self.v2_cta_at)
        lt = t - (self.duration - V2_LOOP)
        if lt > 0:
            if self._v2_first is None:
                self._v2_first = self.frame_at(0.0).convert('RGBA')
            a = clamp(lt / V2_LOOP)
            frame = Image.blend(frame.convert('RGBA'), self._v2_first, a * a * (3 - 2 * a))
        return frame

    # ── timeline ──
    def build_timeline(self, answer_durs, intro_d=0.0, outro_d=0.0):
        t = 0.0
        segs = []
        cta = os.environ.get('QUIZ_MID_CTA', '1') != '0' and len(self.plan['rounds']) >= 3   # = mid_cta()'s condition
        for i, r in enumerate(self.plan['rounds']):
            q = Q_TIME[self.kind]
            if self.v2 and i == 0:   # the intro line ends before round 1's reveal
                q = max(q, V2_START + intro_d + 0.4)
            rev = max(REVEAL_MIN[self.kind], (answer_durs[i] or 0) + 0.45)
            if cta and i == 1:       # the action line fades out before round 3 starts
                rev = max(rev, MID_CTA_DELAY + MID_CTA_LEN + MID_CTA_TAIL)
            segs.append({'i': i, 'start': t, 'reveal': t + q, 'end': t + q + rev})
            t += q + rev
        self.segs = segs
        self.outro_start = segs[-1]['end'] if segs else t  # exactly the last round's end (float sums differ)
        self.duration = self.outro_start + OUTRO
        if self.v2 and segs:   # no outro card: the CTA line plays over the last reveal, then the loop crossfade
            last = segs[-1]
            self.v2_cta_at = last['reveal'] + max(V2_CTA_MIN, 0.08 + (answer_durs[-1] or 0) + 0.15)
            last['end'] = max(last['end'], self.v2_cta_at + (outro_d or 1.6) + V2_TAIL)
            self.duration = last['end']
            self.outro_start = float('inf')

    # ── static layers ──
    def prepare(self):
        fmt, rounds = self.fmt, self.plan['rounds']
        title, sub = TITLE[fmt]
        if self.plan.get('theme') in THEME_TAG and fmt in ('flag', 'shape', 'capital'):
            sub = THEME_TAG[self.plan['theme']]
        self.title = text_layer(title, 116, stroke=10, max_w=980)
        self.subtitle = text_layer(sub, 46, fill=self.accent, stroke=6, max_w=900)
        if self.v2:   # the hook on screen from frame 0, under the instruction (GUESS THE COUNTRY / CAN YOU GET 5/5?)
            self.title, self.subtitle = self.v2_head(title, self.v2_hook_text(V2_GEO_HOOKS), title_size=104)
            self.v2_prepare_cta()
        self.levels = []
        for i, r in enumerate(rounds):
            if self.kind == 'single':
                label = f"LEVEL {i + 1}  ·  {r['levelLabel']}"
                col = LEVEL_COLOR[r['level']]
            else:
                label = f"ROUND {i + 1} / {len(rounds)}"
                col = self.accent
            self.levels.append(pill(label, 44, col, max_w=700))
        self.cards_q, self.cards_a, self.answers, self.subs = [], [], [], []
        self.pair_layers = []
        for r in rounds:
            if self.kind == 'single':
                self._prepare_single(r)
            else:
                self._prepare_pair(r)
        self.ring_size = 190
        self.outro_layers = {
            'l1': text_layer('HOW MANY', 128, stroke=10),
            'l2': text_layer('DID YOU GET?', 128, stroke=10),
            'score': text_layer(f"?/{len(rounds)}", 300, fill=self.accent, stroke=14),
            'cta': pill('COMMENT YOUR SCORE', 64, self.accent, max_w=940),
            'follow': text_layer('NEW QUIZ EVERY DAY', 52, fill=(255, 255, 255, 230), stroke=6),
        }

    def _prepare_single(self, r):
        fmt = self.fmt
        if fmt == 'flag':
            q = flag_card(r['iso2'], 860, 560)
            a = q
            sub = f"NOT {r['decoy'].upper()}!" if r.get('decoy') else (f"CAPITAL: {r['capital'].upper()}" if r.get('capital') else r.get('continent', '').upper())
        elif fmt == 'shape':
            mask, _ = geo.fit_mask(r['numeric'], 800, 600)  # tall countries must clear the timer
            q = silhouette(mask, self.accent)
            a = silhouette(mask, self.accent, texture=load_flag(r['iso2']))
            sub = f"POPULATION: {fmt_num(r['population'])}" if r.get('population') else (r.get('continent') or '').upper()
        else:  # capital
            card = flag_card(r['iso2'], 620, 380)
            ask = text_layer('THE CAPITAL OF', 54, fill=(255, 255, 255, 235), stroke=6)
            name = text_layer(r['name'].upper(), 104, stroke=9, max_w=940)
            w = max(card.size[0], ask.size[0], name.size[0])
            h = card.size[1] + ask.size[1] + name.size[1] - 30
            q = Image.new('RGBA', (w, h), (0, 0, 0, 0))
            q.alpha_composite(card, ((w - card.size[0]) // 2, 0))
            q.alpha_composite(ask, ((w - ask.size[0]) // 2, card.size[1] - 40))
            q.alpha_composite(name, ((w - name.size[0]) // 2, card.size[1] - 40 + ask.size[1] - 6))
            a = q
            sub = f"NOT {r['decoy'].upper()}!" if r.get('decoy') else None
        self.cards_q.append(q)
        self.cards_a.append(a)
        self.answers.append(with_shadow(pill(r['answer'].upper(), 92, WHITE, fg=NAVY, max_w=980, pad_y=20), blur=10, offset=(0, 8)))
        self.subs.append(text_layer(sub, 50, fill=LEVEL_COLOR['medium'] if r.get('decoy') else WHITE, stroke=6, max_w=900) if sub else None)

    def _prepare_pair(self, r):
        L, R = r['left'], r['right']
        box_w, box_h = 440, 470
        layer = {'names': [], 'q': [], 'a': [], 'labels': [], 'true_scale': [1.0, 1.0]}
        if self.fmt == 'bigger':
            ext = [geo.extent_km(L['numeric']), geo.extent_km(R['numeric'])]
            fit = [max(e[0] / (box_w - 20), e[1] / (box_h - 20)) for e in ext]   # km/px to fit each box
            common = max(fit)                                                   # both at the same km/px
            for side, c in (('left', L), ('right', R)):
                k = 0 if side == 'left' else 1
                mask = geo.mask_at_scale(c['numeric'], fit[k])
                layer['q'].append(silhouette(mask, self.accent, outline_px=5))
                layer['a'].append(silhouette(mask, self.accent, outline_px=5, texture=load_flag(c['iso2'])))
                layer['true_scale'][k] = fit[k] / common
                layer['labels'].append(pill(fmt_area(c['areaKm2']), 46, WHITE, max_w=460))
        else:
            for c in (L, R):
                card = flag_card(c['iso2'], 430, 300, border=10, radius=18)
                layer['q'].append(card)
                layer['a'].append(card)
                layer['labels'].append(None)  # population counts up, drawn per frame
        for c in (L, R):
            layer['names'].append(text_layer(c['name'].upper(), 66, stroke=7, max_w=470))
        layer['vs'] = self._vs_badge()
        layer['check'] = check_mark(92, (46, 204, 113))
        self.pair_layers.append(layer)
        self.answers.append(None)
        self.subs.append(None)

    def _vs_badge(self):
        size = 124
        img = Image.new('RGBA', (size * 3, size * 3), (0, 0, 0, 0))
        ImageDraw.Draw(img).ellipse([0, 0, size * 3 - 1, size * 3 - 1], fill=self.accent + (255,))
        img = img.resize((size, size), Image.LANCZOS)
        t = text_layer('VS', 62, fill=NAVY)
        img.alpha_composite(t, ((size - t.size[0]) // 2, (size - t.size[1]) // 2 + 2))
        return with_shadow(img, blur=8, offset=(0, 6))

    # ── audio ──
    def voice_lines(self):
        rounds = self.plan['rounds']
        pick = self.rng.choice
        intros = {'flag': ['Guess the flag in three seconds!', 'Name these flags before the timer runs out.', 'Flag quiz. Easy to impossible. Go!'],
                  'shape': ['Guess the country by its shape!', 'Can you name the country from its outline?', 'No names, just shapes. Which country?'],
                  'capital': ['Name the capital city!', 'Capitals. Three seconds each.', 'Most people fail at least one of these capitals.'],
                  'bigger': ['Which country is actually bigger?', 'The map lies. Which one is bigger?'],
                  'crowd': ['Which country has more people?', 'More people. Left or right?']}
        lines = [pick(intros.get(self.fmt) or [INTRO_LINE[self.fmt]])]
        for r in rounds:
            if self.fmt == 'bigger':
                lines.append(f"{r['answer']}! About {r['ratio']:g} times bigger.")
            elif self.fmt == 'crowd':
                lines.append(f"{r['answer']}! About {r['ratio']:g} times more people.")
            else:
                lines.append(pick(['{a}!', "It's {a}!", 'That was {a}.', 'Easy. {a}!']).format(a=r['answer']))
        lines.append(pick(['Last one!', 'Last one. This one is evil.', 'Final round. Good luck.']))
        lines.append(pick(V2_OUTRO_POOL if self.v2 else
                          ['How many did you get? Comment your score!', 'Be honest. How many did you get?', 'Drop your score in the comments!']))
        return lines

    def make_audio(self, clips):
        n_r = len(self.plan['rounds'])
        voice = []
        if clips[0] is not None:
            voice.append((V2_START if self.v2 else 0.15, clips[0]))
        for i, s in enumerate(self.segs):
            if clips[1 + i] is not None:
                voice.append((s['reveal'] + 0.08, clips[1 + i]))
        if clips[1 + n_r] is not None and n_r >= 3:
            voice.append((self.segs[-1]['start'] + 0.05, clips[1 + n_r]))
        if clips[2 + n_r] is not None:
            voice.append((self.v2_cta_at if self.v2 else self.outro_start + 0.2, clips[2 + n_r]))
        fx = []
        wh = sound.whoosh()
        tk, tkh = sound.tick(), sound.tick(high=True)
        for s in self.segs:
            if s['start'] > 0:
                fx.append((s['start'] - 0.05, wh, 0.35))
            q = s['reveal'] - s['start']
            k = 0.0
            while k < q - 0.05:
                last = (q - k) <= 1.0
                fx.append((s['start'] + k, tkh if last else tk, 0.5 if last else 0.38))
                k += 0.5 if not last else 0.25
            fx.append((s['reveal'], sound.ding(), 0.6))
            fx.append((s['reveal'] + 0.02, sound.pop(), 0.35))
        if self.mid_cta():   # the one action line slides in with a soft pop
            fx.append((self.mid_cta()['t'], sound.pop(), 0.22))
        if self.v2:
            fx.append((self.v2_cta_at, sound.pop(), 0.35))
        else:
            fx.append((self.outro_start, wh, 0.4))
            fx.append((self.outro_start + 0.1, sound.chime(), 0.5))
        m = sound.music(self.duration, seed=self.plan.get('seed') or 0,
                        bpm=self.rng.choice([104, 108, 112, 116, 120])) if self.use_music else None
        out = sound.mix(self.duration, fx, voice, m)
        return self.v2_finish_audio(out) if self.v2 else out

    # ── frames ──
    def draw_header(self, frame, i, t_local, t):
        # title + subtitle stay; the level pill pops on every new round
        ta = self.v2_title_alpha(t)
        put(frame, self.title, W / 2, 262, a=ta)
        put(frame, self.subtitle, W / 2, 352, a=ta)
        if i is not None:
            s = ease_out_back((t_local + self.pop_offset) / 0.3)
            put(frame, self.levels[i], W / 2, 436, s=0.6 + 0.4 * s, a=ta)
            self.draw_progress(frame, i)

    def draw_progress(self, frame, i):
        n = len(self.plan['rounds'])
        seg_w, gap, y = 118, 16, 512
        total = n * seg_w + (n - 1) * gap
        d = ImageDraw.Draw(frame)
        x = (W - total) / 2
        for k in range(n):
            col = self.accent + (255,) if k < i else (WHITE + (255,) if k == i else (255, 255, 255, 45))
            d.rounded_rectangle([x, y, x + seg_w, y + 14], radius=7, fill=col)
            x += seg_w + gap

    def draw_single(self, frame, i, t_local, seg):
        q = seg['reveal'] - seg['start']
        cy = {'capital': 880, 'shape': 880}.get(self.fmt, 900)
        pop_in = ease_out_back((t_local + self.pop_offset) / 0.32)
        s = 0.86 + 0.14 * pop_in
        if t_local < q:
            put(frame, self.cards_q[i], W / 2, cy, s=s)
            self.draw_timer(frame, q - t_local, q)
        else:
            rt = t_local - q
            if self.fmt == 'shape':
                blend = clamp(rt / 0.25)
                put(frame, self.cards_q[i], W / 2, cy, a=1 - blend)
                put(frame, self.cards_a[i], W / 2, cy, a=blend)
            else:
                bump = 1 + 0.05 * math.sin(clamp(rt / 0.3) * math.pi)
                put(frame, self.cards_a[i], W / 2, cy, s=bump)
            ps = ease_out_back(rt / 0.3)
            put(frame, self.answers[i], W / 2, 1320, s=max(0.01, ps))
            if self.subs[i] is not None and rt > 0.18:
                put(frame, self.subs[i], W / 2, 1440 + 20 * (1 - ease_out_cubic((rt - 0.18) / 0.25)), a=clamp((rt - 0.18) / 0.2))

    def draw_pair(self, frame, i, t_local, seg):
        r = self.plan['rounds'][i]
        L = self.pair_layers[i]
        q = seg['reveal'] - seg['start']
        xs = (292, 788)
        cy = 860
        pop_in = ease_out_back((t_local + self.pop_offset) / 0.32)
        win = 0 if r['winner'] == 'left' else 1
        for k in range(2):
            s_in = 0.86 + 0.14 * pop_in
            if t_local < q:
                put(frame, L['q'][k], xs[k], cy, s=s_in)
                put(frame, L['names'][k], xs[k], 1150)
            else:
                rt = t_local - q
                g = ease_out_cubic(rt / 0.55)
                s = 1 + (L['true_scale'][k] - 1) * g if self.fmt == 'bigger' else 1.0
                img = L['a'][k] if self.fmt == 'bigger' and rt > 0.12 else L['q'][k]
                alpha = 1.0 if k == win else 1 - 0.45 * clamp(rt / 0.3)
                put(frame, img, xs[k], cy, s=max(0.02, s), a=alpha)
                put(frame, L['names'][k], xs[k], 1150, a=alpha)
                if self.fmt == 'bigger':
                    put(frame, L['labels'][k], xs[k], 1242, a=clamp((rt - 0.3) / 0.25))
                else:
                    side = r['left'] if k == 0 else r['right']
                    val = (side.get('population') or 0) * ease_out_cubic(rt / 0.7)
                    lab = pill(fmt_num(val), 50, WHITE if k == win else (200, 205, 220), max_w=460)
                    put(frame, lab, xs[k], 1242, a=clamp(rt / 0.15))
                if k == win and rt > 0.25:
                    put(frame, L['check'], xs[k] + 150, cy - 170, s=ease_out_back((rt - 0.25) / 0.3))
        if t_local < q:
            put(frame, L['vs'], W / 2, cy, s=0.8 + 0.2 * pop_in)
            self.draw_timer(frame, q - t_local, q, y=1345)

    def draw_timer(self, frame, remaining, total, y=1330):
        frac = clamp(remaining / total)
        last = remaining <= 1.0
        col = (255, 72, 96) if last else self.accent
        pulse = 1 + 0.06 * max(0.0, 1 - ((total - remaining) % 1.0) / 0.25)
        rg = ring(self.ring_size, frac, col)
        put(frame, rg, W / 2, y, s=pulse)
        num = text_layer(str(max(1, math.ceil(remaining - 1e-6))), 104, fill=WHITE, stroke=0)
        put(frame, num, W / 2, y + 2, s=pulse)

    def draw_outro(self, frame, t):
        o = self.outro_layers
        a = ease_out_back(t / 0.35)
        put(frame, o['l1'], W / 2, 640, s=max(0.01, a))
        put(frame, o['l2'], W / 2, 780, s=max(0.01, ease_out_back((t - 0.08) / 0.35)))
        pulse = 1 + 0.05 * math.sin(t * 2 * math.pi * 1.6)
        put(frame, o['score'], W / 2, 1030, s=max(0.01, ease_out_back((t - 0.2) / 0.4)) * pulse)
        put(frame, o['cta'], W / 2, 1280, s=max(0.01, ease_out_back((t - 0.45) / 0.35)))
        put(frame, o['follow'], W / 2, 1400, a=clamp((t - 0.7) / 0.3))

    def frame_at(self, t):
        off = int(t * 14) % self.map_w
        frame = self.bg.crop((off, 0, off + W, H))
        draw_watermark(frame, t, self.cta_avoid(t))
        if t >= self.outro_start:
            put(frame, self.title, W / 2, 262, a=1 - clamp((t - self.outro_start) / 0.25))
            self.draw_outro(frame, t - self.outro_start)
            return frame
        seg = next((s for s in self.segs if t < s['end']), self.segs[-1])
        i = seg['i']
        tl = t - seg['start']
        self.pop_offset = 0.35 if i == 0 else 0.0  # frame 0 is the feed thumbnail: no pop-in
        self.draw_header(frame, i, tl, t)
        if self.kind == 'single':
            self.draw_single(frame, i, tl, seg)
        else:
            self.draw_pair(frame, i, tl, seg)
        return frame

    # ── output ──
    def render(self, out_path):
        t0 = time.time()
        lines = self.check_lines(self.voice_lines())
        clips = sound.tts_lines(lines, voices=[self.voice_name] if self.voice_name else None,
                                workdir=self.workdir) if self.use_voice else [None] * len(lines)
        n_r = len(self.plan['rounds'])
        answer_durs = [(len(c) / sound.SR) if c is not None else 0 for c in clips[1:1 + n_r]]
        sec = lambda c: (len(c) / sound.SR) if c is not None else 0.0  # noqa: E731
        self.build_timeline(answer_durs, intro_d=sec(clips[0]), outro_d=sec(clips[2 + n_r]))
        self.prepare()
        self.bg, self.map_w = build_background(self.fmt, self.rng)
        audio = self.make_audio(clips)
        wav = os.path.join(self.workdir, 'audio.wav')
        sound.write_wav(wav, audio)
        cmd = ['ffmpeg', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{W}x{H}', '-r', str(FPS),
               '-i', '-', '-i', wav, '-c:v', 'libx264', '-preset', 'medium', '-crf', '19', '-pix_fmt', 'yuv420p',
               '-profile:v', 'high', '-c:a', 'aac', '-b:a', '192k', '-ar', '44100', '-shortest',
               '-movflags', '+faststart', out_path]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        n = int(round(self.duration * FPS))
        for k in range(n):
            proc.stdin.write(self.final_frame(k / FPS).convert('RGB').tobytes())
        proc.stdin.close()
        if proc.wait() != 0:
            raise RuntimeError('ffmpeg failed')
        return {'duration': round(self.duration, 2), 'frames': n, 'renderSec': round(time.time() - t0, 1),
                'voice': sum(c is not None for c in clips), 'voiceLines': len(clips),
                'spoken': self.spoken, 'screen': list(TITLE.get(self.fmt, ()))}

    def check_lines(self, lines):
        """Topic / format consistency (core/quiz/line_check.py): a failing line becomes the format's plain line, else silence."""
        import line_check
        rounds = self.plan['rounds']
        n = len(rounds)
        names = [str(r.get('answer') or '') for r in rounds]
        self.spoken = []
        for k, line in enumerate(lines):
            m = {'slot': 'intro' if k == 0 else f'reveal {k}' if k <= n else 'last' if k == n + 1 else 'outro', 'kind': 'narration'}
            if 1 <= k <= n and names[k - 1]:
                m['name'], m['others'] = names[k - 1], [x for j, x in enumerate(names) if j != k - 1 and len(x) >= 4]
            p = line_check.problems(self.plan, line, m['kind'], m.get('name'), m.get('others') or ())
            if line and p:
                print(f"line check: {m['slot']} {line!r} dropped: {'; '.join(p)}", file=sys.stderr)
                line = {0: INTRO_LINE.get(self.fmt), n + 1: 'Last one!', n + 2: 'Drop your score in the comments!'}.get(k) or f"{m.get('name')}!"
                if line_check.problems(self.plan, line, m['kind'], m.get('name'), m.get('others') or ()):
                    line = None
                lines[k] = line
            if line:
                self.spoken.append({**m, 'line': line})
        return lines


# narrator settings of the quiz channel's CI run (.github/workflows/quiz-channel.yml env); --ci-voice applies them locally
CI_VOICE_ENV = {'TTS_ENGINE': 'kokoro', 'CHATTERBOX_EXAGGERATION': '0.3', 'CHATTERBOX_CFG': '0.6',
                'KOKORO_VOICE': 'am_onyx', 'KOKORO_PITCH': '0', 'KOKORO_SPEED': '0.94'}


def _check_voice(args, info):
    """--ci-voice: every narrator line must be voiced, by the channel's engine."""
    info['ttsEngine'] = sound.LAST_ENGINE
    if args.ci_voice and not args.no_voice:
        if info.get('voice', 0) < info.get('voiceLines', 0) or not str(sound.LAST_ENGINE or '').startswith(os.environ.get('TTS_ENGINE', 'kokoro')):
            print(json.dumps({'ok': False, 'reason': f"narrator incomplete: {info.get('voice')}/{info.get('voiceLines')} lines, "
                                                     f"engine {sound.LAST_ENGINE}"}), flush=True)
            sys.exit(2)


# the Asian pop culture formats (render_pop.py); kept here so the CLI does not import it for geography runs
POP = ('emoji', 'trivia', 'wyr', 'city', 'character', 'idol', 'opening', 'cityphoto', 'vtuber', 'duel', 'scene', 'voice', 'song',
       'silhouette', 'eyes', 'outfit', 'nightcity', 'cuisine')


def main():
    # JSON result must survive non-UTF-8 consoles (Windows cp932/cp1252)
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument('--format', default='flag', choices=planner.FORMATS + POP)
    ap.add_argument('--plan-file', default=None, help='render this plan (JSON) instead of planning one')
    ap.add_argument('--topic', default=None, help='pop formats: topic (anime, kpop song, kpop, vtubers, ...)')
    ap.add_argument('--country', default=None, help='city format: CN, JP or KR')
    ap.add_argument('--out', required=True)
    ap.add_argument('--seed', type=int, default=None)
    ap.add_argument('--theme', default='world')
    ap.add_argument('--avoid', default='')
    ap.add_argument('--rounds', type=int, default=None, help='3 (quick) .. 5; pair formats max 4')
    ap.add_argument('--no-voice', action='store_true')
    ap.add_argument('--no-music', action='store_true')
    ap.add_argument('--voice', default=None)
    ap.add_argument('--ci-voice', action='store_true',
                    help='local review renders: the channel narrator exactly as in .github/workflows/quiz-channel.yml '
                         '(Chatterbox + narrator-ref.wav, Kokoro am_onyx fallback); fails when a line is left unvoiced. '
                         'Run it with a Python that has chatterbox-tts + kokoro-onnx (e.g. %%TEMP%%/ttsvenv)')
    ap.add_argument('--frame', type=float, default=None, help='only save a PNG of this timestamp')
    ap.add_argument('--anim-bg', action='store_true', help='pop quiz: animated looping background (spinning LED globe + theme motion; cached)')
    ap.add_argument('--edition', default=None, help='themed edition from core/quiz/themes.json (beach, halloween, ...)')
    args = ap.parse_args()
    if args.anim_bg:
        os.environ['POP_ANIM_BG'] = '1'
    if args.ci_voice:
        for k, v in CI_VOICE_ENV.items():
            os.environ.setdefault(k, v)
        if not os.environ.get('KOKORO_DIR'):
            tmp_k = os.path.join(os.environ.get('TEMP', ''), 'kokoro')
            if os.path.exists(os.path.join(tmp_k, 'kokoro-v1.0.onnx')):
                os.environ['KOKORO_DIR'] = tmp_k
    seed = args.seed if args.seed is not None else random.randint(1, 10 ** 9)
    avoid = [x.strip().upper() for x in args.avoid.split(',') if x.strip()]
    pop_plan = None
    if args.plan_file:
        with open(args.plan_file, encoding='utf-8') as f:
            pop_plan = json.load(f)
        pop_plan.setdefault('seed', seed)
    elif args.format in POP:
        from render_pop import plan_from_bank
        pop_plan = plan_from_bank(args.format, topic=args.topic, seed=seed, n=args.rounds, country=args.country, edition=args.edition)
    if pop_plan is not None and pop_plan['format'] in POP:
        from render_pop import PopRenderer, gradient_bg
        r = PopRenderer(pop_plan, voice=not args.no_voice, music=not args.no_music, voice_name=args.voice)
        if args.frame is not None:
            if r.fmt in ('opening', 'scene', 'voice', 'song'):
                r._load_clips()
            elif r.fmt == 'emoji':
                r._load_emoji_media()
            elif r.fmt == 'wyr':
                r._load_wyr_media() if r.wyr_clips else r._load_wyr_photos()
            elif r.fmt == 'trivia':
                r._load_trivia_visuals()
            n = len(r.plan['rounds'])
            r.build_pop_timeline([0.0] * n, [1.0] * n, intro_d=1.5 if r.fmt in ('opening', 'scene', 'voice', 'song') else 0.0)
            r.prepare_pop()
            r.bg = gradient_bg(*r.pal, split=r.fmt == 'wyr')
            r.final_frame(args.frame).convert('RGB').save(args.out)
            print(json.dumps({'ok': True, 'path': args.out}, ensure_ascii=False))
            return
        info = r.render(args.out)
        _check_voice(args, info)
        clean = {**r.plan, 'rounds': [{k: v for k, v in x.items() if not k.startswith('_')} for x in r.plan['rounds']]}
        for x in clean['rounds']:
            x.pop('match', None)  # search rules: not needed downstream
        print(json.dumps({'ok': True, 'path': os.path.abspath(args.out), **info, 'plan': clean}, ensure_ascii=False))
        return
    if pop_plan is not None:
        args.format = pop_plan['format']
    p = planner.make_plan(args.format, seed=seed, avoid=avoid, theme=args.theme, rounds=args.rounds)
    if len(p['rounds']) < 3:
        print(json.dumps({'ok': False, 'reason': 'not enough questions', 'plan': p}))
        sys.exit(1)
    r = QuizRenderer(p, voice=not args.no_voice, music=not args.no_music, voice_name=args.voice)
    if args.frame is not None:
        r.build_timeline([1.0] * len(p['rounds']))
        r.prepare()
        r.bg, r.map_w = build_background(r.fmt, r.rng)
        r.final_frame(args.frame).convert('RGB').save(args.out)
        print(json.dumps({'ok': True, 'path': args.out, 'plan': p}))
        return
    info = r.render(args.out)
    _check_voice(args, info)
    print(json.dumps({'ok': True, 'path': os.path.abspath(args.out), **info, 'plan': p}, ensure_ascii=False))


if __name__ == '__main__':
    main()
