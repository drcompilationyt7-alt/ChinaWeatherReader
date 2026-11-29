"""Custom thumbnail for the long (16:9) versions of the sound / slow-mo edits (owner 2026-11-29: "give good thumbnail").

Research (vidIQ 2026 study of breakout videos, Descript): a clear FACE and/or HIGH CONTRAST (89 % of breakouts had one), short
text (<= ~5 words, readable at feed size, contrast >= 4.5:1), the subject separated from the background, and a thumbnail that
matches what the video shows (no bait). So: the frame of the video itself with the biggest, sharpest anime face (else the
sharpest, most colourful frame), pushed toward the face, contrast / colour lifted, the song title in <= 5 big words with a heavy
outline on the side away from the face, and a small tag ("FULL VERSION" / "SLOWED").

  python core/edit/long_thumb.py VIDEO OUT.jpg --title "Shape of You" [--tag "FULL VERSION"]
"""
import argparse
import os
import sys

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
FONT = os.path.join(ROOT, 'core', 'quiz', 'assets', 'fonts', 'LilitaOne-Regular.ttf')
W, H = 1280, 720


def _faces(img):
    try:
        sys.path.insert(0, HERE)
        import post_fx
        return post_fx.detect_faces(img)
    except Exception:  # noqa: BLE001  (no face model: frame quality only)
        return []


def best_frame(video, step_s=1.0, skip_s=3.0):
    """(BGR frame, face box (x, y, w, h) normalised or None) with the best thumbnail score."""
    cap = cv2.VideoCapture(video)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    best, best_s = (None, None), -1.0
    t = skip_s
    while n and t * fps < n - fps:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(t * fps))
        ok, f = cap.read()
        t += step_s
        if not ok:
            continue
        small = cv2.resize(f, (640, int(640 * f.shape[0] / f.shape[1])))
        g = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        sharp = min(1.0, cv2.Laplacian(g, cv2.CV_64F).var() / 600.0)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        sat = float(hsv[..., 1].mean()) / 255.0
        lum = float(hsv[..., 2].mean()) / 255.0
        if lum < 0.18 or lum > 0.9:          # black / blown frames
            continue
        fs = [x for x in _faces(small) if x[4] >= 0.5]
        face = max(fs, key=lambda x: x[2]) if fs else None
        fw = face[2] if face else 0.0
        face_s = 0.0 if not face else (1.0 if 0.12 <= fw <= 0.45 else 0.6)
        s = 2.0 * face_s + sharp + 0.8 * sat + 0.3 * (1 - abs(lum - 0.55) * 2)
        if s > best_s:
            best_s, best = s, (f, face[:4] if face else None)
    cap.release()
    return best


def compose(frame, face, title, tag=None):
    img = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)).convert('RGB')
    # push in 15 % toward the face (or the centre), keep 16:9
    iw, ih = img.size
    cx, cy = ((face[0] + face[2] / 2) * iw, (face[1] + face[3] / 2) * ih) if face else (iw / 2, ih / 2)
    # with a face: zoom 1.35 and put the face on a third (rule of thirds), the text on the other side
    z = 1.35 if face else 1.15
    cw, ch = iw / z, ih / z
    third = 1 / 3 if (not face or (face[0] + face[2] / 2) <= 0.5) else 2 / 3
    x0 = min(max(cx - cw * (third if face else 0.5), 0), iw - cw)
    y0 = min(max(cy - ch * 0.42, 0), ih - ch)
    img = img.crop((int(x0), int(y0), int(x0 + cw), int(y0 + ch))).resize((W, H), Image.LANCZOS)
    img = ImageEnhance.Contrast(img).enhance(1.18)
    img = ImageEnhance.Color(img).enhance(1.25)
    img = ImageEnhance.Sharpness(img).enhance(1.3)
    face_x = ((cx - x0) / cw) if face else 0.5
    left = face_x > 0.5                      # text on the side away from the face
    # dark gradient behind the text side (subject separation + text contrast)
    grad = Image.new('L', (W, 1))
    for x in range(W):
        u = (1 - x / W) if left else (x / W)
        grad.putpixel((x, 0), int(200 * max(0.0, (u - 0.35) / 0.65) ** 1.4))
    shade = Image.new('RGB', (W, H), (0, 0, 0))
    img = Image.composite(shade, img, grad.resize((W, H)))
    d = ImageDraw.Draw(img)
    import re
    words = [w_ for w_ in re.sub(r'\s+[-–|]\s+', ' ', str(title)).upper().split() if re.search(r'[A-Z0-9]', w_)][:5]
    lines, cur = [], ''
    for w_ in words:                          # <= 2 lines, ~12 chars each
        if len(cur) + len(w_) + 1 > 12 and cur:
            lines.append(cur)
            cur = w_
        else:
            cur = (cur + ' ' + w_).strip()
    if cur:
        lines.append(cur)
    lines = lines[:3]
    size = 150 if max(len(x) for x in lines) <= 8 else 118
    font = ImageFont.truetype(FONT, size)
    tw = max(d.textlength(x, font=font) for x in lines)
    while tw > W * 0.55 and size > 70:
        size -= 8
        font = ImageFont.truetype(FONT, size)
        tw = max(d.textlength(x, font=font) for x in lines)
    lh = int(size * 1.02)
    y = int(H * 0.5 - lh * len(lines) / 2)
    x = 56 if left else int(W - 56 - tw)
    for ln in lines:
        d.text((x, y), ln, font=font, fill=(255, 236, 64), stroke_width=max(6, size // 14), stroke_fill=(0, 0, 0))
        y += lh
    if tag:
        tf = ImageFont.truetype(FONT, 54)
        pad = 16
        tl = d.textlength(tag, font=tf)
        bx = x
        by = y + 12
        d.rounded_rectangle((bx, by, bx + tl + 2 * pad, by + 54 + 2 * pad - 6), radius=14, fill=(230, 30, 60))
        d.text((bx + pad, by + pad - 6), tag, font=tf, fill=(255, 255, 255))
    return img.filter(ImageFilter.UnsharpMask(radius=1.2, percent=60, threshold=2))


def make(video, out, title, tag=None):
    frame, face = best_frame(video)
    if frame is None:
        return None
    img = compose(frame, face, title, tag)
    img.save(out, 'JPEG', quality=90, optimize=True)
    if os.path.getsize(out) > 1900 * 1024:    # YouTube limit 2 MB
        img.save(out, 'JPEG', quality=78, optimize=True)
    return {'out': out, 'face': bool(face)}


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('video')
    ap.add_argument('out')
    ap.add_argument('--title', required=True)
    ap.add_argument('--tag', default=None)
    a = ap.parse_args()
    r = make(a.video, a.out, a.title, a.tag)
    print(r)
    sys.exit(0 if r else 1)
