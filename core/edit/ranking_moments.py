"""
Which part of an edit is the good part (owner 2026-12-25: "choose good parts of the edits that are interesting, right now it is
random parts"). One measurement per STEP seconds over the whole clip:

    measure(clip) -> {'n', 'db', 'on', 'mot', 'cut', 'flash', 'sat', 'con', 'face', 'nface', 'blank'} (lists, one value per step)

CLI: python core/edit/ranking_moments.py dump --out DIR   (every clip of the live pool; + a thumbnail strip per clip)
"""
import argparse
import json
import os
import subprocess
import sys

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

STEP = 0.25
VFPS = 12
VW, VH = 320, 180


def _video(clip):
    p = subprocess.Popen(['ffmpeg', '-v', 'error', '-threads', '1', '-i', clip, '-an', '-vf', f'fps={VFPS},scale={VW}:{VH}', '-f', 'rawvideo', '-pix_fmt',
                          'bgr24', '-'], stdout=subprocess.PIPE)
    n = VW * VH * 3
    while True:
        b = p.stdout.read(n)
        if len(b) < n:
            break
        yield np.frombuffer(b, np.uint8).reshape(VH, VW, 3)
    p.stdout.close()
    p.wait()


def _audio(clip, sr=22050):
    r = subprocess.run(['ffmpeg', '-v', 'error', '-i', clip, '-vn', '-ac', '1', '-ar', str(sr), '-f', 'f32le', '-'], capture_output=True, timeout=120)
    return np.frombuffer(r.stdout, np.float32), sr


def measure(clip, faces=None, thumbs=None):
    """faces: a detector (reframe._face_det()), or None; thumbs: a list that gets one small frame per second"""
    k = int(round(VFPS * STEP))
    prev = None
    mot, cut, flash, sat, con, face, nface, blank = [[] for _ in range(8)]
    buf = {x: [] for x in ('mot', 'cut', 'lum')}
    for i, fr in enumerate(_video(clip)):
        g = cv2.resize(cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY), (96, 54), interpolation=cv2.INTER_AREA).astype(np.float32)
        d = 0.0 if prev is None else float(np.abs(g - prev).mean())
        buf['mot'].append(d)
        buf['cut'].append(d)
        buf['lum'].append(float(g.mean()))
        prev = g
        if i % k == 0:
            hsv = cv2.cvtColor(cv2.resize(fr, (96, 54)), cv2.COLOR_BGR2HSV)
            sat.append(float(hsv[..., 1].mean()) / 255)
            con.append(float(g.std()) / 64)
            blank.append(float(g.mean() < 10 or g.std() < 7))
            if faces is not None and len(sat) % 2 == 1:
                fs = [f for f in faces(np.ascontiguousarray(fr), conf=0.4)]
                a = sorted([f[2] * f[3] for f in fs], reverse=True)
                face.append(float(min(1.0, (a[0] if a else 0.0) / 0.12)))
                nface.append(float(sum(x > 0.35 * a[0] for x in a)) if a else 0.0)
            elif face:
                face.append(face[-1])
                nface.append(nface[-1])
            else:
                face.append(0.0)
                nface.append(0.0)
        if thumbs is not None and i % VFPS == 0:
            thumbs.append(cv2.resize(fr, (128, 72), interpolation=cv2.INTER_AREA))
    n = len(sat)
    m = np.array(buf['mot'])
    med = np.array([np.median(m[max(0, i - 6):i + 7]) for i in range(len(m))])
    is_cut = (m > 14) & (m > 3 * med + 4)
    lum = np.array(buf['lum'])
    fl = np.r_[0, np.abs(np.diff(lum))] > 45
    for j in range(n):
        s = slice(j * k, j * k + k)
        mot.append(float(np.mean(np.where(is_cut[s], med[s], m[s]))) if len(m[s]) else 0.0)
        cut.append(float(is_cut[s].sum()))
        flash.append(float(fl[s].sum()))
    y, sr = _audio(clip)
    h = int(sr * STEP)
    db, on = [], []
    if len(y) > sr:
        spec = []
        for j in range(0, len(y) - 1024, 512):
            spec.append(np.log1p(100 * np.abs(np.fft.rfft(y[j:j + 1024] * np.hanning(1024)))[:256]))
        spec = np.array(spec)
        fluxv = np.r_[0, np.maximum(0, np.diff(spec, axis=0)).mean(1)]
        lowv = spec[:, 1:7].mean(1)
        tt = np.arange(len(fluxv)) * 512 / sr
        low = []
        for j in range(n):
            seg = y[j * h:j * h + h]
            db.append(float(20 * np.log10(np.sqrt((seg ** 2).mean()) + 1e-4)) if len(seg) else -80.0)
            q = (tt >= j * STEP) & (tt < (j + 1) * STEP)
            on.append(float(fluxv[q].mean()) if q.any() else 0.0)
            low.append(float(lowv[q].mean()) if q.any() else 0.0)
    else:
        db, on, low = [-80.0] * n, [0.0] * n, [0.0] * n
    r = {'n': n, 'db': db, 'on': on, 'low': low, 'mot': mot, 'cut': cut, 'flash': flash, 'sat': sat, 'con': con, 'face': face, 'nface': nface, 'blank': blank}
    return {a: ([round(v, 3) for v in b] if isinstance(b, list) else b) for a, b in r.items()}


def _one(a):
    clip, iid, out = a
    try:
        cv2.setNumThreads(1)
        import reframe as RFR
        if not hasattr(_one, 'det'):
            _one.det = RFR._face_det()
        th = []
        f = measure(clip, _one.det, th)
        cv2.imwrite(os.path.join(out, 'strips', iid + '.jpg'), np.vstack([np.hstack((th[i:i + 15] + [np.zeros_like(th[0])] * 15)[:15]) for i in range(0, min(len(th), 45), 15)]),
                    [cv2.IMWRITE_JPEG_QUALITY, 62])
        return iid, f
    except Exception as e:  # noqa: BLE001
        return iid, {'error': f'{type(e).__name__}: {e}'}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['dump'])
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    import multiprocessing as mp
    import ranking_pool as RP
    ld = RP.live_dir()
    os.makedirs(os.path.join(a.out, 'strips'), exist_ok=True)
    jobs = [(os.path.join(ld, x['file']), x['id'], a.out) for x in RP.manifest(ld)['items'] if x.get('status') == 'reviewed' and os.path.exists(os.path.join(ld, x['file']))]
    res = {}
    with mp.get_context('spawn').Pool(min(4, os.cpu_count() or 2)) as p:
        for i, (iid, f) in enumerate(p.imap_unordered(_one, jobs)):
            res[iid] = f
            if i % 40 == 0:
                print(i, len(jobs), iid, f.get('error') or f['n'], flush=True)
    json.dump(res, open(os.path.join(a.out, 'moments.json'), 'w'), separators=(',', ':'))
    print('done', len(res), 'errors', sum('error' in f for f in res.values()))


if __name__ == '__main__':
    main()
