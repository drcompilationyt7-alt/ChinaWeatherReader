"""The review of staged ranking edits on GitHub (2026-12-29: ~2 GB a night stays off the owner's PC). Claude looks at the small sheets of
the night (artifact ranking-review-sheets) and writes a decision file; this script applies it (ranking-review.yml).

  python core/edit/ranking_review.py parts  --file core/edit/refs/reviews/X.json --out strips    the chosen ~10 s part of each clip as pictures
  python core/edit/ranking_review.py import --file core/edit/refs/reviews/X.json                 good ones -> live pool + their best part

Decision file: {"good": {id: {"names": [entry names it stands for], "f": sheet picture (0-19) the best part starts on, "s": second or null,
"q": 1-10, "b": seconds (instead of f)}}, "reject": [ids]}. Anything else stays staged.
"""
import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ranking_pool as RP  # noqa: E402
from ranking_judge import SEG, add_parts  # noqa: E402

TW, TH = 96, 54


def times(clip, sheet):
    """the second of each of the 20 sheet pictures: found again in the clip (the sheet takes random frames, in order)"""
    im = cv2.imread(sheet)
    h, w = (im.shape[0] - 44) // 4, im.shape[1] // 5
    tiles = [cv2.resize(im[44 + k // 5 * h:44 + (k // 5 + 1) * h, k % 5 * w:(k % 5 + 1) * w], (TW, TH), interpolation=cv2.INTER_AREA).astype(np.float32) for k in range(20)]
    cap, fr = cv2.VideoCapture(clip), []
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    while True:
        ok, f = cap.read()
        if not ok:
            break
        fr.append(cv2.resize(f, (TW, TH), interpolation=cv2.INTER_AREA))
    cap.release()
    F = np.stack(fr).astype(np.float32)
    D = np.stack([np.abs(F - t).mean((1, 2, 3)) for t in tiles])            # 20 x frames
    n = D.shape[1]
    cost, back = D[0].copy(), []                                            # the best increasing path through all 20
    for k in range(1, 20):
        best, arg = np.minimum.accumulate(cost), np.zeros(n, int)
        m = 0
        for i in range(n):
            if cost[i] < cost[m]:
                m = i
            arg[i] = m
        prev = np.concatenate([[1e9], best[:-1]])
        back.append(np.concatenate([[0], arg[:-1]]))
        cost = prev + D[k]
    i = int(np.argmin(cost))
    out, err = [i], float(cost[i]) / 20
    for b in reversed(back):
        i = int(b[i])
        out.append(i)
    return [x / fps for x in reversed(out)], err


def parts(dec, sd, items):
    """-> {id: entry for ranking-best-parts.json}"""
    def one(k):
        g, it = dec['good'][k], items[k]
        ci, co = float(it['clip_in']), float(it['clip_out'])
        ts, err = times(os.path.join(sd, it['file']), os.path.join(sd, it['sheet'])) if g.get('b') is None else (None, 0)
        at = lambda v, f: None if v is None and f is None else round(max(ci, min(float(v) if v is not None else ts[f] - 0.15, co - SEG)), 2)
        b, s = at(g.get('b'), g.get('f')), at(g.get('sb'), g.get('s'))
        e = {'b': b, 's': s if s is not None and abs(s - b) > 3 else None, 'q': g['q'], 'by': 'eye'}
        if g.get('avoid'):
            e['avoid'] = g['avoid']
        return k, e, err, co - ci
    with ThreadPoolExecutor(4) as ex:
        return list(ex.map(one, dec['good']))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['parts', 'import'])
    ap.add_argument('--file', required=True)
    ap.add_argument('--out', default='strips')
    a = ap.parse_args()
    dec, sd = json.load(open(a.file, encoding='utf-8')), RP.staged_dir()
    man = RP.manifest(sd)
    items = {x['id']: x for x in man['items'] if x['status'] == 'staged'}
    names = {}
    for key, (e, _) in RP.all_entries().items():
        names.setdefault(e['name'], []).append(key)
    gone = [k for k in dec['good'] if k not in items]
    if gone:
        print('not staged any more:', gone)
        dec['good'] = {k: v for k, v in dec['good'].items() if k in items}
    bad = {n for g in dec['good'].values() for n in g['names'] if n not in names}
    if bad:
        raise SystemExit(f'unknown entry names: {sorted(bad)}')
    P = parts(dec, sd, items)
    if a.cmd == 'parts':
        os.makedirs(a.out, exist_ok=True)
        rows = []
        for n, (k, e, err, length) in enumerate(P):
            cap, tl = cv2.VideoCapture(os.path.join(sd, items[k]['file'])), []
            for j in range(10):
                cap.set(cv2.CAP_PROP_POS_MSEC, (e['b'] + 0.1 + j * (SEG - 0.4) / 9) * 1000)
                ok, f = cap.read()
                tl.append(cv2.resize(f, (160, 90)) if ok else np.zeros((90, 160, 3), np.uint8))
            cap.release()
            bar = np.zeros((20, 1600, 3), np.uint8)
            cv2.putText(bar, f"{n} {k} {' / '.join(dec['good'][k]['names'])} b {e['b']} s {e['s']} q {e['q']} of {length:.0f}s match {err:.1f}", (4, 15), 0, .45, (0, 255, 255), 1)
            rows.append(np.vstack([bar, np.hstack(tl)]))
        for i in range(0, len(rows), 12):
            cv2.imwrite(os.path.join(a.out, f'{i // 12:02d}.jpg'), np.vstack(rows[i:i + 12]), [cv2.IMWRITE_JPEG_QUALITY, 85])
        json.dump({k: e for k, e, *_ in P}, open(os.path.join(a.out, 'parts.json'), 'w'), indent=1)
        print(len(rows), 'parts')
        return
    for k, g in dec['good'].items():                      # the names by eye: right show and character, whatever the miner filed it under
        it = items[k]
        keys = [x for n in g['names'] for x in names[n]]
        RP._set_tags(it, keys, None, keys[0])
        it['pick_names'] = g['names']
    RP.save_manifest(sd, man)
    n = RP.import_items(set(dec['good']), set(dec.get('reject') or ()), by='claude')
    live = {x['id'] for x in RP.manifest(RP.live_dir())['items']}
    add_parts({k: e for k, e, *_ in P if k in live})
    print(n, 'edits go live,', len(dec.get('reject') or ()), 'rejected; kept back by the end-card check:', [k for k in dec['good'] if k not in live])


if __name__ == '__main__':
    main()
