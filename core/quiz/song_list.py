#!/usr/bin/env python3
"""
Song-list Shorts for the quiz channel (owner 2026-12-19: "start making these type of shorts"): 8 famous songs, ~7 s of each chorus
with its official video filling the 9:16 frame, the song's number, title and artist, a progress bar, and the question
"how many do you know?". Study of the reference channel (45 Shorts): always 56 s, 8 songs, no voice, the title is a dare
("Japanese songs EVERYONE knows" 2.4M / 674K / 347K, "Anime songs NOBODY skips" 534K, openings of one show 163K); rankings by
stream counts and by year do far worse (10-100K). Our own look (channel font, colours, score question), never a copy of its clips.

  python core/quiz/song_list.py --list jpop_known --out output/quiz/list [--songs "Title;Title;..."] [--seed N]

Songs: core/quiz/assets/songs.json (match rules keep covers out: media.fetch_song). Every song starts on a beat at the most replayed
moment and lasts whole bars; < 59 s in total (a claimed Short over 1 min is blocked worldwide).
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
SEG, N_SONGS, MAX_TOTAL = 7.0, 8, 58.0
FONT = os.path.join(HERE, 'assets', 'fonts', 'LilitaOne-Regular.ttf')
ACCENT, WHITE, INK = (255, 92, 138), (255, 255, 255), (18, 14, 26)
LISTS = {
    'jpop_known': dict(head=['JAPANESE SONGS', 'EVERYONE', 'KNOWS'], title='Japanese songs EVERYONE knows 🔥 #jpop', types=('jpop', 'anime')),
    'kpop_known': dict(head=['K-POP SONGS', 'EVERYONE', 'KNOWS'], title='K-pop songs EVERYONE knows 🔥 #kpop', types=('kpop',)),
    'anime_skip': dict(head=['ANIME SONGS', 'NOBODY', 'SKIPS'], title='Anime songs NOBODY skips 🔥 #anime', types=('anime',)),
    'kpop_skip': dict(head=['K-POP SONGS', 'NOBODY', 'SKIPS'], title='K-pop songs NOBODY skips 🔥 #kpop', types=('kpop',)),
}


def log(*a):
    print('[song_list]', *a, file=sys.stderr, flush=True)


def run(cmd, **k):
    r = subprocess.run(cmd, capture_output=True, **k)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or b'')[-400:])
    return r


def pick(lst, names, seed):
    songs = [s for s in json.load(open(os.path.join(HERE, 'assets', 'songs.json'), encoding='utf-8'))['songs'] if not s.get('season_only')]
    if names:
        by = {s['title'].lower(): s for s in songs}
        out = []
        for n in names.split(';'):
            n, _, at = n.strip().partition('@')          # "APT.@6.9": start there, not at the most replayed moment
            if n:
                out.append({**by[n.strip().lower()], **({'at': float(at)} if at else {})})
        return out
    rng = random.Random(seed)
    pool = [s for s in songs if s['type'] in lst['types'] and s.get('clip', True)]
    rng.shuffle(pool)
    pool.sort(key=lambda s: s.get('difficulty', 2))      # the biggest songs first; spares at the end
    out, artists = [], set()
    for s in pool:
        if s['artist'] not in artists:
            out.append(s)
            artists.add(s['artist'])
    return out


def bars(a, start):
    """(start on a beat, length of whole bars near SEG) from the song's own beat grid."""
    import librosa
    sr = media.SR
    t0 = max(0.0, start - 6)
    y = librosa.resample(a[int(t0 * sr):int((start + SEG + 8) * sr)], orig_sr=sr, target_sr=22050)
    tempo, b = librosa.beat.beat_track(y=y, sr=22050, units='time')
    b = np.asarray(b) + t0
    if len(b) < 10:
        return start, SEG
    P = float(np.median(np.diff(b)))
    i = int(np.argmin(np.abs(b - start)))
    n = max(1, int(round(SEG / (4 * P)))) * 4
    L = n * P
    if not 5.8 <= L <= 7.9:
        n = int(round(SEG / P))
        L = n * P
    return max(0.0, float(b[i]) - 0.03), L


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


def fetch(song, work, k, det, haar):
    out, info = media.fetch_song(song, seconds=SEG + 1.0, video=False)
    if out is None:
        raise RuntimeError(str(info))
    vt = media._fold(info.get('videoTitle'))
    if any(f' {x} ' in vt for x in ('lyric', 'lyrics', 'audio', 'visualizer', 'sub', 'subs', 'romaji')):
        raise RuntimeError('only a lyric / audio upload: ' + str(info.get('videoTitle')))
    vid = info['video']
    ap = media._cache_path(f'songaudio:{vid}', '.m4a')
    start, L = bars(media._decode(ap), song.get('at', info['start']))
    full = os.path.join(work, f'{vid}.mp4')
    if not os.path.exists(full):
        r = media._yt(['-f', 'bv*[height<=1080][vcodec^=avc1]/bv*[height<=1080]', '-N', '4', '-o', full, '--force-overwrites',
                       '--merge-output-format', 'mp4', f'https://www.youtube.com/watch?v={vid}'], timeout=400)
        if r.returncode != 0 or not os.path.exists(full):    # 403 / bot check on one player: ask another one
            time.sleep(8)
            r = media._yt(['-f', 'bv*[height<=1080]', '--extractor-args', 'youtube:player_client=web_safari,android_vr', '-o', full,
                           '--force-overwrites', '--merge-output-format', 'mp4', f'https://www.youtube.com/watch?v={vid}'], timeout=400)
        if r.returncode != 0 or not os.path.exists(full):
            raise RuntimeError('video download failed')
    raw = os.path.join(work, f'{k}_raw.mp4')
    w, h = media.probe_size(full)
    run(['ffmpeg', '-y', '-v', 'error', '-ss', f'{start:.3f}', '-i', full, '-t', f'{L:.3f}', '-an', '-r', str(FPS), '-c:v', 'libx264',
         '-preset', 'veryfast', '-crf', '12', '-pix_fmt', 'yuv420p', raw])
    box = media.pillarbox(raw, w, h)
    if box:                                              # black bars around the picture: cut them off
        tmp = raw + '.c.mp4'
        run(['ffmpeg', '-y', '-v', 'error', '-i', raw, '-vf', f'crop={box[0] // 2 * 2}:{box[1] // 2 * 2}:{box[2]}:{box[3]}', '-c:v', 'libx264',
             '-preset', 'veryfast', '-crf', '12', '-pix_fmt', 'yuv420p', tmp])
        os.replace(tmp, raw)
    v = os.path.join(work, f'{k}_v.mp4')
    shots = vertical(raw, v, L, det, haar)
    wav = os.path.join(work, f'{k}.wav')
    run(['ffmpeg', '-y', '-v', 'error', '-ss', f'{start:.3f}', '-i', ap, '-t', f'{L:.3f}', '-af', 'loudnorm=I=-14:TP=-1.5:LRA=11',
         '-ac', '2', '-ar', '48000', wav])
    log(f"{song['title']} - {song['artist']}: {info.get('videoTitle')} @ {start:.2f} s, {L:.2f} s, {shots} shots, {w}x{h}")
    return {'song': song['title'], 'artist': song['artist'], 'video': vid, 'videoTitle': info.get('videoTitle'), 'start': round(start, 2),
            'len': round(L, 3), 'v': v, 'a': wav}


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


def card_head(lst):
    im = Image.new('RGBA', (W, H))
    d = ImageDraw.Draw(im)
    _line(d, 730, lst['head'][0], 104, WHITE)
    _line(d, 845, lst['head'][1], 150, ACCENT, stroke=11)
    _line(d, 1005, lst['head'][2], 104, WHITE)
    _line(d, 1150, f'how many of these {N_SONGS} do you know?', 54, WHITE, stroke=7)
    return im


def card_song(k, s):
    im = Image.new('RGBA', (W, H))
    d = ImageDraw.Draw(im)
    _line(d, 1080, f'#{k + 1}', 92, ACCENT)
    _line(d, 1185, s['song'], 92, WHITE)
    _line(d, 1298, s['artist'], 54, (255, 214, 226), stroke=7)
    return im


def card_end():
    im = Image.new('RGBA', (W, H))
    d = ImageDraw.Draw(im)
    _line(d, 760, 'HOW MANY', 120, WHITE)
    _line(d, 890, f'OUT OF {N_SONGS}?', 120, ACCENT)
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
    heads, end = prep(card_head(lst)), prep(card_end())
    cards = [prep(card_song(k, s)) for k, s in enumerate(segs)]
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
            if k == 0 and t < HEAD:
                blit(fr, heads, alpha=min(1.0, (HEAD - t) / 0.2), scale=pop(t + 0.12))
            else:
                fr[:] = (fr * (1 - grad)).astype(np.uint8)
                blit(fr, cards[k], scale=pop(t - (HEAD if k == 0 else 0)))
            left = counts[k] / FPS - t
            if k == len(segs) - 1 and left < 2.6:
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--list', required=True, choices=list(LISTS))
    ap.add_argument('--songs', help='exact titles of songs.json, in order, ";" between them; "Title@62.5" sets the start')
    ap.add_argument('--out', required=True)
    ap.add_argument('--seed', type=int, default=1)
    a = ap.parse_args()
    lst = LISTS[a.list]
    work = os.path.join(a.out, 'work-' + a.list)
    os.makedirs(work, exist_ok=True)
    det, haar = RF._face_det(), _haar()
    segs = []
    for s in pick(lst, a.songs, a.seed):
        if len(segs) >= N_SONGS:
            break
        try:
            segs.append(fetch_retry(s, work, len(segs), det, haar))
        except Exception as e:  # noqa: BLE001
            log(f"skipped {s['title']} - {s['artist']}: {str(e)[:200]}")
    if len(segs) < N_SONGS:
        raise SystemExit(f'only {len(segs)} of {N_SONGS} songs: no video')       # never a short list
    while sum(s['len'] for s in segs) > MAX_TOTAL:       # whole bars make some songs longer: the longest one loses a bar
        s = max(segs, key=lambda q: q['len'])
        s['len'] *= 0.75
    out = os.path.join(a.out, a.list + '.mp4')
    total = compose(segs, lst, out)
    with open(os.path.join(a.out, a.list + '.json'), 'w', encoding='utf-8') as f:
        json.dump({'list': a.list, 'title': lst['title'], 'duration': round(total, 2), 'songs': [{k: v for k, v in s.items() if k not in ('v', 'a')} for s in segs]},
                  f, ensure_ascii=False, indent=1)
    log(f'done {out}: {total:.1f} s')


if __name__ == '__main__':
    main()
