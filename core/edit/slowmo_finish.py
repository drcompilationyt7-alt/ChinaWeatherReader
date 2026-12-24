#!/usr/bin/env python3
"""The posted cut of a slow-mo short (2026-12-24), made from the judged render's clean master (short_raw.mp4):

  1. it starts on the first picture. Every slow-mo short so far opened on ~5 s of words on black: only 13-41 % of the viewers stayed.
  2. it is upright: the 16:9 picture (cropped to 4:3) over its own blur, not turned 90 degrees ("rotate your phone"). The sound
     edits' A/B said the same: upright 35-36 % stay, turned 22-28 %.

    python core/edit/slowmo_finish.py --raw short_raw.mp4 --out short.mp4 [--turned 0|1]     -> one JSON line {ok, cut, duration}

The judge has checked the full render before; picture, cuts and sound stay in sync because both are cut at the same moment.
"""
import argparse
import json
import os
import subprocess
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
W, H, PANEL_H = 1080, 1920, 810
MIN_LEFT_S, MAX_CUT_S = 15.0, 9.0


def probe(path):
    r = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height,avg_frame_rate:format=duration',
                        '-of', 'json', path], capture_output=True, text=True, check=True)
    j = json.loads(r.stdout)
    a, b = j['streams'][0]['avg_frame_rate'].split('/')
    return int(j['streams'][0]['width']), int(j['streams'][0]['height']), float(a) / float(b), float(j['format']['duration'])


def first_picture(path, fps):
    """seconds of the first frame that shows a picture (over half of it lit) and keeps showing one for 0.5 s"""
    r = subprocess.run(['ffmpeg', '-v', 'error', '-t', str(MAX_CUT_S + 1), '-i', path, '-an', '-vf', 'scale=54:96,format=gray', '-fps_mode', 'passthrough',
                        '-f', 'rawvideo', '-'], capture_output=True)
    a = np.frombuffer(r.stdout, np.uint8)
    a = a[:len(a) // 5184 * 5184].reshape(-1, 5184)
    lit = (a > 34).mean(1) > 0.5
    n = max(1, int(round(0.5 * fps)))
    for i in range(len(lit) - n):
        if lit[i:i + n].all():
            return i / fps
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--raw', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--turned', type=int, default=1)      # the master is stored turned 90 degrees clockwise (the 9:16 'rotated' delivery)
    a = ap.parse_args()
    w, h, fps, dur = probe(a.raw)
    cut = first_picture(a.raw, fps)
    if cut is None or cut > MAX_CUT_S or dur - cut < MIN_LEFT_S:
        print(json.dumps({'ok': False, 'reason': f'no usable start (first picture {cut}, length {dur:.1f} s)'}))
        return 1
    turned = bool(a.turned) and h > w
    src = f'trim=start={cut:.4f},setpts=PTS-STARTPTS' + (',transpose=2' if turned else '')
    if turned or w > h:
        fc = (f'[0:v]{src},split=2[a][b];[a]scale={W // 4}:{H // 4}:force_original_aspect_ratio=increase,crop={W // 4}:{H // 4},boxblur=9:2,'
              f'scale={W}:{H}:flags=bilinear,eq=brightness=-0.05[bg];'
              f"[b]crop='min(iw,ih*4/3)':ih,scale={W}:{PANEL_H}:flags=lanczos[fg];[bg][fg]overlay=0:{(H - PANEL_H) // 2},format=yuv420p[v];")
    else:
        fc = f'[0:v]{src},format=yuv420p[v];'
    fc += f'[0:a]atrim=start={cut:.4f},asetpts=PTS-STARTPTS,afade=t=in:d=0.05[au]'
    tmp = a.out + '.clean.mp4'
    subprocess.run(['ffmpeg', '-y', '-v', 'error', '-i', a.raw, '-filter_complex', fc, '-map', '[v]', '-map', '[au]', '-c:v', 'libx264', '-preset', 'medium',
                    '-crf', '16', '-c:a', 'aac', '-b:a', '256k', '-movflags', '+faststart', tmp], check=True)
    import watermark as WM
    WM.burn(tmp, a.out, rot90=False, rotate_hint=False)
    os.remove(tmp)
    d2 = probe(a.out)[3]
    ok = abs(d2 - (dur - cut)) < 0.5 and os.path.getsize(a.out) > 500_000
    print(json.dumps({'ok': ok, 'cut': round(cut, 3), 'duration': round(d2, 2), 'upright': turned}))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
