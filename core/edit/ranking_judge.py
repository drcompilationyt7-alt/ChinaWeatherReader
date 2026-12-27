"""The first look at a mined ranking edit without Claude (2026-12-27, owner: "make the nightly mining more efficient ... then you have to process it").
A vision model sees one frame per second (numbered) of the clip and says who is on screen, how good it looks to a casual viewer and
where the best part starts: what refs/ranking-best-parts.json holds by eye.

  python core/edit/ranking_judge.py calibrate --n 90 --out report.json     (needs the live pool; compares with the by-eye picks)
"""
import argparse
import base64
import json
import os
import subprocess
import sys

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'pools'))
import hit_vision as HV  # noqa: E402  (keys, pacing, quota handling)

PROMPT = """You choose parts of fan-made anime edits (AMVs) for a YouTube Short that ranks anime characters. The picture shows the edit "{title}" as numbered
frames, one per second; the yellow number is the second. The anime should be {anime}.
Answer JSON only:
{{"on_screen": [{{"name": "CHARACTER", "share": 0.0-1.0}}, ...],   who is really visible, by appearance (not by the title), biggest share first; the share of all frames
  that clearly show that character
 "anime_ok": true/false,          the pictures really are from that anime
 "best_start": second,            where the best {seg:.0f} s part starts: the named character clear and big from its first frame, bright, varied, exciting
 "second_start": second or null,  another good part that does not overlap the best one
 "bad": [[from, to], ...],        seconds with editor logos / credits / end cards, black or empty pictures, other people for more than 2 s
 "quality": 1-10,                 how good the best part looks to a casual fan: 9 stunning and clear, 7 good, 5 average, 3 dark / blurry / mostly text, 1 unusable
 "problems": [...]}}              from: "ai_art", "live_action", "game", "mostly_text", "too_dark", "blurry", "credits", "nudity", "wrong_anime", "still_pictures\""""
SEG = 10.5
HARD = {'ai_art', 'live_action', 'game', 'nudity', 'wrong_anime', 'still_pictures'}


def sheet(path, t0, t1, w=256, cols=6, most=36):
    """one frame a second with its number, as a jpeg; -> (bytes, seconds shown)"""
    ts = [t0 + k + 0.5 for k in range(int(min(most, max(1, t1 - t0))))]
    h = w * 9 // 16
    im = np.zeros(((len(ts) + cols - 1) // cols * h, cols * w, 3), np.uint8)
    r = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{t0 + 0.5:.2f}', '-t', f'{len(ts) - 0.4:.2f}', '-i', path, '-an', '-vf',
                        f'fps=1:round=down,scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2', '-f', 'rawvideo',
                        '-pix_fmt', 'bgr24', '-'], capture_output=True).stdout
    fr = np.frombuffer(r[:len(r) // (w * h * 3) * w * h * 3], np.uint8).reshape(-1, h, w, 3)
    for k, f in enumerate(fr[:len(ts)]):
        f = f.copy()
        cv2.rectangle(f, (0, 0), (44, 26), (0, 0, 0), -1)
        cv2.putText(f, str(int(ts[k])), (4, 21), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 255, 255), 2)
        im[k // cols * h:(k // cols + 1) * h, k % cols * w:(k % cols + 1) * w] = f
    return cv2.imencode('.jpg', im, [1, 86])[1].tobytes(), len(fr)


def judge(path, it, models=None):
    """-> the first model's answer (dict) or None"""
    jpg, n = sheet(path, float(it['clip_in']), float(it['clip_out']))
    if n < 6:
        return None
    parts = [{'text': PROMPT.format(title=it.get('source_title') or '', anime=it.get('anime') or 'any anime', seg=SEG)},
             {'inlineData': {'mimeType': 'image/jpeg', 'data': base64.b64encode(jpg).decode()}}]
    for m in models or HV.MODELS:
        v = HV.ask(m, parts)
        if isinstance(v, dict) and v.get('quality') is not None:
            return {**v, 'model': m}
    return None


def norm(n):
    return ''.join(c for c in str(n).upper() if c.isalnum() or c == ' ').strip()


def shows(v, name):
    """the share of the frames that show the character `name`"""
    w = [x for x in norm(name).split() if len(x) > 2] or [norm(name)]
    return max([float(p.get('share') or 0) for p in v.get('on_screen') or [] if isinstance(p, dict) and any(x in norm(p.get('name')).split() for x in w)] or [0.0])


def calibrate(a):
    import random
    from concurrent.futures import ThreadPoolExecutor

    import ranking_pool as RP
    best = RP.rj(os.path.join(HERE, 'refs', 'ranking-best-parts.json'), {})['clips']
    bad, sure = RP.family_picks('_not') or {}, set(RP.family_picks('_sure') or ())
    its = [x for x in RP.manifest(RP.live_dir())['items'] if best.get(x['id'], {}).get('by') == 'eye' and os.path.exists(os.path.join(RP.live_dir(), x['file']))]
    rnd = random.Random(7)
    ident = [x for x in its if x['id'] in bad or x['id'] in sure]
    rnd.shuffle(ident)
    rnd.shuffle(its)
    low = [x for x in its if best[x['id']]['q'] <= 4 or best[x['id']].get('no')]
    pick = list({x['id']: x for x in [y for y in ident if y['id'] in bad] + low[:a.n // 4] + ident[:a.n // 3] + its}.values())[:a.n]

    def one(x):
        try:
            return x, judge(os.path.join(RP.live_dir(), x['file']), x)
        except Exception as e:  # noqa: BLE001
            return x, {'error': str(e)[:200]}
    with ThreadPoolExecutor(4) as ex:
        res = list(ex.map(one, pick))
    rows = []
    for x, v in res:
        p = best[x['id']]
        ok = isinstance(v, dict) and 'quality' in v
        rows.append({'id': x['id'], 'name': x['entry_name'], 'title': x['source_title'], 'q_eye': p['q'], 'no': p.get('no'), 'b_eye': [p['b'], p.get('s')], 'avoid': p.get('avoid'),
                     'who': 'wrong' if x['id'] in bad else 'right' if x['id'] in sure else None, 'share': shows(v, x['entry_name']) if ok else None, 'v': v})
    json.dump(rows, open(a.out, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    g = [r for r in rows if r['share'] is not None]
    print(json.dumps({'asked': len(rows), 'answered': len(g), 'corr_quality': round(float(np.corrcoef([r['q_eye'] for r in g], [float(r['v']['quality']) for r in g])[0, 1]), 2) if len(g) > 5 else None}))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['calibrate'])
    ap.add_argument('--n', type=int, default=90)
    ap.add_argument('--out', default='report.json')
    calibrate(ap.parse_args())
