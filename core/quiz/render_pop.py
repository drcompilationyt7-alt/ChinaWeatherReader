"""
Asian pop culture quiz formats for the quiz channel, drawn with the same
engine as render_quiz.py:

  emoji   guess the anime / K-pop song from 4 emojis; the reveal plays the real song (the
          anime's opening / the track) with a clip of the opening or music video      (5 rounds)
  trivia  multiple choice, question read out loud            (5 rounds)
  wyr     would you rather, split screen, "but..." twists; after each timer the narrator
          reveals HIS pick with a real photo of it (never invented stats)    (4 rounds)
  song    guess the song (K-pop, anime, J-pop, C-pop) from its hook; the reveal plays on
          with the music video / creditless opening                           (5 rounds)
  city    guess the city from a dot on the country map       (5 rounds)
  character  guess the anime character: blurred, zoomed image that sharpens
  idol       guess the K-pop idol from a photo (same reveal)
  opening    guess the anime from 3.5 s of its opening (vinyl + visualizer)
  cityphoto  guess the Asian city from a photo (same blur-to-sharp reveal, photo never cropped)
  nightcity  the same from a NIGHT skyline photo (night-city-photos.json, reviewed nightly-mining finds)
  cuisine    guess the dish from a photo (cuisine.json: Commons photos, dish + country; same reveal)
  vtuber     guess the VTuber from their official portrait (same reveal, head-and-shoulders crop)
  duel       two AniList characters side by side, a question, then who fans actually
             picked (AniList favourites, both counts shown)            (4 rounds)
  scene      guess the anime from 4 s of its creditless opening, played in a 16:9 card
  voice      guess the character from 3 s of their voice (hidden card + soundwave)

A plan is a dict {format, topic, theme, rounds: [...]} built by
pipeline/pop-quiz-content.js (or plan_from_bank() below for local tests).

Clip rounds (opening, scene, voice, song) never put the narrator on top of the clip: each
round's lines come first, then the clip starts and the countdown runs with it, and the clip
lasts until the reveal. Music that plays on under a reveal line is pulled down 15 dB while
the narrator talks (make_pop_audio logs every placement and checks it).
"""
import json
import math
import os
import random
import re
import sys
import textwrap

import numpy as np
from PIL import Image, ImageDraw

import quiz_emoji as emj
import geo
import line_check
import media
import sound
from PIL import ImageFilter
from render_quiz import (FPS, H, NAVY, W, WHITE, QuizRenderer, clamp, ease_out_back, ease_out_cubic, font, pill,
                         put, ring, text_layer, with_shadow, flag_card, fmt_num, draw_watermark, faded,
                         V2_START, V2_TAIL, V2_CTA_MIN, V2_OUTRO_POOL, V2_PLAIN_HOOKS, MID_CTA_DELAY, MID_CTA_LEN,
                         MID_CTA_TAIL, tier_text)
V2_SPOKEN_Q = ('trivia', 'wyr', 'duel')   # POP_HOOK_V2: the question itself is the hook (no intro line before it)
V2_NO_FANS = ('city', 'cityphoto', 'nightcity', 'cuisine')   # hooks without "fans" for places / food

HERE = os.path.dirname(os.path.abspath(__file__))
BANK = os.path.join(HERE, 'assets', 'pop-bank.json')

# silhouette / eyes / outfit: precomputed masks, crops and gate results (character-extras.json + assets/pop2/); behind POP_NEW_FORMATS=1 in the pipeline
EXTRA_FORMATS = ('silhouette', 'eyes', 'outfit')
POP_FORMATS = ('emoji', 'trivia', 'wyr', 'city', 'character', 'idol', 'opening', 'cityphoto', 'vtuber', 'duel', 'scene', 'voice',
               'song', 'nightcity', 'cuisine') + EXTRA_FORMATS
MEDIA_FORMATS = ('character', 'idol', 'opening', 'cityphoto', 'vtuber', 'duel', 'scene', 'voice', 'song', 'nightcity', 'cuisine') + EXTRA_FORMATS
CLIP_FORMATS = ('opening', 'scene', 'voice', 'song')  # fetched from YouTube at render time, with spare candidates
GOLD = (255, 214, 0)
GREEN = (46, 204, 113)
PINK = (255, 92, 170)

PALETTE = {  # (top, bottom, accent)
    'emoji': ((58, 8, 64), (150, 28, 110), GOLD),
    'trivia': ((18, 10, 58), (72, 32, 150), (0, 229, 255)),
    'wyr': ((150, 22, 40), (20, 70, 170), WHITE),
    'city': ((70, 6, 16), (150, 24, 36), GOLD),
    'character': ((22, 8, 44), (96, 24, 96), GOLD),
    'idol': ((44, 6, 52), (170, 40, 120), (255, 170, 220)),
    'opening': ((6, 10, 40), (30, 44, 130), (0, 229, 255)),
    'cityphoto': ((6, 34, 52), (18, 100, 130), GOLD),
    'nightcity': ((4, 6, 26), (28, 22, 84), (255, 200, 90)),
    'cuisine': ((60, 16, 8), (170, 60, 24), (255, 226, 120)),
    'vtuber': ((26, 12, 66), (70, 50, 180), (130, 225, 255)),
    'duel': ((48, 6, 24), (120, 20, 60), GOLD),
    'scene': ((10, 6, 26), (58, 18, 84), (255, 110, 180)),
    'voice': ((4, 26, 38), (10, 84, 104), (70, 255, 200)),
    'song': ((28, 4, 40), (124, 22, 84), (255, 196, 64)),
    'silhouette': ((30, 10, 70), (200, 64, 120), (255, 214, 0)),
    'eyes': ((6, 28, 56), (16, 110, 136), (120, 240, 255)),
    'outfit': ((58, 10, 50), (176, 54, 110), (255, 190, 225)),
}
SONG_TYPE = {'kpop': 'K-POP', 'anime': 'ANIME SONG', 'jpop': 'J-POP', 'cpop': 'C-POP'}
CITY_COUNTRY = {'CN': ('CHINA', '156', (160, 20, 30), GOLD), 'JP': ('JAPAN', '392', (150, 20, 50), WHITE),
                'KR': ('KOREA', '410', (18, 50, 130), (255, 90, 90))}
# duel: questions asked per pair (neutral ones fit any pair; the rest need both characters to be 16+)
DUEL_NEUTRAL = ['Who would you trust to protect you?', 'Who wins in a fight?', "Who's the better teacher?",
                'Who would you rather go on an adventure with?']
DUEL_ADULT = ['Who would you rather have as your roommate?']
DUEL_W, DUEL_H = 420, 520
SCENE_W, SCENE_H = 960, 540

TOPIC_TITLE = {
    'emoji': {'anime': ('GUESS THE ANIME', 'FROM THE EMOJIS'), 'kpop song': ('GUESS THE K-POP SONG', 'FROM THE EMOJIS'),
              'jpop song': ('GUESS THE J-POP SONG', 'FROM THE EMOJIS'),
              'kdrama': ('GUESS THE K-DRAMA', 'FROM THE EMOJIS'), 'anime character': ('GUESS THE CHARACTER', 'FROM THE EMOJIS')},
    'trivia': {'kpop': ('K-POP QUIZ', 'HOW MANY CAN YOU GET?'), 'anime': ('ANIME QUIZ', 'EASY TO IMPOSSIBLE'),
               'vtubers': ('VTUBER QUIZ', 'HOW MANY CAN YOU GET?'), 'cdrama': ('C-DRAMA & MOVIE QUIZ', 'EASY TO IMPOSSIBLE'),
               'cities': ('ASIAN CITIES QUIZ', 'EASY TO IMPOSSIBLE'), 'food': ('ASIAN FOOD QUIZ', 'EASY TO IMPOSSIBLE'), 'mixed': ('ASIAN POP QUIZ', 'EASY TO IMPOSSIBLE')},
    'character': {'anime': ('GUESS THE CHARACTER', 'ANIME EDITION')},
    'silhouette': {'anime': ('GUESS THE CHARACTER', 'BY THEIR SILHOUETTE')},
    'eyes': {'anime': ('GUESS THE CHARACTER', 'BY THEIR EYES')},
    'outfit': {'anime': ('GUESS THE CHARACTER', 'BY THEIR OUTFIT')},
    'idol': {'kpop': ('GUESS THE K-POP IDOL', 'HOW MANY DO YOU KNOW?')},
    'opening': {'anime': ('GUESS THE ANIME', 'FROM ITS OPENING')},
    'cityphoto': {'asia': ('GUESS THE CITY', 'FROM ONE PHOTO')},
    'nightcity': {'asia': ('GUESS THE CITY', 'BY NIGHT')},
    'cuisine': {'food': ('GUESS THE DISH', 'ASIAN FOOD EDITION')},
    'vtuber': {'vtubers': ('GUESS THE VTUBER', 'EASY TO IMPOSSIBLE')},
    'duel': {'anime': ('WHO WOULD YOU PICK?', 'THEN SEE WHO FANS PICKED')},
    'scene': {'anime': ('GUESS THE ANIME', 'FROM A 4 SECOND SCENE')},
    'voice': {'anime': ('GUESS THE CHARACTER', 'FROM THEIR VOICE')},
    'song': {'kpop': ('GUESS THE K-POP SONG', 'IN 3 SECONDS'), 'anime': ('GUESS THE ANIME SONG', 'IN 3 SECONDS'),
             'mixed': ('GUESS THE SONG', 'K-POP, ANIME & J-POP')},
    'wyr': {'anime': ('WOULD YOU RATHER', 'ANIME EDITION'), 'kpop': ('WOULD YOU RATHER', 'K-POP EDITION'),
            'food': ('WOULD YOU RATHER', 'ASIAN FOOD EDITION'), 'cities': ('WOULD YOU RATHER', 'ASIA TRAVEL EDITION'),
            'mixed': ('WOULD YOU RATHER', 'ASIA EDITION')},
}
INTRO = {'emoji': {'anime': 'Guess the anime from the emojis!', 'kpop song': 'Guess the K-pop song from the emojis!',
                   'jpop song': 'Guess the J-pop song from the emojis!',
                   'kdrama': 'Guess the K-drama from the emojis!', 'anime character': 'Guess the character from the emojis!'},
         'trivia': 'How many can you get right?', 'wyr': None, 'city': 'Guess the city from the map!',
         'character': 'Guess the anime character!', 'idol': 'Guess the K-pop idol!', 'opening': 'Guess the anime from its opening!',
         'cityphoto': 'Guess the city from the photo!', 'nightcity': 'Guess the city by night!', 'cuisine': 'Guess the dish!',
         'vtuber': 'Guess the VTuber!', 'duel': 'Pick one, then see who the fans picked.',
         'scene': 'Guess the anime from one scene!', 'voice': 'Guess the character by their voice!', 'song': 'Guess the song!',
         'silhouette': 'Guess the character by their silhouette!', 'eyes': 'Guess the character by their eyes!',
         'outfit': 'Guess the character by their outfit!'}

# Varied, conversational narration: the same fixed line every video is what
# makes TTS channels feel robotic (and "repetitive" to YouTube's classifiers).
INTRO_POOL = {
    'character': ['Guess the anime character!', 'Okay, real otakus only. Who is this?', 'Name the character before it unblurs!',
                  "Let's see how much anime you've actually watched."],
    'silhouette': ['Guess the character by their silhouette!', 'Shadows only. Who is this?', 'Name the character from the shadow!',
                   'Only a silhouette. Can you name them?'],
    'eyes': ['Guess the character by their eyes!', 'Just the eyes. Who is this?', 'Name the character from their eyes!',
             'One look at the eyes. Who is it?'],
    'outfit': ['Guess the character by their outfit!', 'Only the outfit. Who wears this?', 'Name the character from the costume!',
               'Fashion check. Whose outfit is this?'],
    'idol': ['Guess the K-pop idol!', 'Real K-pop fans get these instantly.', 'Name the idol before the photo clears up!'],
    # clip formats: one short line (the first clip waits for it)
    'opening': ['Guess the anime from its opening!', 'Headphones on. Name the anime!', 'Name the anime from its opening!'],
    'emoji': None, 'trivia': ['How many can you get right?', "Let's see if you're a real fan.", '{N} questions. No cheating.'],
    'city': ['Guess the city from the map!', 'Where is this dot? Name the city.', 'Map nerds, this one is for you.'],
    'nightcity': ['Guess the city by night!', 'City lights only. Which city is this?', 'Night skyline. Name the city!'],
    'cuisine': ['Guess the dish!', 'Hungry yet? Name the dish!', 'Food nerds, name the dish before it unblurs!'],
    'cityphoto': ['Guess the city from the photo!', 'Which Asian city is this?', 'Travel nerds, name the city before it unblurs!',
                  'One photo. Name the city.'],
    'vtuber': ['Guess the VTuber!', 'Chat, who is this?', 'Real VTuber fans get these instantly.', 'Name the VTuber before it unblurs!'],
    'duel': ['Pick one. Then see who the fans picked.', 'Who would you pick? The fans already voted.',
             "Two characters, one pick. Let's see if you agree with the fans."],
    'scene': ['Guess the anime from one scene!', 'One scene. Name the anime!'],
    'voice': ['Guess the character by their voice!', 'Who is talking? Name them!', 'Close your eyes. Who is this?'],
    'song': ['Guess the song!', 'Headphones on. Name the song!', 'Name the song in three seconds!'],
}
# themed editions: the theme's own intro / outro lines are about characters ("Guess who's in costume!"); every other format
# gets "<Edition> edition!" + its own intro (2026-10-23 audit: an emoji / trivia / wyr / duel edition said "Guess who's ...")
EDITION_LINE_FORMATS = ('character', 'silhouette', 'eyes', 'outfit')
NUM_WORD = {1: 'one', 2: 'two', 3: 'three', 4: 'four', 5: 'five', 6: 'six', 7: 'seven', 8: 'eight'}
REVEAL_POOL = ['{a}!', "It's {a}!", 'That was {a}.', '{a}. Did you get it?', 'Easy. {a}!']


def reveal_pool(r):
    """'Easy.' only on an easy round (it came out on hard rounds too)."""
    return REVEAL_POOL if int(r.get('difficulty', 2) or 2) <= 1 else [x for x in REVEAL_POOL if not x.startswith('Easy')]


def bar_rect(d, box, radius, fill):
    """A rounded bar. Pillow 9.5 raises 'y1 must be greater than or equal to y0' for heights just over 2 * radius
    (2026-11-13: the longer song snippets hit one in a quiet moment and the render died), so then a smaller radius."""
    for r in (radius, radius - 2, 0):
        try:
            return d.rounded_rectangle(box, radius=r, fill=fill) if r > 0 else d.rectangle(box, fill=fill)
        except ValueError:
            continue


SONG_REVEAL_POOL = ['{t}, by {a}!', "It's {t}, by {a}!", 'That was {t}, by {a}.', '{t}! By {a}.']
# the narrator spells out all-caps words ('BLACKPINK' came out letter by letter): names are title-cased
# for speech, except real acronyms; a few names need their own spelling
SAY_KEEP = {'BTS', 'TXT', 'SAO', 'JJK', 'MHA', 'AOT', 'OST', 'NCT', 'DJ', 'TV', 'UK', 'USA'}
SAY_FIX = {'C.C.': 'Cee Cee', 'IVE': "I've", '(G)I-DLE': 'G-I-DLE', 'HUNTR/X': 'Huntrix', 'APT.': 'A.P.T.', 'TT': 'T.T.'}


def speakable(text):
    """'Pink Venom (BLACKPINK)' -> 'Pink Venom (Blackpink)', 'ONE PIECE' -> 'One Piece', 'PSY' -> 'Psy'."""
    out = []
    letters = re.sub(r'[^A-Za-zÀ-ÿ]', '', str(text or ''))
    shout = len(letters) >= 3 and letters.isupper()  # 'DAN DA DAN': every word, short ones too
    for tok in str(text or '').split(' '):
        if tok in SAY_FIX:
            out.append(SAY_FIX[tok])
            continue
        core = re.sub(r'[^A-Za-zÀ-ÿ]', '', tok)
        if (len(core) >= 3 or (shout and core)) and core.isupper() and core not in SAY_KEEP:
            tok = re.sub(r'[A-Za-zÀ-ÿ]+', lambda m: m.group(0).capitalize(), tok)
        out.append(tok)
    return ' '.join(out)
PICK_POOL = ["I'm picking {x}. {why}", "I'd go {x}. {why}", 'My pick? {x}. {why}']
LAST_POOL = ['Last one. This one is evil.', 'Final round. Good luck.', 'Last one, and it gets hard.']
OUTRO_POOL = ['How many did you get? Comment your score!', 'Be honest. How many did you get?', 'Drop your score in the comments!']
DUEL_OUTRO = ['How many times did you agree with the fans? Comment below!', 'Did the fans get it right? Tell me below!']

Q_MIN = {'emoji': 4.0, 'trivia': 4.5, 'wyr': 4.2, 'city': 3.0, 'character': 4.0, 'idol': 4.0, 'opening': 4.3,
         'cityphoto': 4.2, 'nightcity': 4.2, 'cuisine': 4.2, 'vtuber': 4.0, 'duel': 4.8, 'scene': 4.7, 'voice': 4.4, 'song': 4.0,
         'silhouette': 4.0, 'eyes': 4.2, 'outfit': 4.2}
R_MIN = {'emoji': 1.9, 'trivia': 1.6, 'wyr': 2.0, 'city': 1.8, 'character': 1.9, 'idol': 1.9, 'opening': 2.1,
         'cityphoto': 2.3, 'nightcity': 2.3, 'cuisine': 2.3, 'vtuber': 1.9, 'duel': 2.8, 'scene': 2.1, 'voice': 2.1, 'song': 3.2,
         'silhouette': 2.2, 'eyes': 2.5, 'outfit': 2.5}
CLIP_AT = 0.35      # rounds without a narrator line: the card pops in, then the clip (and the countdown) starts
CLIP_GAP = 0.25     # after a narrator line, this much silence before the clip
# owner 2026-11-10 (guess the song / the opening): "when u show the correct song play the opening or music video and for guessing
# and showing give more time compared to other since listening to a longer snippet is more satisfying than a random quick snippet"
SONG_GUESS = float(os.environ.get('POP_SONG_GUESS_SEC', '5.0'))    # song / opening: the snippet before the reveal (owner 2026-11-13 after the samples: 9 s too long, 5 s)
SONG_REVEAL = float(os.environ.get('POP_SONG_REVEAL_SEC', '10.0'))  # the answer's music video / opening plays on this long (was 6 s; owner 2026-11-13: 10 s, get the vibe)
SONG_FETCH = SONG_GUESS + SONG_REVEAL + 1.0                        # seconds fetched per song / opening round
CLIP_WINDOW = {'opening': SONG_GUESS, 'scene': 4.0, 'song': SONG_GUESS}  # the countdown = how long the clip plays before the reveal
CLIP_FETCH = 8.5    # seconds of audio fetched per clip: the countdown plus the music under the reveal
REVEAL_MEDIA = 3.4  # song / emoji reveals with the real song: at least this long (the music plays on)
REVEAL_SAY_AT = 0.12  # reveal line starts this long after the reveal hit
DUCK = 10 ** (-15 / 20)  # music under the narrator's reveal line: -15 dB
EMOJI_MEDIA_BUDGET = 150.0  # seconds for all emoji-reveal fetches (then: plain reveals)
CLIP_BUDGET = float(os.environ.get('POP_CLIP_BUDGET', '420'))  # seconds for all clip fetches of a clip quiz (was 300; 2026-11-11
#                                                               the opening rounds also cut their reveal video, songs fetch 14 s)
CARD_W, CARD_H = 580, 640
TRIVIA_SPARES = [2, 1, 3, 2]   # trivia: spare questions in case a reveal picture cannot be fetched
TRIVIA_PIC_AT = 0.55   # trivia reveal: seconds of the green answer before the picture of it pops in
TRIVIA_PIC_Y = 905     # centre of the reveal picture (max 900 x 600, so it spans ~605..1205)
TRIVIA_ANS_Y = 1330    # where the green answer settles under the picture (the other formats' answer line)


def wrap_lines(text, size, max_w, max_lines=3, min_size=40):
    """Split text into lines that fit max_w, shrinking the font if needed."""
    while True:
        f = font(size)
        words, lines, cur = text.split(), [], ''
        for w in words:
            t = (cur + ' ' + w).strip()
            if f.getbbox(t)[2] <= max_w or not cur:
                cur = t
            else:
                lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
        if len(lines) <= max_lines or size <= min_size:
            return lines, size
        size -= 6


def text_block(text, size, fill=WHITE, stroke=8, max_w=940, max_lines=3, line_gap=8):
    lines, size = wrap_lines(text, size, max_w - 2 * stroke, max_lines)
    imgs = [text_layer(l, size, fill=fill, stroke=stroke, max_w=max_w) for l in lines]
    w = max(i.size[0] for i in imgs)
    h = sum(i.size[1] for i in imgs) - (len(imgs) - 1) * (stroke + 6 - line_gap)
    out = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    y = 0
    for i in imgs:
        out.alpha_composite(i, ((w - i.size[0]) // 2, y))
        y += i.size[1] - (stroke + 6 - line_gap)
    return out


def bar(d, x0, y0, x1, y1, fill):
    """Rounded bar that survives zero width (Pillow needs width > 2 * radius)."""
    r = (y1 - y0) // 2
    if x1 - x0 < 2 * r + 2:
        x1 = x0 + 2 * r + 2
    d.rounded_rectangle([x0, y0, x1, y1], radius=r, fill=fill)


def emoji_img(e, size):
    img = emj.image(e, size)
    if img is None:  # no picture available: fall back to the glyph in the text font
        img = text_layer(e, int(size * 0.7), fill=NAVY, stroke=4, stroke_fill=WHITE)
    return img


def short_title(t, limit=26):
    """'Frieren: Beyond Journey's End' -> 'Frieren' when a title is too long for a small label."""
    t = re.sub(r'\s*\((tv|\d{4})\)$', '', str(t or ''), flags=re.I)  # 'Hunter x Hunter (2011)' -> 'Hunter x Hunter'
    if len(t) <= limit:
        return t
    for sep in (':', ' -', ' – '):
        head = t.split(sep)[0].strip()
        if 3 <= len(head) < len(t):
            return head
    return t


def spoken_count(n):
    """39390 -> '39 thousand' (what the narrator says; the screen shows the exact number)."""
    if n >= 10000:
        return f'{round(n / 1000)} thousand'
    if n >= 1000:
        return f'{n / 1000:.1f} thousand'.replace('.0 ', ' ')
    return str(n)


def age_of(a):
    """AniList age strings ('17-', '15-16 (series)', '6 (self asserted)', '40 Days') -> first number, or None."""
    s = str(a or '')
    if not s or re.search(r'day|week|month', s, re.I):
        return None
    m = re.search(r'\d+', s)
    return int(m.group()) if m else None


def on_backdrop(img, top=(236, 240, 255), bot=(196, 206, 244)):
    """Portraits with a transparent background go on a soft light gradient."""
    if img.mode != 'RGBA' or img.getextrema()[3][0] == 255:
        return img.convert('RGB')
    w, h = img.size
    g = np.zeros((h, w, 3), dtype=np.float32)
    for c in range(3):
        g[:, :, c] = np.linspace(top[c], bot[c], h)[:, None]
    base = Image.fromarray(g.astype(np.uint8), 'RGB').convert('RGBA')
    base.alpha_composite(img)
    return base.convert('RGB')


def fit_contain(img, max_w, max_h):
    """Scale a picture to fit the box, never cropping it (the card takes the picture's shape)."""
    w, h = img.size
    s = min(max_w / w, max_h / h)
    return img.resize((max(2, int(w * s)) // 2 * 2, max(2, int(h * s)) // 2 * 2), Image.LANCZOS)


def gradient_bg(top, bot, accent, split=False, dots_on=True):
    arr = np.zeros((H, W, 3), dtype=np.float32)
    if split:  # would-you-rather: hard split at the "OR"
        arr[:900] = top
        arr[900:] = bot
        shade = np.linspace(0.75, 1.0, H)[:, None, None]
        arr *= shade
    else:
        for c in range(3):
            arr[:, :, c] = np.linspace(top[c], bot[c], H)[:, None]
    if not dots_on:   # animated background: the spinning globe is added by bg_anim
        return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), 'RGB').convert('RGBA')
    dots = np.array(geo.dot_world(2160, 1080, spacing=20, radius=3), dtype=np.float32)[:, :W] / 255.0 * 0.10
    for c in range(3):
        arr[520:1600, :, c] = arr[520:1600, :, c] * (1 - dots) + accent[c] * dots
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), 'RGB').convert('RGBA')


def edition_deco(bg, kind, accent, seed=0, animated=False):
    """Theme decoration on the background: sun + waves, fireworks, moon + bats, snow, hearts, stripes.
    Kept to the top band (y < 200, above the title) and the bottom band (y > 1560, below the answer)."""
    import random as _r
    rng = _r.Random(seed)
    lay = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(lay)
    if kind == 'sun_waves':
        for k, a in enumerate((40, 70, 110, 255)):
            r = 120 - k * 18
            d.ellipse([930 - r, 100 - r, 930 + r, 100 + r], fill=(255, 226, 90, a))
        for k, (y, col) in enumerate(() if animated else ((1620, (255, 255, 255, 70)), (1700, (120, 220, 255, 120)), (1790, (40, 170, 230, 170)), (1860, (20, 120, 200, 210)))):
            pts = [(x, y + 26 * math.sin(x / 95 + k * 1.3)) for x in range(0, W + 20, 20)] + [(W, H), (0, H)]
            d.polygon(pts, fill=col)
    elif kind == 'fireworks':
        for _ in range(0 if animated else 7):
            cx, cy = rng.randrange(60, W - 60), rng.choice([rng.randrange(40, 170), rng.randrange(1600, 1880)])
            col = rng.choice([(255, 200, 80), (255, 110, 160), (120, 220, 255), (190, 255, 120)])
            for k in range(16):
                ang = k * math.pi / 8
                for j in range(3):
                    rr = 30 + j * 22
                    x, y = cx + rr * math.cos(ang), cy + rr * math.sin(ang)
                    d.ellipse([x - 4, y - 4, x + 4, y + 4], fill=col + (200 - j * 50,))
    elif kind == 'moon_bats':
        d.ellipse([850, 20, 1030, 200], fill=(255, 236, 170, 235))
        d.ellipse([890, 10, 1060, 180], fill=(0, 0, 0, 0))
        for _ in range(0 if animated else 9):
            cx, cy = rng.randrange(40, W - 40), rng.choice([rng.randrange(30, 180), rng.randrange(1590, 1880)])
            s_ = rng.uniform(0.6, 1.3)
            pts = [(cx - 40 * s_, cy), (cx - 18 * s_, cy - 12 * s_), (cx, cy + 4 * s_), (cx + 18 * s_, cy - 12 * s_), (cx + 40 * s_, cy), (cx + 10 * s_, cy + 10 * s_), (cx - 10 * s_, cy + 10 * s_)]
            d.polygon(pts, fill=(10, 4, 16, 220))
        for k in range(3):
            cx = 160 + k * 380
            d.ellipse([cx - 60, 1700, cx + 60, 1810], fill=(255, 130, 20, 230))
            d.rectangle([cx - 8, 1686, cx + 8, 1704], fill=(60, 120, 30, 255))
    elif kind == 'snow':
        for _ in range(0 if animated else 170):
            x, y = rng.randrange(0, W), rng.choice([rng.randrange(0, 200), rng.randrange(1560, H), rng.randrange(0, H)])
            r = rng.choice([2, 3, 4, 5])
            d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, rng.randrange(90, 200)))
    elif kind == 'hearts':
        for _ in range(0 if animated else 16):
            cx, cy = rng.randrange(40, W - 40), rng.choice([rng.randrange(30, 180), rng.randrange(1590, 1880)])
            r = rng.randrange(12, 30)
            col = rng.choice([(255, 120, 160), (255, 200, 220), (230, 60, 110)]) + (rng.randrange(120, 220),)
            d.ellipse([cx - r, cy - r, cx, cy], fill=col)
            d.ellipse([cx, cy - r, cx + r, cy], fill=col)
            d.polygon([(cx - r, cy - r / 2), (cx + r, cy - r / 2), (cx, cy + r)], fill=col)
    elif kind == 'stripes':
        for k in range(-4, 14 if not animated else -4):
            x = k * 110
            d.polygon([(x, H), (x + 50, H), (x + 330, 1560), (x + 280, 1560)], fill=accent + (60,))
    out = bg.copy()
    out.alpha_composite(lay)
    return out


class PopRenderer(QuizRenderer):
    def __init__(self, plan, **kw):
        super().__init__({**plan, 'format': 'flag'}, **kw)  # base init needs a known format
        self.plan = plan
        self.fmt = plan['format']
        self.topic = plan.get('topic', 'mixed')
        self.kind = 'pop'
        if self.fmt == 'city':
            iso = plan['rounds'][0]['iso2']
            cname, _, top, acc = CITY_COUNTRY[iso]
            self.pal = (tuple(max(0, c // 3) for c in top), top, acc)
        else:
            self.pal = PALETTE[self.fmt]
        self.edition = plan.get('edition') or None   # themed edition (core/quiz/themes.json)
        if self.edition:
            self.pal = tuple(tuple(c) for c in self.edition['palette'])
        self.accent = self.pal[2]
        self._cards = {}
        self.fetch_log = {}
        self.audio_log = None
        self.clip_at = {}  # round -> seconds into the round when its clip starts
        self._frames = (None, None)  # scene: (round, decoded frames), one round in memory at a time
        self.wyr_clips = self.fmt == 'wyr' and wyr_clips_on()   # POP_WYR_CLIPS: picture split + live-clip reveal
        self.wyr_b_at = {}   # round -> seconds into the round when option B pops in (when the narrator says it)
        self._wstream = (None, None)   # (round, ClipStream) of the pick's clip, one round open at a time
        self._order_rounds()

    def _order_rounds(self):
        """Easy to hard, always: a topic short of hard questions (or a failed opening
        download replaced by a spare) must not put an EASY label after a MEDIUM one."""
        if self.fmt != 'wyr':
            self.plan['rounds'].sort(key=lambda r: int(r.get('difficulty', 2)))

    # ── audio lines ──
    def voice_lines(self):
        rounds = self.plan['rounds']
        intro = INTRO[self.fmt]
        if isinstance(intro, dict):
            intro = intro.get(self.topic, 'Guess it from the emojis!')
        elif INTRO_POOL.get(self.fmt):
            intro = self.rng.choice(INTRO_POOL[self.fmt])
        if intro and '{N}' in intro:   # 'Five questions' said on a 3-round quick cut
            intro = intro.replace('{N}', NUM_WORD.get(len(rounds), str(len(rounds))).capitalize())
        ask, ans = [], []
        for r in rounds:
            if self.fmt == 'trivia':
                ask.append(r['question'])
                ans.append(f"{r['options'][r['answer']]}!")
            elif self.fmt == 'wyr':
                ask.append(f"Would you rather {r['a'][0].lower() + r['a'][1:]}, or {r['b'][0].lower() + r['b'][1:]}?")
                side = wyr_side(r)
                if side and r.get('_wclip_' + side):   # POP_WYR_CLIPS: the pick's clip plays under the line
                    hype = str(r.get('hype') or '').strip() or self.rng.choice(WYR_LOOK_POOL)
                    ans.append(f"{wyr_label(r, side)}! {hype[0].upper() + hype[1:]}")
                elif side and wyr_votes(r):  # real counts: say them, nothing made up
                    pa = wyr_votes(r)[0 if side == 'a' else 1]
                    ans.append(f"{pa} percent of you picked {wyr_label(r, side)}.")
                elif side:  # the narrator's own pick, framed as his opinion
                    ans.append(self.rng.choice(PICK_POOL).format(x=wyr_label(r, side), why=str(r.get('reason') or '').strip()).strip())
                else:
                    tw = r.get('twistA') or r.get('twistB') or ''
                    ans.append(f"{tw[0].upper() + tw[1:]}!" if tw else None)
            elif self.fmt == 'song':
                ask.append(None)
                ans.append(self.rng.choice(SONG_REVEAL_POOL).format(t=r.get('say') or speakable(r['title']),
                                                                    a=r.get('sayArtist') or speakable(r['artist'])))
            elif self.fmt in ('opening', 'scene'):
                ask.append(None)
                ans.append(self.rng.choice(reveal_pool(r)).format(a=speakable(r['title'])))
            elif self.fmt == 'duel':
                a, b = r['a'], r['b']
                ask.append(f"{r['question']} {self._spoken(a['name'])}, or {self._spoken(b['name'])}?")
                w, l = (a, b) if r['winner'] == 'a' else (b, a)
                # the counts are on screen; the narrator only says them when the vote was close
                if w['favourites'] - l['favourites'] < max(300, 0.05 * w['favourites']):
                    ans.append(f"So close! {self._spoken(w['name'])}, by {spoken_count(w['favourites'] - l['favourites'])} favorites.")
                else:
                    ans.append(self.rng.choice(['Fans picked {w}!', '{w} wins it!', 'The fans chose {w}.', 'Easy. {w}!'])
                               .format(w=self._spoken(w['name'])))
            else:
                ask.append(None)
                name = (r.get('answer') or r.get('name')).split(' (')[0]
                ans.append(self.rng.choice(reveal_pool(r)).format(a=speakable(name)))
        outro = ('Which would you pick? Comment below!' if self.fmt == 'wyr' else self.rng.choice(DUEL_OUTRO) if self.fmt == 'duel'
                 else self.rng.choice(V2_OUTRO_POOL if self.v2 else OUTRO_POOL))
        ans = [line_check.tidy(a) for a in ans]   # 'Toradora!. Did you get it?'
        if self.edition:   # themed intro / outro lines (the theme's own lines are about characters: art formats only)
            own = (self.edition.get('format_lines') or {}).get(self.fmt) or {}
            if own.get('intro') and own.get('outro'):   # an edition's own lines for this format (kpop_xmas, 2026-12-01)
                intro = self.rng.choice(own['intro'])
                outro = self.rng.choice(own['outro'])
            elif self.fmt in EDITION_LINE_FORMATS:
                intro = self.rng.choice(self.edition['intro'])
                outro = self.rng.choice(self.edition['outro'])
            else:
                intro = self.safe_line('intro', base=intro)
        # AI-written lines (pipeline/pop-narrator-ai.js): per slot [AI main, AI short, fixed-pool line]; the fixed line is
        # always the last resort. Reveals only where the fixed line is a REVEAL_POOL template (the name goes in as {a}).
        self.ai_slots, self.ai_tmpl = {}, {}
        ai = self.plan.get('ai_lines') or None
        if ai:
            n = len(rounds)
            if ai.get('intro'):
                self.ai_slots[0] = [x for x in ai['intro'] if x] + [intro]
                self.ai_tmpl[0] = [x for x in ai['intro'] if x] + [None]
            if ai.get('outro') and self.fmt not in ('wyr', 'duel'):
                self.ai_slots[1 + 2 * n] = [x for x in ai['outro'] if x] + [outro]
                self.ai_tmpl[1 + 2 * n] = [x for x in ai['outro'] if x] + [None]
            if self.fmt not in ('trivia', 'wyr', 'song', 'duel'):
                for i, r in enumerate(rounds):
                    t = (ai.get('reveal') or [None] * n)[i] if i < len(ai.get('reveal') or []) else None
                    if t and ans[i]:
                        name = speakable(r['title']) if self.fmt in ('opening', 'scene') else speakable((r.get('answer') or r.get('name')).split(' (')[0])
                        self.ai_slots[1 + n + i] = [line_check.tidy(x.replace('{a}', name)) for x in t if x] + [ans[i]]
                        self.ai_tmpl[1 + n + i] = [x for x in t if x] + [None]
        # topic / format consistency (core/quiz/line_check.py, owner 2026-10-23): every candidate of every slot, AI and pool, is
        # checked; a failing candidate is dropped, a slot left without one gets the format's safe template (else it stays silent).
        # A mismatched line is never spoken.
        n = len(rounds)
        self.line_swaps = []
        meta = self.line_meta()
        for k in list(self.ai_slots):
            orig, m = self.ai_slots[k], meta[k]
            keep = [j for j, c in enumerate(orig) if not self._line_problems(c, m, f'{m["slot"]} ({"pool" if j == len(orig) - 1 else "ai"})')]
            cands, tmpls = [orig[j] for j in keep], [self.ai_tmpl[k][j] for j in keep]
            if len(orig) - 1 not in keep:   # the pool line failed too
                safe = self.safe_line(m['slot'], m.get('i'))
                if safe and not self._line_problems(safe, m, None):
                    cands, tmpls = cands + [safe], tmpls + [None]
            if cands:
                self.ai_slots[k], self.ai_tmpl[k] = cands, tmpls
            else:
                del self.ai_slots[k], self.ai_tmpl[k]
                if k == 0:
                    intro = None
                elif k == 1 + 2 * n:
                    outro = None
                else:
                    ans[k - 1 - n] = None
        for k, c in self.ai_slots.items():
            if k == 0:
                intro = c[0]
            elif k == 1 + 2 * n:
                outro = c[0]
            else:
                ans[k - 1 - n] = c[0]
        lines = [intro] + ask + ans + [outro]
        for k, m in enumerate(meta):
            if k in self.ai_slots or not lines[k] or not self._line_problems(lines[k], m, m['slot']):
                continue
            safe = self.safe_line(m['slot'], m.get('i'))
            lines[k] = safe if safe and not self._line_problems(safe, m, None) else None
        # 2026-11-28 analytics: opening / voice keep only 27-32 % of viewers past the first seconds vs 50-58 % for idol / shape.
        # Their first ~2.5 s were a still icon + flat waveform + frozen countdown while the spoken intro played (the first clip
        # waited for it); the idol quiz moves from frame 0. No spoken intro for the audio-clip formats: round 1 starts at frame 0
        # like rounds 2-3 (the title on screen already says what to do). QUIZ_CLIP_INTRO=1 brings the intro back.
        if (self.v2 and self.fmt in V2_SPOKEN_Q) or (self.fmt in ('opening', 'voice', 'song') and os.environ.get('QUIZ_CLIP_INTRO') != '1'):
            lines[0] = None
            self.ai_slots.pop(0, None)
            self.ai_tmpl.pop(0, None)
        self.spoken_meta = meta
        return lines[0], lines[1:1 + n], lines[1 + n:1 + 2 * n], lines[1 + 2 * n]

    def line_meta(self):
        """Per voice slot ([intro] + asks + reveals + [outro]): its kind, and for a reveal its answer + the other rounds' answers."""
        rounds = self.plan['rounds']
        n = len(rounds)
        names = [self.reveal_name(r) for r in rounds]
        content = self.fmt in ('trivia', 'wyr', 'duel')
        meta = [{'slot': 'intro', 'kind': 'narration'}]
        meta += [{'slot': f'ask {i + 1}', 'kind': 'content', 'i': i} for i in range(n)]
        for i in range(n):
            m = {'slot': f'reveal {i + 1}', 'kind': 'content' if content else 'narration', 'i': i}
            if names[i]:
                m['name'] = names[i]
                m['others'] = [x for j, x in enumerate(names) if j != i and x and len(x) >= 4]
            meta.append(m)
        meta.append({'slot': 'outro', 'kind': 'narration'})
        return meta

    def reveal_name(self, r):
        """The answer as the narrator says it in the reveal (None where the reveal is not a name: wyr / duel)."""
        if self.fmt == 'trivia':
            return str(r['options'][r['answer']])
        if self.fmt in ('wyr', 'duel'):
            return None
        if self.fmt == 'song':
            return r.get('say') or speakable(r['title'])
        if self.fmt in ('opening', 'scene'):
            return speakable(r['title'])
        return speakable(str(r.get('answer') or r.get('name') or '').split(' (')[0])

    def _line_problems(self, text, m, slot):
        p = line_check.problems(self.plan, text, m['kind'], m.get('name'), m.get('others') or ())
        if p and slot:
            self.line_swaps.append({'slot': slot, 'line': text, 'why': p})
            print(f'line check: {slot} {text!r} dropped: {"; ".join(p)}', file=sys.stderr)
        return p

    def safe_line(self, slot, i=None, base=None):
        """The format's plain line for a slot: a themed edition's intro outside the art formats, and what replaces a line that
        failed the topic / format check."""
        if slot == 'intro':
            if base is None:
                base = INTRO.get(self.fmt)
                if isinstance(base, dict):
                    base = base.get(self.topic) or 'Guess it from the emojis!'
            base = base or ('Which would you pick?' if self.fmt == 'wyr' else 'How many can you get right?')
            return f"{self.edition['label'].capitalize()}! {base}" if self.edition else base
        if slot == 'outro':
            return 'Which would you pick? Comment below!' if self.fmt == 'wyr' else DUEL_OUTRO[0] if self.fmt == 'duel' else OUTRO_POOL[2]
        if slot.startswith('reveal') and i is not None:
            r = self.plan['rounds'][i]
            name = self.reveal_name(r)
            if self.fmt == 'song':
                return f"{name}, by {r.get('sayArtist') or speakable(r['artist'])}!"
            return line_check.tidy(f'{name}!') if name else None
        return None

    def ai_budget(self, k, n, text, dur):
        """Longest the line in slot k may be so the timing is exactly as tight as with the fixed lines."""
        if k == 0:   # the intro runs under round 1's countdown (clip formats: before the clip, so no longer than a fixed intro)
            if self.v2:   # retention cut: a short line, round 1's clip / reveal waits for it
                return 2.0 if self.fmt in CLIP_FORMATS else self.v2_q(self.fmt) - 0.8
            return 2.4 if self.fmt in CLIP_FORMATS else Q_MIN[self.fmt] - 0.6
        if k == 1 + 2 * n:   # the outro card lasts 2.8 s, the line starts at +0.2
            return 2.5
        i = k - 1 - n   # reveal: within R_MIN, or no more words than the longest fixed line ("{a}. Did you get it?", ~1 s)
        r = self.plan['rounds'][i]
        name = str(r.get('title') if self.fmt in ('opening', 'scene') else (r.get('answer') or r.get('name') or '')).split(' (')[0]
        est_name = dur * min(1.0, len(name) / max(1, len(text)))
        return max(R_MIN[self.fmt] - 0.5, est_name + 1.0)

    @staticmethod
    def _spoken(name):
        """Names as the narrator should say them: 'Monkey D. Luffy' stays, 'L Lawliet' -> 'L'."""
        return {'L Lawliet': 'L'}.get(name, name)

    def clip_window(self, r):
        """How long the round's clip plays before the reveal (= the countdown)."""
        if self.fmt == 'voice':  # the speech, then a short quiet bed before the reveal
            return max(3.6, len(r['_audio']) / sound.SR + 0.9) if r.get('_audio') is not None else 4.0
        return CLIP_WINDOW.get(self.fmt, 3.5)

    def v2_q(self, fmt):
        """POP_HOOK_V2 think time: picture formats 0.6 s shorter (never under 3.4 s, or the format's own if lower);
        spoken questions (trivia / wyr / duel) keep theirs, the question has to be read."""
        q = Q_MIN[fmt]
        return q if fmt in V2_SPOKEN_Q else max(min(q, 3.4), q - 0.6)

    def build_pop_timeline(self, ask_d, ans_d, intro_d=0.0, outro_d=0.0):
        """
        Segments per round: start, reveal, end. In clip formats the narrator's lines for a round come
        first (round 1: the intro), then after CLIP_GAP the clip starts; the countdown runs from the
        clip start (self.clip_at[i], seconds into the round) to the reveal, so the clip covers it.
        """
        t = 0.0
        segs = []
        clip = self.fmt in CLIP_FORMATS
        v2 = self.v2
        gap, clip_at, start0 = (0.15, 0.25, V2_START) if v2 else (CLIP_GAP, CLIP_AT, 0.15)
        cta = os.environ.get('QUIZ_MID_CTA', '1') != '0' and len(self.plan['rounds']) >= 3   # = mid_cta()'s condition
        for i, r in enumerate(self.plan['rounds']):
            if clip:
                lead = start0 + intro_d + gap if (i == 0 and intro_d) else clip_at
                if ask_d[i]:
                    lead += ask_d[i] + gap
                self.clip_at[i] = lead
                q = lead + self.clip_window(r)
            else:
                q = max(self.v2_q(self.fmt) if v2 else Q_MIN[self.fmt],
                        (ask_d[i] or 0) + {'trivia': 2.3, 'wyr': 2.3, 'duel': 2.0}.get(self.fmt, 0))
                if v2 and i == 0 and intro_d:   # the intro line (under round 1's countdown) ends before the reveal
                    q = max(q, start0 + intro_d + 0.5)
            if v2:   # the answer stays readable: >= 1.6 s (song 2.4 s, the music plays on), the line + 0.4 s
                rev = max(2.4 if self.fmt == 'song' else max(1.6, R_MIN[self.fmt] - 0.3), (ans_d[i] or 0) + 0.4)
            else:
                rev = max(R_MIN[self.fmt], (ans_d[i] or 0) + 0.5)
            if self.fmt in ('opening', 'scene'):  # the opening plays on (quietly) under the line, then a beat of it
                rev = max(rev, (ans_d[i] or 0) + REVEAL_SAY_AT + (0.5 if v2 else 0.7))
            if self.fmt == 'song' or (self.fmt == 'emoji' and r.get('_media')):
                if v2:
                    rev = max(rev, 2.6, (ans_d[i] or 0) + REVEAL_SAY_AT + 1.0)
                else:
                    rev = max(rev, REVEAL_MEDIA, (ans_d[i] or 0) + REVEAL_SAY_AT + 1.8)  # then the song at full volume
            if self.fmt in ('song', 'opening') or (self.fmt == 'emoji' and r.get('_media')):
                rev = max(rev, SONG_REVEAL)   # owner 2026-11-10: the answer's music video / opening plays on, a longer listen
            if self.fmt == 'trivia' and r.get('_photo') is not None:   # green answer, then the picture of it
                rev = max(rev, TRIVIA_PIC_AT + 2.3, (ans_d[i] or 0) + REVEAL_SAY_AT + 1.4)
            if self.fmt == 'wyr' and wyr_side(r):
                rev = max(rev, (ans_d[i] or 0) + REVEAL_SAY_AT + 0.6, 2.6)
                if r.get('_wclip_' + wyr_side(r)):   # then the clip on its own, at full level, a beat
                    rev = max(rev, (ans_d[i] or 0) + REVEAL_SAY_AT + 1.3, 3.4)
            if i == 1 and cta:   # the mid-video action line fades out before round 3 starts (owner 2026-11-03)
                rev = max(rev, MID_CTA_DELAY + MID_CTA_LEN + MID_CTA_TAIL)
            segs.append({'i': i, 'start': t, 'reveal': t + q, 'end': t + q + rev})
            t += q + rev
        self.segs = segs
        self.outro_start = segs[-1]['end'] if segs else t  # exactly the last round's end (float sums differ)
        self.duration = self.outro_start + 2.8
        if v2 and segs:   # no outro card: the CTA line over the last reveal (after its answer line), then the loop crossfade
            last = segs[-1]
            say_at = REVEAL_SAY_AT if (clip or self.fmt in ('emoji', 'wyr')) else 0.08
            self.v2_cta_at = last['reveal'] + max(V2_CTA_MIN, say_at + (ans_d[-1] or 0) + 0.15)
            last['end'] = max(last['end'], self.v2_cta_at + (outro_d or 1.6) + V2_TAIL)
            self.duration = last['end']
            self.outro_start = float('inf')

    def _timer(self, frame, i, tl, q, y=1345):
        """Countdown that starts with the round's clip (a full ring while the narrator talks first)."""
        lead = self.clip_at.get(i, 0.0) if self.fmt in CLIP_FORMATS else 0.0
        win = max(0.5, q - lead)
        self.draw_timer(frame, win if tl < lead else q - tl, win, y=y)

    # ── static layers ──
    def screen_text(self):
        """The title card's two lines, checked like the narrator lines (a neutral title when they name another topic)."""
        fmt, rounds = self.fmt, self.plan['rounds']
        if fmt == 'city':
            cname = CITY_COUNTRY[rounds[0]['iso2']][0]
            title, sub = 'GUESS THE CITY', f'{cname} EDITION'
        else:
            opts = TOPIC_TITLE[fmt]
            title, sub = opts.get(self.topic) or opts.get('mixed') or next(iter(opts.values()))
        if self.v2 and not self.edition:   # the hook line under the instruction, on screen from frame 0
            # POP_WYR_CLIPS: a choice hook (the quiz hooks say 'CAN YOU GET 4/4?', which is not a would-you-rather question)
            sub = self.v2_hook_text(WYR_HOOKS if fmt == 'wyr' else V2_PLAIN_HOOKS if fmt in V2_NO_FANS else None)
        if self.edition:
            sub = self.edition['label']
        sub = sub.replace('5/5', f'{len(rounds)}/{len(rounds)}')   # a 3-round quick cut said 'GET 5/5'
        out = []
        for t in (title, sub):
            p = line_check.problems(self.plan, t, 'screen')
            if p:
                print(f'line check: screen {t!r} replaced: {"; ".join(p)}', file=sys.stderr)
                self.line_swaps = getattr(self, 'line_swaps', []) + [{'slot': 'screen', 'line': t, 'why': p}]
                t = 'QUIZ TIME' if t == title else 'HOW MANY CAN YOU GET?'
            out.append(t)
        return out

    def prepare_pop(self):
        fmt, rounds = self.fmt, self.plan['rounds']
        title, sub = self.screen = self.screen_text()
        self.title = text_layer(title, 112, stroke=10, max_w=980)
        self.subtitle = text_layer(sub, 46, fill=self.accent, stroke=6, max_w=900)
        if self.wyr_clips:   # POP_WYR_CLIPS: the title small on top, the pictures take the screen
            self.title = text_layer(title, 84, stroke=9, max_w=980)
            self.subtitle = text_layer(sub, 42, fill=self.accent, stroke=6, max_w=900)
        if self.v2:
            self.title, self.subtitle = self.v2_head(title, sub, 84 if self.wyr_clips else 112, edition=bool(self.edition))
            if fmt == 'wyr':
                self.v2_prepare_cta('WHICH WOULD YOU PICK?', 'COMMENT A OR B')
            elif fmt == 'duel':
                self.v2_prepare_cta('DID YOU AGREE WITH THE FANS?', 'COMMENT YOUR PICKS')
            else:
                self.v2_prepare_cta()
        self.levels = []
        for i, r in enumerate(rounds):
            if fmt == 'wyr':
                label = f'ROUND {i + 1} / {len(rounds)}'
                col = (255, 255, 255)
            elif fmt == 'duel':  # rounds run from a clear fan favourite to the closest vote
                last = i == len(rounds) - 1
                label = 'FINAL ROUND  ·  CLOSEST VOTE' if last and int(r.get('difficulty', 2)) == 3 else f'ROUND {i + 1} / {len(rounds)}'
                col = (255, 64, 96) if last else WHITE
            else:
                d = min(3, max(1, int(r.get('difficulty', 2))))
                if i == len(rounds) - 1 and d == 3:
                    word, col = 'IMPOSSIBLE', (255, 64, 96)
                else:
                    word, col = {1: ('EASY', (61, 220, 132)), 2: ('MEDIUM', (255, 197, 61)), 3: ('HARD', (255, 128, 64))}[d]
                label = f"LEVEL {i + 1}  ·  {word}"
            self.levels.append(pill(label, 36 if self.wyr_clips else 44, col, max_w=700))
        self.layers = [getattr(self, f'_prep_{fmt}')(r) for r in rounds]
        self.ring_size = 190
        self.outro_layers = {
            'l1': text_layer('WHICH WOULD' if fmt == 'wyr' else 'HOW MANY', 124, stroke=10),
            'l2': text_layer('YOU PICK?' if fmt == 'wyr' else 'DID YOU GET?', 124, stroke=10),
            'score': text_layer('A OR B?' if fmt == 'wyr' else f'?/{len(rounds)}', 230 if fmt == 'wyr' else 300,
                                fill=self.accent if fmt != 'wyr' else GOLD, stroke=14),
            'cta': pill('COMMENT BELOW' if fmt == 'wyr' else 'COMMENT YOUR SCORE', 64, GOLD if fmt == 'wyr' else self.accent, max_w=940),
            'follow': text_layer('NEW QUIZ EVERY DAY', 52, fill=(255, 255, 255, 230), stroke=6),
        }
        tier = tier_text(self.topic, len(rounds), fmt)
        if tier:   # owner 2026-11-13: the score tier replaces the follow line (same spot)
            self.outro_layers['follow'] = text_layer(tier, 50, fill=WHITE, stroke=6, max_w=980)
        if fmt == 'duel':
            self.outro_layers.update({
                'l1': text_layer('DID YOU AGREE', 118, stroke=10, max_w=1000),
                'l2': text_layer('WITH THE FANS?', 118, stroke=10, max_w=1000),
                'score': text_layer(f'?/{len(rounds)}', 300, fill=GOLD, stroke=14),
                'cta': pill('COMMENT YOUR PICKS', 64, GOLD, max_w=940),
            })

    def _answer_pill(self, text):
        main, _, sub = text.partition(' (')
        p = with_shadow(pill(main.upper(), 90, WHITE, fg=NAVY, max_w=880, pad_y=20), blur=10, offset=(0, 8))   # x 100..980: clear of the Shorts buttons
        s = text_layer(sub.rstrip(')').upper(), 50, fill=self.accent, stroke=6, max_w=900) if sub else None
        return p, s

    def _prep_emoji(self, r):
        ems = r['emojis'][:4]
        size = 190 if len(ems) >= 4 else 220
        gap = 26
        w = len(ems) * size + (len(ems) - 1) * gap + 70
        panel = Image.new('RGBA', (w, size + 70), (0, 0, 0, 0))
        ImageDraw.Draw(panel).rounded_rectangle([0, 0, w - 1, size + 69], radius=40, fill=(255, 255, 255, 235))
        imgs = [emoji_img(e, size) for e in ems]
        ans, sub = self._answer_pill(r['answer'])
        fact = text_layer(r['fact'].upper(), 44, fill=GOLD, stroke=6, max_w=960) if r.get('fact') else None
        L = {'panel': with_shadow(panel), 'imgs': imgs, 'size': size, 'gap': gap, 'answer': ans, 'sub': sub, 'fact': fact}
        if r.get('_media'):  # the reveal plays the real song with a clip (or a picture) of it
            L.update(self._media_layers(r, 900, 520))
        return L

    def _media_layers(self, r, max_w, max_h):
        """Card for a reveal clip (fitted to its own shape, never cropped) or, without one, a picture."""
        if r.get('_clip'):
            vw, vh = r.get('_w') or 1280, r.get('_h') or 720
            s = min(max_w / vw, max_h / vh)
            size = (int(vw * s) // 2 * 2, int(vh * s) // 2 * 2)
            card, mask = self._card(*size)
            return {'vsize': size, 'vcard': card, 'vmask': mask}
        if r.get('_picture') is not None:
            pic = fit_contain(on_backdrop(r['_picture']), max_w, max_h).convert('RGBA')
            card, mask = self._card(*pic.size)
            pic.putalpha(mask)
            return {'pic': pic, 'pcard': card}
        return {}

    def _draw_media(self, frame, i, L, rt, cx, cy, t0=0.0):
        """The reveal's clip (frames from t0 s into it, in sync with its audio) or picture, popping in."""
        s = 0.85 + 0.15 * ease_out_back(rt / 0.35)
        a = clamp(rt / 0.15)
        if 'vsize' in L:
            r = self.plan['rounds'][i]
            fr = self._clip_frames(i, r['_clip'], L['vsize'], r.get('_crop'), t0)
            scr = Image.fromarray(fr[min(len(fr) - 1, int(max(0.0, rt) * FPS))], 'RGB').convert('RGBA')
            scr.putalpha(L['vmask'])
            put(frame, L['vcard'], cx, cy, s=s, a=a)
            put(frame, scr, cx, cy, s=s, a=a)
        elif 'pic' in L:
            put(frame, L['pcard'], cx, cy, s=s, a=a)
            put(frame, L['pic'], cx, cy, s=s, a=a)

    def _prep_trivia(self, r):
        """Layout (owner 2026-10-21: the old one put the timer bar across the question's second line and left the
        bottom third empty): icon, question, then the timer bar and the options each in their own band, sized from
        the question's real height."""
        icon = emoji_img(r.get('emoji') or '❓', 130)
        q = text_block(r['question'], 74, max_w=960, max_lines=3)
        labels = [f"{'ABCD'[k]}   {o}" for k, o in enumerate(r['options'])]
        wide = max([760] + [pill(lb, 60, WHITE, max_w=900, pad_y=20).size[0] for lb in labels])
        opts = [{'base': pill(lb, 60, WHITE, fg=NAVY, max_w=900, pad_y=20, radius=28, min_w=wide),
                 'good': with_shadow(pill(lb, 60, GREEN, fg=WHITE, max_w=900, pad_y=20, radius=28, min_w=wide), blur=10, offset=(0, 6))}
                for lb in labels]
        q_top = 690
        bar_y = q_top + q.size[1] + 30
        L = {'icon': icon, 'q': q, 'opts': opts, 'icon_y': q_top - 85, 'q_cy': q_top + q.size[1] / 2, 'bar_y': bar_y,
             'opt_y0': bar_y + 100, 'opt_dy': 128}
        if r.get('_photo') is not None:   # the reveal picture: the whole picture (never cropped) on a card
            pic = fit_contain(on_backdrop(r['_photo']), 900, 600).convert('RGBA')
            card, mask = self._card(*pic.size)
            pic.putalpha(mask)
            L.update({'pic': pic, 'pcard': card})
            if r.get('_photo_credit'):
                author, _, lic = str(r['_photo_credit']).rpartition(', ')
                author = author if len(author) <= 34 else author[:32].rstrip(' ,(') + '…'
                txt = f'PHOTO: {author}, {lic}' if author else f'IMAGE: {lic}'
                L['credit'] = text_layer(txt, 22, fill=(255, 255, 255, 225), stroke=3, stroke_fill=(0, 0, 0, 170),
                                         max_w=pic.size[0] - 40, min_size=14)
        return L

    def _prep_wyr(self, r):
        if self.wyr_clips:
            return self._prep_wyr_clips(r)
        L = {
            'ea': emoji_img(r['emojiA'], 230), 'eb': emoji_img(r['emojiB'], 230),
            'ta': text_block(r['a'].upper(), 72, max_w=940, max_lines=2), 'tb': text_block(r['b'].upper(), 72, max_w=940, max_lines=2),
            'wa': text_block(r['twistA'].upper(), 50, fill=GOLD, stroke=6, max_w=920, max_lines=2) if r.get('twistA') else None,
            'wb': text_block(r['twistB'].upper(), 50, fill=GOLD, stroke=6, max_w=920, max_lines=2) if r.get('twistB') else None,
            'or': self._or_badge(), 'side': wyr_side(r), 'votes': wyr_votes(r),
        }
        side = L['side']
        if side:
            w, h = WYR_CARD[side][2:]
            if r.get('_photo') is not None:  # a real photo of the picked option fills the card
                src = on_backdrop(r['_photo'])
                if src.size[0] / src.size[1] < 1.2:
                    # portrait art (AniList covers, characters): the whole picture on a blurred fill of itself
                    ph = cover_crop(src, w, h).filter(ImageFilter.GaussianBlur(18))
                    ph = Image.blend(ph, Image.new('RGB', (w, h), (0, 0, 0)), 0.35)
                    fg = fit_contain(src, w, h - 20)
                    ph.paste(fg, ((w - fg.size[0]) // 2, (h - fg.size[1]) // 2))
                    ph = ph.convert('RGBA')
                else:
                    ph = cover_crop(src, w, h).convert('RGBA')
                card, mask = self._card(w, h, GOLD)
                ph.putalpha(mask)
                # a soft dark band at the bottom keeps the option's name readable on any photo
                shade = np.zeros((h, w, 4), np.uint8)
                shade[:, :, 3] = (np.clip((np.arange(h) - h * 0.55) / (h * 0.45), 0, 1) ** 1.5 * 150).astype(np.uint8)[:, None]
                sh = Image.fromarray(shade, 'RGBA')
                sh.putalpha(Image.fromarray(np.minimum(np.asarray(sh.split()[3]), np.asarray(mask)), 'L'))
                ph.alpha_composite(sh)
                L.update({'photo': ph, 'pcard': card})
                if r.get('_photo_credit'):
                    author, _, lic = str(r['_photo_credit']).rpartition(', ')
                    author = author if len(author) <= 34 else author[:32].rstrip(' ,(') + '…'
                    L['credit'] = text_layer(f'PHOTO: {author}, {lic}' if author else f'PHOTO: {lic}', 22, fill=(255, 255, 255, 225),
                                             stroke=3, stroke_fill=(0, 0, 0, 170), max_w=w - 60, min_size=14)
            label = 'TOP PICK' if L['votes'] else 'MY PICK'
            badge = pill(label, 46, GOLD, fg=NAVY, pad_x=26, pad_y=12)
            L['badge'] = with_shadow(badge.rotate(7, resample=Image.BICUBIC, expand=True), blur=8, offset=(0, 5))
            if L['votes']:
                L['bar'] = self._vote_bar(*L['votes'])
        return L

    # ── would you rather, POP_WYR_CLIPS: A fills the top half, B the bottom half; the pick's clip takes the screen ──
    WYR_SIDE_COL = {'a': (225, 40, 64), 'b': (20, 110, 220)}

    def _prep_wyr_clips(self, r):
        side = wyr_side(r)
        L = {'clips': True, 'side': side, 'votes': wyr_votes(r), 'or': self._or_badge()}
        for s in ('a', 'b'):
            x = {'live': False, 'src': None}
            if r.get('_wclip_' + s):   # the gated window's first frame (the reveal plays on from exactly this frame)
                st = ClipStream(r['_wclip_' + s], *r['_wsize_' + s], crop=r.get('_wcrop_' + s))
                x['src'] = st.frame(r.get('_wk0_' + s, 0))
                st.close()
                x['live'] = s == side and x['src'] is not None
            x['clipsrc'] = x['src']
            if r.get('_wphoto_' + s) is not None and (x['src'] is None or x['live']):
                # a character choice keeps its portrait in the question (an opening's first frame rarely shows that
                # character, 2026-11-01 sample: "Train with Gojo" showed a cursed spirit); the clip plays at the reveal
                x['src'] = on_backdrop(r['_wphoto_' + s]).convert('RGB')
                if x['src'].size[0] / x['src'].size[1] < 1.2:   # portrait art: the whole picture on a blurred fill of itself
                    fill = cover_crop(x['src'], 1600, 900).filter(ImageFilter.GaussianBlur(22))
                    fill = Image.blend(fill, Image.new('RGB', fill.size, (0, 0, 0)), 0.35)
                    fg = fit_contain(x['src'], 1600, 900)
                    fill.paste(fg, ((1600 - fg.size[0]) // 2, (900 - fg.size[1]) // 2))
                    x['src'] = fill
            x['emoji'] = emoji_img(r['emojiA' if s == 'a' else 'emojiB'], 260)
            x['half'] = self._wyr_half(x, s)
            x['text'] = text_block(r[s].upper(), 76, stroke=10, max_w=940, max_lines=2)
            tw = r.get('twistA' if s == 'a' else 'twistB')
            x['twist'] = text_block(tw.upper(), 54, fill=GOLD, stroke=8, max_w=940, max_lines=2) if tw else None
            x['chip'] = with_shadow(pill(s.upper(), 60, self.WYR_SIDE_COL[s], fg=WHITE, pad_x=28, pad_y=6), blur=6, offset=(0, 4))
            cred = r.get('_wcredit_' + s)
            if cred and x['src'] is not None and not x['live']:   # a Commons photo carries its licence credit
                author, _, lic = str(cred).rpartition(', ')
                author = author if len(author) <= 34 else author[:32].rstrip(' ,(') + '…'
                x['credit'] = text_layer(f'PHOTO: {author}, {lic}' if author else f'PHOTO: {lic}', 22, fill=(255, 255, 255, 225),
                                         stroke=3, stroke_fill=(0, 0, 0, 170), max_w=560, min_size=14)
            L[s] = x
        if side:
            L['label'] = with_shadow(pill(wyr_label(r, side).upper(), 92, WHITE, fg=NAVY, max_w=900, pad_y=18), blur=10, offset=(0, 8))
            badge = pill('TOP PICK' if L['votes'] else 'MY PICK', 56, GOLD, fg=NAVY, pad_x=30, pad_y=12)
            L['badge'] = with_shadow(badge.rotate(6, resample=Image.BICUBIC, expand=True), blur=8, offset=(0, 5))
            if L['votes']:
                L['bar'] = self._vote_bar(*L['votes'])
        return L

    def _wyr_half(self, x, s, src=None, zoom=1.0):
        """One choice's half of the screen, edge to edge: its picture cut to the half's shape, darker toward the seam (the
        words sit there) and, on A, at the top (the title); a band of the side's colour on the seam. Without a picture the
        emoji on the side's colour (never an empty half)."""
        y0, y1 = WYR_HALF[s]
        w, h = W, y1 - y0
        src = src if src is not None else x['src']
        if src is not None:
            box = box_crop(src, w / h, ybias=0.45)
            if zoom > 1.0:
                bw, bh = box.size
                dw, dh = bw * (1 - 1 / zoom) / 2, bh * (1 - 1 / zoom) / 2
                box = box.crop((int(dw), int(dh), int(bw - dw), int(bh - dh)))
            img = box.resize((w, h), Image.BILINEAR).convert('RGBA')
            yy = np.arange(h, dtype=np.float32)
            if s == 'a':   # dark toward the seam (bottom) and under the title (top)
                al = np.clip((yy - h * 0.55) / (h * 0.45), 0, 1) ** 1.3 * 175 + np.clip(1 - yy / (h * 0.42), 0, 1) ** 1.5 * 150
            else:          # dark toward the seam (top); the bottom sits under the Shorts overlay anyway
                al = np.clip(1 - yy / (h * 0.42), 0, 1) ** 1.3 * 175
            shade = np.zeros((h, w, 4), np.uint8)
            shade[:, :, 3] = np.clip(al, 0, 255).astype(np.uint8)[:, None]
            img.alpha_composite(Image.fromarray(shade, 'RGBA'))
        else:
            top = self.WYR_SIDE_COL[s]
            g = np.linspace(0, 1, h)[:, None, None]
            arr = (np.array(top) * (1 - 0.45 * g)).astype(np.uint8)
            img = Image.fromarray(np.repeat(arr, w, axis=1), 'RGB').convert('RGBA')
            e = x['emoji']
            cy = h * 0.42 if s == 'a' else h * 0.5   # A: between the title and the words; B: above the overlay
            img.alpha_composite(e, ((w - e.size[0]) // 2, int(cy - e.size[1] / 2)))
        band = Image.new('RGBA', (w, 10), self.WYR_SIDE_COL[s] + (255,))
        img.alpha_composite(band, (0, h - 10 if s == 'a' else 0))
        return img

    @staticmethod
    def _wyr_label_y(x, s):
        """Centre of a choice's words: A's end just above the OR badge, B's start just below it (1 or 2 lines)."""
        h = x['text'].size[1]
        return WYR_LABEL_EDGE[s] - h / 2 if s == 'a' else WYR_LABEL_EDGE[s] + h / 2

    def _wyr_dim(self, s, alpha):
        """A dark veil over one half (option B before the narrator gets to it)."""
        y0, y1 = WYR_HALF[s]
        alpha = max(0, min(255, alpha))
        if alpha != 165:   # the short fade: made per frame (caching every level would hold ~165 full-width layers)
            return Image.new('RGBA', (W, y1 - y0), (0, 0, 0, alpha))
        key = ('wdim', s)
        if key not in self._cards:
            self._cards[key] = Image.new('RGBA', (W, y1 - y0), (0, 0, 0, alpha))
        return self._cards[key]

    def _wyr_stream(self, i, side):
        """The pick's clip of round i, opened once (the previous round's decoder is closed first)."""
        if self._wstream[0] != i:
            if self._wstream[1] is not None:
                self._wstream[1].close()
            r = self.plan['rounds'][i]
            self._wstream = (i, ClipStream(r['_wclip_' + side], *r['_wsize_' + side], crop=r.get('_wcrop_' + side)))
        return self._wstream[1]

    def _wyr_reveal_screen(self, src, live, rt):
        """The reveal: the pick over the whole screen (round 2, 2026-11-01): a full-width square of its picture (clip or
        photo) over a blurred, darkened fill of itself. Returns (screen, (cx, cy, w, h) of the picture)."""
        zoom = 1.0 if live else 1.0 + 0.06 * clamp(rt / 4.0)   # a still picture drifts in slowly
        if zoom > 1.0:
            bw, bh = src.size
            dw, dh = bw * (1 - 1 / zoom) / 2, bh * (1 - 1 / zoom) / 2
            src = src.crop((int(dw), int(dh), int(bw - dw), int(bh - dh)))
        small = box_crop(src, W / H).resize((54, 96), Image.BILINEAR).filter(ImageFilter.GaussianBlur(3))
        bg = Image.blend(small.convert('RGB'), Image.new('RGB', small.size, (0, 0, 0)), 0.45).resize((W, H), Image.BILINEAR)
        vw = vh = W   # full width, square: fills the screen's middle (a 16:9 clip keeps its central 56%)
        vid = box_crop(src, 1.0, ybias=0.45).resize((vw, vh), Image.BILINEAR).convert('RGB')
        bg.paste(vid, ((W - vw) // 2, int(WYR_VID_Y - vh / 2)))
        d = ImageDraw.Draw(bg)
        for y in (int(WYR_VID_Y - vh / 2), int(WYR_VID_Y + vh / 2) - 6):   # a white rim above and below the picture
            d.rectangle([0, y, W, y + 5], fill=WHITE)
        return bg.convert('RGBA'), (W / 2, WYR_VID_Y, vw, vh)

    def _draw_wyr_clips(self, frame, i, tl, q, pop, L):
        rt = tl - q
        side = L['side'] if rt >= 0 else None
        b_at = self.wyr_b_at.get(i, 0.9)
        twist_at = min(q - 0.6, max(b_at + 1.1, q - 1.9))   # the "but..." lands while the clock runs out
        g = ease_out_cubic(rt / 0.35) if side else 0.0
        for s in ('a', 'b'):
            x = L[s]
            y0, y1 = WYR_HALF[s]
            if s == 'a':
                a = 1.0 if i == 0 else clamp((tl + 0.05) / 0.2)   # round 1: on screen from frame 0 (the hook)
                sc = 1.0
            else:   # B lights up when the narrator says it (the split-screen Shorts reveal option B on its line); until then
                tb = tl - b_at   # its picture waits dimmed, words hidden (round 2: an empty bottom half read as unfinished)
                if tb < 0 and rt < 0:
                    put(frame, x['half'], W / 2, (y0 + y1) / 2, a=1.0 if i == 0 else clamp((tl + 0.05) / 0.2))
                    frame.alpha_composite(self._wyr_dim(s, 165), (0, y0))
                    put(frame, x['chip'], 30 + x['chip'].size[0] / 2, WYR_SEAM + 62)
                    continue
                a, sc = (1.0, 1.0 + 0.04 * (1 - ease_out_cubic(tb / 0.3))) if rt < 0 else (1.0, 1.0)
                if rt < 0 and tb < 0.25:   # the dim lifts
                    put(frame, x['half'], W / 2, (y0 + y1) / 2, s=sc)
                    frame.alpha_composite(self._wyr_dim(s, int(165 * (1 - tb / 0.25))), (0, y0))
                    a = clamp(tb / 0.15)
                    put(frame, x['text'], W / 2, self._wyr_label_y(x, s), a=a)
                    put(frame, x['chip'], 30 + x['chip'].size[0] / 2, WYR_SEAM + 62)
                    continue
            put(frame, x['half'], W / 2, (y0 + y1) / 2, s=sc, a=a)
            ly = self._wyr_label_y(x, s)
            put(frame, x['text'], W / 2, ly, a=a)
            if x['twist'] is not None and tl >= twist_at and rt < 0:
                ty = ly - (x['text'].size[1] + x['twist'].size[1]) / 2 - 8 if s == 'a' else ly + (x['text'].size[1] + x['twist'].size[1]) / 2 + 8
                put(frame, x['twist'], W / 2, ty, s=max(0.01, ease_out_back((tl - twist_at) / 0.3)))
            put(frame, x['chip'], 30 + x['chip'].size[0] / 2, WYR_SEAM + (-62 if s == 'a' else 62), a=a)
            if 'credit' in x:
                put(frame, x['credit'], W - 24 - x['credit'].size[0] / 2, WYR_SEAM + (-26 if s == 'a' else 26), a=a)
        if rt < 0:
            put(frame, L['or'], W / 2, WYR_SEAM, s=0.85 + 0.15 * pop)
            frac = clamp((q - tl) / q)
            half = int(420 * frac)
            if half > 16:
                d = ImageDraw.Draw(frame)
                col = (255, 72, 96) if (q - tl) <= 1.0 else WHITE
                bar(d, int(W / 2 - 92 - half), WYR_SEAM - 8, int(W / 2 - 92), WYR_SEAM + 8, col + (240,))
                bar(d, int(W / 2 + 92), WYR_SEAM - 8, int(W / 2 + 92 + half), WYR_SEAM + 8, col + (240,))
            return
        if not side:   # no pick: the halves stay
            return
        x = L[side]
        r = self.plan['rounds'][i]
        src = self._wyr_stream(i, side).frame(r.get('_wk0_' + side, 0) + int(rt * FPS)) if x['live'] else None
        src = src or x['clipsrc'] or x['src']
        if src is None:   # emoji only: the half grows instead
            put(frame, x['half'], W / 2, sum(WYR_HALF[side]) / 2 + (H / 2 - sum(WYR_HALF[side]) / 2) * g, s=1 + 0.9 * g)
            vy, vh = H / 2, 600
        else:
            screen, (vx, vy, vw, vh) = self._wyr_reveal_screen(src, x['live'], rt)
            put(frame, screen, W / 2, H / 2, s=0.94 + 0.06 * g, a=clamp(rt / 0.25))
        put(frame, L['label'], W / 2, vy + vh / 2 + 100, s=max(0.01, ease_out_back((rt - 0.25) / 0.3)))
        # the one mid-video action line (QuizRenderer.mid_cta) sits under the label (and the vote bar), never on them
        m = self.mid_cta()
        if m:
            below = vy + vh / 2 + (210 + L['bar'].size[1] / 2 if L.get('votes') else 100 + L['label'].size[1] / 2)
            self.mid_cta_y = below + 18 + m['layer'].size[1] / 2
        put(frame, L['badge'], 40 + L['badge'].size[0] / 2, vy - vh / 2 + 150, s=max(0.01, ease_out_back((rt - 0.35) / 0.3)))   # clear of the v2 CTA pill
        if L.get('votes'):
            put(frame, L['bar'], W / 2, vy + vh / 2 + 210, s=max(0.01, ease_out_back((rt - 0.5) / 0.35)))

    def _vote_bar(self, pa, pb):
        """Real vote split (only drawn when the item carries real counts): A's colour left, B's right."""
        w, h = 820, 76
        img = Image.new('RGBA', (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([0, 0, w - 1, h - 1], radius=h // 2, fill=(20, 110, 220, 255))
        xa = int(w * pa / 100)
        if xa > h:
            d.rounded_rectangle([0, 0, xa, h - 1], radius=h // 2, fill=(225, 40, 64, 255))
            d.rectangle([xa - h // 2, 0, xa, h - 1], fill=(225, 40, 64, 255))
        for txt, x in ((f'{pa}%', 70), (f'{pb}%', w - 70)):
            t = text_layer(txt, 46, fill=WHITE, stroke=4, stroke_fill=NAVY)
            img.alpha_composite(t, (int(x - t.size[0] / 2), (h - t.size[1]) // 2))
        return with_shadow(img, blur=8, offset=(0, 5))

    def _or_badge(self):
        size = 150
        img = Image.new('RGBA', (size * 3, size * 3), (0, 0, 0, 0))
        ImageDraw.Draw(img).ellipse([0, 0, size * 3 - 1, size * 3 - 1], fill=WHITE + (255,))
        img = img.resize((size, size), Image.LANCZOS)
        t = text_layer('OR', 76, fill=NAVY)
        img.alpha_composite(t, ((size - t.size[0]) // 2, (size - t.size[1]) // 2 + 2))
        return with_shadow(img, blur=10, offset=(0, 6))

    # ── media formats ──
    def _card(self, w=CARD_W, h=CARD_H, color=WHITE):
        """Rounded frame + shadow and the photo mask for a w x h picture (cached per size and colour)."""
        key = (w, h, color)
        if key not in self._cards:
            b = 14
            card = Image.new('RGBA', (w + 2 * b, h + 2 * b), (0, 0, 0, 0))
            ImageDraw.Draw(card).rounded_rectangle([0, 0, card.size[0] - 1, card.size[1] - 1], radius=30, fill=color + (255,))
            m = Image.new('L', (w, h), 0)
            ImageDraw.Draw(m).rounded_rectangle([0, 0, w - 1, h - 1], radius=20, fill=255)
            self._cards[key] = (with_shadow(card), m)
        return self._cards[key]

    def _photo_card(self):
        """White rounded frame + shadow, drawn once; the (animated) photo is pasted inside."""
        card, self._photo_mask = self._card()
        return card

    @staticmethod
    def _fit_photo(img, top_bias, w=CARD_W, h=CARD_H):
        """Crop to the card's aspect (faces sit high in photos) and resize."""
        iw, ih = img.size
        ar = w / h
        if iw / ih > ar:
            nw = int(ih * ar)
            img = img.crop(((iw - nw) // 2, 0, (iw - nw) // 2 + nw, ih))
        else:
            nh = int(iw / ar)
            y0 = int(max(0, min(ih - nh, (ih - nh) * top_bias)))
            img = img.crop((0, y0, iw, y0 + nh))
        return on_backdrop(img).resize((w, h), Image.LANCZOS)

    @staticmethod
    def _fit_portrait(img):
        """VTuber portraits: head and shoulders only (the top of the picture, 72% of its width)."""
        iw, ih = img.size
        cw = iw * 0.72
        ch = cw * CARD_H / CARD_W
        if ch > ih:
            ch, cw = ih, ih * CARD_W / CARD_H
        x0 = (iw - cw) / 2
        return on_backdrop(img.crop((int(x0), 0, int(x0 + cw), int(ch)))).resize((CARD_W, CARD_H), Image.LANCZOS)

    @staticmethod
    def _char_img(c):
        """Themed art (local file from the theme pool) when the round has it, else the AniList portrait."""
        f = c.get('image_file')
        if f and os.path.exists(f):
            return Image.open(f).convert('RGB')
        return media.fetch_image(c['image'])

    def _prep_character(self, r):
        self._photo_card()
        img = self._char_img(r)
        photo = self._fit_portrait(img) if self.fmt == 'vtuber' else self._fit_photo(img, 0.15)
        name = r.get('name') or r['answer']
        ans, _ = self._answer_pill(name)
        if self.fmt == 'vtuber':
            sub = r.get('agency', '') + (' (graduated)' if r.get('graduated') else '')
        else:
            sub = r.get('anime') if self.fmt in ('character', 'voice') else r.get('group')
        subl = text_layer(sub.upper(), 50, fill=self.accent, stroke=6, max_w=960) if sub else None
        return {'photo': photo, 'answer': ans, 'sub': subl}

    _prep_idol = _prep_character
    _prep_vtuber = _prep_character

    # ── silhouette / eyes / outfit: precomputed in character-extras.json + assets/pop2 (no model runs at render time) ──
    def _load_extras(self):
        """Keep the rounds whose stored files are intact and pass the render-time checks; spares replace the rest (same level)."""
        want = self.plan.get('want') or min(5, len(self.plan['rounds']))
        ok, bad = [], []
        for r in self.plan['rounds']:
            why = extra_check(self.fmt, r)
            (bad if why else ok).append((r, why))
        for r, why in bad:
            print(f"{self.fmt} item dropped: {r.get('name')}: {why}", file=sys.stderr)
        pool = [r for r, _ in ok]
        chosen = []
        for d in RAMPS.get(want, RAMPS[5]):
            c = next((r for r in pool if r not in chosen and int(r.get('difficulty', 2)) == d), None) or next((r for r in pool if r not in chosen), None)
            if c:
                chosen.append(c)
        if len(chosen) < 3:
            raise RuntimeError(f'only {len(chosen)} {self.fmt} items passed the render-time checks')
        self.fetch_log.update({'extras': f'{len(chosen)}/{len(self.plan["rounds"])}', 'dropped': len(bad)})
        self.plan['rounds'] = chosen
        self._order_rounds()

    @staticmethod
    def _gradient_card(w, h, top=(250, 250, 252), bot=(228, 230, 238)):
        a = np.linspace(0, 1, h)[:, None, None]
        arr = (np.array(top) * (1 - a) + np.array(bot) * a).repeat(w, axis=1).astype(np.uint8)
        return Image.fromarray(arr, 'RGB')

    @staticmethod
    def _burst_card(w, h, inner=(255, 238, 160), outer=(255, 150, 30), rays=18):
        """Warm radial glow with soft sun rays behind the silhouette (gold reads clean on the purple background)."""
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        cx, cy = w / 2, h * 0.46
        d = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2) / (0.75 * math.hypot(w / 2, h / 2))
        d = np.clip(d, 0, 1)[..., None] ** 1.2
        arr = np.array(inner, np.float32) * (1 - d) + np.array(outer, np.float32) * d
        ang = np.arctan2(yy - cy, xx - cx)
        ray = (np.sin(ang * rays) > 0.35).astype(np.float32)[..., None]
        arr = arr + ray * 16 * (1 - d * 0.4)
        return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), 'RGB')

    def _flash(self, w, h, a):
        """White hit over a card at the reveal (a: 0-1)."""
        key = ('flash', w, h)
        if key not in self._cards:
            f = Image.new('RGBA', (w, h), (0, 0, 0, 0))
            ImageDraw.Draw(f).rounded_rectangle([0, 0, w - 1, h - 1], radius=20, fill=(255, 255, 255, 255))
            self._cards[key] = f
        return faded(self._cards[key], a)

    def _prep_silhouette(self, r):
        base = os.path.join(POP2, r.get('dir') or 'sil', str(r.get('file_id') or r['id']))
        col, mk = Image.open(base + '.jpg').convert('RGB'), Image.open(base + '.png').convert('L')
        cw, ch = CARD_W, CARD_H   # same card as the character format: clear of the progress bar and the timer
        card, mask = self._card(cw, ch)
        fit = min((cw * 0.86) / col.size[0], (ch * 0.9) / col.size[1])
        size = (max(2, int(col.size[0] * fit)), max(2, int(col.size[1] * fit)))
        # crisp, smooth edge: upsample the small mask, then a soft threshold
        m = mk.resize(size, Image.BICUBIC).filter(ImageFilter.GaussianBlur(0.8)).point(
            lambda v: 0 if v < 100 else 255 if v > 156 else int((v - 100) * 255 / 56))
        c = col.resize(size, Image.LANCZOS)
        pos = ((cw - size[0]) // 2, ch - size[1] - int(ch * 0.05))
        back = self._burst_card(cw, ch).convert('RGBA')
        # soft floor shadow under the feet grounds the figure
        fl = Image.new('L', (cw, ch), 0)
        ImageDraw.Draw(fl).ellipse([cw / 2 - size[0] * 0.42, pos[1] + size[1] - 16, cw / 2 + size[0] * 0.42, pos[1] + size[1] + 16], fill=90)
        back.paste(Image.new('RGBA', (cw, ch), (120, 50, 0, 255)), (0, 0), fl.filter(ImageFilter.GaussianBlur(10)))
        dark = back.copy()
        dark.paste(Image.new('RGBA', size, (20, 8, 40, 255)), pos, m)
        lit = back.copy()
        lit.paste(c.convert('RGBA'), pos, m)
        for im in (dark, lit):
            im.putalpha(mask)
        ans, _ = self._answer_pill(r['name'])
        sub = text_layer(str(r.get('anime') or '').upper(), 50, fill=self.accent, stroke=6, max_w=960) if r.get('anime') else None
        return {'dark': dark, 'lit': lit, 'card': card, 'answer': ans, 'sub': sub}

    def _draw_silhouette(self, frame, i, tl, q, pop, L):
        cx, cy = W / 2, 900
        s = (0.92 + 0.08 * pop) * (1 + 0.03 * clamp(tl / max(0.1, q)))   # slow push-in over the countdown
        if tl < q:
            put(frame, L['card'], cx, cy, s=s)
            put(frame, L['dark'], cx, cy, s=s)
            self.draw_timer(frame, q - tl, q, y=1345)
            return
        rt = tl - q
        hit = 1 + 0.04 * max(0.0, 1 - rt / 0.25)   # a small punch at the reveal
        put(frame, L['card'], cx, cy, s=hit)
        put(frame, L['dark'], cx, cy, s=hit)
        put(frame, L['lit'], cx, cy, s=hit, a=clamp((rt - 0.04) / 0.4))  # the colour fades in
        if rt < 0.3:
            put(frame, self._flash(CARD_W, CARD_H, 0.55 * (1 - rt / 0.3)), cx, cy, s=hit)
        put(frame, L['answer'], W / 2, 1335, s=max(0.01, ease_out_back((rt - 0.1) / 0.3)))
        if L['sub'] is not None:
            put(frame, L['sub'], W / 2, 1440, a=clamp((rt - 0.3) / 0.2))

    # outfit: a card that shows the waist-to-feet part of the picture and zooms out to the whole picture at the reveal
    def _prep_zoom(self, r, pic, box, c0, c1, band=None):
        """pic: the full picture, box: start view (fractions of pic), c0 / c1: card sizes before / after the reveal."""
        ans, _ = self._answer_pill(r['name'])
        sub = text_layer(str(r.get('anime') or '').upper(), 50, fill=self.accent, stroke=6, max_w=960) if r.get('anime') else None
        pw, ph = pic.size
        sc = max(c1[0] / pw, c1[1] / ph)
        bw_, bh_ = max(c1[0], int(pw * sc)), max(c1[1], int(ph * sc))
        arr = np.asarray(pic)
        edge = np.concatenate([arr[:6].reshape(-1, 3), arr[-6:].reshape(-1, 3), arr[:, :6].reshape(-1, 3), arr[:, -6:].reshape(-1, 3)])
        if edge.mean() > 228:   # cut-out art on white: a clean light backdrop, not a blurred smear of the picture
            bg = Image.new('RGB', (bw_, bh_), tuple(int(v) for v in np.median(edge, axis=0)))
        else:
            bg = pic.resize((max(2, int(pw * sc / 6)), max(2, int(ph * sc / 6))), Image.BILINEAR).filter(ImageFilter.GaussianBlur(4))
            bg = Image.blend(bg.resize((bw_, bh_), Image.BILINEAR), Image.new('RGB', (bw_, bh_), (255, 255, 255)), 0.25)
        x0, y0, x1, y1 = box[0] * pw, box[1] * ph, box[2] * pw, box[3] * ph
        return {'pic': pic, 'box': (x0, y0, x1, y1), 'c0': c0, 'c1': c1, 'bg': bg, 'answer': ans, 'sub': sub,
                'band': band.convert('RGB').resize(c0, Image.LANCZOS) if band is not None else None}

    @staticmethod
    def _zoom_frame(L, p, drift=0.0):
        """The card image at zoom progress p (0 = the start view, 1 = the whole picture), as an RGB image of the card's size then."""
        pic, (bx0, by0, bx1, by1) = L['pic'], L['box']
        pw, ph = pic.size
        e = ease_out_cubic(p)
        cw = int(round((L['c0'][0] + (L['c1'][0] - L['c0'][0]) * e) / 2) * 2)
        ch = int(round((L['c0'][1] + (L['c1'][1] - L['c0'][1]) * e) / 2) * 2)
        ar = cw / ch

        def fit(w, h):
            return (h * ar, h) if w / h < ar else (w, w / ar)
        sw, sh = fit(bx1 - bx0, by1 - by0)
        ew, eh = fit(pw, ph)
        vw = math.exp(math.log(sw) * (1 - e) + math.log(ew) * e)
        vh = vw / ar
        vcx = (bx0 + bx1) / 2 + (pw / 2 - (bx0 + bx1) / 2) * e + drift * vw * 0.012
        vcy = (by0 + by1) / 2 + (ph / 2 - (by0 + by1) / 2) * e
        scale = cw / vw
        x0, y0 = vcx - vw / 2, vcy - vh / 2
        bgi = L['bg']
        bs = max(cw / bgi.size[0], ch / bgi.size[1])
        bgr = bgi.resize((max(cw, int(bgi.size[0] * bs)), max(ch, int(bgi.size[1] * bs))), Image.BILINEAR)
        out = bgr.crop(((bgr.size[0] - cw) // 2, (bgr.size[1] - ch) // 2, (bgr.size[0] - cw) // 2 + cw, (bgr.size[1] - ch) // 2 + ch))
        vx0, vy0 = max(0.0, x0), max(0.0, y0)
        vx1, vy1 = min(float(pw), x0 + vw), min(float(ph), y0 + vh)
        if vx1 - vx0 > 1 and vy1 - vy0 > 1:
            part = pic.crop((int(vx0), int(vy0), int(math.ceil(vx1)), int(math.ceil(vy1))))
            tw, th = max(1, int(round(part.size[0] * scale))), max(1, int(round(part.size[1] * scale)))
            part = part.resize((tw, th), Image.LANCZOS if scale < 3 else Image.BICUBIC)
            out.paste(part, (int(round((int(vx0) - x0) * scale)), int(round((int(vy0) - y0) * scale))))
        return out

    def _draw_zoom(self, frame, i, tl, q, pop, L, cy, drift=True):
        s = (0.92 + 0.08 * pop) * (1 + 0.03 * clamp(tl / max(0.1, q)))   # slow push-in over the countdown (no frozen frames)
        if tl < q:
            w, h = L['c0']
            card, mask = self._card(w, h)
            put(frame, card, W / 2, cy, s=s)
            im = L['band'] if L['band'] is not None else self._zoom_frame(L, 0.0, drift=(tl / q - 0.5) if drift else 0.0)
            im = im.convert('RGBA')
            im.putalpha(mask)
            put(frame, im, W / 2, cy, s=s)
            self.draw_timer(frame, q - tl, q, y=1345)
            return
        rt = tl - q
        p = clamp(rt / 0.9)
        im = self._zoom_frame(L, p, drift=0.5 * (1 - ease_out_cubic(p)) if drift else 0.0)
        cw, ch = im.size
        card, mask = self._card(cw, ch)
        im = im.convert('RGBA')
        im.putalpha(mask)
        put(frame, card, W / 2, cy)
        put(frame, im, W / 2, cy)
        if rt < 0.3:
            put(frame, self._flash(cw, ch, 0.5 * (1 - rt / 0.3)), W / 2, cy)
        put(frame, L['answer'], W / 2, 1335, s=max(0.01, ease_out_back((rt - 0.3) / 0.3)))
        if L['sub'] is not None:
            put(frame, L['sub'], W / 2, 1440, a=clamp((rt - 0.5) / 0.2))

    # eyes: ONE eye, very tight, in a slightly tilted card that breathes; at the reveal it slides left and shrinks while
    # the character's portrait card slides in beside it (the layout of the popular "guess the anime eyes" quizzes)
    EYE_CARD = (840, 580)   # with the tilt it stays left of the Shorts like / comment column (x < 990)
    EYE_SMALL = 0.47
    EYE_PORT = (410, 590)

    def _prep_eyes(self, r):
        base = os.path.join(POP2, r.get('dir') or 'eyes', str(r.get('file_id') or r['id']))
        eye, port = Image.open(base + '.jpg').convert('RGB'), Image.open(base + '_p.jpg').convert('RGB')
        ew, eh = self.EYE_CARD
        if eye.size != (ew, eh):
            eye = cover_crop(eye, ew, eh)
        card, mask = self._card(ew, eh)
        pw, ph = self.EYE_PORT
        pcard, pmask = self._card(pw, ph)
        pim = self._fit_photo(port, 0.12, pw, ph).convert('RGBA')
        pim.putalpha(pmask)
        pc = pcard.copy()
        pc.alpha_composite(pim, ((pc.size[0] - pw) // 2, (pc.size[1] - ph) // 2))
        ans, _ = self._answer_pill(r['name'])
        sub = text_layer(str(r.get('anime') or '').upper(), 50, fill=self.accent, stroke=6, max_w=960) if r.get('anime') else None
        return {'eye': eye, 'card': card, 'mask': mask, 'port': pc.rotate(2.0, resample=Image.BICUBIC, expand=True),
                'answer': ans, 'sub': sub}

    def _eye_layer(self, L, zoom, flash=0.0):
        """Eye card (frame + picture) at a slow push-in `zoom` (1 = as stored)."""
        ew, eh = self.EYE_CARD
        eye = L['eye']
        if zoom > 1.001:
            zw, zh = ew / zoom, eh / zoom
            eye = eye.resize((ew, eh), Image.BICUBIC, box=((ew - zw) / 2, (eh - zh) / 2, (ew + zw) / 2, (eh + zh) / 2))
        im = eye.convert('RGBA')
        if flash > 0.01:
            im = Image.blend(im, Image.new('RGBA', (ew, eh), (255, 255, 255, 255)), min(1.0, flash))
        im.putalpha(L['mask'])
        out = L['card'].copy()
        out.alpha_composite(im, ((out.size[0] - ew) // 2, (out.size[1] - eh) // 2))
        return out

    def _draw_eyes(self, frame, i, tl, q, pop, L):
        cy = 900
        ang = (-1.5, 1.3, -1.2, 1.5, -1.3)[i % 5]
        if tl < q:
            s = 0.9 + 0.1 * pop
            zoom = 1.0 + 0.06 * clamp(tl / max(0.1, q))           # slow push-in over the countdown
            bob = 6 * math.sin(tl * 2 * math.pi / 2.2)
            card = self._eye_layer(L, zoom).rotate(ang + 0.6 * math.sin(tl * 2 * math.pi / 3.1), resample=Image.BICUBIC, expand=True)
            put(frame, card, W / 2, cy + bob, s=s)
            self.draw_timer(frame, q - tl, q, y=1345)
            return
        rt = tl - q
        e = ease_out_cubic(clamp(rt / 0.45))
        flash = 0.85 * max(0.0, 1 - rt / 0.22)
        sc = 1 + (self.EYE_SMALL - 1) * e
        ex = W / 2 + (285 - W / 2) * e
        card = self._eye_layer(L, 1.06, flash).rotate(ang * (1 - e) - 2.0 * e, resample=Image.BICUBIC, expand=True)
        put(frame, card, ex, cy, s=sc)
        if rt > 0.12:
            k = clamp((rt - 0.12) / 0.4)
            px = W + 260 + (757 - (W + 260)) * ease_out_cubic(k)   # rests at x <= 987: clear of the Shorts buttons
            put(frame, L['port'], px, cy, s=max(0.01, 0.85 + 0.15 * ease_out_back(k)))
        put(frame, L['answer'], W / 2, 1335, s=max(0.01, ease_out_back((rt - 0.35) / 0.3)))
        if L['sub'] is not None:
            put(frame, L['sub'], W / 2, 1440, a=clamp((rt - 0.55) / 0.2))

    def _prep_outfit(self, r):
        full = Image.open(os.path.join(POP2, r.get('dir') or 'outfit', f"{r.get('file_id') or r['id']}.jpg")).convert('RGB')
        return self._prep_zoom(r, full, r['crop'], (CARD_W, CARD_H), (520, 660))

    def _draw_outfit(self, frame, i, tl, q, pop, L):
        self._draw_zoom(frame, i, tl, q, pop, L, 900)

    def _prep_cityphoto(self, r):
        photo = fit_contain(on_backdrop(media.fetch_image(r['image'])), 940, 600)
        card, mask = self._card(*photo.size)
        ans, _ = self._answer_pill(r['name'])
        cname = CITY_COUNTRY[r['iso2']][0]
        flag = flag_card(r['iso2'], 84, 58, border=4, radius=8)
        label = text_layer(cname, 50, fill=WHITE, stroke=6)
        country = Image.new('RGBA', (flag.size[0] + label.size[0] - 30, max(flag.size[1], label.size[1])), (0, 0, 0, 0))
        country.alpha_composite(flag, (0, (country.size[1] - flag.size[1]) // 2))
        country.alpha_composite(label, (flag.size[0] - 30, (country.size[1] - label.size[1]) // 2))
        fact = text_layer(r['fact'].upper(), 44, fill=self.accent, stroke=6, max_w=980) if r.get('fact') else None
        author, _, lic = str(r.get('credit') or '').rpartition(', ')
        author = author if len(author) <= 34 else author[:32].rstrip(' ,(') + '…'
        credit = text_layer(f'PHOTO: {author}, {lic}' if author else f'PHOTO: {lic}', 22, fill=(255, 255, 255, 215), stroke=3,
                            stroke_fill=(0, 0, 0, 160), max_w=photo.size[0] - 40, min_size=14) if r.get('credit') else None
        return {'photo': photo, 'card': card, 'mask': mask, 'answer': ans, 'country': country, 'fact': fact, 'credit': credit}

    def _blur_zoom(self, ph, tl, q, focus_y):
        """The shared question effect: zoomed in and blurred, sharpening as the timer runs down."""
        w, h = ph.size
        if tl >= q:
            return ph
        p = clamp(tl / q)
        z = 2.1 - 1.1 * ease_out_cubic(p)
        radius = 26 * (1 - p) ** 1.3 + 1.5
        if z > 1.001:
            cw, ch = w / z, h / z
            x0, y0 = (w - cw) / 2, (h - ch) * focus_y
            ph = ph.crop((int(x0), int(y0), int(x0 + cw), int(y0 + ch))).resize((w, h), Image.BILINEAR)
        if radius > 0.5:
            f = max(1, int(radius / 3))
            small = ph.resize((w // f, h // f), Image.BILINEAR).filter(ImageFilter.GaussianBlur(radius / f))
            ph = small.resize((w, h), Image.BILINEAR)
        return ph

    _prep_nightcity = _prep_cityphoto   # night skyline photos: the cityphoto card, its own palette / titles

    def _prep_cuisine(self, r):
        """Guess the dish: the cityphoto card; the reveal shows the dish's country (flag + name) and the dish name."""
        photo = fit_contain(on_backdrop(media.fetch_image(r['image'])), 940, 600)
        card, mask = self._card(*photo.size)
        ans, _ = self._answer_pill(r['name'])
        iso = str(r.get('iso2') or '').upper()
        label = text_layer(str(r.get('country') or '').upper(), 50, fill=WHITE, stroke=6)
        try:
            flag = flag_card(iso, 84, 58, border=4, radius=8)
        except Exception:  # noqa: BLE001  (no flag file: the country name alone)
            flag = None
        if flag is not None:
            country = Image.new('RGBA', (flag.size[0] + label.size[0] - 30, max(flag.size[1], label.size[1])), (0, 0, 0, 0))
            country.alpha_composite(flag, (0, (country.size[1] - flag.size[1]) // 2))
            country.alpha_composite(label, (flag.size[0] - 30, (country.size[1] - label.size[1]) // 2))
        else:
            country = label
        fact = text_layer(r['fact'].upper(), 44, fill=self.accent, stroke=6, max_w=980) if r.get('fact') else None
        author, _, lic = str(r.get('credit') or '').rpartition(', ')
        author = author if len(author) <= 34 else author[:32].rstrip(' ,(') + '…'
        credit = text_layer(f'PHOTO: {author}, {lic}' if author else f'PHOTO: {lic}', 22, fill=(255, 255, 255, 215), stroke=3,
                            stroke_fill=(0, 0, 0, 160), max_w=photo.size[0] - 40, min_size=14) if r.get('credit') else None
        return {'photo': photo, 'card': card, 'mask': mask, 'answer': ans, 'country': country, 'fact': fact, 'credit': credit}

    def _draw_cityphoto(self, frame, i, tl, q, pop, L):
        cx, cy = W / 2, 868
        s = 0.92 + 0.08 * pop
        put(frame, L['card'], cx, cy, s=s)
        ph = self._blur_zoom(L['photo'], tl, q, 0.45).convert('RGBA')
        ph.putalpha(L['mask'])
        put(frame, ph, cx, cy, s=s)
        bottom = cy + L['photo'].size[1] / 2
        if tl < q:
            self.draw_timer(frame, q - tl, q, y=1345)
        else:
            rt = tl - q
            if L['credit'] is not None:
                put(frame, L['credit'], cx, bottom - 22, a=clamp(rt / 0.3))
            put(frame, L['country'], W / 2, bottom + 62, s=max(0.01, ease_out_back(rt / 0.3)))
            put(frame, L['answer'], W / 2, 1345, s=max(0.01, ease_out_back((rt - 0.05) / 0.3)))
            if L['fact'] is not None:
                put(frame, L['fact'], W / 2, 1448, a=clamp((rt - 0.2) / 0.25))

    def _draw_nightcity(self, frame, i, tl, q, pop, L):
        self._draw_cityphoto(frame, i, tl, q, pop, L)

    def _draw_cuisine(self, frame, i, tl, q, pop, L):
        self._draw_cityphoto(frame, i, tl, q, pop, L)

    @staticmethod
    def _spectrum(a):
        """Per-frame (30 fps) spectrum bars of a snippet, 28 log-spaced bands, computed once."""
        hop = sound.SR // 30
        bands = []
        edges = np.maximum(np.geomspace(3, 600, 29).astype(int), np.arange(29) + 3)  # log spacing collapses at the low end
        for k in range(0, len(a) - 2048, hop):
            spec = np.abs(np.fft.rfft(a[k:k + 2048] * np.hanning(2048)))[:600]
            bands.append([float(spec[edges[i]:max(edges[i] + 1, edges[i + 1])].mean()) for i in range(28)])
        bands = np.nan_to_num(np.array(bands)) if bands else np.zeros((1, 28))
        return np.clip(bands / (float(np.percentile(bands, 95)) or 1.0), 0, 1.2)

    def _prep_opening(self, r):
        cover = self._fit_photo(media.fetch_image(r['cover']), 0.0) if r.get('cover') else None
        ans, _ = self._answer_pill(r['title'])
        sub = text_layer(str(r.get('year') or '').upper() or 'ANIME OPENING', 46, fill=self.accent, stroke=6, max_w=900)
        return {'cover': cover, 'answer': ans, 'sub': sub, 'bands': self._spectrum(r['_audio']), **self._media_layers(r, 940, 540)}

    # ── song: the hook on a spinning record, then the music video / opening plays on ──
    def _prep_song(self, r):
        ans, sub = self._answer_pill(f"{r['title']} ({r['artist']})")
        chip = pill(SONG_TYPE.get(r.get('type'), 'SONG'), 42, WHITE, fg=NAVY, pad_x=28, pad_y=10)
        show = r.get('anime') or r.get('anime_film')  # anime songs: which show / film it is from
        extra = text_layer(short_title(show, 30).upper(), 40, fill=WHITE, stroke=5, max_w=900) if show else None
        return {'answer': ans, 'sub': sub, 'chip': with_shadow(chip, blur=8, offset=(0, 5)), 'bands': self._spectrum(r['_audio']),
                'show': extra, **self._media_layers(r, 940, 540)}

    def _draw_bars(self, frame, L, k, base=1215):
        vals = L['bands'][k] if 0 <= k < len(L['bands']) else np.zeros(28)
        d = ImageDraw.Draw(frame)
        bw, gap = 22, 10
        x = W / 2 - (28 * bw + 27 * gap) / 2
        for v in vals:
            h = 12 + 150 * float(v)
            bar_rect(d, [x, base - h, x + bw, base], 8, self.accent + (230,))
            x += bw + gap

    def _draw_song(self, frame, i, tl, q, pop, L):
        cx, cy = W / 2, 900
        lead = self.clip_at.get(i, CLIP_AT)
        if tl < q:
            # the chip sits between the progress bars and the record (top edge cy - 260 = 640; owner 2026-10-31: they overlapped)
            put(frame, L['chip'], W / 2, 575, s=max(0.01, ease_out_back((tl + self.pop_offset) / 0.3)))
            put(frame, self._vinyl(520, max(0.0, tl - lead) * 200), cx, cy, s=0.9 + 0.1 * pop)
            self._draw_bars(frame, L, int((tl - lead) * 30), base=1250)
            self._timer(frame, i, tl, q, y=1360)
        else:
            rt = tl - q
            # the clip continues exactly where the question's audio is: frames from the countdown's length in
            self._draw_media(frame, i, L, rt, cx, cy - 10, t0=q - lead)
            if 'vsize' not in L and 'pic' not in L:
                put(frame, self._vinyl(520, (q - lead) * 200 + rt * 90), cx, cy, s=0.9)
            put(frame, L['answer'], W / 2, 1335, s=max(0.01, ease_out_back(rt / 0.3)))
            if L['sub'] is not None:
                put(frame, L['sub'], W / 2, 1440, a=clamp((rt - 0.15) / 0.2))
            if L['show'] is not None:
                put(frame, L['show'], W / 2, 1510, a=clamp((rt - 0.3) / 0.2))

    def _vinyl(self, size, angle):
        if not hasattr(self, '_disc'):
            ss = 2
            S = size * ss
            d0 = Image.new('RGBA', (S, S), (0, 0, 0, 0))
            d = ImageDraw.Draw(d0)
            d.ellipse([0, 0, S - 1, S - 1], fill=(16, 16, 20, 255))
            for k in range(8, 46, 3):
                rr = S / 2 * k / 50
                d.ellipse([S / 2 - rr, S / 2 - rr, S / 2 + rr, S / 2 + rr], outline=(40, 40, 48, 255), width=2)
            lr = S * 0.2
            d.ellipse([S / 2 - lr, S / 2 - lr, S / 2 + lr, S / 2 + lr], fill=self.accent + (255,))
            self._disc_q = text_layer('?', int(size * 0.2), fill=NAVY)  # pasted upright, the record spins under it
            # a highlight so the spin is visible
            hl = Image.new('RGBA', (S, S), (0, 0, 0, 0))
            ImageDraw.Draw(hl).pieslice([0, 0, S - 1, S - 1], -30, 10, fill=(255, 255, 255, 28))
            d0.alpha_composite(hl)
            self._disc = d0.resize((size, size), Image.LANCZOS)
        disc = self._disc.rotate(-angle, resample=Image.BICUBIC)
        q = self._disc_q
        disc.alpha_composite(q, ((size - q.size[0]) // 2, (size - q.size[1]) // 2))
        return disc

    def _draw_character(self, frame, i, tl, q, pop, L):
        cx, cy = W / 2, 900
        card = self._photo_card()
        put(frame, card, cx, cy, s=0.92 + 0.08 * pop)
        focus = {'idol': 0.12, 'vtuber': 0.2}.get(self.fmt, 0.3)  # zoom towards the face
        ph = self._blur_zoom(L['photo'], tl, q, focus).convert('RGBA')
        ph.putalpha(self._photo_mask)
        put(frame, ph, cx, cy, s=0.92 + 0.08 * pop)
        if tl < q:
            self.draw_timer(frame, q - tl, q, y=1345)
        else:
            rt = tl - q
            put(frame, L['answer'], W / 2, 1335, s=max(0.01, ease_out_back(rt / 0.3)))
            if L['sub'] is not None:
                put(frame, L['sub'], W / 2, 1440, a=clamp((rt - 0.15) / 0.2))

    _draw_idol = _draw_character
    _draw_vtuber = _draw_character

    # ── duel: two characters, one question, the fans' pick ──
    def _prep_duel(self, r):
        a, b = r['a'], r['b']
        win = 0 if r['winner'] == 'a' else 1
        sides = []
        for c in (a, b):
            photo = self._fit_photo(self._char_img(c), 0.1, DUEL_W, DUEL_H).convert('RGBA')
            _, mask = self._card(DUEL_W, DUEL_H)
            photo.putalpha(mask)
            heart = emoji_img('❤️', 42)
            num = text_layer(f"{c['favourites']:,}", 46, fill=NAVY)
            fav = Image.new('RGBA', (heart.size[0] + num.size[0] + 60, max(heart.size[1], num.size[1]) + 22), (0, 0, 0, 0))
            ImageDraw.Draw(fav).rounded_rectangle([0, 0, fav.size[0] - 1, fav.size[1] - 1], radius=fav.size[1] // 2, fill=WHITE + (255,))
            fav.alpha_composite(heart, (24, (fav.size[1] - heart.size[1]) // 2))
            fav.alpha_composite(num, (24 + heart.size[0] + 8, (fav.size[1] - num.size[1]) // 2))
            show = short_title(c.get('anime'), 24).upper()
            show = (text_layer(show, 32, fill=self.accent, stroke=5, max_w=480, min_size=24) if len(show) <= 34 else
                    text_block(show, 32, fill=self.accent, stroke=5, max_w=480, max_lines=2))  # one line unless very long
            sides.append({'photo': photo, 'name': text_layer(c['name'].upper(), 50, stroke=6, max_w=480), 'anime': show,
                          'fav': with_shadow(fav, blur=8, offset=(0, 5))})
        w, l = (a, b) if win == 0 else (b, a)
        verdict = text_layer(f"FANS PICKED {w['name'].split(' (')[0].upper()}", 72, fill=GOLD, stroke=8, max_w=1000)
        counts = text_layer(f"{w['favourites']:,} VS {l['favourites']:,} FAVORITES ON ANILIST", 36, stroke=5, max_w=980)
        from render_quiz import check_mark
        return {'sides': sides, 'win': win, 'q': text_block(r['question'].upper(), 68, max_w=980, max_lines=2),
                'verdict': verdict, 'counts': counts, 'check': check_mark(96, GREEN)}

    def _draw_duel(self, frame, i, tl, q, pop, L):
        xs, cy = (282, 798), 1000
        white, _ = self._card(DUEL_W, DUEL_H)
        gold, _ = self._card(DUEL_W, DUEL_H, GOLD)
        rt = tl - q
        for k, sd in enumerate(L['sides']):
            t_k = tl + self.pop_offset - 0.12 * k
            s = 0.88 + 0.12 * ease_out_back(t_k / 0.32)
            a = 1.0
            if rt >= 0:
                g = ease_out_cubic(rt / 0.35)
                s = 1 + (0.06 if k == L['win'] else -0.06) * g
                a = 1.0 if k == L['win'] else 1 - 0.5 * g
            put(frame, gold if (rt >= 0 and k == L['win']) else white, xs[k], cy, s=s, a=a)
            put(frame, sd['photo'], xs[k], cy, s=s, a=a)
            put(frame, sd['name'], xs[k], 1318, a=a)
            put(frame, sd['anime'], xs[k], 1374 + (sd['anime'].size[1] - 44) / 2, a=a)
            if rt >= 0:
                put(frame, sd['fav'], xs[k], cy + DUEL_H / 2 * s - 48, s=max(0.01, ease_out_back((rt - 0.1 * k) / 0.3)), a=max(a, 0.8))
                if k == L['win'] and rt > 0.3:
                    put(frame, L['check'], xs[k] + DUEL_W / 2 - 12, cy - DUEL_H / 2 + 12, s=max(0.01, ease_out_back((rt - 0.3) / 0.3)))
        if tl < q:
            put(frame, L['q'], W / 2, 640, s=0.9 + 0.1 * pop)
            self.draw_timer(frame, q - tl, q, y=cy)
        else:
            put(frame, L['q'], W / 2, 640, a=1 - clamp(rt / 0.08))
            put(frame, L['verdict'], W / 2, 612, s=max(0.01, ease_out_back((rt - 0.1) / 0.35)))
            put(frame, L['counts'], W / 2, 690, a=clamp((rt - 0.25) / 0.25))

    # ── scene: a few seconds of the opening, played in a 16:9 card ──
    def _prep_scene(self, r):
        cover = self._fit_photo(media.fetch_image(r['cover']), 0.0) if r.get('cover') else None
        ans, _ = self._answer_pill(r['title'])
        sub = text_layer(str(r.get('year') or '').upper() or 'ANIME', 46, fill=self.accent, stroke=6, max_w=900)
        vw, vh = r.get('_w') or 1280, r.get('_h') or 720
        s = min(SCENE_W / vw, SCENE_H / vh)
        size = (int(vw * s) // 2 * 2, int(vh * s) // 2 * 2)  # the card takes the picture's shape: fitted, never cropped
        card, mask = self._card(*size)
        return {'cover': cover, 'answer': ans, 'sub': sub, 'size': size, 'card': card, 'mask': mask}

    def _clip_frames(self, i, path, size, crop=None, t0=0.0):
        """Decoded frames of a clip from t0 s on at 30 fps, fitted (never cropped) to `size`; one clip in memory at a time."""
        key = (i, path, round(t0, 3))
        if self._frames[0] != key:
            import subprocess
            self._frames = (None, None)  # free the previous round first
            w, h = size
            vf = (f'crop={crop[0]}:{crop[1]}:{crop[2]}:{crop[3]},' if crop else '') + f'fps={FPS},scale={w}:{h}:flags=bicubic,setsar=1'
            r = subprocess.run(['ffmpeg', '-v', 'error'] + (['-ss', f'{t0:.3f}'] if t0 > 0 else []) + ['-i', path, '-vf', vf,
                                '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], capture_output=True)
            n = len(r.stdout) // (w * h * 3)
            frames = np.frombuffer(r.stdout[:n * w * h * 3], dtype=np.uint8).reshape(n, h, w, 3) if n else np.zeros((1, h, w, 3), np.uint8)
            self._frames = (key, frames)
        return self._frames[1]

    def _scene_frames(self, i):
        r = self.plan['rounds'][i]
        return self._clip_frames(i, r['_clip'], self.layers[i]['size'], r.get('_crop'))

    def _draw_scene(self, frame, i, tl, q, pop, L):
        cx, cy = W / 2, 862
        card = L['card']
        at = self.clip_at.get(i, CLIP_AT)
        if tl < q + 0.35:
            fr = self._scene_frames(i)
            k = int(max(0.0, tl - at) * FPS)  # the first frame waits (still) while the narrator talks
            scr = Image.fromarray(fr[min(len(fr) - 1, k)], 'RGB').convert('RGBA')
            scr.putalpha(L['mask'])
            fade = 1 - clamp((tl - q) / 0.35)
            s = (0.92 + 0.08 * pop) * (1 - 0.1 * (1 - fade))
            put(frame, card, cx, cy, s=s, a=fade)
            put(frame, scr, cx, cy, s=s, a=fade)
        if tl < q:
            self._timer(frame, i, tl, q, y=1345)
        else:
            rt = tl - q
            if L['cover'] is not None:
                cover_card = self._photo_card()
                ph = L['cover'].convert('RGBA')
                ph.putalpha(self._photo_mask)
                s = 0.85 + 0.15 * ease_out_back((rt - 0.1) / 0.35)
                a = clamp((rt - 0.1) / 0.2)
                put(frame, cover_card, cx, cy + 28, s=s, a=a)
                put(frame, ph, cx, cy + 28, s=s, a=a)
            put(frame, L['answer'], W / 2, 1335, s=max(0.01, ease_out_back(rt / 0.3)))
            put(frame, L['sub'], W / 2, 1440, a=clamp((rt - 0.15) / 0.2))

    # ── voice: a hidden card with a speaker and a live soundwave ──
    def _prep_voice(self, r):
        base = self._prep_character(r)
        a = r['_audio']
        hop = sound.SR // FPS
        edges = np.geomspace(5, 230, 25).astype(int)  # FFT bins, ~100 Hz .. 5 kHz (speech)
        edges = np.maximum(edges, np.arange(25) + 5)  # at least one bin per band
        bands = []
        for k in range(0, max(1, len(a) - 2048), hop):
            spec = np.abs(np.fft.rfft(a[k:k + 2048] * np.hanning(2048)))
            bands.append([float(spec[edges[j]:max(edges[j] + 1, edges[j + 1])].mean()) for j in range(24)])
        bands = np.nan_to_num(np.array(bands)) if bands else np.zeros((1, 24))
        bands = np.clip(bands / (float(np.percentile(bands, 95)) or 1.0), 0, 1.2)
        # the hidden side of the card: dark panel, a speaker in a ring, "who is talking?"
        panel = np.zeros((CARD_H, CARD_W, 3), dtype=np.float32)
        for c, (t0, b0) in enumerate(zip((16, 40, 58), (6, 16, 30))):
            panel[:, :, c] = np.linspace(t0, b0, CARD_H)[:, None]
        hidden = Image.fromarray(panel.astype(np.uint8), 'RGB').convert('RGBA')
        qm = text_layer('?', 420, fill=self.accent + (38,), stroke=0)
        hidden.alpha_composite(qm, ((CARD_W - qm.size[0]) // 2, (CARD_H - qm.size[1]) // 2 - 20))
        spk = emoji_img('🔊', 150)
        hidden.alpha_composite(spk, ((CARD_W - spk.size[0]) // 2, 225 - spk.size[1] // 2))
        who = text_layer('WHO IS TALKING?', 46, fill=WHITE, stroke=0)
        hidden.alpha_composite(who, ((CARD_W - who.size[0]) // 2, 560))
        return {**base, 'bands': bands, 'hidden': hidden}

    def _draw_voice(self, frame, i, tl, q, pop, L):
        cx, cy = W / 2, 900
        card = self._photo_card()
        s = 0.92 + 0.08 * pop
        at = self.clip_at.get(i, CLIP_AT)
        rt = tl - q
        put(frame, card, cx, cy, s=s)
        if rt < 0.12:
            hid = L['hidden'].copy()
            d = ImageDraw.Draw(hid)
            k = int((tl - at) * FPS) if tl >= at else -1
            vals = L['bands'][k] if 0 <= k < len(L['bands']) else np.zeros(24)
            bw, gap, base = 14, 8, 445
            x = CARD_W / 2 - (24 * bw + 23 * gap) / 2
            for v in vals:
                h = 12 + 150 * float(v)
                bar_rect(d, [x, base - h / 2, x + bw, base + h / 2], 7, self.accent + (235,))
                x += bw + gap
            lvl = float(np.mean(vals))
            for ring_r, alpha in ((118 + 30 * lvl, 170), (150 + 55 * lvl, 70)):
                d.ellipse([CARD_W / 2 - ring_r, 225 - ring_r, CARD_W / 2 + ring_r, 225 + ring_r], outline=self.accent + (alpha,), width=5)
            hid.putalpha(self._photo_mask)
            put(frame, hid, cx, cy, s=s)
        if rt >= 0:
            # quick unblur of the real picture at the reveal
            ph = self._blur_zoom(L['photo'], 0.35 + 0.65 * clamp(rt / 0.35), 1.0, 0.3) if rt < 0.35 else L['photo']
            ph = ph.convert('RGBA')
            ph.putalpha(self._photo_mask.point(lambda v: int(v * clamp(rt / 0.12))))
            put(frame, ph, cx, cy, s=s * (1 + 0.04 * math.sin(clamp(rt / 0.3) * math.pi)))
            put(frame, L['answer'], W / 2, 1335, s=max(0.01, ease_out_back(rt / 0.3)))
            if L['sub'] is not None:
                put(frame, L['sub'], W / 2, 1440, a=clamp((rt - 0.15) / 0.2))
        else:
            self._timer(frame, i, tl, q, y=1345)

    def _draw_opening(self, frame, i, tl, q, pop, L):
        cx, cy = W / 2, 840
        lead = self.clip_at.get(i, CLIP_AT)
        if tl < q:
            # the record starts spinning (and the bars move) when the opening starts, after the narrator
            put(frame, self._vinyl(560, max(0.0, tl - lead) * 200), cx, cy, s=0.9 + 0.1 * pop)
            self._draw_bars(frame, L, int((tl - lead) * 30) if tl >= lead else -1)
            self._timer(frame, i, tl, q, y=1345)
        else:
            rt = tl - q
            if 'vsize' in L:   # the opening's own footage, in sync with its music (frames from the countdown's length in)
                self._draw_media(frame, i, L, rt, cx, cy + 50, t0=q - lead)
            elif L['cover'] is not None:
                card = self._photo_card()
                ph = L['cover'].convert('RGBA')
                ph.putalpha(self._photo_mask)
                s = 0.85 + 0.15 * ease_out_back(rt / 0.35)
                put(frame, card, cx, cy + 50, s=s)
                put(frame, ph, cx, cy + 50, s=s)
            put(frame, L['answer'], W / 2, 1335, s=max(0.01, ease_out_back(rt / 0.3)))
            put(frame, L['sub'], W / 2, 1440, a=clamp((rt - 0.15) / 0.2))

    def _prep_city(self, r):
        if not hasattr(self, '_city_map'):
            iso = self.plan['rounds'][0]['iso2']
            numeric = CITY_COUNTRY[iso][1]
            pts = [(c['lon'], c['lat']) for c in self.plan['rounds']]
            mask, xy = geo.fit_mask_points(numeric, 860, 680, pts)
            from render_quiz import silhouette
            self._city_map = silhouette(mask, (245, 245, 245), outline=(255, 255, 255), outline_px=0)
            # silhouette() pads by outline_px + 2 and with_shadow() adds its own padding
            pad = 2 + (self._city_map.size[0] - (mask.size[0] + 4)) // 2
            self._city_xy = [(x + pad, y + pad) for x, y in xy]
            self._city_idx = 0
        i = self._city_idx
        self._city_idx += 1
        ans, sub = self._answer_pill(r['name'])
        fact = text_layer(r['fact'].upper(), 46, fill=self.accent, stroke=6, max_w=960) if r.get('fact') else None
        return {'xy': self._city_xy[i], 'answer': ans, 'fact': fact, **self._city_answer_photo(r)}

    def _city_answer_photo(self, r):
        """Owner 2026-11-13 ("geo works but when you show the answer show a picture"): the map quiz's answer shows a photo of
        the city (the city-photo pool: free-licence photos with their credit). No photo: the map answer as before."""
        try:
            pool = json.load(open(os.path.join(HERE, 'assets', 'city-photos.json'), encoding='utf-8')).get('cities') or []
        except (OSError, ValueError):
            return {}
        name = str(r.get('name') or '').lower()
        hits = [c for c in pool if c.get('iso2') == r.get('iso2') and str(c.get('name') or '').lower() == name and c.get('image')]
        random.Random(name).shuffle(hits)
        best = None
        for c in hits[:4]:
            try:
                img = media.fetch_image(c['image'])
            except Exception:  # noqa: BLE001  (a dead photo URL: try the next one)
                continue
            if img is None:
                continue
            if best is None or img.size[0] / max(1, img.size[1]) > best[1].size[0] / max(1, best[1].size[1]):
                best = (c, img)              # the widest photo wins (a skyline, not a close-up of one tower)
            if img.size[0] >= 1.3 * img.size[1]:
                break
        for c, img in ([best] if best else []):
            photo = fit_contain(on_backdrop(img), 760, 440)
            card, mask = self._card(*photo.size)
            ph = photo.convert('RGBA')
            ph.putalpha(mask)
            author, _, lic = str(c.get('credit') or '').rpartition(', ')
            author = author if len(author) <= 34 else author[:32].rstrip(' ,(') + '…'
            credit = text_layer(f'PHOTO: {author}, {lic}' if author else f'PHOTO: {lic}', 22, fill=(255, 255, 255, 215), stroke=3,
                                stroke_fill=(0, 0, 0, 160), max_w=photo.size[0] - 40, min_size=14) if c.get('credit') else None
            return {'ans_photo': ph, 'ans_card': card, 'ans_credit': credit}
        return {}

    # ── frames ──
    def draw_round(self, frame, i, tl, seg):
        L = self.layers[i]
        q = seg['reveal'] - seg['start']
        pop = ease_out_back((tl + self.pop_offset) / 0.32)
        getattr(self, f'_draw_{self.fmt}')(frame, i, tl, q, pop, L)

    def _draw_emoji(self, frame, i, tl, q, pop, L):
        media_reveal = tl >= q and ('vsize' in L or 'pic' in L)
        # with a clip to show, the emojis shrink up out of its way at the reveal
        g = ease_out_cubic((tl - q) / 0.3) if media_reveal else 0.0
        cy, ps = 860 - 250 * g, 1 - 0.45 * g
        put(frame, L['panel'], W / 2, cy, s=(0.9 + 0.1 * pop) * ps)
        n = len(L['imgs'])
        total = n * L['size'] + (n - 1) * L['gap']
        x0 = W / 2 - total / 2 + L['size'] / 2
        for k, im in enumerate(L['imgs']):
            t_k = tl + self.pop_offset - 0.12 * k
            s = ease_out_back(t_k / 0.3) if t_k < 0.3 else 1 + 0.04 * math.sin((tl - k * 0.2) * 5)
            put(frame, im, W / 2 + (x0 + k * (L['size'] + L['gap']) - W / 2) * ps, cy, s=max(0.01, s) * ps)
        if tl < q:
            self.draw_timer(frame, q - tl, q)
        elif media_reveal:
            rt = tl - q
            self._draw_media(frame, i, L, rt, W / 2, 955)
            put(frame, L['answer'], W / 2, 1335, s=max(0.01, ease_out_back(rt / 0.3)))
            y = 1440
            if L['sub'] is not None:
                put(frame, L['sub'], W / 2, y, a=clamp((rt - 0.1) / 0.2))
                y += 70
            if L['fact'] is not None:
                put(frame, L['fact'], W / 2, y, a=clamp((rt - 0.25) / 0.25))
        else:
            rt = tl - q
            put(frame, L['answer'], W / 2, 1300, s=max(0.01, ease_out_back(rt / 0.3)))
            if L['sub'] is not None:
                put(frame, L['sub'], W / 2, 1400, a=clamp((rt - 0.1) / 0.2))
            if L['fact'] is not None:
                put(frame, L['fact'], W / 2, 1400 + (70 if L['sub'] is not None else 0), a=clamp((rt - 0.25) / 0.25))

    def _draw_trivia(self, frame, i, tl, q, pop, L):
        r = self.plan['rounds'][i]
        rt = tl - q
        pic = 'pic' in L
        # the reveal: the right option turns green (the others dim), then at TRIVIA_PIC_AT the question and the wrong
        # options make room, the picture of the answer pops in and the green answer slides under it
        g = ease_out_cubic((rt - TRIVIA_PIC_AT) / 0.3) if (pic and rt >= TRIVIA_PIC_AT) else 0.0
        if g < 1:
            put(frame, L['icon'], W / 2, L['icon_y'], s=0.8 + 0.2 * pop, a=1 - g)
            put(frame, L['q'], W / 2, L['q_cy'], a=1 - g)
        for k, o in enumerate(L['opts']):
            y = L['opt_y0'] + k * L['opt_dy']
            if rt >= 0:
                if k == r['answer']:
                    put(frame, o['good'], W / 2, y + (TRIVIA_ANS_Y - y) * g, s=1 + 0.05 * math.sin(clamp(rt / 0.3) * math.pi))
                elif g < 1:
                    put(frame, o['base'], W / 2, y, a=(1 - 0.6 * clamp(rt / 0.25)) * (1 - g))
            else:
                t_k = tl + self.pop_offset - 0.2 - 0.1 * k
                put(frame, o['base'], W / 2, y, s=max(0.01, ease_out_back(t_k / 0.3)))
        if pic and rt >= TRIVIA_PIC_AT:
            pt = rt - TRIVIA_PIC_AT
            s = 0.85 + 0.15 * ease_out_back(pt / 0.35)
            a = clamp(pt / 0.15)
            put(frame, L['pcard'], W / 2, TRIVIA_PIC_Y, s=s, a=a)
            put(frame, L['pic'], W / 2, TRIVIA_PIC_Y, s=s, a=a)
            if 'credit' in L:
                put(frame, L['credit'], W / 2, TRIVIA_PIC_Y + L['pic'].size[1] / 2 + 34, a=clamp((pt - 0.3) / 0.3))
        if tl < q:
            frac = clamp((q - tl) / q)
            d = ImageDraw.Draw(frame)
            y = int(L['bar_y'])
            bar(d, 140, y - 9, 940, y + 9, (255, 255, 255, 60))
            col = (255, 72, 96) if (q - tl) <= 1.0 else self.accent
            bar(d, 140, y - 9, 140 + int(800 * frac), y + 9, col + (255,))

    def _draw_wyr(self, frame, i, tl, q, pop, L):
        if L.get('clips'):
            return self._draw_wyr_clips(frame, i, tl, q, pop, L)
        rt = tl - q
        side = L['side'] if rt >= 0 else None
        g = ease_out_cubic(rt / 0.3) if side else 0.0
        # the picked side: its photo replaces the emoji; the other side dims
        dim = {'a': 1.0, 'b': 1.0}
        if side:
            other = 'b' if side == 'a' else 'a'
            dim[other] = 1 - 0.55 * g
            x0, y0, x1, y1 = (70, 440, 1010, 885) if other == 'a' else (70, 915, 1010, 1480)
            ov = Image.new('RGBA', (x1 - x0, y1 - y0), (0, 0, 0, 0))
            ImageDraw.Draw(ov).rounded_rectangle([0, 0, x1 - x0 - 1, y1 - y0 - 1], radius=36, fill=(0, 0, 0, int(90 * g)))
            frame.alpha_composite(ov, (x0, y0))
        photo = side and 'photo' in L
        up = 40 * g if (photo and side == 'a') else 0.0  # A's name slides up so its twist fits inside the card
        for k, (e, t, ey, ty) in {'a': ('ea', 'ta', 560, 770 - up), 'b': ('eb', 'tb', 1110, 1310)}.items():
            s_e = 0.85 + 0.15 * (pop if k == 'a' else ease_out_back((tl + self.pop_offset - 0.15) / 0.32))
            if photo and k == side:
                cx, cy, w, h = WYR_CARD[side]
                s = 0.85 + 0.15 * ease_out_back(rt / 0.35)
                put(frame, L[e], W / 2, ey, s=s_e, a=1 - clamp(rt / 0.15))
                put(frame, L['pcard'], cx, cy, s=s, a=clamp(rt / 0.12))
                put(frame, L['photo'], cx, cy, s=s, a=clamp(rt / 0.12))
                if 'credit' in L:
                    put(frame, L['credit'], cx + w / 2 - 30 - L['credit'].size[0] / 2, cy - h / 2 + 30, a=clamp((rt - 0.3) / 0.3))
            else:
                put(frame, L[e], W / 2, ey, s=s_e, a=dim[k])
            put(frame, L[t], W / 2, ty, a=dim[k])
        if side and L.get('votes'):
            put(frame, L['bar'], W / 2, 900, s=max(0.01, ease_out_back((rt - 0.1) / 0.35)))
        else:
            put(frame, L['or'], W / 2, 900, s=0.8 + 0.2 * pop)
        if tl < q:
            frac = clamp((q - tl) / q)
            d = ImageDraw.Draw(frame)
            half = int(420 * frac)
            if half > 16:
                bar(d, int(W / 2 - 95 - half), 893, int(W / 2 - 95), 907, WHITE + (230,))
                bar(d, int(W / 2 + 95), 893, int(W / 2 + 95 + half), 907, WHITE + (230,))
        else:
            for key, y, k in (('wa', 808 if (photo and side == 'a') else 855, 'a'), ('wb', 1450 if (photo and side == 'b') else 1400, 'b')):
                if L[key] is not None:
                    put(frame, L[key], W / 2, y, s=max(0.01, ease_out_back(rt / 0.35)), a=dim[k])
            if side:
                cx, cy, w, h = WYR_CARD[side]
                bx = cx - w / 2 + L['badge'].size[0] / 2 - 10
                put(frame, L['badge'], bx, cy - h / 2 + 4, s=max(0.01, ease_out_back((rt - 0.15) / 0.3)))

    def _draw_city(self, frame, i, tl, q, pop, L):
        cx, cy = W / 2, 900
        m = self._city_map
        put(frame, m, cx, cy)
        x = cx - m.size[0] / 2 + L['xy'][0]
        y = cy - m.size[1] / 2 + L['xy'][1]
        d = ImageDraw.Draw(frame)
        ph = (tl * 1.6) % 1.0
        r_out = 18 + 34 * ph
        d.ellipse([x - r_out, y - r_out, x + r_out, y + r_out], outline=(255, 40, 60, int(255 * (1 - ph))), width=6)
        s = 0.6 + 0.4 * ease_out_back((tl + self.pop_offset) / 0.3)
        r_in = 17 * s
        d.ellipse([x - r_in - 4, y - r_in - 4, x + r_in + 4, y + r_in + 4], fill=WHITE + (255,))
        d.ellipse([x - r_in, y - r_in, x + r_in, y + r_in], fill=(235, 30, 50, 255))
        if tl < q:
            self.draw_timer(frame, q - tl, q, y=1350)
        else:
            rt = tl - q
            if L.get('ans_photo') is not None:   # the city's photo pops over the map, the pin stays visible above it
                s = max(0.01, ease_out_back((rt - 0.1) / 0.35))
                # above or below the pin, whichever leaves it visible (the pin is the answer's location)
                ph_h = L['ans_photo'].size[1]
                py = cy - 330 + ph_h / 2 if y > cy else cy + 330 - ph_h / 2
                put(frame, L['ans_card'], cx, py, s=s)
                put(frame, L['ans_photo'], cx, py, s=s)
                if L['ans_credit'] is not None:
                    put(frame, L['ans_credit'], cx, py + L['ans_photo'].size[1] / 2 - 22, a=clamp((rt - 0.3) / 0.3))
            put(frame, L['answer'], W / 2, 1330, s=max(0.01, ease_out_back(rt / 0.3)))
            if L['fact'] is not None:
                put(frame, L['fact'], W / 2, 1440, a=clamp((rt - 0.2) / 0.25))

    def frame_at(self, t):
        frame = self.bg_loop.frame_at(t) if getattr(self, 'bg_loop', None) else self.bg.copy()
        draw_watermark(frame, t, self.cta_avoid(t))
        if t >= self.outro_start:
            self.draw_outro(frame, t - self.outro_start)
            return frame
        seg = next((s for s in self.segs if t < s['end']), self.segs[-1])
        i = seg['i']
        tl = t - seg['start']
        self.pop_offset = 0.35 if i == 0 else 0.0
        top = 250 if self.fmt != 'wyr' else 150 if self.wyr_clips else 230
        ta = self.v2_title_alpha(t)
        if self.wyr_clips:   # the round's pictures go under the title (POP_WYR_CLIPS: they fill the screen)
            self.draw_round(frame, i, tl, seg)
        if self.fmt == 'wyr':
            # owner 2026-11-01: title / edition line / round pill stacked by their real heights with a gap, never touching,
            # all centred on the same axis (the fixed offsets let them overlap)
            gap = 14
            y_sub = top + self.title.size[1] / 2 + gap + self.subtitle.size[1] / 2
            y_lvl = y_sub + self.subtitle.size[1] / 2 + gap + self.levels[i].size[1] / 2
            put(frame, self.title, W / 2, top, a=ta)
            put(frame, self.subtitle, W / 2, y_sub, a=ta)
            put(frame, self.levels[i], W / 2, y_lvl, a=ta)
        else:
            put(frame, self.title, W / 2, top, a=ta)
            put(frame, self.subtitle, W / 2, top + 90, a=ta)
            put(frame, self.levels[i], W / 2, top + 174, s=0.6 + 0.4 * ease_out_back((tl + self.pop_offset) / 0.3), a=ta)
            self.draw_progress(frame, i)
        if not self.wyr_clips:
            self.draw_round(frame, i, tl, seg)
        return frame

    def _load_clips(self):
        """Fetch the YouTube clips (opening audio, scene video, voice, song) in parallel; spares replace failures."""
        want = self.plan.get('want') or min(5, len(self.plan['rounds']))
        rounds = _clip_rounds(self.plan['rounds'], want, self.fmt, log=self.fetch_log)
        if len(rounds) < 3:
            raise RuntimeError(f'only {len(rounds)} {self.fmt} clips could be fetched')
        self.plan['rounds'] = rounds
        self._order_rounds()

    _load_openings = _load_clips

    def _load_emoji_media(self):
        """The real song (and a clip or picture) for each emoji reveal, in parallel within EMOJI_MEDIA_BUDGET.
        A round whose media fails keeps the plain reveal."""
        import sys
        rounds = self.plan['rounds']
        res = media.run_parallel(lambda r: emoji_media(r, self.topic, seconds=max(6.0, SONG_REVEAL + 1.0)), rounds, workers=4,
                                 budget=EMOJI_MEDIA_BUDGET)
        # owner 2026-11-28 (wFJ2vtC9ie0: "Boy With Luv did not play"): a reveal without its song is a broken round. Like trivia,
        # a round whose media fails is DROPPED and the closest spare takes its place; fewer than 3 = the render fails and the
        # pipeline falls back to another format, so a silent reveal never goes out.
        want = int(self.plan.get('want') or len(rounds))
        ok = {}
        for k, r in enumerate(rounds):
            got, err = res.get(k, (None, 'time budget used up'))
            if got:
                r.update(got)
                ok[k] = r
            else:
                print(f"emoji round dropped (no song / clip for the reveal): {r.get('answer')}: {str(err)[:160]}", file=sys.stderr)
        kept = keep_ramp(rounds, ok, want)
        self.fetch_log.update({'media': f'{len(ok)}/{len(rounds)}', 'kept': len(kept), 'clips': sum(bool(r.get('_clip')) for r in kept)})
        if len(kept) < min(3, want):
            raise RuntimeError(f'emoji: only {len(kept)} rounds have their reveal media (needs {min(3, want)})')
        self.plan['rounds'] = kept

    def _load_trivia_visuals(self):
        """
        Owner 2026-10-21: every trivia reveal shows the actual thing (city, landmark, dish, idol, character, show).
        Each round's `image` query is fetched (photo_for); a round without a usable picture is DROPPED and the
        closest spare (same difficulty) takes its place. Fewer than 3 rounds with pictures: the render fails
        (the pipeline then falls back to another format), so a text-only trivia never goes out.
        """
        import sys
        rounds = self.plan['rounds']
        want = int(self.plan.get('want') or len(rounds))
        res = media.run_parallel(lambda r: photo_for(r.get('image') or '') if r.get('image') else (None, 'no image query'),
                                 rounds, workers=4, budget=90.0)
        got, pages = {}, set()
        for k, r in enumerate(rounds):
            out, err = res.get(k, (None, 'time budget used up'))
            img, info = out if out else (None, err)
            if img is None or not picture_ok(img):
                print(f"trivia skipped (no reveal picture): {r.get('question')}: {str(info if img is None else 'blank / tiny picture')[:160]}",
                      file=sys.stderr)
                continue
            page = (info or {}).get('page') or r.get('image')
            if page in pages:   # the same picture twice in one quiz: keep the first
                print(f"trivia skipped (same picture as another round): {r.get('question')}", file=sys.stderr)
                continue
            pages.add(page)
            r['_photo'], r['_photo_credit'] = img, (info or {}).get('credit')
            r['photoCredit'] = {'option': r['options'][r['answer']], 'credit': (info or {}).get('credit'), 'page': (info or {}).get('page')}
            got[k] = r
        kept = keep_ramp(rounds, got, want)
        self.fetch_log.update({'photos': f'{len(got)}/{len(rounds)}', 'kept': len(kept)})
        if len(kept) < min(3, want):
            raise RuntimeError(f'trivia: only {len(kept)} rounds have a reveal picture (needs {min(3, want)})')
        self.plan['rounds'] = kept
        self._order_rounds()

    def _load_wyr_photos(self):
        """A real photo of each round's picked option (snapshot photo, AniList cover or Wikimedia Commons)."""
        import sys
        todo = [r for r in self.plan['rounds'] if wyr_side(r)]
        res = media.run_parallel(lambda r: wyr_photo(r, wyr_side(r)), todo, workers=4, budget=90.0)
        ok = 0
        for k, r in enumerate(todo):
            got, err = res.get(k, (None, 'time budget used up'))
            img, info = got if got else (None, err)
            if img is None:
                print(f"wyr photo skipped: {r.get('a')} / {r.get('b')}: {str(info)[:160]}", file=sys.stderr)
                continue
            ok += 1
            r['_photo'], r['_photo_credit'] = img, info.get('credit')
            side = wyr_side(r)
            r['photoCredit'] = {'option': r[side], 'credit': info.get('credit'), 'page': info.get('page')}
        self.fetch_log.update({'photos': f'{ok}/{len(todo)}'})

    def _load_wyr_media(self):
        """POP_WYR_CLIPS: per choice a clip or a picture, in parallel (WYR_MEDIA_BUDGET 480 s at most). The pick tries its clip first (it plays
        at the reveal), then a photo; the other choice a photo first (it is only shown still), then a clip's first frame.
        A choice with neither keeps its emoji on the side's colour. Logged in fetch_log + each round's wyrMedia."""
        rounds = self.plan['rounds']
        for r in rounds:   # the round's topic decides the clip hints (wyr_clip_candidates)
            r.setdefault('topic', self.topic)
        tasks = [(r, s) for r in rounds for s in ('a', 'b')]
        # owner 2026-11-01: every topic gets reveal clips, K-pop concerts too ("copyright claims are fine for now while the
        # channel grows"); POP_WYR_NO_CLIP_TOPICS (comma list, e.g. 'kpop') keeps the photos for those topics
        no_clip = {x.strip() for x in os.environ.get('POP_WYR_NO_CLIP_TOPICS', '').split(',') if x.strip()}
        clips_ok = str(self.topic or self.plan.get('topic') or '') not in no_clip

        def one(t):
            r, s = t
            why, miss = [], []   # miss: why each clip candidate failed (in the run's fetch log: the CI log shows no stderr)
            kinds = (('clip', 'photo') if s == wyr_side(r) else ('photo', 'clip')) if clips_ok else ('photo',)
            for kind in kinds:
                try:
                    if kind == 'clip':
                        # the pick tries its candidate clips in turn (wyr_clip_candidates); the other choice only its first
                        cands = wyr_clip_candidates(r, s) if s == wyr_side(r) else wyr_clip_candidates(r, s)[:1]
                        got, info = None, 'no clip query'
                        for spec, rank in cands:
                            got, info = wyr_clip(r, s, spec, rank)
                            if got is None:
                                miss.append(f'{spec[1] if spec else "-"}#{rank}: {str(info)[:60]}')
                                continue
                            # the gate: lit, detailed frames that show the choice; else the next candidate, then the photo
                            # a backup search ('London 4k') is judged by its own words, not the item's ('London concert crowd')
                            gate_text = wyr_gate_words(spec[1]) if spec and spec[0] == 'query' else wyr_clip_text(r, s)
                            other = wyr_subject(r, 'b' if s == 'a' else 'a') if spec and spec[0] == 'query' else None
                            k0, gi = wyr_clip_window(got['path'], info['width'], info['height'], info.get('crop'), gate_text,
                                                     neg=(other,) if other else ())
                            if k0 is not None:
                                break
                            print(f"wyr {s.upper()} clip not shown ({gi}): {info.get('videoTitle')}", file=sys.stderr)
                            miss.append(f'{spec[1] if spec else "-"}#{rank}: gate {str(gi)[:60]}')
                            got, info = None, gi
                        if got is not None:
                            out = {'clip': got, 'info': {**info, **gi}}
                            if str(r.get('imageQueryA' if s == 'a' else 'imageQueryB') or '').startswith('character:'):
                                img, pinfo = wyr_photo(r, s)   # the portrait for the question card (see _prep_wyr_clips)
                                if img is not None and picture_ok(img):
                                    out.update({'photo': img, 'photoInfo': pinfo or {}})
                            return out
                    else:
                        img, info = wyr_photo(r, s)
                        if img is not None and picture_ok(img):
                            return {'photo': img, 'info': info or {}, 'clipMiss': miss}
                        info = info if img is None else 'blank / tiny picture'
                except Exception as e:  # noqa: BLE001  (a failed fetch is a fallback, never a failed render)
                    info = e
                why.append(f'{kind}: {str(info)[:90]}')
            raise RuntimeError('; '.join(why))

        res = media.run_parallel(one, tasks, workers=4, budget=float(os.environ.get("WYR_MEDIA_BUDGET", "480")))   # up to 6 clips a pick
        n_clip = n_photo = 0
        for k, (r, s) in enumerate(tasks):
            got, err = res.get(k, (None, 'time budget used up'))
            rec = r.setdefault('wyrMedia', {})
            if not got:
                print(f"wyr {s.upper()} keeps its emoji: {r.get(s)}: {str(err)[:200]}", file=sys.stderr)
                rec[s] = {'kind': 'emoji'}
                continue
            info = got['info'] if isinstance(got['info'], dict) else {}
            if 'clip' in got:
                n_clip += 1
                r['_wclip_' + s], r['_wsize_' + s], r['_wcrop_' + s] = got['clip']['path'], (info['width'], info['height']), info.get('crop')
                r['_wcaudio_' + s], r['_wk0_' + s] = got['clip']['audio'], int(info.get('k0') or 0)
                rec[s] = {'kind': 'clip', **{k2: info.get(k2) for k2 in ('query', 'video', 'videoTitle', 'channel', 'start', 'gate', 'relevance')}}
                if got.get('photo') is not None:   # a character's portrait for the question card
                    r['_wphoto_' + s] = got['photo']
                    rec[s]['photoCredit'] = (got.get('photoInfo') or {}).get('credit')
            else:
                n_photo += 1
                r['_wphoto_' + s], r['_wcredit_' + s] = got['photo'], info.get('credit')
                rec[s] = {'kind': 'photo', 'credit': info.get('credit'), 'page': info.get('page')}
        live = sum(bool(r.get('_wclip_' + wyr_side(r))) for r in rounds if wyr_side(r))
        self.fetch_log.update({'wyrClips': n_clip, 'wyrPhotos': n_photo, 'wyrLiveReveals': f'{live}/{len(rounds)}'})
        miss = {wyr_label(r, wyr_side(r)): (res.get(k) or (None,))[0].get('clipMiss')[:4]
                for k, (r, s) in enumerate(tasks) if s == wyr_side(r) and isinstance((res.get(k) or (None,))[0], dict)
                and (res.get(k) or (None,))[0].get('clipMiss')}
        if miss:   # the picks that fell back to a photo, and why (2026-11-01: 1/3 live reveals on CI, reasons unknown)
            self.fetch_log['wyrClipMiss'] = miss

    def make_pop_audio(self, clips, n):
        """
        Narrator lines, the clip bus (openings, songs, character voices, emoji-reveal songs), SFX and
        the synth music. The narrator and a clip never overlap at full level: in the question a round's
        lines end before its clip starts, and under a reveal line the music is pulled down by DUCK
        (-15 dB). Every placement goes to self.audio_log with the measured overlap (should be 0).
        """
        intro, asks, anss, outro = clips[0], clips[1:1 + n], clips[1 + n:1 + 2 * n], clips[1 + 2 * n]
        SR = sound.SR
        voice, lines = [], []

        def say(t, a, what):
            voice.append((t, a))
            lines.append({'what': what, 'start': round(t, 3), 'end': round(t + len(a) / SR, 3)})

        clip_fmt = self.fmt in CLIP_FORMATS
        start0 = V2_START if self.v2 else 0.15
        intro_end = start0 + len(intro) / SR if intro is not None else 0.0
        if intro is not None:
            say(start0, intro, 'intro')
        for i, s in enumerate(self.segs):
            if asks[i] is not None:
                gap = (0.15 if self.v2 else CLIP_GAP) if clip_fmt else 0.2
                at = (intro_end + gap) if (i == 0 and intro is not None) else (start0 if i == 0 else 0.15)
                say(s['start'] + at, asks[i], f'ask {i + 1}')
                if self.wyr_clips:   # option B pops in about when the narrator gets to it ("..., or <B>?")
                    r = self.plan['rounds'][i]
                    pre, full = len(f"Would you rather {r['a']}, or "), len(f"Would you rather {r['a']}, or {r['b']}?")
                    self.wyr_b_at[i] = at + len(asks[i]) / SR * pre / full - 0.1
            if anss[i] is not None:
                say(s['reveal'] + (REVEAL_SAY_AT if (clip_fmt or self.fmt in ('emoji', 'wyr')) else 0.08), anss[i], f'reveal {i + 1}')
        if outro is not None:
            say(self.v2_cta_at if self.v2 else self.outro_start + 0.2, outro, 'outro')

        # the clip bus, levelled against the narrator (active RMS: pauses would drag a plain RMS down)
        N = int(self.duration * SR)
        bus = np.zeros(N)
        spans = []  # (start, end, kind) of every clip
        tts = [c for c in clips if c is not None]
        ref = float(np.median([_active_rms(c) for c in tts])) if tts else 0.1

        def place(a, t0, t1, rel, fade_out, what):
            a = np.asarray(a, dtype=np.float64)
            k = min(len(a), int((t1 - t0) * SR))
            if k <= 0:
                return
            g = min(rel * ref / (_active_rms(a[:k]) or 1), 0.95 / (np.abs(a[:k]).max() or 1))
            seg = a[:k] * g
            f = min(k, int(fade_out * SR))
            seg[k - f:] *= np.linspace(1, 0, f) ** 1.5
            i0 = int(t0 * SR)
            j = min(N, i0 + k)
            bus[i0:j] += seg[:j - i0]
            spans.append({'what': what, 'start': round(t0, 3), 'end': round(t0 + k / SR, 3)})

        for i, (s, r) in enumerate(zip(self.segs, self.plan['rounds'])):
            if clip_fmt and r.get('_audio') is not None:
                t0 = s['start'] + self.clip_at.get(i, CLIP_AT)
                if self.fmt == 'voice':  # the speech ends by the reveal; a character's voice never runs under the answer
                    place(r['_audio'], t0, s['reveal'] + 0.05, 1.1, 0.06, f'voice {i + 1}')
                else:  # the music lasts the whole countdown and plays on (ducked) under the reveal line
                    place(r['_audio'], t0, s['end'] - 0.04, 0.95, 0.5, f'clip {i + 1}')
            elif self.fmt == 'emoji' and r.get('_media') and r.get('_reveal_audio') is not None:
                place(r['_reveal_audio'], s['reveal'], s['end'] - 0.04, 0.95, 0.5, f'song {i + 1}')
            elif self.wyr_clips and wyr_side(r) and r.get('_wcaudio_' + wyr_side(r)) is not None:
                # the pick's clip sound from the frame the card comes alive on (a short fade in: it starts mid-video)
                a = np.array(r['_wcaudio_' + wyr_side(r)], dtype=np.float64, copy=True)[int(r.get('_wk0_' + wyr_side(r), 0) / FPS * SR):]
                f = min(len(a), int(0.08 * SR))
                a[:f] *= np.linspace(0, 1, f)
                place(a, s['reveal'], s['end'] - 0.04, 0.95, 0.4, f'pick clip {i + 1}')

        narr = [(l['start'], l['end'], WYR_CLIP_DUCK if self.wyr_clips else DUCK) for l in lines]
        clip_env = sound.span_gain(N, narr, attack=0.12, release=0.35)
        music_env = None
        if spans:  # the synth music makes room for the real one (and stays a quiet bed under a character's voice)
            bed = 0.35 if self.fmt == 'voice' else 0.05
            music_env = sound.span_gain(N, [(c['start'], c['end'], bed) for c in spans], attack=0.15, release=0.4)

        fx = []
        wh, tk, tkh = sound.whoosh(), sound.tick(), sound.tick(high=True)
        for s in self.segs:
            if s['start'] > 0:
                fx.append((s['start'] - 0.05, wh, 0.35))
            q = s['reveal'] - s['start']
            k = max(0.0, q - 3.0)  # tick only through the last 3 seconds; clip rounds: no ticks over the clip
            while k < q - 0.05 and not clip_fmt:
                last = (q - k) <= 1.0
                fx.append((s['start'] + k, tkh if last else tk, 0.45 if last else 0.32))
                k += 0.25 if last else 0.5
            fx.append((s['reveal'], sound.ding(), 0.6))
            fx.append((s['reveal'] + 0.02, sound.pop(), 0.35))
        if self.mid_cta():   # the one action line slides in with a soft pop
            fx.append((self.mid_cta()['t'], sound.pop(), 0.22))
        if self.v2:
            fx.append((self.v2_cta_at, sound.pop(), 0.35))
        else:
            fx.append((self.outro_start, wh, 0.4))
            fx.append((self.outro_start + 0.1, sound.chime(), 0.5))
        m = sound.music(self.duration, seed=self.plan.get('seed') or 0, bpm=self.rng.choice([100, 108, 116, 124]),
                        mood=(self.edition or {}).get('music')) \
            if self.use_music and self.fmt not in ('opening', 'scene', 'song') else None
        self.audio_log = self._check_overlap(lines, spans, bus, clip_env)
        out = sound.mix(self.duration, fx, voice, m, music_gain=0.4 if self.fmt == 'voice' else 0.55, target_lufs=-14.0,
                        clip_track=bus, clip_env=clip_env, music_env=music_env)
        return self.v2_finish_audio(out) if self.v2 else out

    def _check_overlap(self, lines, spans, bus, clip_env):
        """Seconds where a narrator line and clip audio sound together with the clip less than 12 dB down
        (must be 0), and the loudest clip gain under any line. Printed and returned with the render."""
        SR = sound.SR
        N = len(bus)
        k = int(0.02 * SR)
        env = np.sqrt(np.convolve(bus ** 2, np.ones(k) / k, mode='same'))
        audible = env > 0.02 * (env.max() or 1)  # the clip is actually sounding (not a fade tail or a pause)
        narr = np.zeros(N, bool)
        for l in lines:
            narr[int(l['start'] * SR):int(l['end'] * SR)] = True
        both = narr & audible
        loud = both & (clip_env > (WYR_CLIP_DUCK * 1.05 if self.wyr_clips else 10 ** (-12 / 20)))   # wyr clips: ducked 10 dB by design
        worst = float(20 * np.log10(clip_env[both].max())) if both.any() else None
        log = {'lines': lines, 'clips': spans, 'overlapSec': round(float(both.sum()) / SR, 2),
               'overlapUnduckedSec': round(float(loud.sum()) / SR, 3), 'clipGainUnderVoiceDb': round(worst, 1) if worst is not None else None}
        import sys
        print('audio placements: ' + '; '.join(f"{x['what']} {x['start']:.2f}-{x['end']:.2f}" for x in sorted(lines + spans, key=lambda x: x['start'])),
              file=sys.stderr)
        print(f"audio check: narrator over clip {log['overlapSec']} s (all ducked to {log['clipGainUnderVoiceDb']} dB), "
              f"unducked overlap {log['overlapUnduckedSec']} s", file=sys.stderr)
        return log

    def render(self, out_path):
        import subprocess
        import time
        t0 = time.time()
        if self.fmt in CLIP_FORMATS:
            self._load_clips()
        elif self.fmt == 'emoji':
            self._load_emoji_media()
        elif self.fmt == 'wyr':
            self._load_wyr_media() if self.wyr_clips else self._load_wyr_photos()
        elif self.fmt == 'trivia':
            self._load_trivia_visuals()
        elif self.fmt in EXTRA_FORMATS:
            self._load_extras()
        self.fetch_log['fetchSec'] = round(time.time() - t0, 1)
        intro, asks, anss, outro = self.voice_lines()
        n = len(self.plan['rounds'])
        lines = [intro] + asks + anss + [outro]
        idx = [k for k, l in enumerate(lines) if l]
        clips = [None] * len(lines)
        if self.use_voice and idx:
            got = sound.tts_lines([lines[k] for k in idx], voices=[self.voice_name] if self.voice_name else None, workdir=self.workdir)
            for k, c in zip(idx, got):
                clips[k] = c
        self.ai_log = {}
        if self.use_voice and getattr(self, 'ai_slots', None):
            n_r = len(self.plan['rounds'])
            pick = {k: 0 for k in self.ai_slots}
            for _ in range(2):   # main -> short rewrite -> fixed-pool line
                redo = []
                for k, cands in self.ai_slots.items():
                    c = clips[k]
                    if c is None or (len(c) / sound.SR) > self.ai_budget(k, n_r, lines[k], len(c) / sound.SR):
                        if pick[k] + 1 < len(cands):
                            pick[k] += 1
                            lines[k] = cands[pick[k]]
                            redo.append(k)
                if not redo:
                    break
                for k, c in zip(redo, sound.tts_lines([lines[k] for k in redo], voices=[self.voice_name] if self.voice_name else None, workdir=self.workdir)):
                    clips[k] = c
            for k, cands in self.ai_slots.items():
                kind = 'pool' if pick[k] == len(cands) - 1 else ('ai-short' if pick[k] else 'ai')
                self.ai_log[k] = {'slot': 'intro' if k == 0 else 'outro' if k == 1 + 2 * n_r else f'reveal {k - n_r}', 'used': kind, 'line': lines[k], 'template': self.ai_tmpl[k][pick[k]],
                                  'sec': round(len(clips[k]) / sound.SR, 2) if clips[k] is not None else None}
        dur = [(len(c) / sound.SR) if c is not None else 0 for c in clips]
        # clip formats: round 1's clip waits for the intro (build_pop_timeline puts it after the line)
        self.build_pop_timeline(dur[1:1 + n], dur[1 + n:1 + 2 * n], intro_d=dur[0] if (self.fmt in CLIP_FORMATS or self.v2) else 0.0,
                                outro_d=dur[1 + 2 * n])
        # the first question also has to fit the intro line before it
        if clips[0] is not None and self.fmt in ('trivia', 'wyr', 'duel'):
            extra = dur[0] + 0.2
            for k, s in enumerate(self.segs):
                s['start'] += 0 if k == 0 else extra
                s['reveal'] += extra
                s['end'] += extra
            self.outro_start += extra
            self.v2_cta_at += extra
            self.duration += extra
        self.prepare_pop()
        top, bot, acc = self.pal
        self.bg_loop = None
        kind = (self.edition or {}).get('deco')
        if os.environ.get('POP_ANIM_BG') == '1':   # spinning LED globe + per-theme motion, pre-rendered once (bg_anim)
            try:
                import bg_anim
                base = gradient_bg(top, bot, acc, split=self.fmt == 'wyr', dots_on=False)
                if kind:
                    base = edition_deco(base, kind, acc, seed=7, animated=True)
                self.bg_loop = bg_anim.LoopReader(bg_anim.render_loop(base, acc, kind))
                self.bg = base
            except Exception as e:  # noqa: BLE001  (never fail the run over the background: static one instead)
                print(f'animated background unavailable ({str(e)[:80]}), static background', file=sys.stderr)
                self.bg_loop = None
        if self.bg_loop is None:
            self.bg = gradient_bg(top, bot, acc, split=self.fmt == 'wyr')
            if kind:
                self.bg = edition_deco(self.bg, kind, acc, seed=self.plan.get('seed') or 0)
        audio = self.make_pop_audio(clips, n)
        wav = os.path.join(self.workdir, 'audio.wav')
        sound.write_wav(wav, audio)
        cmd = ['ffmpeg', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{W}x{H}', '-r', str(FPS),
               '-i', '-', '-i', wav, '-c:v', 'libx264', '-preset', 'medium', '-crf', '19', '-pix_fmt', 'yuv420p',
               '-profile:v', 'high', '-c:a', 'aac', '-b:a', '192k', '-ar', '44100', '-shortest',
               '-movflags', '+faststart', out_path]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        nf = int(round(self.duration * FPS))
        for k in range(nf):
            proc.stdin.write(self.final_frame(k / FPS).convert('RGB').tobytes())
        proc.stdin.close()
        if self._wstream[1] is not None:   # POP_WYR_CLIPS: the last round's clip decoder
            self._wstream[1].close()
        if proc.wait() != 0:
            raise RuntimeError('ffmpeg failed')
        # AAC can push a sharp transient back over -1 dBTP: measure the upload and, if so, lower the audio a touch
        lufs_i, tp = sound.measure_file(out_path)
        if tp is not None and tp > -1.2:
            # re-master under a lower peak ceiling rather than turning the whole mix down (keeps -14 LUFS)
            wav2 = os.path.join(self.workdir, 'audio-tp.wav')
            sound.write_wav(wav2, sound.master(audio, -14.0, tp_ceiling=max(-8.0, -3.0 - (tp + 1.5))))
            fixed = out_path + '.tp.mp4'
            r = subprocess.run(['ffmpeg', '-y', '-v', 'error', '-i', out_path, '-i', wav2, '-map', '0:v', '-map', '1:a', '-c:v', 'copy',
                                '-c:a', 'aac', '-b:a', '192k', '-ar', '44100', '-shortest', '-movflags', '+faststart', fixed])
            if r.returncode == 0:
                os.replace(fixed, out_path)
                lufs_i, tp = sound.measure_file(out_path)
        return {'duration': round(self.duration, 2), 'frames': nf, 'renderSec': round(time.time() - t0, 1),
                'voice': sum(c is not None for c in clips), 'voiceLines': len(idx), 'lufs': lufs_i, 'truePeak': tp,
                'aiLines': list(self.ai_log.values()) if getattr(self, 'ai_log', None) else None,
                # every spoken line + the title card, for the pre-upload line check (pipeline/quiz-guard.js)
                'spoken': [{'slot': m['slot'], 'kind': m['kind'], 'line': lines[k], 'name': m.get('name'), 'others': m.get('others')}
                           for k, m in enumerate(getattr(self, 'spoken_meta', [])) if k < len(lines) and lines[k]],
                'screen': list(getattr(self, 'screen', []) or []), 'lineSwaps': getattr(self, 'line_swaps', None) or None,
                'fetch': self.fetch_log, 'audioCheck': {k: v for k, v in (self.audio_log or {}).items() if k not in ('lines', 'clips')},
                'placements': sorted((self.audio_log or {}).get('lines', []) + (self.audio_log or {}).get('clips', []), key=lambda x: x['start'])}


def _active_rms(x):
    """RMS of the parts of a clip that are actually sounding (pauses would drag a plain RMS down)."""
    x = np.asarray(x, dtype=np.float64)
    if not len(x):
        return 0.0
    k = int(0.02 * sound.SR)
    env = np.sqrt(np.convolve(x ** 2, np.ones(k) / k, mode='same'))
    act = env > 0.1 * (env.max() or 1)
    return float(np.sqrt(np.mean(x[act] ** 2))) if act.any() else 0.0


def _src(info):
    return {k: info.get(k) for k in ('video', 'videoTitle', 'start') if info.get(k) is not None}


def _fetch_clip(fmt, r):
    """One round's clip: (round with '_audio' etc., None) or (None, reason)."""
    if fmt == 'scene':  # 4 s of picture; the audio runs on under the reveal
        got, info = media.fetch_scene(r['title'], r.get('romaji'), seconds=CLIP_WINDOW['scene'], audio_seconds=CLIP_FETCH)
        if got is None:
            return None, info
        return {**r, '_clip': got['path'], '_audio': got['audio'], '_w': info['width'], '_h': info['height'], '_crop': info.get('crop'),
                'source': _src(info)}, None
    if fmt == 'song':
        got, info = media.fetch_song(r, seconds=SONG_FETCH, video=True)
        if got is None:
            return None, info
        out = {**r, '_audio': got['audio'], 'source': _src(info)}
        if got['path']:
            out.update({'_clip': got['path'], '_w': info['width'], '_h': info['height'], '_crop': info.get('crop')})
        else:  # no clip: the upload's thumbnail (or the show's cover) on the reveal
            a = anime_entry(r.get('anime')) if r.get('anime') else None
            out['_picture'] = media.fetch_thumb(info['video']) or (media.fetch_image(a['cover']) if a and a.get('cover') else None)
        return out, None
    if fmt == 'voice':
        audio, info = media.fetch_voice(r['name'], r.get('anime'), pinned={k: r.get(k) for k in ('video', 'start', 'videoTitle')})
        return (None, info) if audio is None else ({**r, '_audio': audio, 'source': _src(info)}, None)
    audio, info = media.fetch_opening(r['title'], r.get('romaji'), seconds=SONG_FETCH)
    if audio is None:
        return None, info
    out = {**r, '_audio': audio, 'source': _src(info)}
    # owner 2026-11-10: the reveal plays the opening itself (the same upload and moment as the audio); without it the cover
    try:
        p, v = media.cut_video(info['video'], info['start'], SONG_FETCH)
    except Exception as e:  # noqa: BLE001
        p, v = None, str(e)
    if p is not None:
        out.update({'_clip': p, '_w': v['width'], '_h': v['height'], '_crop': v.get('crop')})
    return out, None


def _clip_rounds(rounds, want, fmt='opening', budget=CLIP_BUDGET, log=None):
    """
    Fetch clips in parallel (daemon threads, `budget` seconds at most). The first `want` rounds are the
    planned easy-to-hard ramp, the rest spares: a failed round is replaced by the spare closest to its
    difficulty, so the ramp holds. Waiting stops as soon as the whole ramp is in.
    """
    import sys
    import time
    t0 = time.time()
    ramp = range(min(want, len(rounds)))
    res = media.run_parallel(lambda r: _fetch_clip(fmt, r), rounds, workers=4, budget=budget,
                             enough=lambda d: all(j in d and d[j][0] and d[j][0][0] is not None for j in ramp))
    got = {}
    for k in sorted(res):
        out, err = res[k]
        rr, why = out if out else (None, err)
        if rr is None:
            print(f'{fmt} skipped: {rounds[k].get("title") or rounds[k].get("name")}: {str(why)[:160]}', file=sys.stderr)
        else:
            got[k] = rr
    if log is not None:
        log.update({'clips': f'{len(got)}/{len(res)} fetched of {len(rounds)} candidates', 'clipSec': round(time.time() - t0, 1)})
    spares = [k for k in sorted(got) if k >= want]
    out = []
    for j in range(min(want, len(rounds))):
        if j in got:
            out.append(got[j])
        elif spares:
            d = int(rounds[j].get('difficulty', 2))
            k = min(spares, key=lambda s: (abs(int(rounds[s].get('difficulty', 2)) - d), s))
            spares.remove(k)
            out.append(got[k])
    return out


def keep_ramp(rounds, got, want):
    """The first `want` rounds are the planned ramp, the rest spares: a failed round (not in `got`) is replaced by the
    spare closest to its difficulty."""
    spares = [k for k in sorted(got) if k >= want]
    out = []
    for j in range(min(want, len(rounds))):
        if j in got:
            out.append(got[j])
        elif spares:
            d = int(rounds[j].get('difficulty', 2))
            k = min(spares, key=lambda s: (abs(int(rounds[s].get('difficulty', 2)) - d), s))
            spares.remove(k)
            out.append(got[k])
    return out


def _opening_rounds(rounds, want):
    return _clip_rounds(rounds, want, 'opening')


# ── lookups in the snapshots ──

_snap = {}


def _asset(name, field):
    if name not in _snap:
        try:
            _snap[name] = json.load(open(os.path.join(HERE, 'assets', name), encoding='utf-8'))[field]
        except Exception:
            _snap[name] = []
    return _snap[name]


def media_safe(a):
    """An anime whose clips and covers may be shown: no AniList nsfw flag, not a fan-service show."""
    return bool(a) and not a.get('nsfw') and not any(same_series(a.get('title'), s) for s in SCENE_SKIP)


def anime_entry(title):
    """The AniList snapshot entry for a show name ('Frieren' -> 'Frieren: Beyond Journey's End'), first seasons first."""
    if not title:
        return None
    t = str(title).lower()
    items = _asset('anime-list.json', 'anime')
    exact = [a for a in items if str(a.get('title')).lower() == t or str(a.get('romaji') or '').lower() == t]
    if exact:
        return exact[0]
    cands = [a for a in items if same_series(a['title'], title) or same_series(a.get('romaji') or '', title)]
    cands = [a for a in cands if not is_sequel(a['title'])] or cands
    return max(cands, key=lambda a: a.get('popularity') or 0) if cands else None


def song_entry(title, artist=None):
    """songs.json entry by title (and artist when given)."""
    f = media._fold
    for s in _asset('songs.json', 'songs'):
        if f(s['title']) == f(title) and (not artist or f(artist).strip() in f(s['artist']) or f(s['artist']).strip() in f(artist)):
            return s
    return None


def song_spec(r, topic=None):
    """What to search for an emoji answer's song: its songs.json entry, else one built from the item
    (song, artist, query, match). 'Dynamite (BTS)' answers give title and artist themselves."""
    title, artist = r.get('song'), r.get('artist')
    if not title and (topic in ('kpop song', 'jpop song') or r.get('topic') in ('kpop song', 'jpop song')):
        m = re.match(r'^(.*?)\s*\((.*)\)\s*$', str(r.get('answer') or ''))
        if m:
            title, artist = m.group(1), m.group(2)
    if not title:
        return None
    known = song_entry(title, artist)
    if known:
        return known
    spec = {'title': title, 'artist': artist or '', 'query': r.get('query') or f"{artist or ''} {title} official MV".strip()}
    if r.get('match'):
        spec['match'] = r['match']
    elif (topic or r.get('topic')) == 'anime':  # an anime film's song: the song's name and the artist or the film
        spec['match'] = [[title], [x for x in (artist, str(r.get('answer') or '').split(':')[0]) if x]]
    elif artist:
        spec['match'] = [[title], [artist]]
    else:
        return None
    return spec


def emoji_media(r, topic, seconds=6.0):
    """
    The reveal media for an emoji round: {'_media', '_reveal_audio', '_clip' | '_picture', ...}.
    Anime: the show's creditless opening (audio + the same moment's video), else its opening audio
    with the AniList cover. K-pop / films: the song via fetch_song (music-video clip, else thumbnail).
    Raises with the reason when nothing can be played (the round keeps its plain reveal).
    """
    ans = str(r.get('answer') or '')
    if topic == 'anime' or r.get('topic') == 'anime':
        a = anime_entry(r.get('anime') or ans)
        if a is not None and not media_safe(a):
            raise RuntimeError('not shown: nsfw / fan-service show')
        if a is not None and not r.get('song'):
            got, info = media.fetch_scene(a['title'], a.get('romaji'), seconds=seconds, audio_seconds=seconds)
            if got is not None:
                return {'_media': True, '_reveal_audio': got['audio'], '_clip': got['path'], '_w': info['width'], '_h': info['height'],
                        '_crop': info.get('crop'), 'source': _src(info)}
            audio, info2 = media.fetch_opening(a['title'], a.get('romaji'), seconds=seconds)
            if audio is None:
                raise RuntimeError(f'{info} / {info2}')
            return {'_media': True, '_reveal_audio': audio, 'source': _src(info2),
                    '_picture': media.fetch_image(a['cover']) if a.get('cover') else media.fetch_thumb(info2['video'])}
    spec = song_spec(r, topic)
    if spec is None:
        raise RuntimeError('no song to play for this answer')
    got, info = media.fetch_song(spec, seconds=seconds, video=True)
    if got is None:
        raise RuntimeError(info)
    out = {'_media': True, '_reveal_audio': got['audio'], 'source': _src(info)}
    if got['path']:
        out.update({'_clip': got['path'], '_w': info['width'], '_h': info['height'], '_crop': info.get('crop')})
    else:
        out['_picture'] = media.fetch_thumb(info['video'])
    return out


# ── would you rather: the pick and its photo ──

WYR_CARD = {'a': (W / 2, 648, 940, 400), 'b': (W / 2, 1178, 940, 440)}  # centre x, centre y, width, height

# ── POP_WYR_CLIPS=1 (default off; owner 2026-10-31 "the emoji is not as captivating as showing a video") ──
# What the top #wouldyourather Shorts do (2026-10-31 study: 12M / 1.8M split-screen quizzes, 17M / 13M animated ones):
# option A FILLS the top half and B the bottom half, edge to edge, a big label on each picture at the seam, the OR on
# the seam, the title small on top (round 2, 2026-11-01: the first cut's cards left 40% of the screen empty); option B
# pops in when it is said, a "but..." twist lands mid-question, then the payoff. Here the payoff is the owner's idea:
# the pick takes the whole screen and its real clip plays (the whole 16:9 picture over a blurred fill of itself) with
# its own sound, ducked 10 dB under the narrator's line ("London! Just look at this!"), then up. A clip only plays when
# it passes the gate (wyr_clip_window: lit + detailed frames, and SigLIP says they show the choice): a good photo
# (slow zoom) beats a wrong clip (2026-11-01: Kyoto played an old man painting, Gojo a dark blur). Without a picture
# the emoji on the side's colour; never an empty half. Percent bars stay real-votes-only (wyr_votes): nothing invented.
WYR_CLIP_SEC = 10.0                      # seconds fetched per clip (the gate picks the best 4 s window in it)
WYR_SHOW_SEC = 4.0                       # what the reveal plays (and the gate checks)
WYR_CLIP_DUCK = 10 ** (-10 / 20)         # the pick's clip under the narrator: -10 dB ("slightly lower, you still hear it")
WYR_SEAM = 905                           # A: 0..905, B: 905..1920 (the bottom ~18% sits under the Shorts overlay)
WYR_HALF = {'a': (0, WYR_SEAM), 'b': (WYR_SEAM, H)}
WYR_LABEL_EDGE = {'a': 812, 'b': 998}    # the options' words end / start here: at the seam, clear of the OR badge
WYR_VID_Y = 830                          # reveal: centre of the pick's square picture (290..1370: title above, label below)
WYR_LOOK_POOL = ['Just look at this!', 'Look at that!', 'Come on, just look at it!', 'Tell me that is not amazing!']
WYR_HOOKS = ['YOU CAN ONLY PICK ONE', 'NO SKIPPING. PICK ONE.', 'THE HARDEST CHOICES EVER']   # the top Shorts' titles / opener
WYR_MIN_DETAIL = 6.0                     # frame_ok: mean neighbour difference below this = a blur
WYR_HINT = {'food': 'cooking close up', 'cities': 'city 4k drone', 'kpop': 'kpop stage', 'anime': 'anime'}
# SigLIP relevance: the choice's own words must beat every one of these on most sampled frames
WYR_DISTRACT = ['a person talking to the camera', 'a person painting or drawing', 'text, a title card or subtitles on a screen',
                'a dark blurry frame', 'a video game screenshot', 'a logo on a plain background', 'hands holding a phone',
                # 2026-11-01: a London concert search opened on a 'subscribe / comment & like' animation
                'a subscribe and like button graphic', 'a YouTube end screen with video thumbnails', 'a cartoon graphic with arrows']


def wyr_clips_on():
    """POP_WYR_CLIPS=1: the picture split + live-clip reveal; read at call time so a test can flip it."""
    return os.environ.get('POP_WYR_CLIPS') == '1'


def wyr_clip_spec(r, side):
    """(kind, value) of what to fetch for a choice's clip: ('anime', show) plays the show's creditless opening (the scene
    quiz's fetch: safe-listed shows only), ('query', words) a plain YouTube search. clipQueryA / clipQueryB from the item
    first (the generator writes them under POP_WYR_CLIPS), else derived from its image query; None when nothing fits."""
    q = str(r.get('clipQueryA' if side == 'a' else 'clipQueryB') or '').strip()
    img = str(r.get('imageQueryA' if side == 'a' else 'imageQueryB') or '').strip()
    for src in (q, img):
        kind, _, val = src.partition(':')
        val = val.strip()
        if kind == 'anime' and val:
            return 'anime', val
        if kind == 'character' and val:
            c = next((c for c in _asset('anime-characters.json', 'characters') if media._fold(c['name']) == media._fold(val)), None)
            if c and c.get('anime') and not c.get('nsfw'):
                return 'anime', c['anime']
            continue
        if src is q and src:
            return 'query', src
        # a city photo query stands for the option only when the option IS the city (owner 2026-11-11: 'Eat through Dotonbori
        # in Osaka' with city:Osaka revealed an Osaka skyline drone shot)
        if kind == 'city' and val and not (set(media._qclip_tokens(wyr_subject(r, side))) - set(media._qclip_tokens(val))):
            return 'query', f'{val} city 4k drone'
    lab = wyr_label(r, side)
    hint = WYR_HINT.get(str(r.get('topic') or ''), '')
    if hint == 'anime':
        return None
    if lab and _wyr_label_ok(r, side):
        return 'query', f'{lab} {hint}'.strip()
    subj = wyr_subject(r, side)   # one thing in a city / a dish: search the thing ('Peking Duck 4k'), not the label
    return ('query', f'{subj} 4k') if subj else None


WYR_CLIP_TRIES = int(os.environ.get('WYR_CLIP_TRIES', '8'))   # clips the pick tries (gate each) before its photo


def wyr_clip_candidates(r, side):
    """Owner 2026-11-01: 'clips after clicking, an image only in the worst case: try to find a clip'. The pick's clips in
    the order they are tried: the item's own search (its best 3 uploads; an anime: its opening), then the choice's label in
    4K and with the topic hint (2 uploads each). Each one still has to pass the reveal gate (wyr_clip_window)."""
    out, seen = [], set()

    def add(spec, ranks):
        for k in ranks:
            if spec and (spec, k) not in seen:
                seen.add((spec, k))
                out.append((spec, k))
    spec = wyr_clip_spec(r, side)
    add(spec, (0,) if spec and spec[0] == 'anime' else (0, 1, 2))
    if not spec or spec[0] != 'anime':
        if str(r.get('topic') or '') == 'anime':
            add(wyr_named_show(r.get(side)), (0,))   # 'Help Bocchi survive her maid shift': that show's opening
    lab = wyr_label(r, side)
    hint = WYR_HINT.get(str(r.get('topic') or ''), '')
    subj = wyr_subject(r, side)
    if spec and spec[0] == 'anime':
        if lab:
            add(('query', f'{spec[1]} anime 4k'), (0, 1))
    elif lab or subj:
        # owner 2026-11-11 ('Devour authentic Peking Duck' revealed a steamed fish via 'Beijing Roast 4k', 'Eat through Dotonbori
        # in Osaka' the Osaka skyline via 'Osaka 4k'): the backups search the option's own subject; the short label (often only
        # the city) only when it names everything the option shows ('Live in Tokyo' -> 'Tokyo'). Each backup is gated by its own
        # words, so the subject's words are what the reveal must show.
        label_ok = _wyr_label_ok(r, side)
        for base in dict.fromkeys(b for b in (subj, lab if label_ok else None) if b):
            # 'cinematic' uploads are 1-5 min (a city 'walk' is hours long: over the 10 min the downloader takes)
            add(('query', f'{base} cinematic 4k'), (0, 1))
            add(('query', f'{base} 4k'), (0, 1))
        if hint and hint != 'anime' and label_ok:
            add(('query', f'{lab} {hint}'), (0, 1))
    return out[:WYR_CLIP_TRIES]


# an option's leading verb (+ preposition) and filler adjectives: what is left is the thing the clip / photo must show
_WYR_SUBJ_VERB = re.compile(
    r"^(?:only |never |just )?(?:gaze|devour|witness|stroll|feast|wander|ride|taste|try|hike|climb|shop|cruise|relax|soak|sail|"
    r"fly|dine|sip|savou?r|sample|admire|marvel|experience|enjoy|discover|tour|camp|surf|ski|swim|dive|snorkel|bike|cycle|walk|"
    r"run|party|celebrate|chill|sleep|stay|order|cook|bake|binge|spend|watch|see|visit|explore|eat|drink|live|go|travel|attend|"
    r"meet|join|have|own|get|learn|study|work|move|be|become|sing|dance|train|adopt|catch|hear|listen|play|take)"
    r"(?:\s+(?:at|on|in|through|to|with|for|around|across|into|by|up|out|along|down|over|under))?\s+(?:a |an |the )?", re.I)
_WYR_FILLER = re.compile(r"\b(?:authentic|famous|world[- ]famous|iconic|legendary|traditional|local|delicious|amazing|beautiful|"
                         r"stunning|bustling|vibrant|breathtaking|incredible|epic|best)\b\s*", re.I)


def wyr_subject(r, side):
    """What an option itself shows, for its clip / photo searches: 'Devour authentic Peking Duck' -> 'Peking Duck', 'Eat through
    Dotonbori in Osaka' -> 'Dotonbori in Osaka', "Gaze at Pudong's skyscrapers" -> 'Pudong skyscrapers'."""
    text = str(r.get(side) or '').strip()
    s = _WYR_FILLER.sub('', _WYR_SUBJ_VERB.sub('', text, count=1))
    s = re.sub(r"\s+", ' ', re.sub(r"['’]s\b", '', s)).strip(' ,.!?')
    return s or text


def _wyr_label_ok(r, side):
    """True when the short label names everything the option shows ('Live in Tokyo' / 'Tokyo'), so a search for the label is a
    search for the option; False for one thing in a city ('Dotonbori in Osaka' / 'Osaka', 'Peking Duck' / 'Beijing Roast')."""
    lab = wyr_label(r, side)
    return bool(lab) and not (set(media._qclip_tokens(wyr_subject(r, side))) - set(media._qclip_tokens(lab)))


_SHOW_STOP = {'attack', 'demon', 'dragon', 'violet', 'world', 'another', 'summer', 'golden', 'little', 'black', 'great', 'super',
              'tokyo', 'kyoto', 'osaka', 'colorful', 'blue', 'mobile', 'sword', 'fruits', 'spirited', 'silent', 'your', 'grand',
              'hunter', 'death', 'fire', 'magic', 'love', 'school', 'girls', 'monster', 'beast', 'heaven', 'devil', 'spice'}


def wyr_named_show(text):
    """('anime', show) when a choice names an anime character ('Kaguya', "Gojo's") or a show by its distinctive first word
    ('Bocchi'), from the quiz pool's anime-characters.json; else None. Long-vowel spellings are folded (Gotou = Goto).
    Only for anime-topic Shorts (a cities 'Live in Tokyo' is not Tokyo Ghoul)."""
    fold = lambda s: media._fold(s).replace('ou', 'o').replace('uu', 'u')
    words_of = lambda s: re.findall(r'[a-z0-9]+', fold(re.sub(r"['’]", ' ', s or '')))   # "Gojo's" -> gojo s
    t = f" {' '.join(words_of(text))} "
    if len(t.strip()) < 3:
        return None
    for c in _asset('anime-characters.json', 'characters'):
        if c.get('nsfw') or not c.get('anime'):
            continue
        names = [w for w in words_of(c.get('name')) if len(w) >= 4 and w not in _SHOW_STOP]
        first = (words_of(re.split(r'[:!(]', c['anime'])[0]) or [''])[0]
        if any(f' {w} ' in t for w in names) or (len(first) >= 5 and first not in _SHOW_STOP and f' {first} ' in t):
            return 'anime', c['anime']
    return None


def wyr_clip(r, side, spec=None, rank=0):
    """({'path', 'audio'}, info) of a choice's clip, or (None, reason)."""
    spec = spec or wyr_clip_spec(r, side)
    if spec is None:
        return None, 'no clip query'
    kind, val = spec
    if kind == 'anime':
        a = anime_entry(val)
        if a is None or not media_safe(a):
            return None, f'no safe AniList entry for {val}'
        got, info = media.fetch_scene(a['title'], a.get('romaji'), seconds=WYR_CLIP_SEC, audio_seconds=WYR_CLIP_SEC)
    else:
        got, info = media.fetch_query_clip(val, seconds=WYR_CLIP_SEC, rank=rank)
    return (got, {**info, 'query': f'{kind}:{val}#{rank}'}) if got is not None else (None, info)


def _frame_stats(img):
    """(mean, contrast, detail) of a frame: brightness, spread, and the mean neighbour difference (a blur scores low)."""
    g = np.asarray(img.convert('L').resize((160, 90), Image.BILINEAR), dtype=np.float32)
    return float(g.mean()), float(g.std()), float(np.abs(np.diff(g, axis=1)).mean() + np.abs(np.diff(g, axis=0)).mean())


def frame_ok(img):
    """A frame worth showing big: lit, not flat, not a blur (2026-11-01: the Gojo reveal opened on a dark blur)."""
    m, sd, det = _frame_stats(img)
    return m > 45 and sd > 18 and det > WYR_MIN_DETAIL


_sig_lock = __import__('threading').Lock()


# 2026-11-11 (owner: 'Peking duck' revealed a steamed fish, 'Dotonbori' a Ferris wheel and a train in Umeda): the choice must
# also beat what it is easily mixed up with. A look-alike that shares a word with the choice is left out ('street food' keeps
# 'a train', a 'bullet train' choice drops it).
WYR_LOOKALIKE = ['a fish dish', 'a bowl of noodles', 'a plate of rice', 'a dessert', 'a bowl of soup', 'a train', 'a ferris wheel']


def wyr_negatives(text, neg=()):
    """The look-alikes a reveal clip of `text` must also lose to: WYR_LOOKALIKE minus any sharing a word with it, plus `neg`
    (the round's other choice, when it shares no word either)."""
    mine = set(media._qclip_tokens(text or ''))
    return [x for x in list(WYR_LOOKALIKE) + [str(n) for n in neg if n]
            if not (set(media._qclip_tokens(x)) & mine) and media._qclip_tokens(x)]


def wyr_siglip(frames, text, extra=(), margins=False):
    """Per frame True when SigLIP (pop_onmodel's model, the same cache) matches the choice's words better than every
    WYR_DISTRACT line and every `extra` look-alike (margins=True: the similarity margin over the best of those, > 0 = True);
    None when SigLIP is not installed (then only frame_ok gates) or WYR_CLIP_SIGLIP=0."""
    if os.environ.get('WYR_CLIP_SIGLIP', '1') == '0' or not frames:
        return None
    try:
        import torch
        import pop_onmodel
        with _sig_lock:
            p, m = pop_onmodel._load()
            dev = pop_onmodel._m['dev']
            with torch.no_grad():
                tx = p(text=[f'a photo of {text}'] + WYR_DISTRACT + [f'a photo of {x}' for x in extra], padding='max_length',
                       return_tensors='pt')
                t = m.get_text_features(**{k: v.to(dev) for k, v in tx.items()})
                t = t if hasattr(t, 'shape') else t.pooler_output
                im = p(images=[f.convert('RGB') for f in frames], return_tensors='pt')
                v = m.get_image_features(**{k: x.to(dev) for k, x in im.items()})
                v = v if hasattr(v, 'shape') else v.pooler_output
                t, v = t / t.norm(dim=-1, keepdim=True), v / v.norm(dim=-1, keepdim=True)
                sim = (v @ t.T).cpu().numpy()
        if margins:
            return [float(row[0] - row[1:].max()) for row in sim]
        return [bool(row.argmax() == 0) for row in sim]
    except Exception as e:  # noqa: BLE001  (no SigLIP here: the frame checks alone)
        print(f'wyr clip relevance skipped (SigLIP unavailable: {str(e)[:90]})', file=sys.stderr)
        return None


def wyr_clip_window(path, w, h, crop, text=None, neg=()):
    """
    (first frame index, info) of the first WYR_SHOW_SEC window of a fetched clip that may play big at the reveal, or
    (None, reason). Frames every 0.5 s: every one in the window passes frame_ok, and with `text` (the choice's words;
    None for an anime opening, which is the right show by construction) SigLIP matches it on >= 80% of them, the first two included,
    against the look-alikes too (wyr_negatives: `neg` = the round's other choice). A clip that fails is not shown: the photo with
    the slow zoom takes its place.
    """
    st = ClipStream(path, w, h, crop, cover=(320, 180))
    step = FPS // 2
    frames, k = [], 0
    while True:
        f = st.frame(k)
        if f is None or st.k < k:
            break
        frames.append(f.copy())
        k += step
    st.close()
    n = int(WYR_SHOW_SEC * 2) + 1
    if len(frames) < n:
        return None, f'clip too short ({len(frames) / 2:.1f} s)'
    ok = [frame_ok(f) for f in frames]
    margin = wyr_siglip(frames, text, wyr_negatives(text, neg), margins=True) if text else None
    rel = None if margin is None else [m > 0 for m in margin]
    best, why, best_m = None, 'dark / blurry / flat frames', None
    for j in range(0, len(frames) - n + 1):
        if not all(ok[j:j + n]):
            continue
        if rel is not None:
            hit = sum(rel[j:j + n]) / n
            if hit < 0.8 or not (rel[j] and rel[j + 1]):   # the window opens on the thing itself (Kyoto opened on a painter)
                why = f'frames do not show "{text}" (SigLIP {hit:.0%} at best)' if best is None else why
                continue
            # 2026-11-11: the passing window that shows the choice MOST clearly, not the first (a Dotonbori travel film opened
            # on a train in Umeda; its neon street came 4 s later)
            m = float(np.mean(margin[j:j + n]))
            if best_m is None or m > best_m + 1e-6:
                best, best_m = j, m
            continue
        best = j
        break
    if best is None:
        return None, why
    info = {'k0': best * step, 'gate': 'frames' + ('' if rel is None else ' + SigLIP'),
            'relevance': None if rel is None else round(sum(rel[best:best + n]) / n, 2)}
    return best * step, info


def wyr_clip_text(r, side):
    """The words the reveal clip must show (SigLIP): the clip query without the search words (4k, drone, ...); any anime scene for an opening."""
    spec = wyr_clip_spec(r, side)
    if spec is None:
        return None
    if spec[0] == 'anime':   # an opening is the right show, but an upload can end on a card (Frieren: "THANKS FOR WATCHING")
        return 'an anime scene'
    return wyr_gate_words(spec[1])


def wyr_gate_words(q):
    """A search query without the search-only words (4k, drone, walk ...): what its frames must show."""
    t = re.sub(r'\b(4k|8k|hd|uhd|1080p|60fps|drone|walk|walking|tour|close up|official|cinematic)\b', ' ', q or '', flags=re.I)
    return re.sub(r'\s+', ' ', t).strip() or None


def box_crop(img, aspect, ybias=0.4):
    """The largest box of `aspect` (w / h) inside img, centred (slightly high, like cover_crop)."""
    iw, ih = img.size
    if iw / ih > aspect:
        w, h = ih * aspect, ih
    else:
        w, h = iw, iw / aspect
    x0, y0 = (iw - w) / 2, (ih - h) * ybias
    return img.crop((int(x0), int(y0), int(x0 + w), int(y0 + h)))


class ClipStream:
    """Frames of one clip in order, decoded on demand at a size that covers the reveal card (aspect kept, nothing cropped:
    the question card and the growing card cut their own box from it, so the still and the playing clip line up): one
    frame in memory, a request for an earlier frame restarts the decoder."""

    def __init__(self, path, src_w, src_h, crop=None, cover=(W, H - WYR_SEAM)):
        s = max(cover[0] / max(1, src_w), cover[1] / max(1, src_h))
        self.size = (int(src_w * s + 1) // 2 * 2, int(src_h * s + 1) // 2 * 2)
        self.path, self.crop = path, crop
        self.proc, self.k, self.cur = None, -1, None

    def _open(self):
        import subprocess
        self.close()
        w, h = self.size
        vf = (f'crop={self.crop[0]}:{self.crop[1]}:{self.crop[2]}:{self.crop[3]},' if self.crop else '') + \
             f'fps={FPS},scale={w}:{h}:flags=bicubic,setsar=1'
        self.proc = subprocess.Popen(['ffmpeg', '-v', 'error', '-i', self.path, '-vf', vf, '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.k = -1

    def frame(self, k):
        if self.proc is None or k < self.k:
            self._open()
        w, h = self.size
        while self.k < k:
            buf = self.proc.stdout.read(w * h * 3) if self.proc else b''
            if len(buf) < w * h * 3:   # the clip ended: hold its last frame
                break
            self.cur = buf
            self.k += 1
        if self.cur is None:
            return None
        return Image.frombuffer('RGB', (w, h), self.cur, 'raw', 'RGB', 0, 1)

    def close(self):
        if self.proc is not None:
            try:
                self.proc.stdout.close()
                self.proc.kill()
                self.proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass
        self.proc = None


def wyr_votes(r):
    """(percent A, percent B) from REAL vote counts on the item (e.g. a community-post tally), else None.
    Nothing here is ever estimated: without counts the reveal is the narrator's own pick."""
    v = r.get('votes') or {}
    try:
        a, b = int(v.get('a')), int(v.get('b'))
    except (TypeError, ValueError):
        return None
    if a < 0 or b < 0 or a + b < 20:
        return None
    pa = round(100 * a / (a + b))
    return pa, 100 - pa


def wyr_side(r):
    """The side the reveal highlights: the majority of real votes, else the narrator's pick ('a' / 'b'), else None."""
    v = wyr_votes(r)
    if v and v[0] != v[1]:
        return 'a' if v[0] > v[1] else 'b'
    p = str(r.get('pick') or '').lower()
    return p if p in ('a', 'b') else None


_VERB = re.compile(r'^(?:only |never )?(?:live|spend (?:a|one) (?:year|week|month|day)|study|work|travel|move|go|eat|drink|have|own|get|'
                   r'adopt|be|become|visit|train|learn|sing|attend|see|watch|meet|join|debut|dance|fight|explore)'
                   r'(?:\s+(?:in|to|at|with|on|inside|for))?\s+(?:a |an |the )?', re.I)


def wyr_label(r, side):
    """What the narrator calls an option: labelA/labelB, else the option without its verb ('Live in Tokyo' -> 'Tokyo')."""
    lab = r.get('labelA' if side == 'a' else 'labelB')
    if lab:
        return str(lab).strip()
    text = str(r[side]).strip()
    short = _VERB.sub('', text, count=1).strip()
    short = re.sub(r'\s+(forever|every day|for life|for a year)$', '', short, flags=re.I)
    return short if 0 < len(short.split()) <= 4 else text[0].lower() + text[1:]


def wyr_photo(r, side):
    """wyr_photo_raw + the relevance gate (owner 2026-11-24: "the would you rather images are still bad, they don't even
    relate, they are so random": the 11-23 K-pop edition showed Commons search hits for "write a global summer hit song").
    A photo FOUND BY SEARCH (Wikimedia Commons) must show the option: SigLIP has to match the option's words better than every
    WYR_DISTRACT line, the look-alikes and the round's other choice, else (None, why) and the side keeps its emoji card.
    Curated sources (city snapshots, AniList covers / characters, idol / group / VTuber snapshots, pinned files) are trusted."""
    q = str(r.get('imageQueryA' if side == 'a' else 'imageQueryB') or '').strip()
    kind = q.partition(':')[0].strip().lower() if ':' in q else ''
    img, info = wyr_photo_raw(r, side)
    searched = isinstance(info, dict) and (info.pop('_searched', False) or kind not in ('city', 'anime', 'character', 'idol', 'group',
                                                                                         'vtuber', 'file', ''))
    if img is None or not searched or os.environ.get('WYR_PHOTO_GATE', '1') == '0':
        return img, info
    text = wyr_subject(r, side) or str(r[side])
    other = wyr_subject(r, 'b' if side == 'a' else 'a')
    m = wyr_siglip([img], text, wyr_negatives(text, (other,) if other else ()), margins=True)
    if m is None:            # no SigLIP here: keep the photo (the old behaviour) but say so
        return img, info
    if m[0] <= float(os.environ.get('WYR_PHOTO_MARGIN', '0.0')):
        return None, f'searched photo does not show "{text}" (SigLIP margin {m[0]:.3f}): {str(info.get("file") or info.get("page") or "")[:80]}'
    return img, info


def wyr_photo_raw(r, side):
    """(PIL image, {'credit', 'page'}) of a would-you-rather option (see photo_for); without a query, a city named in the option.
    An option about one thing in a city ('Eat through Dotonbori in Osaka', 'Feast on street food in Chengdu': both showed their
    city's skyline, owner 2026-11-11) looks for a Commons photo of that thing first; the city photo stays the fallback."""
    q = str(r.get('imageQueryA' if side == 'a' else 'imageQueryB') or '').strip()
    text = str(r[side])
    kind, _, val = q.partition(':')
    kind = kind.strip().lower() if ':' in q else ''
    if kind in ('city', ''):
        f = media._fold
        city = val.strip() if kind == 'city' else next(
            (c['name'] for c in _asset('city-photos.json', 'cities') if f(c['name']).strip() in f(text)), '')
        subj = wyr_subject(r, side)
        need = set(media._qclip_tokens(subj)) - set(media._qclip_tokens(city))
        if subj and need:
            try:
                img, info = media.commons_photo(subj)
            except Exception:  # noqa: BLE001  (the city / query photo below is the fallback)
                img, info = None, None
            # every word of the thing must be in the file name ('street food in Chengdu' found 'Chengdu Zoo ... Bear Begging
            # for Food': the city photo is better than that)
            named = isinstance(info, dict) and all(f' {w} ' in f(info.get('file') or '') for w in need)
            if img is not None and named and picture_ok(img):
                return img, dict(info, _searched=True)
    img, info = photo_for(q, text)
    if isinstance(info, dict) and kind in ('city', '') and img is not None and info.get('_searched') is None:
        # 'city:<x>' / no query: a curated snapshot unless photo_for fell back to a Commons '<x> skyline' search
        snap = any(media._fold(c['name']) == media._fold((q.partition(':')[2] or '').strip()) for c in _asset('city-photos.json', 'cities'))
        info = dict(info, _searched=bool(q) and not snap)
    return img, info


def photo_for(q, text=''):
    """
    (PIL image, {'credit', 'page'}) or (None, reason) for an image query: 'city:<name>' (city snapshot),
    'anime:<title>' (AniList cover), 'character:<name>' (AniList), 'idol:<name>' (idol snapshot),
    'group:<K-pop group>' (a member's snapshot photo; pin real group photos as file:),
    'vtuber:<name>' (official portrait from the VTuber snapshot), 'file:<Commons file>' or a Wikimedia
    Commons search. An empty query looks for a city named in `text`.
    """
    q = str(q or '').strip()
    kind, _, val = q.partition(':')
    if kind not in ('city', 'anime', 'character', 'idol', 'group', 'vtuber', 'file', 'commons'):
        kind, val = ('commons', q) if q else ('', '')
    val = val.strip()
    f = media._fold
    if kind in ('city', ''):
        name = val or next((c['name'] for c in _asset('city-photos.json', 'cities') if f(c['name']).strip() in f(text)), None)
        c = next((c for c in _asset('city-photos.json', 'cities') if name and f(c['name']) == f(name)), None)
        if c:
            return media.fetch_image(c['image']), {'credit': c.get('credit'), 'page': c.get('page')}
        if not val:
            return None, 'no image query'
        kind = 'commons'
        val = f'{val} skyline'
    if kind == 'anime':
        a = anime_entry(val)
        if not media_safe(a):
            return None, f'no safe AniList entry for {val}'
        return media.fetch_image(a['cover']), {'credit': 'AniList', 'page': f"https://anilist.co/anime/{a['id']}"}
    if kind == 'character':
        c = next((c for c in _asset('anime-characters.json', 'characters') if f(c['name']) == f(val)), None)
        if not c or c.get('nsfw') or any(same_series(c.get('anime'), s) for s in SCENE_SKIP):
            return None, f'no character {val}'
        return media.fetch_image(c['image']), {'credit': 'AniList', 'page': f"https://anilist.co/character/{c['id']}"}
    if kind == 'vtuber':
        c = next((c for c in _asset('vtubers.json', 'vtubers') if f(c['name']) == f(val)), None)
        if not c or not c.get('image'):
            return None, f'no VTuber {val}'
        return media.fetch_image(c['image']), {'credit': 'Virtual YouTuber Wiki (official art)', 'page': c.get('page')}
    if kind == 'group':   # a member's reviewed snapshot photo (a Commons search for 'BTS' found a radio mast): pin group photos with file:
        members = [c for c in _asset('kpop-idols.json', 'idols') if f(c.get('group') or '') == f(val) and c.get('image')]
        if not members:
            return None, f'no photo of {val}'
        c = members[0]
        return media.fetch_image(c['image']), {'credit': c.get('credit'), 'page': c.get('page')}
    if kind == 'idol':
        idols = _asset('kpop-idols.json', 'idols')
        c = next((c for c in idols if f(c['name']) == f(val)), None)
        if c:
            return media.fetch_image(c['image']), {'credit': c.get('credit'), 'page': c.get('page')}
        kind, val = 'commons', val
    img, info = media.commons_photo(('file:' + val) if kind == 'file' else val)
    # a Commons SEARCH (not a pinned file:) is marked, so wyr_photo's relevance gate checks it (an idol: name missing from the
    # snapshot lands here too)
    return img, (dict(info, _searched=True) if isinstance(info, dict) and kind != 'file' else info)


def picture_ok(img):
    """A reveal picture worth showing: big enough and not a flat / blank image."""
    if img is None or min(img.size) < 160:
        return False
    return float(np.asarray(img.convert('L').resize((64, 64))).std()) > 12.0


POP2 = os.environ.get('POP2_DIR') or os.path.join(HERE, 'assets', 'pop2')
EXTRAS_FILE = os.environ.get('POP_EXTRAS_FILE') or os.path.join(HERE, 'assets', 'character-extras.json')


def extra_check(fmt, r):
    """Render-time safety net for silhouette / eyes / outfit rounds: None when fine, else why the item is dropped.
    The models ran at snapshot-build time; here only the stored results and files are checked, and anything doubtful is dropped."""
    try:
        if not r.get('id') or r.get('nsfw'):
            return 'flagged'
        if any(same_series(r.get('anime'), s) for s in SCENE_SKIP):
            return 'skip-listed show'
        if r.get('age_class') not in ('adult', 'minor', 'unknown'):
            return 'no age class'
        g = r.get('gate') or {}
        if not g.get('why') or not g.get('rating'):
            return 'no stored gate result'
        if g['rating'].get('explicit', 0) > 0.15 or g['rating'].get('questionable', 0) > 0.4:
            return 'rating'
        strict = r['age_class'] != 'adult' or g.get('class', 'adult') not in ('adult', 'adult-modest')   # minors, unknown, overrides
        if strict and (g['rating'].get('general', 0) < 0.6 or g.get('swimwear')):
            return 'strict gate (minor / unknown age / young-looking)'
        if fmt == 'silhouette':
            d = r.get('dir') or 'sil'
            fid = r.get('file_id') or r['id']   # theme variants: several pictures of one character (file_id = <id>_v2 ...)
            files = [os.path.join(POP2, d, f"{fid}.jpg"), os.path.join(POP2, d, f"{fid}.png")]
        elif fmt == 'eyes':
            d = r.get('dir') or 'eyes'
            fid = r.get('file_id') or r['id']
            files = [os.path.join(POP2, d, f"{fid}.jpg"), os.path.join(POP2, d, f"{fid}_p.jpg")]
            if r.get('kind') != 'eye1':
                return 'old two-eye band (rebuild with --phase eyes)'
        else:  # outfit: confirmed adult women only
            if r['age_class'] != 'adult' or r.get('gender') != 'Female' or g.get('class') not in ('adult', 'adult-modest'):
                return 'outfit needs a confirmed adult woman with the adult rule'
            files = [os.path.join(POP2, r.get('dir') or 'outfit', f"{r.get('file_id') or r['id']}.jpg")]
            if not r.get('crop'):
                return 'no crop'
            if r['crop'][1] < 0.3:   # the crop starts at the waist or lower, never higher up
                return 'crop starts too high'
        for f in files:
            if not os.path.exists(f) or os.path.getsize(f) < 500:
                return 'missing file ' + os.path.basename(f)
            Image.open(f).verify()
    except Exception as e:  # noqa: BLE001
        return f'unreadable: {str(e)[:50]}'
    return None


def cover_crop(img, w, h):
    """Fill w x h (crop the overflow, centred slightly high: subjects sit high in photos)."""
    iw, ih = img.size
    s = max(w / iw, h / ih)
    img = img.resize((max(w, int(iw * s + 0.5)), max(h, int(ih * s + 0.5))), Image.LANCZOS)
    x0 = (img.size[0] - w) // 2
    y0 = int((img.size[1] - h) * 0.4)
    return img.crop((x0, y0, x0 + w, y0 + h))


# ── local plans from the starter bank (the pipeline builds plans itself) ──

MEDIA_FILES = {'character': ('anime-characters.json', 'characters'), 'idol': ('kpop-idols.json', 'idols'),
               'opening': ('anime-list.json', 'anime'), 'scene': ('anime-list.json', 'anime'),
               'voice': ('voice-lines.json', 'voices'), 'cityphoto': ('city-photos.json', 'cities'),
               'vtuber': ('vtubers.json', 'vtubers'), 'song': ('songs.json', 'songs'),
               'silhouette': ('character-extras.json', 'silhouette'), 'eyes': ('character-extras.json', 'eyes'),
               'outfit': ('character-extras.json', 'outfit'),
               'nightcity': ('night-city-photos.json', 'cities'), 'cuisine': ('cuisine.json', 'dishes')}
MEDIA_TOPIC = {'idol': 'kpop', 'cityphoto': 'asia', 'vtuber': 'vtubers', 'nightcity': 'asia', 'cuisine': 'food'}
SONG_TOPICS = {'kpop': ('kpop',), 'anime': ('anime',), 'mixed': ('kpop', 'anime', 'jpop', 'cpop')}
# clips can fail to download: spare candidates per level (hard shows fail most often: fewer uploads)
SPARES = {'opening': [2, 3, 2, 3, 1], 'scene': [3, 3, 2, 3, 1], 'voice': [3, 2, 3, 1, 2, 1], 'song': [2, 3, 1, 2, 3],
          'silhouette': [2, 3, 1, 3, 2], 'eyes': [2, 3, 1, 3, 2], 'outfit': [2, 3, 1, 3, 2]}
RAMPS = {3: [1, 2, 3], 4: [1, 2, 2, 3], 5: [1, 1, 2, 2, 3]}
DUEL_SKIP = {'bakemonogatari'}  # fan-service heavy even where AniList does not tag it
# openings with fan-service shots, although AniList does not flag the show (the scene quiz plays video)
SCENE_SKIP = ['Bakemonogatari', 'Kakegurui', "DON'T TOY WITH ME, MISS NAGATORO", 'The Pet Girl of Sakurasou', "Masamune-kun's Revenge",
              'Fire Force', 'Akame ga Kill!', 'Rascal Does Not Dream of Bunny Girl Senpai', 'Arifureta', 'The Misfit of Demon King Academy',
              "Miss Kobayashi's Dragon Maid", 'Cyberpunk: Edgerunners', 'The Quintessential Quintuplets', 'Nisekoi', 'Monogatari']


def franchise(title):
    """'Attack on Titan Final Season' -> 'attack on': one entry per series in a quiz (mirrors pop-quiz-content.js)."""
    t = str(title or '').lower()
    head = re.split(r'[:\-–]', t)[0]
    words = re.findall(r'[a-z0-9]+', head if len(head.strip()) >= 4 else t)
    return ' '.join(words[:2])


def is_sequel(title):
    return bool(re.search(r'\b(season|part|cour)\s*\d|final season|\b(ii|iii|iv)\b|\d+(st|nd|rd|th) season|\barc\b|√a|:re\b|\bmovie\b|\?$',
                          str(title or ''), re.I))


def same_series(a, b):
    """'noragami' / 'noragami aragoto': one franchise key is the start of the other."""
    x, y = franchise(a).split(), franchise(b).split()
    k = min(len(x), len(y))
    return k > 0 and x[:k] == y[:k]


def media_pool(fmt, items):
    """What each format may draw from: nothing flagged nsfw, one entry (the most popular) per series for scenes
    and openings (a guess is the show's name, and sequel openings often match the first season's upload)."""
    if fmt in ('scene', 'opening'):
        keep = []
        for a in sorted(items, key=lambda a: -(a.get('popularity') or 0)):
            if (not a.get('nsfw') and not is_sequel(a['title']) and not any(same_series(a['title'], s) for s in SCENE_SKIP)
                    and not any(same_series(a['title'], k['title']) for k in keep)):
                keep.append(a)
        return keep
    if fmt in ('character', 'silhouette', 'eyes', 'outfit'):  # nothing flagged nsfw, no fan-service shows
        return [c for c in items if not c.get('nsfw') and not any(same_series(c.get('anime'), s) for s in SCENE_SKIP)
                and franchise(c.get('anime')) not in DUEL_SKIP]
    if fmt == 'voice':  # voice-lines.json: characters with a verified clip (difficulty by popularity rank)
        return [c for c in items if not c.get('nsfw') and not any(same_series(c.get('anime'), s) for s in SCENE_SKIP)]
    if fmt == 'song':  # anime songs from nsfw-flagged or fan-service shows stay out
        return [s for s in items if s.get('type') != 'anime' or not s.get('anime') or media_safe(anime_entry(s['anime']))]
    return items


def duel_rounds(chars, n, rng, fresh=lambda key: True, questions=None):
    """Pairs of popular characters (same series, else same gender among the top 80) with a question each.
    Difficulty = how close the fan vote is: 1 = clear favourite ... 3 = within 20%."""
    top = [c for c in chars[:150] if not c.get('nsfw') and franchise(c['anime']) not in DUEL_SKIP]
    rank = {c['id']: k for k, c in enumerate(top)}
    same, cross = [], []
    for x in range(len(top)):
        for y in range(x + 1, len(top)):
            a, b = top[x], top[y]
            if franchise(a['anime']) == franchise(b['anime']):
                same.append((a, b))
            elif rank[a['id']] < 80 and rank[b['id']] < 80 and a.get('gender') == b.get('gender') and a.get('gender') in ('Male', 'Female'):
                cross.append((a, b))

    def level(p):
        hi, lo = max(p[0]['favourites'], p[1]['favourites']), min(p[0]['favourites'], p[1]['favourites'])
        r = hi / max(1, lo)
        return 1 if r >= 1.6 else 2 if r >= 1.2 else 3

    rounds, used, asked, shows = [], set(), set(), set()
    for d in RAMPS.get(n, RAMPS[4]):
        pick = None
        for pool in ((same, cross) if rng.random() < 0.75 else (cross, same)):
            cand = [p for p in pool if level(p) == d and p[0]['id'] not in used and p[1]['id'] not in used
                    and fresh(f"duel:{min(p[0]['id'], p[1]['id'])}-{max(p[0]['id'], p[1]['id'])}")]
            cand = [p for p in cand if not {franchise(p[0]['anime']), franchise(p[1]['anime'])} & shows] or cand  # vary the shows
            if cand:
                pick = rng.choice(cand)
                shows.update((franchise(pick[0]['anime']), franchise(pick[1]['anime'])))
                break
        if not pick:
            continue
        a, b = pick if rng.random() < 0.5 else pick[::-1]
        used.update((a['id'], b['id']))
        ages = [age_of(c.get('age')) for c in (a, b)]
        grown = all(x is not None and x >= 16 for x in ages)
        if questions:   # themed edition: its own questions; the adult-only ones still need both characters 16+
            qs = [x['q'] for x in questions if x['q'] not in asked and (grown or not x.get('adult'))]
            neutral = [x['q'] for x in questions if not x.get('adult')] or DUEL_NEUTRAL
            special = None
        else:
            qs = [q for q in DUEL_NEUTRAL + (DUEL_ADULT if grown else []) if q not in asked]
            neutral = DUEL_NEUTRAL
            special = ('Best girl?' if a.get('gender') == b.get('gender') == 'Female' else
                       'Best boy?' if a.get('gender') == b.get('gender') == 'Male' else None) if grown else None
        q = special if special and special not in asked and rng.random() < 0.5 else rng.choice(qs or neutral)
        asked.add(q)
        keep = ('id', 'name', 'anime', 'image', 'favourites', 'image_file', 'source')
        w = a if a['favourites'] >= b['favourites'] else b
        rounds.append({'a': {k: a[k] for k in keep if k in a}, 'b': {k: b[k] for k in keep if k in b}, 'question': q, 'difficulty': d,
                       'winner': 'a' if w is a else 'b', 'answer': w['name']})
    return rounds


THEMES_FILE = os.path.join(HERE, 'themes.json')


def load_edition(tid):
    """themes.json entry as the plan's 'edition' (with its id)."""
    th = json.load(open(THEMES_FILE, encoding='utf-8'))['themes'][tid]
    return {**th, 'id': tid}


def theme_pool(tid, fmt):
    """Items of a theme pool for an art format (character items get their themed art file). A format with a theme pool file
    (themes.json pool_files, e.g. kpop_xmas idol -> kpop-xmas-idols.json, 2026-12-03) reads that file: reviewed items only."""
    own = ((json.load(open(THEMES_FILE, encoding='utf-8'))['themes'].get(tid) or {}).get('pool_files') or {}).get(fmt)
    if own:
        data = json.load(open(os.path.join(HERE, 'assets', own[0]), encoding='utf-8')).get(own[1]) or []
        return [it for it in data if it.get('id') and it.get('name') and it.get('image') and it.get('review') == 'ok']
    ex = json.load(open(EXTRAS_FILE, encoding='utf-8'))
    items = ((ex.get('themes') or {}).get(tid) or {}).get(fmt) or []
    if fmt == 'character':
        items = [{**it, 'image_file': os.path.join(POP2, it['dir'], f"{it.get('file_id') or it['id']}.jpg")} if it.get('dir') else it for it in items]
    return items


def plan_from_bank(fmt, topic=None, seed=None, n=None, country=None, edition=None):
    rng = random.Random(seed)
    if edition:
        ed = load_edition(edition)
        if fmt not in ed['formats']:
            raise ValueError(f'theme {edition} does not fit the {fmt} format')
        if fmt == 'duel':
            chars = sorted(theme_pool(edition, 'character'), key=lambda c: -c['favourites'])
            if len(chars) < 10 and ed.get('duel_base_art'):   # thin themed art pool: normal cards, themed deco + questions
                chars = json.load(open(os.path.join(HERE, 'assets', 'anime-characters.json'), encoding='utf-8'))['characters']
            return {'format': 'duel', 'topic': 'anime', 'seed': seed, 'edition': ed,
                    'rounds': duel_rounds(chars, n or 4, rng, questions=ed.get('duel_questions'))}
        if (ed.get('pool_files') or {}).get(fmt):   # a theme's own photo pool (kpop_xmas idol): the plain ramp, one idol once
            pool = theme_pool(edition, fmt)
            n = n or 5
            rounds = []
            for d in RAMPS.get(n, RAMPS[5]):
                ok = [x for x in pool if not any(x['name'] == r['name'] for r in rounds)]
                cand = [x for x in ok if x.get('difficulty', 2) == d] or ok
                if not cand:
                    break
                it = rng.choice(cand)
                rounds.append({**it, 'answer': it['name']})
            return {'format': fmt, 'topic': (ed.get('topics') or {}).get(fmt) or MEDIA_TOPIC.get(fmt, 'anime'), 'seed': seed,
                    'rounds': rounds, 'edition': ed}
        if fmt in ('character',) + EXTRA_FORMATS:
            pool = media_pool(fmt, theme_pool(edition, fmt))
            n = n or 5
            rounds, used = [], set()
            for d in RAMPS.get(n, RAMPS[5]) + SPARES.get(fmt, []):
                ok = [x for x in pool if id(x) not in used and not any(same_series(x['anime'], r['anime']) for r in rounds)]
                cand = [x for x in ok if x.get('difficulty', 2) == d] or ok
                if not cand:
                    break
                fem = [x for x in cand if x.get('gender') == 'Female']   # owner 2026-10-11: themed rounds ~75 % women
                men = [x for x in cand if x.get('gender') != 'Female']
                if fem and men:
                    cand = fem if rng.random() < 0.75 else men
                it = rng.choice(cand)
                used.add(id(it))
                rounds.append({**it, 'answer': it['name']})
            return {'format': fmt, 'topic': 'anime', 'seed': seed, 'rounds': rounds, 'want': n, 'edition': ed}
    if fmt == 'duel':
        chars = json.load(open(os.path.join(HERE, 'assets', 'anime-characters.json'), encoding='utf-8'))['characters']
        return {'format': 'duel', 'topic': 'anime', 'seed': seed, 'rounds': duel_rounds(chars, n or 4, rng)}
    if fmt in MEDIA_FILES:
        f, k = MEDIA_FILES[fmt]
        fpath = EXTRAS_FILE if f == 'character-extras.json' else os.path.join(HERE, 'assets', f)
        pool = media_pool(fmt, json.load(open(fpath, encoding='utf-8'))[k])
        if fmt == 'song':
            topic = topic if topic in SONG_TOPICS else rng.choice(['kpop', 'anime', 'mixed'])
            pool = [s for s in pool if s.get('type') in SONG_TOPICS[topic]]
        n = n or 5
        ramp = RAMPS.get(n, RAMPS[5])
        spare_d = SPARES.get(fmt, [])
        rounds, used = [], set()
        for d in ramp + spare_d:
            ok = [x for x in pool if id(x) not in used and (fmt != 'scene' or not any(same_series(x['title'], r['title']) for r in rounds))
                  and (fmt not in EXTRA_FORMATS or not any(same_series(x['anime'], r['anime']) for r in rounds))]
            cand = [x for x in ok if x.get('difficulty', 2) == d] or ok
            if not cand:
                break
            it = rng.choice(cand)
            used.add(id(it))
            rounds.append({**it, 'answer': f"{it['title']} ({it['artist']})" if fmt == 'song' else it.get('name') or it.get('title')})
        return {'format': fmt, 'topic': topic if fmt == 'song' else MEDIA_TOPIC.get(fmt, 'anime'), 'seed': seed, 'rounds': rounds, 'want': n}
    bank = json.load(open(BANK, encoding='utf-8'))
    if fmt == 'city':
        country = country or rng.choice(['CN', 'JP', 'KR'])
        pool = [c for c in bank['cities'] if c['iso2'] == country]
        n = n or 5
        by_d = sorted(pool, key=lambda c: (c['difficulty'], rng.random()))
        ramp = [1, 1, 2, 2, 3][:n]
        rounds, used = [], set()
        for d in ramp:
            cand = [c for c in pool if c['difficulty'] == d and c['name'] not in used] or [c for c in by_d if c['name'] not in used]
            c = rng.choice(cand)
            used.add(c['name'])
            rounds.append({**c, 'answer': c['name']})
        return {'format': 'city', 'topic': country, 'seed': seed, 'rounds': rounds}
    items = bank[fmt]
    if fmt == 'trivia':   # only questions with a reveal picture (owner 2026-10-21)
        items = [i for i in items if i.get('image')]
    topics = sorted({i['topic'] for i in items})
    topic = topic or rng.choice(topics)
    pool = [i for i in items if i['topic'] == topic]
    n = n or (4 if fmt == 'wyr' else 5)
    if fmt == 'wyr':
        rounds = rng.sample(pool, min(n, len(pool)))
    else:
        ramp = [1, 1, 2, 2, 3][:n] + (TRIVIA_SPARES if fmt == 'trivia' else [])
        rounds, used = [], set()
        for d in ramp:
            if len(used) >= len(pool):
                break
            cand = [i for i in pool if i.get('difficulty', 2) == d and id(i) not in used] or [i for i in pool if id(i) not in used]
            it = rng.choice(cand)
            used.add(id(it))
            rounds.append(it)
    return {'format': fmt, 'topic': topic, 'seed': seed, 'rounds': rounds, **({'want': n} if fmt == 'trivia' else {})}
