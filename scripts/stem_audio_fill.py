"""Kaggle side of the stem song store (2026-11-30): GitHub runners cannot reach YouTube, so the stem (acapella) edit's songs
are fetched here and kept on the release 'stem-audio' (<slug>.mp3 + <slug>.json = the upload id, title, most-replayed heatmap).
pipeline/meme-pipeline.js downloadSong reads that release first.

  python scripts/stem_audio_fill.py SONGS.json HAVE.txt OUT_DIR   (SONGS.json = [{name, query}], HAVE.txt = slugs already stored)
"""
import json
import os
import re
import subprocess
import sys
import time


def slug(name):
    return re.sub(r'[^a-z0-9]+', '-', str(name).lower()).strip('-')[:60]


def main(songs_p, have_p, out):
    songs = json.load(open(songs_p, encoding='utf-8'))
    have = {x.strip() for x in open(have_p, encoding='utf-8')} if os.path.exists(have_p) else set()
    os.makedirs(out, exist_ok=True)
    cookies = os.environ.get('YT_COOKIES')
    import shutil
    deno = shutil.which('deno')
    # 2026-11-30 first fill: every DOWNLOAD with the cookie jar got HTTP 403 (searches were fine); the 11-27 probe downloaded an
    # official song with no cookies and an explicit deno runtime -> no cookies first, the jar only as a fallback
    plain = [sys.executable, '-m', 'yt_dlp', '--no-playlist', '--no-warnings'] + (['--js-runtimes', f'deno:{deno}'] if deno else [])
    withck = plain + (['--cookies', cookies] if cookies and os.path.exists(cookies) else [])
    base = plain
    ok = fail = streak = 0
    for s in songs:
        sl = slug(s['name'])
        if sl in have:
            continue
        if streak >= 8:
            print('8 rate-limited in a row: stopping', flush=True)
            break
        r = subprocess.run(base + ['-J', '--match-filter', 'duration > 60 & duration < 420', f"ytsearch1:{s['query']}"],
                           capture_output=True, text=True, timeout=180)
        try:
            info = json.loads(r.stdout)
            e = info['entries'][0] if info.get('entries') else info
        except Exception:  # noqa: BLE001
            e = None
        if not e or not e.get('id'):
            fail += 1
            streak = streak + 1 if re.search(r'rate.?limit|not a bot|429', r.stderr or '', re.I) else 0
            print(f'FAIL search {s["name"]}: {(r.stderr or "")[-160:]}', flush=True)
            time.sleep(8)
            continue
        dl = ['-f', 'bestaudio/best', '-x', '--audio-format', 'mp3', '-o', os.path.join(out, sl + '.%(ext)s'), f"https://www.youtube.com/watch?v={e['id']}"]
        d = subprocess.run(plain + dl, capture_output=True, text=True, timeout=600)
        if (d.returncode or not os.path.exists(os.path.join(out, sl + '.mp3'))) and withck != plain:
            d = subprocess.run(withck + dl, capture_output=True, text=True, timeout=600)
        if d.returncode or not os.path.exists(os.path.join(out, sl + '.mp3')):
            fail += 1
            streak = streak + 1 if re.search(r'rate.?limit|not a bot|429', d.stderr or '', re.I) else 0
            print(f'FAIL download {s["name"]}: {(d.stderr or "")[-160:]}', flush=True)
        else:
            json.dump({'name': s['name'], 'id': e['id'], 'title': e.get('title'), 'heatmap': e.get('heatmap')},
                      open(os.path.join(out, sl + '.json'), 'w', encoding='utf-8'))
            ok += 1
            streak = 0
            print(f'ok {s["name"]} <- {e.get("title")}', flush=True)
        time.sleep(8)
    print(json.dumps({'ok': ok, 'failed': fail}), flush=True)


if __name__ == '__main__':
    main(*sys.argv[1:4])
