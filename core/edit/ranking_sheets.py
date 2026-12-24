#!/usr/bin/env python3
"""Contact sheets of the ranking clips one topic family may use, for the review by eye (2026-12-24: a "cutest couples" list showed a
Jinwoo action edit without Cha Hae-In). Runs on GitHub (ranking-sheets.yml): the pool is ~2 GB, the sheets are a few MB.

    python core/edit/ranking_sheets.py --family romance --out sheets     -> sheets/NN.jpg + sheets/clips.json (id, entries, light, colour)
"""
import argparse
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ranking_pool as RP      # noqa: E402
import ranking_topics as RT    # noqa: E402

COLS, FW, FH, ROWS = 16, 144, 81, 12


def row(it, names, ld):
    ci, co = float(it['clip_in']), float(it['clip_out'])
    r = subprocess.run(['ffmpeg', '-v', 'error', '-threads', '1', '-ss', f'{ci:.2f}', '-t', f'{co - ci:.2f}', '-i', os.path.join(ld, it['file']), '-an', '-vf',
                        f'fps={COLS / max(1, co - ci):.4f},scale={FW}:{FH}:force_original_aspect_ratio=decrease,pad={FW}:{FH}:(ow-iw)/2:(oh-ih)/2',
                        '-pix_fmt', 'bgr24', '-f', 'rawvideo', '-'], capture_output=True)
    a = np.frombuffer(r.stdout, np.uint8)
    a = a[:len(a) // (FW * FH * 3) * (FW * FH * 3)].reshape(-1, FH, FW, 3)[:COLS]
    img = np.zeros((FH + 18, FW * COLS, 3), np.uint8)
    light = colour = 0.0
    if len(a):
        img[18:, :FW * len(a)] = np.hstack(list(a))
        hsv = cv2.cvtColor(np.ascontiguousarray(a.reshape(-1, FW, 3)), cv2.COLOR_BGR2HSV)
        light, colour = float(hsv[..., 2].mean()), float(hsv[..., 1].mean())
    cv2.putText(img, f"{it['id']}  {co - ci:.0f}s  light {light:.0f}  {' / '.join(sorted(names))}  {it.get('editor_handle') or ''}", (4, 13), 0, 0.42, (255, 255, 255), 1)
    return img, dict(id=it['id'], names=sorted(names), light=round(light), colour=round(colour), len=round(co - ci, 1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--family', default='romance')
    ap.add_argument('--out', default='sheets')
    a = ap.parse_args()
    ld, sm = RP.live_dir(), RP.shows()
    items = {i['id']: i for i in RP.manifest(ld)['items']}
    want = {}
    for T in RT.load().values():
        if T.get('family') != a.family:
            continue
        for e in T['entries']:
            for c in RP.entry_clips(T, e, list(items.values()), {}, None, sm):
                want.setdefault(c['id'], set()).add(e['name'])
    todo = [(items[i], n) for i, n in sorted(want.items(), key=lambda x: sorted(x[1])) if os.path.exists(os.path.join(ld, items[i]['file']))]
    os.makedirs(a.out, exist_ok=True)
    with ThreadPoolExecutor(4) as ex:
        rows = list(ex.map(lambda x: row(x[0], x[1], ld), todo))
    for k in range(0, len(rows), ROWS):
        cv2.imwrite(os.path.join(a.out, f'{k // ROWS:02d}.jpg'), np.vstack([r[0] for r in rows[k:k + ROWS]]), [cv2.IMWRITE_JPEG_QUALITY, 82])
    json.dump([r[1] for r in rows], open(os.path.join(a.out, 'clips.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print(len(rows), 'clips,', len(want) - len(rows), 'without a file')


if __name__ == '__main__':
    main()
