"""
Character lists in the song-list look for Zero Yen Otaku (owner 2026-12-27: "the same ranking as the quiz one but for anime ... anime
characters everyone knows"): seven characters, each with the good part of a reviewed edit from the ranking pool. The edit is never
cropped (owner 2026-12-25: full-screen crops of edits "cut the context"): a wide edit sits over its own blurred picture.

    plans(seed, last) -> {plan id: plan} for core/quiz/song_list.py cmd_render (songs carry 'item' and 'win')
    cut(song, out)    -> writes the 1080x1920 clip of one character
"""
import json
import os
import random
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ranking_pool as RP  # noqa: E402

N, SEG = 7, 7.9
ART_H = 1010                  # the picture ends above the name card (y 1080)
# best known first: the first eight open the lists
GIRLS = ['ZERO TWO', 'MARIN', 'NEZUKO', 'MIKASA', 'FRIEREN', 'MAKIMA', 'YOR', 'REM', 'ALYA', 'EMILIA', 'POWER', 'KAGUYA', 'HORI', 'VIOLET']
FAMOUS = ['GOJO', 'NARUTO', 'GOKU', 'LUFFY', 'SASUKE', 'ZORO', 'LEVI', 'EREN', 'ITACHI', 'SUNG JINWOO', 'RIMURU', 'SUKUNA', 'ICHIGO', 'SAITAMA', 'DENJI',
          'ZERO TWO', 'NEZUKO', 'MAKIMA', 'DEKU', 'MADARA', 'FRIEREN', 'MARIN', 'YOR', 'ALL MIGHT', 'YUJI']
AURA = ['GOJO', 'TOJI', 'MADARA', 'SUNG JINWOO', 'SUKUNA', 'ITACHI', 'LEVI', 'ZORO', 'RIMURU', 'AIZEN', 'SHADOW', 'SHANKS', 'SASUKE', 'ICHIGO', 'YUTA']
VILLAINS = ['SUKUNA', 'MADARA', 'AIZEN', 'MUZAN', 'AKAZA', 'MAKIMA', 'YHWACH', 'TOJI']
SETS = {'chars_known': (FAMOUS, ['ANIME CHARACTERS', 'EVERYONE', 'KNOWS'], 'Anime characters EVERYONE knows', 'known'),
        'chars_girls': (GIRLS, ['ANIME GIRLS', 'EVERYONE', 'KNOWS'], 'Anime girls EVERYONE knows', 'known'),
        'chars_aura': (AURA, ['CHARACTERS WITH', 'THE MOST AURA', 'IN ANIME'], 'Anime characters with the most AURA', 'skip'),
        'chars_villains': (VILLAINS, ['ANIME VILLAINS', 'EVERYONE', 'KNOWS'], 'Anime villains EVERYONE knows', 'known')}
SHOW = {'That Time I Got Reincarnated as a Slime': 'Slime', 'Demon Slayer: Kimetsu no Yaiba': 'Demon Slayer', 'JUJUTSU KAISEN': 'Jujutsu Kaisen',
        'Alya Sometimes Hides Her Feelings in Russian': 'Alya', 'Re:ZERO -Starting Life in Another World-': 'Re:Zero', 'ONE PIECE': 'One Piece',
        'DARLING in the FRANXX': 'Darling in the Franxx', 'Kaguya-sama: Love is War': 'Kaguya-sama', 'SPY x FAMILY': 'Spy x Family'}


def clips():
    """{character: [(item, start, floor, end, quality)]}: reviewed clips whose good part was picked by eye and shows the character"""
    parts = (RP.rj(os.path.join(HERE, 'refs', 'ranking-best-parts.json'), {}) or {}).get('clips') or {}
    wrong, led, out = set(RP.family_picks('_wrong') or ()), RP.ledger()[1], {}
    wrong_as, sure = RP.family_picks('_not') or {}, set(RP.family_picks('_sure') or ())
    for it in RP.manifest(RP.live_dir())['items']:
        p, nm = parts.get(it['id']) or {}, it.get('entry_name')
        if it.get('kind') != 'character' or it.get('status') != 'reviewed' or it['id'] in wrong or nm in wrong_as.get(it['id'], ()) or p.get('no') or p.get('b') is None or (p.get('q') or 5) <= 5:
            continue
        if it['id'] not in sure and float((it.get('cast') or {}).get(nm) or 0) < 0.6:         # the name on the card must be the one on the screen
            continue
        ci, co = float(it['clip_in']), float(it['clip_out'])
        past = RP.past_windows(it, led)
        for s in [x for x in (p['b'], p.get('s')) if x is not None]:
            end = min([co] + [float(a) for a, *_ in p.get('avoid') or [] if float(a) >= s])
            floor = max([ci] + [float(b) for _, b, *_ in p.get('avoid') or [] if float(b) <= s])
            s = max(floor, min(float(s), end - SEG))
            if end - s >= SEG - 0.05 and not any(min(s + SEG, b) - max(s, a) > 3 for a, b in past):
                out.setdefault(nm, []).append((it, s, floor, end, p.get('q') or 5))
    return out


def plans(seed=1, last=None):
    rng, last, C, out = random.Random(seed), last or {}, clips(), {}
    used = RP.ledger()[1].get('items') or {}
    for pid, (names, head, title, kind) in SETS.items():
        have = [n for n in names if C.get(n)]
        rng.shuffle(have)
        have.sort(key=lambda n: (last.get('who-' + n.lower().replace(' ', '-'), ''), names.index(n) >= 16))     # not shown for longest first
        # owner 2026-12-28 ("the very popular ones at the start at least"): four of the eight best known names are always in it
        lead = [n for n in have if n in names[:8]][:4]
        have = lead + [n for n in have if n not in lead]
        pick, shows, eds = [], {}, set()
        for cap in (1, 2, 3):                                        # different shows first
            for n in have:
                if len(pick) == N or any(n == q['title'] for q in pick):
                    continue
                opts = [c for c in C[n] if c[0].get('editor_handle') not in eds or cap == 3]
                if not opts or shows.get(opts[0][0]['anime'], 0) >= cap:
                    continue
                opts.sort(key=lambda c: (str((used.get(f"ranking/clip/{c[0]['id']}") or {}).get('used_at') or ''), -c[4], rng.random()))
                it, s, floor, end, q = opts[0]
                shows[it['anime']] = shows.get(it['anime'], 0) + 1
                eds.add(it.get('editor_handle'))
                pick.append({'key': 'who-' + n.lower().replace(' ', '-'), 'title': n, 'artist': '', 'show': SHOW.get(it['anime'], it['anime']), 'year': None,
                             'type': 'char', 'kind': 'char', 'len': SEG, 'bar': 0, 'item': it['id'], 'file': it['file'], 'source': it.get('source_id'),
                             'editor': it.get('editor_handle') or it.get('source_channel') or '', 'win': [round(s, 2), floor, end], 'q': q})
        if len(pick) < N:
            continue
        rng.shuffle(pick)
        big = sorted([x for x in pick if x['title'] in names[:8]], key=lambda x: x['q'] < 8)[:4]      # the first picture decides: a famous one with a good looking clip
        rest = [x for x in pick if x not in big]
        out[pid] = dict(id=pid, kind='chars', songs=big[:3] + rest + big[3:], hook=len(pick) > 3 and len(big) > 2, head=head, title=f'{title} 🔥 #anime', label='rank', wide=True, q='who' if kind == 'known' else 'best_char')
    return out


def cut(s, out):
    """one character's part -> 1080x1920: a tall edit fills the screen, any other keeps its whole picture over a blurred copy"""
    src = os.path.join(RP.live_dir(), s['file'])
    spans = RP.blank_spans(src)
    st, floor, end = s['win']
    t0 = min([st + 0.25 * k for k in range(-12, 13) if floor <= st + 0.25 * k <= end - SEG] or [st],
             key=lambda t: SEG * RP.blank_share(spans, t, t + SEG) + 3 * RP.blank_share(spans, t, t + 0.6) + 0.1 * abs(t - st))
    s['shape'] = fit(src, t0, SEG + 0.3, out)
    s['used'] = [round(t0, 2), round(t0 + SEG, 2)]
    return out


def fit(src, t0, dur, out):
    """dur seconds of an edit from t0 -> 1080x1920, the whole picture kept (see the top); returns 'WxH' of the source"""
    r = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height', '-of', 'json', src],
                                  capture_output=True, text=True).stdout)['streams'][0]
    w, h = r['width'], r['height']
    # owner 2026-12-27: "keep it the same aspect ratio of the edit so we don't zoom in and cut out content": always the whole picture
    tall = h / w > 1.6
    bw, bh, y0 = (1080, 1920, 0) if tall else (1080, ART_H - 170, 170)
    k = min(bw / w, bh / h)
    fw, fh = int(w * k) // 2 * 2, int(h * k) // 2 * 2
    vf = ('split[a][b];[a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,gblur=sigma=14,eq=brightness=-0.12,scale=1080:1920[bg];'
          f'[b]scale={fw}:{fh}[fg];[bg][fg]overlay=(W-w)/2:{(y0 + (bh - fh) // 2) // 2 * 2}')
    subprocess.run(['ffmpeg', '-y', '-v', 'error', '-ss', f'{t0:.3f}', '-i', src, '-t', f'{dur:.3f}', '-filter_complex', f'[0:v]{vf},fps=30,setsar=1[v]',
                    '-map', '[v]', '-map', '0:a:0', '-af', 'loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '17',
                    '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '256k', out], check=True)
    return f'{w}x{h}'


def ranking_video(T, rows, open_slots, out, work):
    """A ranking in the list look (owner 2026-12-27: "just like the quiz format, so the content is the same but we have the title at the
    start and then just show the edit with a title ... try both"). rows: play order, {rank, entry, clip, s, e}; the same sections as the
    board look. -> seconds"""
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'quiz'))
    import song_list as SL
    segs = []
    for r in rows:
        p, d = os.path.join(work, f"card_{r['rank']}.mp4"), round((r['e'] - r['s']) * SL.FPS) / SL.FPS
        fit(r['clip'], r['s'], d + 0.1, p)
        an = r['entry'].get('anime') or ''
        segs.append({'key': f"r{r['rank']}", 'title': r['entry']['name'], 'show': '' if T.get('kind') == 'anime' else SHOW.get(an, an), 'artist': '', 'year': None,
                     'top': f"#{r['rank']}", 'len': d, 'v': p, 'a': p})
    t = [str(x) for x in T['title']]
    lst = {'songs': segs, 'wide': True, 'head': [t[0], ' '.join(t[1:]), 'RANKED'], 'label': 'rank', 'q': ('rank_open' if T.get('kind') == 'character' else 'rank_open_what') if 1 in open_slots else 'rank'}
    total = SL.compose(segs, lst, out, '@zeroyenotaku')
    for s in segs:
        os.remove(s['v'])
    return total


def mark(songs, video):
    """the shown parts -> memory/edit-pool-used.json, as the rankings do: later videos take other clips and other parts"""
    import time
    lp, led = RP.ledger()
    for s in songs:
        if s.get('item'):
            old = (led.setdefault('items', {}).get(f"ranking/clip/{s['item']}") or {}).get('windows') or []
            led['items'][f"ranking/clip/{s['item']}"] = {'used_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'video': video,
                                                         'windows': ([list(w) for w in old] + [s['used']])[-4:]}
    RP.wj(lp, led)


if __name__ == '__main__':
    if sys.argv[1:2] == ['mark']:
        mark(json.load(open(sys.argv[2], encoding='utf-8'))['songs'], sys.argv[3])
    else:
        sys.stdout.reconfigure(encoding='utf-8')
        for i, p in plans(int((sys.argv[1:] or ['1'])[0])).items():
            print(i, '|', p['title'], '|', ', '.join(f"{s['title']} ({s['show']}, q{s['q']}, {s['editor']}, {s['win'][0]})" for s in p['songs']))
