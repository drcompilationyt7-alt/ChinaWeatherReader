"""WHAT SONG IS THIS? - the guess quiz made from the reviewed song-list clips (owner 2026-12-27: "what about the quiz like what song is this,
or guess the vtuber ... don't do just all ranking"). The old song quiz needed a YouTube download at render time, which GitHub cannot do;
the song-list clips (~8 s of the best-known part, whole bars, picture reviewed) are already on our release.

A round: about 5 s of the song over a hidden (strongly blurred) picture with a countdown, then the song simply PLAYS ON (owner 2026-12-28:
"continue from the song when you reveal, not go back to the start") and, on a bar, the clear music video / opening and its name appear.
Clips with a long part ('full', ~16 s) give ~5 s + ~10 s; the older ~8 s clips about 4 s + 4 s until the miner has cut them again. Three rounds (owner 2026-12-06: always 3), the easiest first.

  python core/quiz/song_guess.py --kind auto|kpop|opening|jpop --out DIR [--history FILE] [--seed N] [--clips DIR]     one JSON line
"""
import argparse
import json
import os
import random
import subprocess
import sys

import cv2
import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import song_formats as SF  # noqa: E402
import song_list as SL  # noqa: E402

W, H, FPS = SL.W, SL.H, SL.FPS
ROUNDS, GUESS_S, REVEAL_S = 3, 5.0, 10.0      # both numbers are the owner's (2026-11-13)
# w = the auto draw of the quiz channel (owner 2026-12-29: K-pop first, a few Japanese); the anime openings go out on Zero Yen Otaku
KIND = {'kpop': dict(w=5, ask=('WHAT K-POP', 'SONG IS THIS?'), what='K-pop song', tag='#kpop', take=lambda s: s['type'] == 'kpop'),
        'opening': dict(w=0, ask=('WHAT ANIME', 'IS THIS FROM?'), what='anime opening', tag='#anime', take=lambda s: s['type'] == 'anime' and s['kind'] == 'op'),
        'jpop': dict(w=1, ask=('WHAT JAPANESE', 'SONG IS THIS?'), what='Japanese song', tag='#jpop', take=lambda s: s['type'] == 'jpop')}


def pick(kind, songs, uploads, rng):
    """three famous songs by different artists / shows, the ones heard longest ago first; the most viewed one opens"""
    last = {}
    for i, u in enumerate(uploads):
        for x in u.get('answers') or []:
            if str(x).startswith('song:'):
                last[str(x).split(':', 1)[1]] = i
    L = [s for s in songs if KIND[kind]['take'](s) and s['fame'] == 1]
    rng.shuffle(L)
    n = len(uploads)
    rest = lambda s: 0 if s['key'] not in last else 1 + max(0, 20 - (n - last[s['key']]))  # noqa: E731  (never used, then older than 20 posts, then the oldest)
    L.sort(key=lambda s: rest(s) + (0 if s.get('full') else 10))       # a long clip that rested 11 posts goes before a new short one
    out = SF._distinct(L, ROUNDS, ('artist', 'show'))
    return sorted(out, key=lambda s: -(s.get('views') or 0)) if len(out) == ROUNDS else None


def split(s):
    """(seconds to guess, seconds of reveal): one uncut run of the song, the reveal on a bar"""
    b, total = float(s.get('bar') or 0), float(s.get('full') or s['len'])
    step = b if 0.8 <= b <= 3.3 else 0.5
    want = GUESS_S if total >= 12 else total / 2                    # a short clip is shared evenly: the answer needs its time too
    g = max(1, int(want / step + 0.501)) * step      # a tie goes to the longer one (2 s bars: 6 s, not 4)
    if not (4.0 <= g <= 6.0 if total >= 12 else 3.2 <= g <= total - 3.2):
        g = want
    r = total - g
    if r > REVEAL_S + 1:
        r = max(1, round(REVEAL_S / step)) * step
    return g, min(r, total - g)


def card(lines):
    im = Image.new('RGBA', (W, H))
    d = ImageDraw.Draw(im)
    for y, t, size, fill in lines:
        SL._line(d, y, t, size, fill, stroke=11 if size > 120 else 9 if size > 60 else 7)
    return SL.prep(im)


def hidden(fr):
    """the picture gives nothing away: only its colours stay (on a violet base: a dark clip never opens on black)"""
    s = cv2.GaussianBlur(cv2.resize(fr, (18, 32), interpolation=cv2.INTER_AREA), (0, 0), 1.3)
    return (cv2.resize(s, (W, H), interpolation=cv2.INTER_CUBIC).astype(np.float32) * 0.6 + np.float32([62, 30, 48])).clip(0, 255).astype(np.uint8)


def compose(segs, kind, out, wm):
    ask = KIND[kind]['ask']
    q = card([(560, ask[0], 118, SL.WHITE), (690, ask[1], 118, SL.ACCENT)])
    nums = {k: card([(960, str(k), 260, SL.WHITE)]) for k in range(1, 8)}
    names = []
    for k, s in enumerate(segs):
        a, b = (s['show'], f"{s['title']} · {s['artist']}") if kind == 'opening' else (s['title'], s['artist'])
        names.append(card([(1080, f'{k + 1} / {len(segs)}', 64, SL.ACCENT), (1175, a, 104, SL.WHITE), (1300, b, 56, (255, 214, 226))]))
    end = card([(760, 'HOW MANY DID', 112, SL.WHITE), (885, 'YOU GET?', 112, SL.ACCENT)])
    im = Image.new('RGBA', (W, H))
    ImageDraw.Draw(im).text((W / 2, 1480), wm, font=SL._font(34), fill=(255, 255, 255, 120), anchor='mm', stroke_width=2, stroke_fill=(0, 0, 0, 80))
    wmk = SL.prep(im)
    grad = (0.42 * np.exp(-((np.arange(H) - 1200) / 200.0) ** 2)).astype(np.float32)[:, None, None]
    tmp = out + '.v.mp4'
    enc = subprocess.Popen(['ffmpeg', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', f'{W}x{H}', '-r', str(FPS), '-i', '-',
                            '-c:v', 'libx264', '-preset', 'medium', '-crf', '18', '-pix_fmt', 'yuv420p', tmp], stdin=subprocess.PIPE)
    lens = []
    for k, s in enumerate(segs):
        ng, nr = int(round(s['g'] * FPS)), int(round(s['r'] * FPS))
        lens.append((ng / FPS, nr / FPS))
        it, last = SL.RF._frames(s['v'], W, H), None      # one run for both parts
        for part, n in (('guess', ng), ('answer', nr)):
            for i in range(n):
                fr = next(it, None)
                fr = last.copy() if fr is None else np.ascontiguousarray(fr).copy()
                last = fr.copy()
                t = i / FPS
                if part == 'guess':
                    fr = hidden(fr)
                    SL.blit(fr, q, scale=SL.pop(t + (0.12 if k == 0 else 0)))
                    left = n / FPS - t
                    c = max(1, min(7, int(np.ceil(left - 1e-6))))
                    cv2.ellipse(fr, (W // 2, 1105), (190, 190), -90, 0, 360, (70, 60, 66), 16, cv2.LINE_AA)
                    cv2.ellipse(fr, (W // 2, 1105), (190, 190), -90, 0, 360 * left / (n / FPS), SL.ACCENT[::-1], 16, cv2.LINE_AA)
                    SL.blit(fr, nums[c], scale=SL.pop(max(0.0, c - left)) if left < n / FPS - 0.3 else 1.0)
                else:
                    if t < 0.10:                         # a short flash on the beat
                        fr = cv2.addWeighted(fr, 1 - 0.7 * (1 - t / 0.10), np.full_like(fr, 255), 0.7 * (1 - t / 0.10), 0)
                    fr[:] = (fr * (1 - grad)).astype(np.uint8)
                    SL.blit(fr, names[k], scale=SL.pop(t))
                    if k == len(segs) - 1 and n / FPS - t < 2.4:
                        SL.blit(fr, end, scale=SL.pop(2.4 - (n / FPS - t)))
                x0, gap, bw = 90, 14, (W - 2 * 90 - 14 * (len(segs) - 1)) / len(segs)
                for j in range(len(segs)):
                    a = int(x0 + j * (bw + gap))
                    f = 1.0 if j < k else ((i + (ng if part == 'answer' else 0)) / (ng + nr) if j == k else 0)
                    cv2.rectangle(fr, (a, 150), (int(a + bw), 162), (70, 60, 66), -1)
                    if f > 0:
                        cv2.rectangle(fr, (a, 150), (int(a + bw * f), 162), SL.ACCENT[::-1], -1)
                SL.blit(fr, wmk)
                enc.stdin.write(fr.tobytes())
    enc.stdin.close()
    if enc.wait() != 0:
        raise RuntimeError('compose failed')
    inputs, parts, lab = [], [], ''
    for k, s in enumerate(segs):
        inputs += ['-i', s['v']]
        g, r = lens[k]
        fo = 0.5 if k == len(segs) - 1 else 0.06
        parts.append(f'[{k + 1}:a]apad,atrim=0:{g + r:.4f},afade=t=in:d=0.03,afade=t=out:st={g + r - fo:.4f}:d={fo}[a{k}]')
        lab += f'[a{k}]'
    SL.run(['ffmpeg', '-y', '-v', 'error', '-i', tmp] + inputs + ['-filter_complex', ';'.join(parts) + ';' + lab + f'concat=n={len(segs)}:v=0:a=1[a]',
           '-map', '0:v', '-map', '[a]', '-c:v', 'copy', '-c:a', 'aac', '-b:a', '224k', '-movflags', '+faststart', out])
    os.remove(tmp)
    return lens


def check(path, lens):
    """problems of the finished Short (empty = ok to publish)"""
    r = json.loads(SL.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration:stream=codec_type,width,height', '-of', 'json', path]).stdout)
    dur, kinds, bad, t = float(r['format']['duration']), {x['codec_type']: x for x in r['streams']}, [], 0.0
    if not 20 <= dur < 59 or abs(dur - sum(map(sum, lens))) > 0.4:
        bad.append(f'duration {dur:.1f} s')
    if 'audio' not in kinds or (kinds.get('video', {}).get('width'), kinds.get('video', {}).get('height')) != (W, H):
        bad.append('streams')
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-vf', 'fps=5,scale=108:192,format=gray', '-f', 'rawvideo', '-'], capture_output=True).stdout
    f = np.frombuffer(raw[:len(raw) // 20736 * 20736], np.uint8).reshape(-1, 192, 108).astype(np.float32)
    detail = lambda g: float(np.abs(np.diff(g[:, 20:52, 6:102], axis=2)).mean()) if len(g) else 0.0  # noqa: E731  (above the words)
    for k, (g, a) in enumerate(lens):
        for what, L in (('guess', g), ('answer', a)):
            db = SL._rms_db(path, t + 0.2, L - 0.5)
            if db < -28:
                bad.append(f'round {k + 1} {what} silent ({db:.0f} dB)')
            v = f[int((t + 0.4) * 5):int((t + L - 0.2) * 5)]
            if what == 'guess' and detail(v) > 2.0:
                bad.append(f'round {k + 1}: the picture is not hidden')
            if what == 'answer' and (len(v) < 5 or float(np.abs(np.diff(v[:, 20:105], axis=0)).mean()) < 0.8):
                bad.append(f'round {k + 1} frozen')
            t += L
    return bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--kind', default='auto')
    ap.add_argument('--out', required=True)
    ap.add_argument('--history')
    ap.add_argument('--seed', type=int, default=1)
    ap.add_argument('--clips', help='take the clips from this folder (a test)')
    ap.add_argument('--wm', default='@asianpopquiz')
    a = ap.parse_args()
    ups = (SL._load(a.history, {'uploads': []}).get('uploads') or []) if a.history else []
    rng, songs = random.Random(a.seed), SF.pool()
    if a.clips:
        songs = [s for s in songs if os.path.exists(os.path.join(a.clips, s['key'] + '.mp4'))]
    can = {k: p for k in KIND if (p := pick(k, songs, ups, rng))}
    kind = a.kind
    if kind == 'auto':
        prev = next((u.get('theme') for u in reversed(ups) if u.get('format') == 'song'), None)          # only K-pop twice in a row
        ks = [k for k in can if KIND[k]['w'] and (k != prev or k == 'kpop')]
        kind = rng.choices(ks, weights=[KIND[k]['w'] for k in ks])[0] if ks else None
    if kind not in can:
        raise SystemExit(f'not enough clips for a {a.kind} guess quiz')
    os.makedirs(a.out, exist_ok=True)
    segs = []
    for s in can[kind]:
        p = os.path.join(a.clips or a.out, s['key'] + '.mp4')
        if not os.path.exists(p):
            SL.fetch_clip(s['key'], p)
        g, r = split(s)
        segs.append({**s, 'v': p, 'g': g, 'r': r})
    out = os.path.join(a.out, f'songguess-{kind}-{a.seed}.mp4')
    lens = compose(segs, kind, out, a.wm)
    bad = check(out, lens)
    if not a.clips:
        for s in segs:
            os.remove(s['v'])
    if bad:
        os.remove(out)
        raise SystemExit('check failed: ' + '; '.join(bad))
    five = all(4.5 <= g <= 5.5 for g, _ in lens)         # a title never promises another time than the video gives
    print(json.dumps({'ok': True, 'path': out, 'kind': kind, 'what': KIND[kind]['what'], 'five': five, 'tag': KIND[kind]['tag'], 'duration': round(sum(map(sum, lens)), 2),
                      'songs': [{k: s.get(k) for k in ('key', 'title', 'artist', 'show', 'year')} for s in segs]}, ensure_ascii=False))


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    main()
