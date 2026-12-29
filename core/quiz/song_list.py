#!/usr/bin/env python3
"""
Song-list Shorts for the quiz channel (owner 2026-12-19: "start making these type of shorts"; 12-21: "love it, the format and all
that", every list kind of the reference channel, songs slightly longer, made on GitHub without supervision): 7 famous songs, ~8 s
of the most replayed part of each with its video filling the 9:16 frame, title cards, a progress bar, a question at the end.
Under 59 s always (a claimed Short over 1 min is blocked worldwide). Formats: song_formats.py.

Quality without supervision: YouTube is only touched by the MINER (Kaggle, nightly rotation). A mined clip passes the automatic
gates (clip_gate) and then Claude's eye (pull -> sheets -> import) before it is in the pool; the render uses pool clips ONLY and
checks the finished file (check_video). Anything wrong -> exit 1, and the channel posts a normal quiz instead.

  mine    --out DIR --state FILE [--budget-min 120] [--only key,key]   songs of the catalog without a clip yet -> DIR/<key>.mp4 + clips.json
  stage   --out DIR --state FILE                              (CI) DIR -> one tar + the state on the staging release
  pull    [--tars A,B]                                        staged tars -> output/song-list/review/*.jpg + index.txt
  import  [--reject N,N]                                      (both on GitHub: song-list-review.yml) the rest -> release song-list-clips + assets/song-list-pool.json
  render  --plan ID|auto --out DIR [--history FILE] [--seed N]   one Short from the pool; prints one JSON line
"""
import argparse
import json
import os
import random
import re
import subprocess
import sys
import time

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'edit'))
import media  # noqa: E402
import reframe as RF  # noqa: E402

W, H, FPS = 1080, 1920, 30
SEG, N_SONGS, MAX_TOTAL = 8.2, 7, 58.4
# 2026-12-28 (owner: "continue from the song when you reveal, not go back to the start"): a clip file runs on after its list part ('len')
# up to 'full' seconds, whole bars: ~5 s to guess + ~10 s of reveal for song_guess.py. The lists only ever use the first 'len' seconds.
FULL = 16.6
FONT = os.path.join(HERE, 'assets', 'fonts', 'LilitaOne-Regular.ttf')
ACCENT, WHITE, INK = (255, 92, 138), (255, 255, 255), (18, 14, 26)
ROOT = os.path.dirname(os.path.dirname(HERE))
WORK = os.path.join(ROOT, 'output', 'song-list')
STAGING, CLIPS, STATE = 'edit-pools-staging', 'song-list-clips', 'song-list-state.json'
REPO = os.environ.get('GITHUB_REPOSITORY') or 'drcompilationyt7-alt/ChinaWeatherReader'
# uploads never to be used: 7aMOurgDB-o burnt-in subtitles, pmanD_s7G3U staff credits on screen, JuYeHPFR3f0 480p fan slideshow
BLOCK = {'7aMOurgDB-o', 'pmanD_s7G3U', 'JuYeHPFR3f0'}
# 2026-12-28: KICK BACK came from a Star Wars edit, Gurenge from Helluva Boss, Golden from a street dance: other pictures under the right song
FAN = re.compile(r' (paint version|in public|dance performance by|dance video|star wars|helluva ?boss|hazbin|ava|animation vs|minecraft|roblox|lego|sonic|'
                 r'undertale|subtitles|lyrics|soundtrack|full audio|all three versions|memory archive|openings combined|all openings|openings|comparison|vs|recreated|recreation|redraw|reanimated|low budget|ai) ')
OPENING = re.compile(r' (opening|openings|op ?\d*|ncop ?\d*|creditless|textless|non ?telop|non credit|tv size)\b|オープニング|ノンクレジット|ノンテロップ')


# hand-picked uploads without credits / subtitles whose title does not name the song, so the search cannot take them (2026-12-28)
PIN = {('unravel', 'Tokyo Ghoul'): 'gjD_x4222Q8', ("A Cruel Angel's Thesis", 'Neon Genesis Evangelion'): 'WWWTWgyYYAk',
       ('Mixed Nuts', 'SPY x FAMILY'): 'EzGs8Tm_C2g', ('THE DAY', 'My Hero Academia'): 'wqzY2-ha_Ig', ('Peace Sign', 'My Hero Academia'): 'Pu8Aszf62Lc',
       ('My Soul, Your Beats!', 'Angel Beats!'): '-zdQGK-JiRA', ('Gurenge', 'Demon Slayer'): 'YkJvHe3KK2c', ('Otonoke', 'DAN DA DAN'): 'rl2AsWx8BA4',
       ('CHA-LA HEAD-CHA-LA', 'Dragon Ball'): 'b16RIXxUQT4', ('Golden', ''): 'hohuFW0zQUw'}


def pinned(song):
    v = PIN.get((song.get('title'), song.get('show') or ''))
    return [{'id': v, 'title': f"{song['title']} {song['artist']} opening", 'duration': 90}] if v and v not in BLOCK else []


def usable(e, song, last=False):
    """may this search result be used for the song? For an anime opening it has to be the opening itself, not the band's own video
    (allowed on the last try only)"""
    t = str(e.get('title') or '')
    f = media._fold(t)
    if FAN.search(f) and not FAN.search(media._fold(f"{song['title']} {song['artist']} {song.get('show', '')}")):
        return False
    if song.get('kind') != 'op':
        return True
    if re.search(r' by .+\(.*\bop(ening)? ?\d*\W*\)', t, re.I):       # "<another show> Anime Opening | KICK BACK by ... (Chainsaw Man Op1)"
        return False
    if re.search(r'full ?[『「]| music video ', t + f, re.I) and not last:         # a still picture with the whole song / the band
        return False
    return last or bool(OPENING.search(f))


QUESTION = {'know': (f'how many of these {N_SONGS} do you know?', 'HOW MANY', f'OUT OF {N_SONGS}?'),
            'skip': ('which one do you never skip?', 'WHICH ONE DO', 'YOU NEVER SKIP?'),
            'best': ('which one is your #1?', 'WHICH ONE IS', 'YOUR #1?'),
            'watch': ('which one are you watching?', 'WHICH ONE ARE', 'YOU WATCHING?'),
            'seen': (f'how many of these {N_SONGS} have you seen?', 'HOW MANY', 'HAVE YOU SEEN?'),
            'who': (f'how many of these {N_SONGS} do you know?', 'HOW MANY', f'OUT OF {N_SONGS}?'),
            'best_char': ('who is your #1?', 'WHO IS', 'YOUR #1?'),
            'rank': ('do you agree with the order?', 'DO YOU AGREE', 'WITH #1?'),
            'rank_open': ('who is your #1?', 'WHO IS', 'YOUR #1?'),
            'rank_open_what': ('what is your #1?', 'WHAT IS', 'YOUR #1?'),
            'era': ('which era is yours?', 'WHICH ERA', 'IS YOURS?'),
            'agree': ('do you agree with every year?', 'WHAT WOULD', 'YOU CHANGE?')}


def log(*a):
    print('[song_list]', *a, file=sys.stderr, flush=True)


def run(cmd, **k):
    r = subprocess.run(cmd, capture_output=True, **k)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or b'')[-400:])
    return r


def bars(a, start):
    """(start on a beat, length of whole bars near SEG) from the song's own beat grid."""
    import librosa
    sr = media.SR
    t0 = max(0.0, start - 6)
    y = librosa.resample(a[int(t0 * sr):int((start + SEG + 8) * sr)], orig_sr=sr, target_sr=22050)
    tempo, b = librosa.beat.beat_track(y=y, sr=22050, units='time')
    b = np.asarray(b) + t0
    if len(b) < 10:
        return start, SEG, 0.0
    P = float(np.median(np.diff(b)))
    i = int(np.argmin(np.abs(b - start)))
    n = max(1, int(round(SEG / (4 * P)))) * 4
    L = n * P
    bar = 4 * P
    if not SEG - 1.2 <= L <= SEG + 1.0:
        n = int(round(SEG / P))
        L = n * P
    return max(0.0, float(b[i]) - 0.03), L, bar


def long_len(L, bar, start, dur):
    """the list part + as many whole bars as fit in FULL and in the song (its last 1.5 s are a fade or a logo); 0 = no room"""
    step = bar if 0.8 <= bar <= 3.3 else 0.5
    n = int((min(FULL, dur - 1.5 - start) - L) / step + 1e-6)
    return round(L + n * step, 3) if n > 0 and L + n * step >= 12 else 0


def _haar():
    try:
        return cv2.CascadeClassifier(cv2.data.haarcascades + 'haarcascade_frontalface_default.xml')
    except Exception:  # noqa: BLE001
        return None


def vertical(src, out, dur, det, haar):
    """The clip (any landscape shape) as 1080x1920 frames: one crop per camera shot that follows the subject (reframe.py)."""
    w, h, _ = RF._probe(src)
    frames = list(RF._frames(src, w, h, (640, int(round(640 * h / w / 2) * 2))))
    n = len(frames)
    cuts, prev = [0], None
    for i, f in enumerate(frames):
        s = cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2HSV), (32, 18)).astype(np.float32)
        if prev is not None and np.abs(s - prev).mean() > 22 and i - cuts[-1] >= 4:
            cuts.append(i)
        prev = s
    cw = h * W / H
    half = cw / w / 2
    tracks = []
    for a, b in zip(cuts, cuts[1:] + [n]):
        sm, pg = [], None
        for i in range(a, b, 3):
            f = frames[i]
            c, sp, kind = RF._centre(f, pg, det)
            g = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)
            if kind != 'face' and haar is not None:
                fs = haar.detectMultiScale(g, 1.15, 6, minSize=(34, 34))
                if len(fs):
                    x, _, fw, _ = max(fs, key=lambda q: q[2] * q[3])
                    c, sp, kind = (x + fw / 2) / f.shape[1], fw / f.shape[1], 'face'
            pg = g.astype(np.float32)
            sm.append(((i - a) / max(1, b - a), c, sp, kind))
        faces = [s for s in sm if s[3] == 'face']
        tracks.append(RF.plan_track(faces if len(faces) >= max(1, len(sm) // 3) else sm, half, (b - a) / FPS))
    enc = subprocess.Popen(['ffmpeg', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', f'{W}x{H}', '-r', str(FPS), '-i', '-',
                            '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '14', '-pix_fmt', 'yuv420p', out], stdin=subprocess.PIPE)
    k = 0
    for i, fr in enumerate(RF._frames(src, w, h)):
        while k < len(cuts) - 1 and i >= cuts[k + 1]:
            k += 1
        a, b = cuts[k], (cuts + [n])[k + 1]
        u = (i - a) / max(1, b - a)
        cx = (tracks[k][0] + (tracks[k][1] - tracks[k][0]) * u * u * (3 - 2 * u)) * w
        x0 = float(np.clip(cx - cw / 2, 0, w - cw))
        M = np.float32([[H / h, 0, -x0 * H / h], [0, H / h, 0]])
        v = cv2.warpAffine(fr, M, (W, H), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
        v = cv2.addWeighted(v, 1.5, cv2.GaussianBlur(v, (0, 0), 1.6), -0.5, 0)
        enc.stdin.write(v.tobytes())
    enc.stdin.close()
    if enc.wait() != 0:
        raise RuntimeError('vertical encode failed')
    return len(cuts)


class BadUpload(RuntimeError):
    def __init__(self, vid, why):
        super().__init__(why)
        self.vid = vid


def fetch_retry(song, work, k, det, haar, tries=3):
    """fetch, again after a pause when YouTube refuses the download; a finished song is kept for the next run."""
    key = re.sub(r'\W+', '_', f"{song['title']}-{song['artist']}-{song.get('at', '')}").strip('_')
    meta = os.path.join(work, key + '.json')
    if os.path.exists(meta):
        s = json.load(open(meta, encoding='utf-8'))
        if os.path.exists(s['v']) and os.path.exists(s['a']):
            return s
    for i in range(tries):
        try:
            s = fetch(song, work, key, det, haar)
            json.dump(s, open(meta, 'w', encoding='utf-8'), ensure_ascii=False)
            return s
        except Exception as e:  # noqa: BLE001
            if 'download failed' not in str(e) or i == tries - 1:
                raise
            log(f"{song['title']}: download refused, again in {25 * (i + 1)} s")
            time.sleep(25 * (i + 1))


def fetch_trailer(song):
    """the official trailer of a season entry: same facts as media.fetch_song"""
    vid = song['trailer']
    vi = media._video_info(vid)
    if not vi:
        raise RuntimeError('download failed: no info for the trailer ' + vid)
    ap = media._cache_path(f'songaudio:{vid}', '.m4a')
    err = None if os.path.exists(ap) else media._download_audio(f'https://www.youtube.com/watch?v={vid}', ap, vi.get('duration'), 240)
    if err:
        raise RuntimeError('download failed: ' + err)
    a = media._decode(ap)
    start = media._best_window(a, vi.get('heatmap'), SEG + 1.0, lo=6.0, hi=110.0, skip_end=14.0)     # the end is logos and dates
    return {'video': vid, 'videoTitle': vi.get('title'), 'channel': vi.get('channel'), 'start': start}


def fetch_redo(song):
    """a clip that is already live, once more from the sharper upload size: the same video and the same seconds"""
    c = song['redo']
    ap = media._cache_path(f"songaudio:{c['video']}", '.m4a')
    err = None if os.path.exists(ap) else media._download_audio(f"https://www.youtube.com/watch?v={c['video']}", ap, None, 240)
    if err:
        raise RuntimeError('download failed: ' + err)
    return {'video': c['video'], 'videoTitle': c.get('videoTitle'), 'start': c['start']}


# 2026-12-27 (owner: "higher quality"): the upright crop of a 1080p video is only 608 px wide; from 4K it is 1215 px
FMT = 'bv*[height>1080][height<=2160][filesize<?1100M]/bv*[height<=1080][vcodec^=avc1]/bv*[height<=1080]'


def fetch(song, work, k, det, haar):
    if song.get('redo'):
        info = fetch_redo(song)
    elif song.get('trailer'):
        info = fetch_trailer(song)
    else:
        out, info = media.fetch_song(song, seconds=SEG + 1.0, video=False)
        if out is None:
            raise RuntimeError(str(info))
    vt = media._fold(info.get('videoTitle'))
    if not song.get('trailer') and not song.get('redo') and any(f' {x} ' in vt for x in ('lyric', 'lyrics', 'audio', 'visualizer', 'sub', 'subs', 'romaji')):
        raise BadUpload(info['video'], 'only a lyric / audio upload: ' + str(info.get('videoTitle')))
    vid = info['video']
    if vid in BLOCK:
        raise BadUpload(vid, 'blocked upload')
    ap = media._cache_path(f'songaudio:{vid}', '.m4a')
    pcm = media._decode(ap)
    start, L, bar = (song['redo'][x] for x in ('start', 'len', 'bar')) if song.get('redo') else bars(pcm, song.get('at', info['start']))
    full_len = 0 if song.get('trailer') else long_len(L, bar, start, len(pcm) / media.SR)
    T = full_len or L
    full = os.path.join(work, f'{vid}.mp4')
    if not os.path.exists(full):
        r = media._yt(['-f', FMT, '-N', '4', '-o', full, '--force-overwrites',
                       '--merge-output-format', 'mp4', f'https://www.youtube.com/watch?v={vid}'], timeout=900)
        if r.returncode != 0 or not os.path.exists(full):    # 403 / bot check on one player: ask another one
            time.sleep(8)
            r = media._yt(['-f', 'bv*[height<=1080]', '--extractor-args', 'youtube:player_client=web_safari,android_vr', '-o', full,
                           '--force-overwrites', '--merge-output-format', 'mp4', f'https://www.youtube.com/watch?v={vid}'], timeout=400)
        if r.returncode != 0 or not os.path.exists(full):
            raise RuntimeError('video download failed')
    raw = os.path.join(work, f'{k}_raw.mp4')
    w, h = media.probe_size(full)
    if h < 700 and w < 1200:
        raise BadUpload(vid, f'only {w}x{h}')
    run(['ffmpeg', '-y', '-v', 'error', '-ss', f'{start:.3f}', '-i', full, '-t', f'{T:.3f}', '-an', '-r', str(FPS), '-c:v', 'libx264',
         '-preset', 'veryfast', '-crf', '12', '-pix_fmt', 'yuv420p', raw])
    box = media.pillarbox(raw, w, h)
    if box:                                              # black bars around the picture: cut them off
        tmp = raw + '.c.mp4'
        run(['ffmpeg', '-y', '-v', 'error', '-i', raw, '-vf', f'crop={box[0] // 2 * 2}:{box[1] // 2 * 2}:{box[2]}:{box[3]}', '-c:v', 'libx264',
             '-preset', 'veryfast', '-crf', '12', '-pix_fmt', 'yuv420p', tmp])
        os.replace(tmp, raw)
    v = os.path.join(work, f'{k}_v.mp4')
    shots = vertical(raw, v, T, det, haar)
    wav = os.path.join(work, f'{k}.wav')
    run(['ffmpeg', '-y', '-v', 'error', '-ss', f'{start:.3f}', '-i', ap, '-t', f'{T:.3f}', '-af', 'loudnorm=I=-14:TP=-1.5:LRA=11',
         '-ac', '2', '-ar', '48000', wav])
    log(f"{song['title']} - {song['artist']}: {info.get('videoTitle')} @ {start:.2f} s, {L:.2f} s (long {full_len}), {shots} shots, {w}x{h}")
    return {'song': song['title'], 'artist': song['artist'], 'video': vid, 'videoTitle': info.get('videoTitle'), 'start': round(start, 2),
            'len': round(L, 3), 'bar': round(bar, 3), 'shots': shots, 'h': h, 'v': v, 'a': wav} | ({'full': full_len} if full_len else {})


# ---------------------------------------------------------------- text
def _font(size):
    return ImageFont.truetype(FONT, size)


def _line(d, y, text, size, fill, max_w=940, stroke=9):
    f = _font(size)
    while d.textlength(text, font=f) > max_w and size > 34:
        size -= 2
        f = _font(size)
    x = (W - d.textlength(text, font=f)) / 2
    d.text((x, y + 5), text, font=f, fill=(0, 0, 0, 150), stroke_width=stroke, stroke_fill=(0, 0, 0, 110))
    d.text((x, y), text, font=f, fill=fill + (255,), stroke_width=stroke, stroke_fill=INK + (255,))
    return size


def card_head(plan):
    im = Image.new('RGBA', (W, H))
    d = ImageDraw.Draw(im)
    y = 225 if plan.get('wide') else 0                   # an uncropped edit fills y 170..1010: the words stay below it
    _line(d, 730 + y, plan['head'][0], 104, WHITE)
    _line(d, 845 + y, plan['head'][1], 150, ACCENT, stroke=11)
    _line(d, 1005 + y, plan['head'][2], 104, WHITE)
    _line(d, 1150 + y, QUESTION[plan['q']][0], 54, WHITE, stroke=7)
    return im


def card_song(k, s, plan):
    im = Image.new('RGBA', (W, H))
    d = ImageDraw.Draw(im)
    n = len(plan['songs'])
    top = s.get('top') or {'year': str(s['year']), 'views': f'#{n - k}'}.get(plan['label'], f'#{k + 1}')
    sub = s['show'] or s['artist']                       # an anime song is known by its show
    if plan['label'] == 'views':
        v = s['views']
        sub = f"{s['artist']} · {v / 1e9:.1f}B views" if v >= 1e9 else f"{s['artist']} · {v / 1e6:.0f}M views"
    if plan['label'] == 'date':
        import song_formats as SF
        top, sub = f'#{k + 1}', SF.date_text(s['date'])
    _line(d, 1080, top, 92, ACCENT)
    if d.textlength(s['title'], font=_font(60)) > 940:   # a long anime title: two lines
        import textwrap
        ls = textwrap.wrap(s['title'], max(18, len(s['title']) // 2 + 6), break_on_hyphens=False)[:2]
        for i, t in enumerate(ls):
            _line(d, 1180 + 58 * i, t, 54, WHITE, stroke=7)
        _line(d, 1312, sub, 54, (255, 214, 226), stroke=7)
        return im
    _line(d, 1185, s['title'], 92, WHITE)
    if sub:
        _line(d, 1298, sub, 54, (255, 214, 226), stroke=7)
    return im


def card_end(plan):
    im = Image.new('RGBA', (W, H))
    d = ImageDraw.Draw(im)
    y = 330 if plan.get('wide') else 0
    _line(d, 760 + y, QUESTION[plan['q']][1], 120, WHITE)
    _line(d, 890 + y, QUESTION[plan['q']][2], 120, ACCENT)
    return im


def blit(fr, card, alpha=1.0, scale=1.0, cy=None):
    """card: (premultiplied BGR float, alpha float, bbox) -> drawn on fr in place, scaled about its own centre (pop-in)."""
    bgr, al, (x0, y0, x1, y1) = card
    if scale != 1.0:
        nw, nh = max(2, int((x1 - x0) * scale)), max(2, int((y1 - y0) * scale))
        cx, cyy = (x0 + x1) / 2, (y0 + y1) / 2
        bgr, al = cv2.resize(bgr, (nw, nh)), cv2.resize(al, (nw, nh))[..., None] if al.ndim == 3 else al
        x0, y0 = int(cx - nw / 2), int(cyy - nh / 2)
        sx, sy = max(0, -x0), max(0, -y0)
        x0, y0 = max(0, x0), max(0, y0)
        bgr, al = bgr[sy:sy + H - y0, sx:sx + W - x0], al[sy:sy + H - y0, sx:sx + W - x0]
        x1, y1 = x0 + bgr.shape[1], y0 + bgr.shape[0]
    roi = fr[y0:y1, x0:x1].astype(np.float32)
    fr[y0:y1, x0:x1] = np.clip(roi * (1 - al * alpha) + bgr * alpha, 0, 255).astype(np.uint8)


def prep(im):
    a = np.asarray(im).astype(np.float32)
    ys, xs = np.where(a[..., 3] > 0)
    b = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)
    a = a[b[1]:b[3], b[0]:b[2]]
    al = a[..., 3:] / 255
    return a[..., 2::-1] * al, al, b


def pop(t):
    """0.22 s pop-in with a small overshoot"""
    u = min(1.0, t / 0.22)
    return 0.72 + 0.28 * (1 + 2.2 * (u - 1) ** 3 + 1.2 * (u - 1) ** 2) if u < 1 else 1.0


def compose(segs, lst, out, wm='@asianpopquiz'):
    heads, end = prep(card_head(lst)), prep(card_end(lst))
    cards = [prep(card_song(k, s, lst)) for k, s in enumerate(segs)]
    wim = Image.new('RGBA', (W, H))
    ImageDraw.Draw(wim).text((W / 2, 1480), wm, font=_font(34), fill=(255, 255, 255, 120), anchor='mm', stroke_width=2, stroke_fill=(0, 0, 0, 80))
    wmk = prep(wim)
    grad = np.zeros((H, 1, 1), np.float32)               # a soft shade behind the titles: white pictures stay readable
    yy = np.arange(H)
    grad[:, 0, 0] = 0.42 * np.exp(-((yy - 1210) / 210.0) ** 2)
    HEAD = 2.6
    tmp = out + '.v.mp4'
    enc = subprocess.Popen(['ffmpeg', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', f'{W}x{H}', '-r', str(FPS), '-i', '-',
                            '-c:v', 'libx264', '-preset', 'medium', '-crf', '18', '-pix_fmt', 'yuv420p', tmp], stdin=subprocess.PIPE)
    n_done, lens, total_n = 0, [], 0
    counts = [int(round(s['len'] * FPS)) for s in segs]
    for k, s in enumerate(segs):
        last = None
        it = RF._frames(s['v'], W, H)
        for i in range(counts[k]):
            fr = next(it, None)
            fr = last.copy() if fr is None else np.ascontiguousarray(fr).copy()
            last = fr.copy()
            t = i / FPS
            left = counts[k] / FPS - t
            ending = k == len(segs) - 1 and left < 2.6
            if k == 0 and t < HEAD:
                blit(fr, heads, alpha=min(1.0, (HEAD - t) / 0.2), scale=pop(t + 0.12))
            else:
                fr[:] = (fr * (1 - grad)).astype(np.uint8)
                if not (ending and lst.get('wide')):     # there the question takes the name's place
                    blit(fr, cards[k], scale=pop(t - (HEAD if k == 0 else 0)))
            if ending:
                blit(fr, end, scale=pop(2.6 - left))
            x0, gap, y = 90, 10, 150                      # progress: one bar per song
            bw = (W - 2 * x0 - gap * (len(segs) - 1)) / len(segs)
            for j in range(len(segs)):
                a = int(x0 + j * (bw + gap))
                cv2.rectangle(fr, (a, y), (int(a + bw), y + 12), (70, 60, 66), -1)
                f = 1.0 if j < k else (i / counts[k] if j == k else 0)
                if f > 0:
                    cv2.rectangle(fr, (a, y), (int(a + bw * f), y + 12), ACCENT[::-1], -1)
            blit(fr, wmk)
            enc.stdin.write(fr.tobytes())
            n_done += 1
        lens.append(counts[k] / FPS)
    enc.stdin.close()
    if enc.wait() != 0:
        raise RuntimeError('compose failed')
    inputs, parts = [], []
    for k, s in enumerate(segs):
        inputs += ['-i', s['a']]
        fo = 0.5 if k == len(segs) - 1 else 0.06
        parts.append(f'[{k + 1}:a]apad,atrim=0:{lens[k]:.4f},afade=t=in:d=0.03,afade=t=out:st={lens[k] - fo:.4f}:d={fo}[a{k}]')
    fc = ';'.join(parts) + ';' + ''.join(f'[a{k}]' for k in range(len(segs))) + f'concat=n={len(segs)}:v=0:a=1[a]'
    run(['ffmpeg', '-y', '-v', 'error', '-i', tmp] + inputs + ['-filter_complex', fc, '-map', '0:v', '-map', '[a]', '-c:v', 'copy', '-c:a', 'aac',
         '-b:a', '224k', '-movflags', '+faststart', out])
    os.remove(tmp)
    return sum(lens)


# ---------------------------------------------------------------- pool: mine -> stage -> review -> import
def _gh(*a, ok=False):
    r = subprocess.run(['gh', *a, '--repo', REPO], capture_output=True, text=True, encoding='utf-8')
    if r.returncode != 0 and not ok:
        raise RuntimeError('gh ' + ' '.join(a[:3]) + ': ' + (r.stderr or '')[-300:])
    return r


def _load(p, d):
    try:
        return json.load(open(p, encoding='utf-8'))
    except (OSError, ValueError):
        return d


def _save(p, o):
    with open(p + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(o, f, ensure_ascii=False, indent=1)
    os.replace(p + '.tmp', p)


def _sample(path, n=24, t0=0.0, dur=None):
    """n small grey frames spread over a clip (or dur seconds of it from t0)"""
    r = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{t0:.3f}', '-i', path] + (['-t', f'{dur:.3f}'] if dur else []) + ['-vf', 'fps=6,scale=108:192,format=gray', '-f', 'rawvideo', '-'], capture_output=True)
    f = np.frombuffer(r.stdout, np.uint8)
    f = f[:len(f) // (108 * 192) * 108 * 192].reshape(-1, 192, 108).astype(np.float32)
    return f[np.linspace(0, len(f) - 1, min(n, len(f))).astype(int)] if len(f) else f


def _rms_db(path, t0=0.0, dur=None):
    r = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{t0:.3f}', '-i', path] + (['-t', f'{dur:.3f}'] if dur else [])
                       + ['-vn', '-ac', '1', '-ar', '16000', '-f', 's16le', '-'], capture_output=True)
    y = np.frombuffer(r.stdout, np.int16).astype(np.float32) / 32768
    return 20 * np.log10(np.sqrt((y ** 2).mean()) + 1e-9) if len(y) else -120.0


def clip_gate(path, length, t0=0.0):
    """the reason a mined clip (its seconds t0 .. t0 + length) is no good, or None"""
    f = _sample(path, t0=t0, dur=length)
    if len(f) < 20:
        return 'unreadable video'
    flat = float((f.std(axis=(1, 2)) < 9).mean())
    if flat > 0.25:
        return f'black / blank on {flat:.0%} of the frames'
    if float(np.abs(np.diff(f, axis=0)).mean()) < 2.0:
        return 'a still picture'
    db = _rms_db(path, t0, length)
    if db < -26:
        return f'too quiet ({db:.0f} dB)'
    if not t0 and not SEG - 2.2 <= length <= SEG + 1.4:
        return f'length {length:.1f} s'
    return None


KPOP_POOL = 220       # (80 until 2026-12-29: the quiz channel is K-pop first now) below this many reviewed K-pop songs, the miner takes K-pop first (2026-12-27)


def guess_first(songs):
    """the famous openings, K-pop and Japanese songs in turn (what song_guess.py asks for), then the others, K-pop first"""
    g = [[s for s in songs if s['fame'] == 1 and s['type'] == t and s['kind'] in ('op', 'song')] for t in ('anime', 'kpop', 'jpop')]
    out = [s for i in range(max(map(len, g))) for q in g for s in q[i:i + 1]]
    ks = {s['key'] for s in out}
    return out + sorted((s for s in songs if s['key'] not in ks), key=lambda s: s['type'] != 'kpop')


def cmd_mine(a):
    import song_formats as SF
    search = media._search
    st, cur = _load(a.state, {}).get('songs', {}), {}
    media._search = lambda q, n=6: pinned(cur) or [e for e in search(q, n) if e.get('id') not in BLOCK
                                    and (not cur or usable(e, cur, st.get(cur['key'], {}).get('tries', 0) >= 2))]
    BLOCK.update(v for x in st.values() for v in x.get('block', []))      # uploads turned down in a review
    have = {s['key'] for s in SF.pool()}
    only = set(filter(None, (a.only or '').split(',')))
    todo = [s for s in SF.catalog() if (s['key'] in only if only else s['key'] not in have and st.get(s['key'], {}).get('st') not in ('staged', 'live', 'rejected')
                                        and st.get(s['key'], {}).get('tries', 0) < 3)]
    # the famous first, the types in turn: every night's batch opens new formats of each kind
    todo.sort(key=lambda s: (st.get(s['key'], {}).get('tries', 0), -SF.tier(s), s['fame']))     # the really big songs before everything (2026-12-28)
    if not only:
        def fresh(get):
            try:
                return [s for s in get() if s['key'] not in have and st.get(s['key'], {}).get('st') not in ('staged', 'live', 'rejected')
                        and st.get(s['key'], {}).get('tries', 0) < 3]
            except Exception as e:  # noqa: BLE001
                log('no anime calendar:', e)
                return []
        sea, thm = fresh(SF.season_anime), fresh(SF.theme_anime)     # the season's trailers first: only good for a few weeks
    else:
        thm = []
        sea = [s for s in SF.season_anime() if s['key'] in only] if any(k.startswith('season-') for k in only) else []
    q = {}
    for s in todo:
        q.setdefault((s['fame'], s['type']), []).append(s)
    rest = [s for fame in (1, 2, 3) for grp in [[q.get((fame, t), []) for t in ('anime', 'kpop', 'jpop')]]
            for i in range(max(map(len, grp), default=0)) for g, k in zip(grp, (1, 3, 1)) for s in g[i * k:(i + 1) * k]]      # K-pop three times as fast (2026-12-24)
    first = sum(s['fame'] == 1 for s in rest)
    todo = sea + rest[:first // 2] + thm + rest[first // 2:]
    if sum(k in have for k in (s['key'] for s in SF.catalog() if s['type'] == 'kpop')) < KPOP_POOL:       # K-pop goes out most: its songs first
        # 2026-12-27: K-pop goes out on the quiz channel, anime openings on Zero Yen Otaku: their famous songs first, in turn
        a_, b_ = ([s for s in todo if s['type'] == t and s['fame'] <= 2 and s['kind'] in ('song', 'op')] for t in ('kpop', 'anime'))
        mix = [s for i in range(max(len(a_), len(b_))) for s in a_[2 * i:2 * i + 2] + b_[i:i + 1]]
        ks = {s['key'] for s in mix}
        todo = sea + mix + [s for s in todo if s['key'] not in ks and s['type'] != 'season']
    if not only:
        big = [s for s in todo if s['kind'] != 'trailer' and SF.tier(s) == 3]     # the songs everyone knows open every list: they come first
        ks = {s['key'] for s in big}
        todo = big + [s for s in todo if s['key'] not in ks]
        # one live clip after every new song again, from the 4K upload and with the long part; the famous ones the guess quiz takes first,
        # openings and K-pop in turn (2026-12-28; one after every 3 new songs before)
        old = [{'key': s['key'], 'type': s['type'], 'kind': s['kind'], 'title': s['title'], 'artist': s['artist'], 'show': s.get('show', ''),
                'query': '', 'redo': cl[s['key']]} for cl in [_load(SF.POOL, {'clips': {}})['clips']]
               for s in guess_first(SF.pool()) if not cl[s['key']].get('h') and not s.get('trailer')]
        todo = [x for i in range(max(len(todo), len(old))) for x in todo[i:i + 1] + old[i:i + 1]]
    os.makedirs(a.out, exist_ok=True)
    work = os.path.join(a.out, '..', 'song-work')
    os.makedirs(work, exist_ok=True)
    det, haar, t0, clips, tried, fails, rests, streak = RF._face_det(), _haar(), time.time(), {}, {}, 0, 0, []
    log(f'{len(sea)} season trailers, {len(thm)} theme trailers, {len(todo)} in all to mine, face model {"on" if det else "OFF"}')
    for s in todo:
        size = sum(os.path.getsize(os.path.join(a.out, k + '.mp4')) for k in clips)
        if time.time() - t0 > a.budget_min * 60 or len(clips) >= a.max or size > 1.85e9:       # one release file must stay under 2 GB
            break
        cur.clear()
        cur.update(s)
        try:
            for t in range(3):                           # a bad upload is blocked and the next one tried
                try:
                    r = fetch_retry(s, work, s['key'], det, haar)
                    out = os.path.join(a.out, s['key'] + '.mp4')
                    run(['ffmpeg', '-y', '-v', 'error', '-i', r['v'], '-i', r['a'], '-map', '0:v', '-map', '1:a', '-c:v', 'libx264', '-preset', 'medium',
                         '-crf', '19', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '256k', '-movflags', '+faststart', out])
                    why = clip_gate(out, r['len'])
                    if not why:
                        tail = r.get('full') and clip_gate(out, r['full'] - r['len'], r['len'])
                        if tail:                         # the lists can still use the clip
                            log(f"{s['title']}: no long part: {tail}")
                            r.pop('full')
                        break
                    os.remove(out)
                    raise BadUpload(r['video'], 'gate: ' + why)
                except BadUpload as e:
                    log(f"{s['title']}: {e.vid} {e}")
                    if t == 2 or s.get('redo'):
                        raise
                    BLOCK.add(e.vid)
                    s = {**s, 'query': s['query'] + ' '}  # a new cache key: search again without that upload
                    for f in os.listdir(work):
                        if f.endswith('.json'):
                            os.remove(os.path.join(work, f))
            views = (media._video_info(r['video']) or {}).get('view_count') if s['type'] in ('kpop', 'jpop') else None
            streak = []
            clips[s['key']] = {k: r[k] for k in ('video', 'videoTitle', 'start', 'len', 'bar', 'shots', 'h', 'full') if k in r} | ({'redo': True} if s.get('redo') else {}) | ({'views': views} if views else {}) | ({'info': s} if s.get('trailer') else {})
            fails = 0
        except Exception as e:  # noqa: BLE001
            tried[s['key']] = str(e)[:160]
            refused = 'download failed' in str(e) or 'search failed' in str(e)
            fails, streak = (fails + 1, streak + [s['key']]) if refused else (0, [])
            log(f"skipped {s['title']}: {str(e)[:160]}")
        for f in os.listdir(work):                       # sources are large: gone after each song
            if f.endswith(('.mp4', '.wav', '.json')):
                os.remove(os.path.join(work, f))
        _save(os.path.join(a.out, 'clips.json'), {'clips': clips, 'tried': tried})
        if fails >= 4:                                   # 2026-12-27: a long night waits instead of stopping (12-24: refused after 82 min)
            rests += 1
            for k_ in streak:                            # YouTube refused the login, not these songs: no try is counted (cmd_stage)
                tried[k_] = 'cookies refused: ' + tried[k_]
            streak = []
            _save(os.path.join(a.out, 'clips.json'), {'clips': clips, 'tried': tried})
            if rests > 6 or time.time() - t0 > (a.budget_min - 45) * 60:
                log('YouTube refuses everything: stopping')
                break
            log(f'YouTube refuses everything: a pause of 40 min ({rests})')
            time.sleep(40 * 60)
            fails = 0
        elif a.budget_min > 200:
            time.sleep(60)                               # spread the downloads over the night
    print(json.dumps({'ok': True, 'mined': len(clips), 'skipped': len(tried), 'min': round((time.time() - t0) / 60)}))


def SF_POOL():
    import song_formats as SF
    return SF.POOL


def go_live(a, c, st):
    """2026-12-27 (owner: less waiting for Claude): the clips two picture models call clean (song_judge.py) and the sharper copies of live
    clips are published at once; the rest stays in `c` and is staged for Claude's look"""
    from concurrent.futures import ThreadPoolExecutor

    import song_formats as SF
    import song_judge as SJ
    cat = {s['key']: s for s in SF.catalog()}
    pool = _load(SF.POOL, {'clips': {}})
    t0, votes = time.time(), {}

    def whole(k, s, cl, p):
        """the clip is clean from the first to the last second of the long part"""
        try:
            ok, votes[k + ' long'] = SJ.judge(SJ.sheet(p, cl['full'], 12), s, cl, 12, sec=cl['full'])
            return ok
        except Exception as e:  # noqa: BLE001
            log(f'judge {k} long: {type(e).__name__}: {str(e)[:120]}')
            return False

    def one(k):
        cl, p = c['clips'][k], os.path.join(a.out, k + '.mp4')
        old = pool['clips'].get(k)
        s = cl.get('info') or cat.get(k)
        if cl.get('redo'):                               # its list part was reviewed long ago; only the long part is new
            if cl.get('full') and not (s and time.time() - t0 < a.auto_min * 60 and whole(k, s, cl, p)):
                if (votes.get(k + ' long') or [{'none': True}])[-1].get('none'):       # nobody looked at the long part: Claude does
                    return k, False
                cl.pop('full')
            return k, bool(old and old['video'] == cl['video'] and old['start'] == cl['start'])
        if not s or old or time.time() - t0 > a.auto_min * 60:
            return k, False
        if cl.get('full') and whole(k, s, cl, p):
            return k, True
        try:
            ok, votes[k] = SJ.judge(SJ.sheet(p, cl['len']), s, cl, sec=cl['len'])
            if ok:                                       # clean, but not all of the long part
                cl.pop('full', None)
            return k, ok
        except Exception as e:  # noqa: BLE001
            log(f'judge {k}: {type(e).__name__}: {str(e)[:120]}')
            return k, False
    with ThreadPoolExecutor(3) as ex:
        ok = [k for k, v in ex.map(one, list(c['clips'])) if v]
    _save(os.path.join(a.out, 'votes.json'), votes)
    for i in range(0, len(ok), 10):
        _gh('release', 'upload', CLIPS, *[os.path.join(a.out, k + '.mp4') for k in ok[i:i + 10]], '--clobber')
    up = {x['name']: x['size'] for x in json.loads(_gh('release', 'view', CLIPS, '--json', 'assets').stdout)['assets']}
    c['auto'] = []
    for k in ok:
        if up.get(k + '.mp4') != os.path.getsize(os.path.join(a.out, k + '.mp4')):
            log('not on the release, stays staged:', k)
            continue
        cl = c['clips'].pop(k)
        redo = cl.pop('redo', None)
        pool['clips'][k] = {**{x: y for x, y in (pool['clips'].get(k) or {}).items() if x != 'full'}, **cl} | ({} if redo else {'auto': time.strftime('%Y-%m-%d', time.gmtime())})
        st['songs'][k] = {'st': 'live'}
        c['auto'].append(k)
    for k in [k for k, v in c['clips'].items() if v.get('redo') and not v.get('full')]:      # nothing new to review
        c['clips'].pop(k)
    _save(SF.POOL, pool)
    log(f"live by themselves: {len(c['auto'])} ({sum(bool(pool['clips'][k].get('full')) for k in c['auto'])} with the long part), for Claude: {len(c['clips'])}, judged {len(votes)} in {time.time() - t0:.0f} s")


def cmd_stage(a):
    import tarfile
    c = _load(os.path.join(a.out, 'clips.json'), {'clips': {}, 'tried': {}})
    st = _load(a.state, {'songs': {}})
    st.setdefault('songs', {})
    day = time.strftime('%Y%m%d-%H%M', time.gmtime())
    if a.auto:
        go_live(a, c, st)
    live = {k for k, v in st['songs'].items() if v.get('st') == 'live'} | set(_load(SF_POOL(), {'clips': {}})['clips'])
    for k, why in c['tried'].items():
        if k in live:                                    # a live clip that could not be cut again stays as it is
            continue
        if 'cookies' in why:                             # YouTube refused the login, not the song: no try is counted
            continue
        st['songs'][k] = {**st['songs'].get(k, {}), 'st': 'failed', 'why': why, 'tries': st['songs'].get(k, {}).get('tries', 0) + 1}
    if c['clips']:
        tar = f"song-cand-{day}-n{len(c['clips'])}.tar"
        with tarfile.open(tar, 'w') as t:
            t.add(os.path.join(a.out, 'clips.json'), 'clips.json')
            for k in c['clips']:
                t.add(os.path.join(a.out, k + '.mp4'), k + '.mp4')
                st['songs'][k] = {**st['songs'].get(k, {}), 'st': 'staged'}
        _gh('release', 'upload', STAGING, tar)
    p = os.path.join(os.path.dirname(os.path.abspath(a.state)), STATE)
    _save(p, st)
    _gh('release', 'upload', STAGING, p, '--clobber')
    print(json.dumps({'ok': True, 'live': c.get('auto', []), 'staged': len(c['clips']), 'failed': c['tried']}, ensure_ascii=False))


def cmd_pull(a):
    import tarfile
    import song_formats as SF
    names = [x['name'] for x in json.loads(_gh('release', 'view', STAGING, '--json', 'assets').stdout)['assets'] if x['name'].startswith('song-cand-')]
    if a.tars:                                           # exactly the tars that were reviewed: a newer one waits for its own review
        names = [n for n in names if n in a.tars.split(',')]
    rv = os.path.join(WORK, 'review')
    os.makedirs(rv, exist_ok=True)
    cat, rows = {s['key']: s for s in SF.catalog()}, []
    for n in names:
        d = os.path.join(WORK, 'staged', n[:-4])
        if not os.path.exists(os.path.join(d, 'clips.json')):
            os.makedirs(d, exist_ok=True)
            _gh('release', 'download', STAGING, '--pattern', n, '--dir', WORK, '--clobber')
            with tarfile.open(os.path.join(WORK, n)) as t:
                t.extractall(d, filter='data')
            os.remove(os.path.join(WORK, n))
        for k, c in _load(os.path.join(d, 'clips.json'), {'clips': {}})['clips'].items():
            if c.get('info'):
                cat[k] = c['info']
            if k in cat and os.path.exists(os.path.join(d, k + '.mp4')):      # the clips that went live by themselves are not in the tar
                rows.append({'n': len(rows), 'key': k, 'dir': d, 'tar': n, 'clip': c})
    longs = [r for r in rows if r['clip'].get('full')]
    for kind, part, i in [('songs', rows, i) for i in range(0, len(rows), 14)] + [('tails', longs, i) for i in range(0, len(longs), 14)]:
        # 2 columns x 7 rows, 6 frames of each clip; tails_*.jpg: the long part after it (bad there only: import --short KEY)
        im = Image.new('RGB', (1720, 7 * 300), (18, 18, 22))
        dr = ImageDraw.Draw(im)
        for j, r in enumerate(part[i:i + 14]):
            t0, tl = (r['clip']['len'], r['clip']['full'] - r['clip']['len']) if kind == 'tails' else (0.0, r['clip']['len'])
            x, y, s = j % 2 * 860, j // 2 * 300, cat[r['key']]
            for q in range(6):
                f = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{t0 + tl * (q + 0.4) / 6:.2f}', '-i', os.path.join(r['dir'], r['key'] + '.mp4'),
                                    '-frames:v', '1', '-vf', 'scale=140:249', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], capture_output=True).stdout
                if len(f) == 140 * 249 * 3:
                    im.paste(Image.frombytes('RGB', (140, 249), f), (x + q * 142, y + 26))
            dr.text((x + 4, y + 2), f"{r['n']}. {s['title']} - {s['show'] or s['artist']} {s['year'] or ''}", font=ImageFont.truetype(FONT, 20), fill=(255, 230, 90))
        im.save(os.path.join(rv, f'{kind}_{i // 14:02d}.jpg'), quality=88)
    _save(os.path.join(rv, 'index.json'), rows)
    with open(os.path.join(rv, 'index.txt'), 'w', encoding='utf-8') as f:
        for r in rows:
            f.write(f"{r['n']}\t{cat[r['key']]['title']} | {cat[r['key']]['show'] or cat[r['key']]['artist']} | {r['clip']['videoTitle']} | {r['clip']['len']} s\n")
    print(json.dumps({'ok': True, 'to_review': len(rows), 'review': rv, 'tars': ','.join(names)}))


def cmd_import(a):
    import shutil
    import song_formats as SF
    rows = _load(os.path.join(WORK, 'review', 'index.json'), [])
    rej = {x.strip() for x in (a.reject or '').split(',') if x.strip()}      # numbers of the sheet or song keys
    rej = {r['n'] for r in rows if str(r['n']) in rej or r['key'] in rej}
    keep = [r for r in rows if r['n'] not in rej]
    short = {x.strip() for x in (a.short or '').split(',')}                  # good, but not after the list part
    _gh('release', 'view', CLIPS, ok=True).returncode and _gh('release', 'create', CLIPS, '--title', 'Song-list clips (reviewed)', '--notes',
                                                              'Reviewed clips of the song-list Shorts (core/quiz/song_list.py).', '--prerelease')
    for i in range(0, len(keep), 10):
        _gh('release', 'upload', CLIPS, *[os.path.join(r['dir'], r['key'] + '.mp4') for r in keep[i:i + 10]], '--clobber')
    up = {x['name']: x['size'] for x in json.loads(_gh('release', 'view', CLIPS, '--json', 'assets').stdout)['assets']}
    pool = _load(SF.POOL, {'clips': {}})
    _gh('release', 'download', STAGING, '--pattern', STATE, '--dir', WORK, '--clobber')
    st = _load(os.path.join(WORK, STATE), {'songs': {}})
    for r in rows:
        if r['n'] in rej:
            old = st['songs'].get(r['key'], {})
            if r['clip'].get('redo'):                    # a new cut of a live clip: the live one stays
                st['songs'][r['key']] = {'st': 'live'}
                continue
            if r['clip'].get('info'):                    # a trailer: there is no better one
                st['songs'][r['key']] = {'st': 'rejected'}
            else:                                        # a song: the miner tries again with another upload
                st['songs'][r['key']] = {'st': 'failed', 'why': 'review', 'tries': old.get('tries', 0) + 1, 'block': old.get('block', []) + [r['clip']['video']]}
            continue
        if up.get(r['key'] + '.mp4') != os.path.getsize(os.path.join(r['dir'], r['key'] + '.mp4')):
            raise SystemExit('not on the release, nothing deleted: ' + r['key'])
        pool['clips'][r['key']] = {x: y for x, y in r['clip'].items() if x != 'redo' and (x != 'full' or r['key'] not in short)}
        st['songs'][r['key']] = {'st': 'live'}
    _save(SF.POOL, pool)
    _save(os.path.join(WORK, STATE), st)
    _gh('release', 'upload', STAGING, os.path.join(WORK, STATE), '--clobber')
    for t in {r['tar'] for r in rows}:
        _gh('release', 'delete-asset', STAGING, t, '--yes')
    shutil.rmtree(WORK, ignore_errors=True)              # no large local pools
    print(json.dumps({'ok': True, 'imported': len(keep), 'rejected': len(rows) - len(keep), 'pool': len(pool['clips'])}))


# ---------------------------------------------------------------- render from the pool
WEIGHT = {'chars': 4, 'topic': 5, 'anime': 3, 'group': 3, 'gen': 3, 'artist': 3, 'season': 3, 'season_theme': 2.5, 'theme': 2.5, 'known': 3, 'skip': 3, 'show': 2.5, 'iconic': 1, 'endings': 1, 'fight': 1, 'underrated': 1, 'year': 1, 'each_year': 0.8, 'evolution': 0.7, 'most_viewed': 2}


KPOP_BOOST = 3.5       # 2.5 until 2026-12-27; since then 20,200 / 10,200 / 2,900 (4 h) for K-pop lists, 2,000 Japanese, 400 season (owner: more of them)
# 2026-12-24: the K-pop list got 10,000 views in a day (374 likes), the Japanese one 1,800


def scoped(plans, scope):
    """owner 2026-12-27: 'music' = the quiz channel (K-pop + Japanese songs), 'anime' = Zero Yen Otaku (openings, shows, seasons, characters)"""
    music = lambda i: 'kpop' in i or 'jpop' in i  # noqa: E731
    return {i: p for i, p in plans.items() if scope == 'all' or music(i) == (scope == 'music')}


def choose(plans, hist, seed):
    """weighted by what works on the reference channel; no plan again within 12 uploads, no kind twice in a row, topics in turn"""
    ups = [u for u in hist if u.get('format') == 'songlist']
    recent = [str(u.get('theme') or '') for u in ups]
    ok = {i: p for i, p in plans.items() if i not in (recent if p['kind'].startswith('season') else recent[-12:])} or plans      # a season list goes out once
    shown = {str(x).split(':', 1)[-1] for u in ups[-5:] for x in u.get('answers') or []}
    # the running season's list waits while its trailers were just shown as the coming season's
    news = [i for i, p in ok.items() if p['kind'] == 'season' and i not in recent and sum(s['key'] in shown for s in p['songs']) <= 3]
    if news:                                             # season lists are news: each once, as soon as the clips are there
        return news[0]
    ok = {i: p for i, p in ok.items() if p['kind'] != 'season'} or ok
    if any('jpop' in r for r in recent[-6:]) and any('kpop' in i for i in ok):       # owner 2026-12-29: just a few Japanese, one list a week at most
        ok = {i: p for i, p in ok.items() if 'jpop' not in i} or ok
    lk = recent[-1] if recent else ''
    used = {str(x).split(':', 1)[-1] for u in ups[-3:] for x in u.get('answers') or []}       # songs of the last three lists: other songs first
    fam = lambda i: 'kpop' if 'kpop' in i else 'jpop' if 'jpop' in i else 'anime'  # noqa: E731
    late = {next((q['kind'] for i, q in plans.items() if i == r), r.split('_')[0]) for r in recent[-4:-1]}       # owner 2026-12-27: mix it, not the same Short again
    w = {i: (0.4 if p['kind'] in late else 1) * WEIGHT[p['kind']] / sum(q['kind'] == p['kind'] for q in ok.values()) * (0.15 if lk and i.split('_')[0] == lk.split('_')[0] else 1)
         * (0.5 if lk and fam(i) == fam(lk) != 'kpop' else 1) * 0.6 ** sum(s['key'] in used for s in p['songs']) * (KPOP_BOOST if fam(i) == 'kpop' else 1) for i, p in ok.items()}
    return random.Random(seed).choices(list(w), weights=list(w.values()))[0]


def first_luma(path):
    r = subprocess.run(['ffmpeg', '-v', 'error', '-t', '1.0', '-i', path, '-vf', 'fps=5,scale=54:96,format=gray', '-f', 'rawvideo', '-'], capture_output=True).stdout
    a = np.frombuffer(r, np.uint8)
    return float(a[:len(a) // 5184 * 5184].reshape(-1, 5184).mean(1).min()) if len(a) >= 5184 else 0.0


def check_video(path, lens):
    """problems of the finished Short (empty = ok to publish)"""
    bad = []
    r = json.loads(run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration:stream=codec_type,width,height', '-of', 'json', path]).stdout)
    dur = float(r['format']['duration'])
    kinds = {x['codec_type']: x for x in r['streams']}
    if not 45 <= dur < 59.3 or abs(dur - sum(lens)) > 0.4:
        bad.append(f'duration {dur:.1f} s')
    if 'audio' not in kinds or (kinds.get('video', {}).get('width'), kinds.get('video', {}).get('height')) != (W, H):
        bad.append('streams')
    t = 0.0
    f = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-vf', 'fps=5,scale=108:192,format=gray', '-f', 'rawvideo', '-'], capture_output=True).stdout
    f = np.frombuffer(f, np.uint8).reshape(-1, 192, 108).astype(np.float32)
    for k, L in enumerate(lens):
        db = _rms_db(path, t + 0.3, L - 0.8)
        g = f[int((t + 0.4) * 5):int((t + L - 0.2) * 5)][:, 20:105]          # the picture above the cards
        if db < -28:
            bad.append(f'song {k + 1} silent ({db:.0f} dB)')
        if len(g) < 5 or float(np.abs(np.diff(g, axis=0)).mean()) < 0.8:
            bad.append(f'song {k + 1} frozen')
        t += L
    return bad


def fetch_clip(key, p):
    """a reviewed clip from our release, four tries"""
    import urllib.request
    for i in range(4):
        if os.path.exists(p):
            return
        try:
            urllib.request.urlretrieve(f'https://github.com/{REPO}/releases/download/{CLIPS}/{key}.mp4', p + '.part')
            os.replace(p + '.part', p)
        except OSError as e:
            log(f'{key}: {e}')
            time.sleep(8 * (i + 1))


def cmd_render(a):
    import song_formats as SF
    hist = _load(a.history, {'uploads': []}).get('uploads', []) if a.history else []
    last = {}
    for i, u in enumerate(hist):
        if u.get('format') == 'songlist':
            for x in u.get('answers') or []:
                last[x.split(':', 1)[-1]] = f'{i:06d}'
    songs = SF.pool()
    sea = [s for s in songs if s['type'] == 'season' and (s['year'], s['season']) in SF.seasons()]
    songs = [s for s in songs if s['type'] != 'season']
    if sea:
        try:
            songs += SF.refresh_dates(sea)
        except Exception as e:  # noqa: BLE001
            log('AniList does not answer, no season list today:', e)
    plans = scoped(SF.plans(songs, a.seed, last), a.scope if a.plan == 'auto' else 'all')
    if a.chars:                                          # Zero Yen Otaku: characters out of the edit pool
        sys.path.insert(0, os.path.join(ROOT, 'core', 'edit'))
        import anime_list as AL
        plans.update(AL.plans(a.seed, last))
    if not plans:
        raise SystemExit('the pool cannot make any format yet')
    pid = choose(plans, hist, a.seed) if a.plan == 'auto' else a.plan
    plan = plans[pid]
    os.makedirs(a.out, exist_ok=True)
    tmp = os.path.join(a.out, 'clips')
    os.makedirs(tmp, exist_ok=True)
    segs = [dict(s) for s in plan['songs']]
    for s in segs:
        p = os.path.join(tmp, s['key'] + '.mp4')
        if s.get('item'):
            AL.cut(s, p)
        fetch_clip(s['key'], p)
        s['v'] = s['a'] = p
    if plan.get('hook'):      # no counting order: never open on a dark picture, but only one of the biggest four may take the first place
        top = [0, 1, 2, len(segs) - 1]
        lum = {i: first_luma(segs[i]['v']) for i in top}
        b = max(top, key=lambda i: lum[i])
        if lum[0] < 60 and lum[b] > lum[0] + 15:
            segs[0], segs[b] = segs[b], segs[0]
    while sum(s['len'] for s in segs) > MAX_TOTAL:       # whole bars make some songs longer: the longest one loses a bar
        s = max(segs, key=lambda q: q['len'])
        s['len'] -= s['bar'] if 0.8 <= s.get('bar', 0) <= 3 else s['len'] * 0.2
    out = os.path.join(a.out, f'songlist-{pid}-{a.seed}.mp4')
    total = compose(segs, plan, out, a.wm)
    bad = check_video(out, [int(round(s['len'] * FPS)) / FPS for s in segs])
    for f in os.listdir(tmp):
        os.remove(os.path.join(tmp, f))
    if bad:
        os.remove(out)
        raise SystemExit('check failed: ' + '; '.join(bad))
    print(json.dumps({'ok': True, 'path': out, 'plan': pid, 'kind': plan['kind'], 'title': plan['title'], 'question': QUESTION[plan['q']][0],
                      'duration': round(total, 2), 'songs': [{k: s[k] for k in ('key', 'title', 'artist', 'show', 'year', 'len', 'item', 'source', 'editor', 'used', 'shape') if s.get(k) is not None} | ({'when': SF.date_text(s['date'])} if s.get('date') else {}) for s in segs]}, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest='cmd', required=True)
    p = sp.add_parser('mine')
    p.add_argument('--out', required=True)
    p.add_argument('--state', default='')
    p.add_argument('--budget-min', type=float, default=120)
    p.add_argument('--max', type=int, default=180)       # ~9.5 MB a clip: one release file must stay under 2 GB
    p.add_argument('--only')
    p = sp.add_parser('stage')
    p.add_argument('--out', required=True)
    p.add_argument('--state', required=True)
    p.add_argument('--auto', action='store_true', help='clips two picture models call clean go live at once (song_judge.py)')
    p.add_argument('--auto-min', type=float, default=60)
    sp.add_parser('pull').add_argument('--tars', default='')
    p = sp.add_parser('import')
    p.add_argument('--reject')
    p.add_argument('--short', default='', help='song keys whose long part is no good (the clip itself is)')
    p = sp.add_parser('render')
    p.add_argument('--plan', default='auto')
    p.add_argument('--scope', default='all', choices=('all', 'music', 'anime'))
    p.add_argument('--chars', action='store_true', help='also the character lists (core/edit/anime_list.py; needs the ranking pool)')
    p.add_argument('--wm', default='@asianpopquiz')
    p.add_argument('--out', required=True)
    p.add_argument('--history')
    p.add_argument('--seed', type=int, default=1)
    a = ap.parse_args()
    {'mine': cmd_mine, 'stage': cmd_stage, 'pull': cmd_pull, 'import': cmd_import, 'render': cmd_render}[a.cmd](a)


if __name__ == '__main__':
    main()
