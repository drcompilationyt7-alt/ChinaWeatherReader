"""
Face identity check for K-pop idol photos (2026-12-03, the K-pop Christmas idol pool).

A candidate photo (a Christmas / winter concept photo, stage still ...) is only kept when its main face is the same person as the
idol's reference photo (the live idol pool's Wikidata / Commons portrait, else the Wikidata P18 image):
    OpenCV YuNet (face detection) + SFace (face embedding, cosine similarity), the OpenCV Zoo models the edit library already
    uses (cached in CLIP_FINDER_CACHE / ~/.cache/clip_finder, downloaded once, ~37 MB). CPU only, ~50 ms a photo.

    check(img, refs) -> {'ok', 'score', 'faces', 'main_share', 'why'}
        ok      the largest face matches a reference face at cosine >= MATCH (SFace's published same-person threshold 0.363,
                raised a little: idol photos are retouched and the pool must not name the wrong member)
        faces   faces found; a photo whose second face is nearly as big as the main one is ambiguous (group shots) -> not ok

    python core/quiz/idol_face.py <candidate image> <reference image> [<reference image> ...]
"""
import os
import sys
import urllib.request

MODELS = {
    'det': ('face_detection_yunet_2023mar.onnx', 100_000,
            'https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx'),
    'rec': ('face_recognition_sface_2021dec.onnx', 30_000_000,
            'https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx'),
}
MATCH = 0.40           # cosine: SFace same-person threshold is 0.363
AMBIGUOUS = 0.7        # a second face at >= 70 % of the main face's width: a group shot, not a solo photo
MIN_FACE = 40          # px: smaller faces are not used

_cache = {}


def _model(key):
    name, min_size, url = MODELS[key]
    d = os.environ.get('CLIP_FINDER_CACHE') or os.path.join(os.path.expanduser('~'), '.cache', 'clip_finder')
    p = os.path.join(d, name)
    if not (os.path.exists(p) and os.path.getsize(p) >= min_size):
        os.makedirs(d, exist_ok=True)
        data = urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'quiz-pool-bot/1.0'}), timeout=120).read()
        if len(data) < min_size:
            raise RuntimeError(f'{name}: short download')
        with open(p + '.tmp', 'wb') as f:
            f.write(data)
        os.replace(p + '.tmp', p)
    return p


def available():
    try:
        import cv2
        return hasattr(cv2, 'FaceRecognizerSF') and hasattr(cv2, 'FaceDetectorYN')
    except Exception:  # noqa: BLE001
        return False


def _bgr(img):
    import numpy as np
    from PIL import Image
    if isinstance(img, str):
        img = Image.open(img)
    im = img.convert('RGB')
    s = 960 / max(im.size)
    if s < 1:
        im = im.resize((int(im.size[0] * s), int(im.size[1] * s)), Image.LANCZOS)
    return np.ascontiguousarray(np.asarray(im)[:, :, ::-1])


def _init():
    import cv2
    if 'det' not in _cache:
        _cache['det'] = cv2.FaceDetectorYN.create(_model('det'), '', (320, 320), 0.7, 0.3, 50)
        _cache['rec'] = cv2.FaceRecognizerSF.create(_model('rec'), '')
    return _cache['det'], _cache['rec']


def faces(img):
    """[(width, feature)] of every face, largest first."""
    import cv2
    a = _bgr(img)
    h, w = a.shape[:2]
    det, rec = _init()
    det.setInputSize((w, h))
    _, found = det.detect(a)
    out = []
    for f in (found if found is not None else []):
        if f[2] < MIN_FACE:
            continue
        crop = rec.alignCrop(a, f)
        out.append((float(f[2]), rec.feature(crop)))
    return sorted(out, key=lambda x: -x[0])


def similarity(f1, f2):
    import cv2
    return float(_init()[1].match(f1, f2, cv2.FaceRecognizerSF_FR_COSINE))


def ref_features(refs):
    """The main face of each reference picture (path or PIL image)."""
    out = []
    for r in refs:
        try:
            fs = faces(r)
        except Exception:  # noqa: BLE001
            continue
        if fs:
            out.append(fs[0][1])
    return out


def check(img, refs):
    """refs: reference pictures or features (ref_features). The largest face must match one of them."""
    feats = [r for r in refs if not isinstance(r, (str, bytes)) and hasattr(r, 'shape')] or ref_features(refs)
    if not feats:
        return {'ok': False, 'score': 0.0, 'faces': 0, 'main_share': 0.0, 'why': 'no reference face'}
    fs = faces(img)
    if not fs:
        return {'ok': False, 'score': 0.0, 'faces': 0, 'main_share': 0.0, 'why': 'no face'}
    score = max(similarity(fs[0][1], r) for r in feats)
    share = fs[1][0] / fs[0][0] if len(fs) > 1 else 0.0
    why = None
    if share >= AMBIGUOUS:
        why = f'{len(fs)} faces of similar size (group photo)'
    elif score < MATCH:
        why = f'face does not match the reference ({score:.2f} < {MATCH})'
    return {'ok': why is None, 'score': round(score, 3), 'faces': len(fs), 'main_share': round(share, 2), 'why': why}


if __name__ == '__main__':
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    print(check(sys.argv[1], sys.argv[2:]))
