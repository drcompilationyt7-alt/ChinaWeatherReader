"""Quiz media prefetch (2026-11-28): fill the quiz media cache OFF GitHub (a Kaggle CPU session, scripts/kaggle_run.py).

Why: since ~11-25 GitHub runners cannot download from YouTube, and the quiz fetches its songs / openings / scenes / voice clips
from YouTube while it renders, so only items already in the runner cache could play (wFJ2vtC9ie0: the 'Boy With Luv' reveal
went out without its song). This calls the SAME fetch functions with the SAME lengths the renderer uses (core/quiz/render_pop.py),
so the files land under the cache keys a render looks for; .github/workflows/quiz-media-prefetch.yml merges them into the
runner cache 'quiz-media-*'.

  python core/quiz/prefetch.py --cached /tmp/quiz-cached.txt --budget-min 180      (QUIZ_MEDIA_CACHE = an empty output dir)

--cached: basenames already in the runner cache; those items are skipped (their metadata file name is the cache key's hash).
"""
import argparse
import hashlib
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import media  # noqa: E402
import render_pop as RP  # noqa: E402


def log(*a):
    print(time.strftime('%H:%M:%S'), '[prefetch]', *a, flush=True)


def meta_name(key):
    return hashlib.sha1(key.encode()).hexdigest()[:20] + '.json'


def jobs():
    """(meta key, label, fn) in priority order: songs (song + emoji rounds), anime openings + scenes, voice lines."""
    out = []
    songs = json.load(open(os.path.join(HERE, 'assets', 'songs.json'), encoding='utf-8'))['songs']
    emoji_s = max(6.0, RP.SONG_REVEAL + 1.0)
    for s in songs:
        key = f"song3:{s.get('title')}|{s.get('artist')}|{s.get('query')}|{json.dumps(s.get('match'))}"
        for sec in (RP.SONG_FETCH, emoji_s):
            out.append((key + f'#{sec}', f"song {s.get('artist')} - {s.get('title')} ({sec:.0f} s)",
                        lambda s=s, sec=sec: media.fetch_song(s, seconds=sec, video=True), meta_name(key)))
    anime = json.load(open(os.path.join(HERE, 'assets', 'anime-list.json'), encoding='utf-8'))['anime']
    for a in anime:
        if not RP.media_safe(a):
            continue
        t, ro = a['title'], a.get('romaji')

        def opening(t=t, ro=ro):
            audio, info = media.fetch_opening(t, ro, seconds=RP.SONG_FETCH)
            if audio is not None:
                media.cut_video(info['video'], info['start'], RP.SONG_FETCH)
            return audio, info
        out.append((f'op:{t}', f'opening {t}', opening, meta_name(f'op:{t}')))
        for sec, asec in ((RP.CLIP_WINDOW['scene'], RP.CLIP_FETCH), (emoji_s, emoji_s)):
            out.append((f'scene:{t}#{sec}', f'scene {t} ({sec:.0f} s)',
                        lambda t=t, ro=ro, sec=sec, asec=asec: media.fetch_scene(t, ro, seconds=sec, audio_seconds=asec),
                        meta_name(f'scene:{t}')))
    voices = json.load(open(os.path.join(HERE, 'assets', 'voice-lines.json'), encoding='utf-8'))['voices']
    for v in (voices if isinstance(voices, list) else list(voices.values())):
        name, an = v.get('name'), v.get('anime')
        pinned = {k: v.get(k) for k in ('video', 'start', 'videoTitle')}
        out.append((f'voice5:{name}|{an}', f'voice {name}', lambda name=name, an=an, pinned=pinned:
                    media.fetch_voice(name, an, pinned=pinned), meta_name(f'voice5:{name}|{an}')))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cached', default='')
    ap.add_argument('--budget-min', type=float, default=180)
    a = ap.parse_args()
    have = set()
    if a.cached and os.path.exists(a.cached):
        have = {x.strip() for x in open(a.cached, encoding='utf-8') if x.strip()}
    t_end = time.time() + a.budget_min * 60
    todo = [j for j in jobs() if j[3] not in have]
    log(f'{len(todo)} items not in the runner cache ({len(have)} cached files)')
    ok = fail = streak = 0
    pace = float(os.environ.get('PREFETCH_PACE_S', '8'))
    for _, label, fn, _ in todo:
        if time.time() > t_end:
            log('budget used up')
            break
        if streak >= int(os.environ.get('PREFETCH_STOP_STREAK', '8')):
            # 2026-11-30 first run: ~100 items in, YouTube answered every request with its rate-limit notice (500 fails in a
            # row); stop instead of hammering (the cookie account gets flagged); the next day picks up the rest
            log(f'{streak} rate-limited fetches in a row: stopping for today')
            break
        try:
            got, info = fn()
        except Exception as e:  # noqa: BLE001
            got, info = None, f'{type(e).__name__}: {e}'
        if got is None:
            fail += 1
            rl = any(k in str(info).lower() for k in ('rate limit', 'rate-limit', 'too many requests', '429', 'not a bot'))
            streak = streak + 1 if rl else 0
            log(f'FAIL {label}: {str(info)[:140]}')
        else:
            ok += 1
            streak = 0
            log(f'ok   {label}')
        time.sleep(pace)
    n = len(os.listdir(media.CACHE)) if os.path.isdir(media.CACHE) else 0
    log(f'done: {ok} ok, {fail} failed, {n} files in {media.CACHE}')
    print(json.dumps({'ok': ok, 'failed': fail, 'files': n}))


if __name__ == '__main__':
    main()
