"""The first look at a mined song clip without Claude (2026-12-27, owner: "make the nightly mining more efficient ... then you have to
process it to make it good"). A vision model sees frames of the finished upright clip + what it claims to be. Only a clip it
calls clean goes live by itself (song_list.py stage --auto); every other one waits for Claude's look at the sheet, nothing is thrown away.

  python core/quiz/song_judge.py calibrate --sheets DIR [--sheets DIR2] --labels labels.json --out report.json
"""
import argparse
import base64
import io
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'pools'))
import hit_vision as HV  # noqa: E402  (keys, pacing, quota handling)

# checked 2026-12-27 on the 113 clips Claude had judged by eye: gemini-2.5-flash alone let 60 of 91 good ones through and none of the 22 bad
# ones; gemini-3.5-flash ran out of its daily quota after ~15 clips
MODELS = [m for m in os.environ.get('SONG_JUDGE_MODELS', 'gemini-2.5-flash').split(',') if m]
BAR = float(os.environ.get('SONG_JUDGE_BAR', '0.8'))
PROMPT = """You check one {sec} second clip for a "songs everyone knows" YouTube Short. The picture shows {n} frames of the clip in time order (left to
right, top to bottom), already cropped upright from the official video.
It must be: {what}
The upload it was taken from is titled: "{up}"
{rule}
Problems, list each one that you really see:
- "credits": staff / cast / production credits, a title card, a logo card or a release date over the picture
- "text": burned-in lyrics, subtitles, captions, big slogans or banners in 2 or more frames (small text that is part of the scene is fine)
- "wrong": the upload title or the pictures show another song, a cover by somebody else, a remix, a mashup, a live / dance practice / teaser / reaction, or another show
- "fan": a fan edit, a slideshow, a lyric video or AI pictures instead of the real video
- "dark": most frames too dark, blurred, empty or without anything to look at
- "crop": people's faces cut off by the upright crop in most frames
- "split": borders, split screens, frames inside the picture
Answer JSON only: {{"problems": [...], "good_looking": 0-10, "accept": true/false, "confidence": 0-1, "why": "short"}}. accept = no problem at all
and good_looking >= 6. If you are not sure the upload is the right song, do not accept."""
RULE = {'anime': 'The original creditless opening / ending of the show is wanted (animation of that show). A band video is "wrong".',
        'trailer': 'The official trailer of the show is wanted: animation of that show, without title cards, dates or subtitles in these frames.',
        'song': 'The original artist\'s official music video is wanted (people or animation, both fine).'}


def meta(s, clip):
    if s.get('trailer'):
        return f"the trailer of the anime \"{s.get('show') or s.get('title')}\"", clip.get('videoTitle') or '', 'trailer'
    if s.get('type') == 'anime':
        kind = {'op': 'opening', 'ed': 'ending', 'ins': 'insert song', 'film': 'movie song'}.get(s.get('kind'), 'opening')
        return f"the {kind} \"{s['title']}\" by {s['artist']} of the anime \"{s['show']}\"", clip.get('videoTitle') or '', 'anime' if s.get('kind') in ('op', 'ed') else 'song'
    return f"the official music video of \"{s['title']}\" by {s['artist']}", clip.get('videoTitle') or '', 'song'


def sheet(path, dur, n=8, w=234, h=416):
    """n frames of an upright clip, 4 a row -> jpeg bytes"""
    from PIL import Image
    im = Image.new('RGB', (4 * w, (n + 3) // 4 * h))
    for k in range(n):
        r = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{dur * (k + 0.4) / n:.2f}', '-i', path, '-frames:v', '1', '-vf', f'scale={w}:{h}', '-f', 'rawvideo',
                            '-pix_fmt', 'rgb24', '-'], capture_output=True).stdout
        if len(r) == w * h * 3:
            im.paste(Image.frombytes('RGB', (w, h), r), (k % 4 * w, k // 4 * h))
    b = io.BytesIO()
    im.save(b, 'JPEG', quality=88)
    return b.getvalue()


def judge(jpg, s, clip, n=8, sec=8):
    """-> (goes live by itself?, the votes)"""
    what, up, rule = meta(s, clip)
    parts = [{'text': PROMPT.format(n=n, sec=round(sec), what=what, up=up, rule=RULE[rule])},
             {'inlineData': {'mimeType': 'image/jpeg', 'data': base64.b64encode(jpg).decode()}}]
    votes = []
    for m in MODELS:
        v = HV.ask(m, parts)
        votes.append({'model': m, **(v if isinstance(v, dict) else {'none': True})})
        if not good(votes[-1]):                 # one no is enough: Claude looks at it
            break
    return len(votes) == len(MODELS) >= 1 and all(map(good, votes)), votes


def good(v):
    try:
        return v.get('accept') is True and not v.get('problems') and float(v.get('confidence') or 0) >= BAR and float(v.get('good_looking') or 0) >= 6
    except (TypeError, ValueError):
        return False


def calibrate(a):
    """re-judge the clips of old review sheets (6 frames of 140x249 each) and compare with what Claude decided by eye"""
    from concurrent.futures import ThreadPoolExecutor

    from PIL import Image
    import song_formats as SF
    cat, lab, jobs = {s['key']: s for s in SF.catalog()}, json.load(open(a.labels, encoding='utf-8')), []
    for d in a.sheets:
        for r in json.load(open(os.path.join(d, 'index.json'), encoding='utf-8')):
            s = r['clip'].get('info') or cat.get(r['key'])
            if not s:
                continue
            im = Image.open(os.path.join(d, f"songs_{r['n'] // 14:02d}.jpg"))
            j = r['n'] % 14
            x, y = j % 2 * 860, j // 2 * 300 + 26
            c = Image.new('RGB', (3 * 234, 2 * 416))
            for q in range(6):
                c.paste(im.crop((x + q * 142, y, x + q * 142 + 140, y + 249)).resize((234, 416), Image.LANCZOS), (q % 3 * 234, q // 3 * 416))
            b = io.BytesIO()
            c.save(b, 'JPEG', quality=90)
            jobs.append((r['key'], r['clip'], s, b.getvalue()))
    jobs = jobs[::a.every]
    with ThreadPoolExecutor(3) as ex:
        res = list(ex.map(lambda q: (q[0], q[1], judge(q[3], q[2], q[1], 6)), jobs))
    rows = [{'key': k, 'want': lab.get(k + '|' + c['video'], True), 'got': r[0], 'votes': r[1], 'up': c.get('videoTitle')} for k, c, r in res]
    live = [r for r in rows if r['got']]
    out = {'n': len(rows), 'auto': len(live), 'auto_wrong': [r['key'] for r in live if not r['want']], 'kept_by_eye': sum(r['want'] for r in rows),
           'unanswered': sum(any(v.get('none') for v in r['votes']) for r in rows), 'rows': rows}
    json.dump(out, open(a.out, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print(json.dumps({k: v for k, v in out.items() if k != 'rows'}))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['calibrate'])
    ap.add_argument('--sheets', action='append', default=[])
    ap.add_argument('--labels')
    ap.add_argument('--out', default='report.json')
    ap.add_argument('--every', type=int, default=1)
    calibrate(ap.parse_args())
