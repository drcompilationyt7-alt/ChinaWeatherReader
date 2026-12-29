#!/usr/bin/env python3
"""
Every list format of the song-list Shorts (song_list.py), built from core/quiz/assets/song-list-catalog.txt (owner 2026-12-21:
"make format for everyone of them": the list kinds of the reference channel, our own songs, wording and look).

A format exists only when the reviewed pool holds enough DIFFERENT songs for it (never a short list). Kinds:
  known / skip      a dare: "... EVERYONE knows", "... NOBODY skips"            (the reference's strongest by far)
  show              the openings of one show, oldest first
  evolution         one opening / hit per era, oldest first, the year on screen
  each_year         one opening per year, years in a row
  iconic            newest to oldest, the year on screen
  year              openings of one year
  endings, films, fight, underrated
  most_viewed       countdown by the YouTube views of the official video (jpop / kpop only: anime uploads are fan uploads,
                    their views say nothing about the song)

  season            the most awaited anime of a season / what to watch now: official trailers + release dates (AniList,
                    asked again on the day of the render: a moved date is never shown)

  python core/quiz/song_formats.py             formats of the full catalog
  python core/quiz/song_formats.py --pool      formats the reviewed pool can already make
"""
import json
import os
import datetime as dt
import random
import re
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CATALOG = os.path.join(HERE, 'assets', 'song-list-catalog.txt')
POOL = os.path.join(HERE, 'assets', 'song-list-pool.json')
N = 7
SHOW_ALIAS = {'Attack on Titan': ['shingeki no kyojin'], 'Demon Slayer': ['kimetsu no yaiba'], 'My Hero Academia': ['boku no hero academia'],
              'Naruto Shippuden': ['naruto shippuuden', 'naruto'], "JoJo's Bizarre Adventure": ['jojo', 'jojos bizarre adventure'],
              'Haikyuu!!': ['haikyuu', 'haikyu'], 'Your Lie in April': ['shigatsu wa kimi no uso'], 'ERASED': ['boku dake ga inai machi'],
              'Pokémon': ['pokemon'], 'Steins;Gate': ['steins gate'], 'Re:ZERO': ['re zero'], 'One-Punch Man': ['one punch man'],
              'Dragon Ball': ['dragonball', 'dbz'], 'Sword Art Online': ['sao'], 'Hunter x Hunter': ['hunter hunter', 'hxh']}
# one artist's songs (solo songs of its members count) and girl / boy groups: the follow-ups of "K-pop songs EVERYONE knows"
# (2026-12-23: 10,000 views in a day, ten times any other quiz Short)
UNIT = {'BLACKPINK': ('BLACKPINK', 'JENNIE', 'LISA', 'JISOO', 'ROSÉ', 'ROSÉ & Bruno Mars'), 'BTS': ('BTS', 'Jung Kook', 'Jimin'), 'TWICE': ('TWICE',),
        **{g: (g,) for g in ('aespa', 'Stray Kids', 'NewJeans', 'LE SSERAFIM', 'IVE', 'ITZY', 'Red Velvet')}}
# generations by debut (2026-12-27: more K-pop list ideas, the owner's best format)
GEN = {'2ND': ("Girls' Generation", 'Super Junior', 'BIGBANG', 'Wonder Girls', 'SHINee', '2NE1', 'T-ARA'),
       '3RD': ('EXO', 'BTS', 'BLACKPINK', 'TWICE', 'Red Velvet', 'SEVENTEEN', 'iKON', 'MOMOLAND', 'MAMAMOO'),
       '4TH': ('ITZY', 'aespa', 'IVE', 'NewJeans', 'LE SSERAFIM', '(G)I-DLE', 'Stray Kids', 'FIFTY FIFTY')}
GIRLS = {"Girls' Generation", 'BLACKPINK', 'TWICE', 'ITZY', 'Red Velvet', 'aespa', 'IVE', 'NewJeans', 'LE SSERAFIM', '(G)I-DLE', 'FIFTY FIFTY', 'ILLIT', 'Wonder Girls',
         '2NE1', 'T-ARA', 'EXID', 'MOMOLAND', 'MAMAMOO', 'BABYMONSTER'}
BOYS = {'Super Junior', 'BIGBANG', 'EXO', 'BTS', 'iKON', 'Stray Kids', 'SEVENTEEN', 'SHINee'}
TAG = {'anime': '#anime', 'jpop': '#jpop', 'kpop': '#kpop'}


def key(t, a):
    k = re.sub(r'[^a-z0-9]+', '-', f'{t} {a}'.lower()).strip('-')
    return k[:70]


ARTIST_JP = {k: v.split(';') for k, v in {              # official Japanese uploads often carry only the Japanese name (2026-12-27)
    'Kenshi Yonezu': '米津玄師', 'Aimyon': 'あいみょん', 'Yuuri': '優里', 'Fujii Kaze': '藤井風;藤井 風', 'ZUTOMAYO': 'ずっと真夜中でいいのに;zutomayo',
    'Yorushika': 'ヨルシカ', 'Gen Hoshino': '星野源;星野 源', 'Hikaru Utada': '宇多田ヒカル;utada', 'Kana Nishino': '西野カナ', 'Ringo Sheena': '椎名林檎',
    'Spitz': 'スピッツ', 'Macaroni Empitsu': 'マカロニえんぴつ', 'Nogizaka46': '乃木坂46;乃木坂', 'Keyakizaka46': '欅坂46;欅坂', 'Morning Musume': 'モーニング娘',
    "L'Arc-en-Ciel": 'l arc en ciel;larc', 'Houshou Marine': '宝鐘マリン;marine', 'Hoshimachi Suisei': '星街すいせい;suisei', 'Hatsune Miku': '初音ミク;黒うさ;kurousa',
    'Hatsune Miku & Kasane Teto': '初音ミク;重音テト;サツキ;satsuki', 'Kocchi no Kento': 'こっちのけんと', 'Kyary Pamyu Pamyu': 'きゃりーぱみゅぱみゅ',
    'natori': 'なとり', 'GReeeeN': 'gre4n boyz;gre4n', 'Miki Matsubara': '松原みき', 'Mariya Takeuchi': '竹内まりや;竹内 まりや', 'Ado': 'ado',
    'ATARASHII GAKKO!': '新しい学校のリーダーズ;atarashii gakko', 'PIKOTARO': 'ピコ太郎', 'DECO*27': 'deco 27;deco27', "B'z": 'b z', 'Tani Yuuki': 'たにゆうき',
    'Perfume': 'perfume', 'Gawr Gura': 'gura'}.items()}


def catalog():
    out = []
    for ln in open(CATALOG, encoding='utf-8'):
        ln = ln.rstrip('\n')
        if not ln or ln.startswith('#'):
            continue
        ty, kind, y, f, t, a, show, al, tags = ln.split('|')
        al = [x for x in al.split(';') if x] if show != 'Steins;Gate' else []
        s = {'key': key(t, a), 'type': ty, 'kind': kind, 'year': int(y) if y else None, 'fame': int(f), 'title': t, 'artist': a,
             'show': show, 'tags': [x for x in tags.split(',') if x]}
        what = {'op': 'opening', 'ed': 'ending', 'ins': 'insert song', 'film': 'movie song'}.get(kind)
        s['query'] = f'{show} {what} {t} creditless' if kind in ('op', 'ed') else f'{show} {t} {a}' if what else f'{a} {t} Official MV'
        who = [a] + re.split(r' x | feat\. | & ', a) + ([show] + SHOW_ALIAS.get(show, []) if show else [])
        s['match'] = [[t] + al, list(dict.fromkeys(who + ARTIST_JP.get(a, [])))]
        out.append(s)
    return out


SEASONS = ('WINTER', 'SPRING', 'SUMMER', 'FALL')
MONTH = 'January February March April May June July August September October November December'.split()


def anilist(query, **v):
    req = urllib.request.Request('https://graphql.anilist.co', json.dumps({'query': query, 'variables': v}).encode(),
                                 {'Content-Type': 'application/json', 'Accept': 'application/json', 'User-Agent': 'song-list/1.0'})
    for i in range(4):
        try:
            return json.load(urllib.request.urlopen(req, timeout=40))['data']
        except urllib.error.HTTPError as e:              # 30 requests a minute; 429 clears after a minute
            if e.code not in (429, 500, 502, 503) or i == 3:
                raise
            time.sleep(min(90, int(e.headers.get('Retry-After') or 30) + 2))


def season_start(y, q):
    return dt.date(y, 3 * SEASONS.index(q) + 1, 1)


def seasons(today=None):
    """the running season (its first 6 weeks) and the next one (from 75 days before it starts)"""
    d = today or dt.date.today()
    q = (d.month - 1) // 3
    n = (d.year + (q == 3), SEASONS[(q + 1) % 4])
    out = [(d.year, SEASONS[q])] if (d - season_start(d.year, SEASONS[q])).days <= 42 else []
    return out + ([n] if (season_start(*n) - d).days <= 75 else [])


def season_anime(today=None, n=24):
    """the most followed new anime of those seasons that have an official YouTube trailer, as songs of type 'season'"""
    out = []
    for y, q in seasons(today):
        g = '''query($q:MediaSeason,$y:Int){Page(perPage:30){media(season:$q,seasonYear:$y,type:ANIME,sort:POPULARITY_DESC,isAdult:false,
               format_in:[TV,ONA,MOVIE]){id popularity genres tags{name rank} title{english romaji} startDate{year month day} trailer{id site}}}}'''
        k = 0
        for m in anilist(g, q=q, y=y)['Page']['media']:
            tr = m.get('trailer') or {}
            if tr.get('site') != 'youtube' or not m['startDate'].get('month') or 'Ecchi' in m['genres'] or k == n:
                continue
            k += 1
            t = m['title']['english'] or m['title']['romaji']
            out.append({'key': f"season-{y}-{q.lower()}-{m['id']}", 'type': 'season', 'kind': 'trailer', 'year': y, 'season': q, 'fame': 1, 'title': t,
                        'artist': '', 'show': '', 'tags': [], 'trailer': tr['id'], 'anilist': m['id'], 'pop': m['popularity'], 'date': m['startDate'],
                        'themes': [th for th, (_, v) in THEMES.items() if _fits(v, m)]})
    return out


# owner 2026-12-21: "do it by theme like fantasy or romance or action or isekai or overpowered"
THEMES = {'isekai': ('ISEKAI', dict(tag='Isekai')), 'romance': ('ROMANCE', dict(genre='Romance', no='Action')), 'action': ('ACTION', dict(genre='Action')),
          'fantasy': ('FANTASY', dict(genre='Fantasy', also='Adventure')), 'overpowered': ('OVERPOWERED MC', dict(names=[   # AniList has no such tag: hand-picked
              'One-Punch Man', 'Solo Leveling', 'Overlord', 'The Eminence in Shadow', 'Mob Psycho 100', 'MASHLE: MAGIC AND MUSCLES',
              'The Misfit of Demon King Academy', 'That Time I Got Reincarnated as a Slime', 'The Disastrous Life of Saiki K.',
              'Classroom of the Elite', 'Hellsing Ultimate']))}


def _fits(v, m):
    """does a season entry (AniList media) belong to the theme"""
    if v.get('no') in m['genres'] or (v.get('also') and v['also'] not in m['genres']):
        return False
    if v.get('names'):
        t = _base(m['title']['english'] or m['title']['romaji'])
        return any(t == _base(x) for x in v['names'])
    return v.get('genre') in m['genres'] or any(x['name'] == v.get('tag') and x['rank'] >= 60 for x in m.get('tags') or [])


def _base(t):
    """the franchise: 'SAKAMOTO DAYS Season 2' -> 'sakamoto days'"""
    t = re.split(r':| season | part | cour | \d+(st|nd|rd|th)? | movie| final|\s-\s', ' ' + t.lower() + ' ')[0]
    return re.sub(r' (i{1,3}|iv|v)$', '', re.sub(r'[^a-z0-9]+', ' ', t).strip())


def theme_anime(n=12):
    """well rated, well known anime per theme with an official trailer (one per franchise and theme), as entries of type 'theme'"""
    out = {}
    for th, (_, v) in THEMES.items():
        F = '{id popularity genres title{english romaji} startDate{year} trailer{id site}}'
        if v.get('names'):
            q = '{' + ''.join(f'a{i}:Media(search:{json.dumps(x)},type:ANIME,format_in:[TV,ONA,OVA]){F}' for i, x in enumerate(v['names'])) + '}'
            L = [x for x in anilist(q).values() if x]
        else:
            k = 'tag' if v.get('tag') else 'genre'
            L = anilist(f'''query($v:String){{Page(perPage:50){{media({k}:$v,type:ANIME,sort:POPULARITY_DESC,isAdult:false,averageScore_greater:74,
                format_in:[TV,ONA],status_in:[FINISHED,RELEASING]{',minimumTagRank:70' if k == 'tag' else ''}){F}}}}}''', v=v[k])['Page']['media']
            L = [m for m in L if v.get('no') not in m['genres'] and (not v.get('also') or v['also'] in m['genres'])]
        seen = set()
        for m in L:
            tr, t = m.get('trailer') or {}, m['title']['english'] or m['title']['romaji']
            if tr.get('site') != 'youtube' or 'Ecchi' in m['genres'] or _base(t) in seen or len(seen) == n:
                continue
            seen.add(_base(t))
            e = out.setdefault(m['id'], {'key': f"theme-{m['id']}", 'type': 'theme', 'kind': 'trailer', 'year': m['startDate']['year'], 'fame': 2, 'title': t,
                                         'artist': '', 'show': '', 'tags': [], 'trailer': tr['id'], 'anilist': m['id'], 'pop': m['popularity'], 'themes': []})
            e['themes'].append(th)
    return list(out.values())


def refresh_dates(items):
    """today's dates of season entries; one that left its season is dropped. No answer from AniList = no season list today."""
    now = {m['id']: m for m in anilist('query($i:[Int]){Page(perPage:50){media(id_in:$i){id season seasonYear popularity startDate{year month day}}}}',
                                       i=[s['anilist'] for s in items])['Page']['media']}
    return [{**s, 'date': now[s['anilist']]['startDate'], 'pop': now[s['anilist']]['popularity']} for s in items
            if s['anilist'] in now and (now[s['anilist']]['seasonYear'], now[s['anilist']]['season']) == (s['year'], s['season'])
            and now[s['anilist']]['startDate'].get('month')]


def date_text(d, today=None):
    t = f"{MONTH[d['month'] - 1][:3] if d.get('day') else MONTH[d['month'] - 1]}{' ' + str(d['day']) if d.get('day') else ''}"
    out = d.get('day') and dt.date(d['year'], d['month'], d['day']) <= (today or dt.date.today())
    return 'out now' if out else f'starts {t}' if d.get('day') else f'coming in {t}'


def pool():
    """reviewed clips: catalog entry + clip facts (asset, len, views)"""
    try:
        clips = json.load(open(POOL, encoding='utf-8'))['clips']
    except (OSError, ValueError, KeyError):
        clips = {}
    return [{**s, **clips[s['key']]} for s in catalog() if s['key'] in clips] + [{**c['info'], **c} for c in clips.values() if c.get('info')]


def _distinct(songs, n, by=('artist',), cap=1):
    out, c = [], {}
    for s in songs:
        ks = [(b, s[b]) for b in by if s.get(b)]
        if all(c.get(k, 0) < cap for k in ks):
            out.append(s)
            for k in ks:
                c[k] = c.get(k, 0) + 1
        if len(out) == n:
            break
    return out


# Owner 2026-12-28, after "Gurl nobody knows these lmao" under the girl group list (it opened with I AM THE BEST and Supernova): the very
# popular ones come first. K-pop lists so far: opened with How You Like That / APT. / Dynamite 21,000 views, Kill This Love / BOOMBAYAH
# 15,000, FANTASTIC BABY 4,700. HIT3 = people who do not follow the genre know it, HIT2 = every fan does; the card's title decides (also show names).
HIT3 = set("""Gangnam Style;APT.;How You Like That;DDU-DU DDU-DU;Kill This Love;Dynamite;Butter;Boy With Luv;Cupid;Pink Venom;BOOMBAYAH;Money;Seven;JUMP;Golden;Super Shy;LALISA;SOLO;Flower;Hype Boy;What is Love?;TT
Idol;Bling-Bang-Bang-Born;Shinunoga E-Wa;Racing into the Night;Lemon;PPAP;Usseewa;KICK BACK;NIGHT DANCER;Senbonzakura
Blue Bird;Gurenge;unravel;Guren no Yumiya;Shinzou wo Sasageyo!;Silhouette;The Rumbling;Kaikai Kitan;SPECIALZ;A Cruel Angel's Thesis;the WORLD;We Are!;CHA-LA HEAD-CHA-LA;ReawakeR
Naruto;One Piece;Attack on Titan;Demon Slayer;Jujutsu Kaisen;Dragon Ball;Death Note;Solo Leveling;Pokémon;Chainsaw Man;My Hero Academia;One-Punch Man""".replace('\n', ';').split(';'))
HIT2 = set("""Growl;Ring Ding Dong;I AM;ELEVEN;Savage;FANCY;OMG;LOVE DIVE;Magnetic;WANNABE;God's Menu;Next Level;BANG BANG BANG;LOVE SCENARIO
Gee;Soda Pop;Whiplash;CHEER UP;Feel Special;like JENNIE;ANTIFRAGILE
Show;Plastic Love;Stay With Me;New Genesis;IRIS OUT;Otonoke;Kaibutsu;Overdose;Pretender;The Brave;Hikaru Nara;crossing field;Haruka Kanata;Peace Sign;Sign;again;Cry Baby;Mixed Nuts;Tank!;departure!
Zankyosanka;BLOODY STREAM;Ao no Sumika;Butter-Fly;Rolling star;Mesmerizer;Zenzenzense;Imagination;COLORS;LOST IN PARADISE;DAN DAN Kokoro Hikareteku
Bleach;Hunter x Hunter;Tokyo Ghoul;SPY x FAMILY;Haikyuu!!;BLUE LOCK;Frieren;Fullmetal Alchemist: Brotherhood;Sword Art Online;DAN DA DAN;Your Name;OSHI NO KO;Neon Genesis Evangelion""".replace('\n', ';').split(';'))


HIT3_ARTIST = ('BTS', 'BLACKPINK', 'TWICE', 'FIFTY FIFTY')         # owner 2026-12-28: "most bts and blackpink songs and fifty fifty etc are pretty big": their famous ones

# owner 2026-12-29: "add these ranking songs but for anime openings or anime topics" (Zero Yen Otaku, instead of the stem edits)
SHONEN = ('Naruto', 'Naruto Shippuden', 'Bleach', 'ONE PIECE', 'Dragon Ball', 'JUJUTSU KAISEN', 'Demon Slayer', 'Attack on Titan', 'Black Clover', 'Tokyo Revengers', "JoJo's Bizarre Adventure",
          'My Hero Academia', 'Hunter x Hunter', 'Chainsaw Man', 'Fullmetal Alchemist: Brotherhood', 'Haikyuu!!', 'BLUE LOCK', 'MASHLE', 'Death Note')
HYPE = ('Guren no Yumiya', 'Shinzou wo Sasageyo!', 'The Rumbling', 'SPECIALZ', 'Kaikai Kitan', 'ReawakeR', 'Silhouette', 'BLOODY STREAM', 'Zankyosanka', 'crossing field', 'unravel', 'KICK BACK',
        'Bling-Bang-Bang-Born', 'Imagination', 'COLORS', 'Haruka Kanata', 'Cry Baby', 'Peace Sign', 'again', 'OVER THE TOP')


def tier(s):
    return 3 if s['title'] in HIT3 or (s['fame'] == 1 and s['artist'] in HIT3_ARTIST) else \
        2 if s['title'] in HIT2 or (s['type'] == 'kpop' and (s['fame'] == 1 or s['artist'] in HIT3_ARTIST)) else 0      # "big bands songs usually is known"


def hook_order(items):
    """the three biggest open (owner: "top big songs first, especially like everyone knows"), the fourth waits at the end, the rest gets less known in between. Among equals the
    order of `items` stays (longest not shown first): not the same opener every day."""
    L = sorted(items, key=lambda s: (-tier(s), -(s.get('pop') or 0), 0 if tier(s) == 3 else -(s.get('views') or 0)))
    return L[:3] + L[4:] + L[3:4]


# owner 2026-12-29 on the 21,000-view K-pop list ("this disagreement was good"): its comments are people who know every song but one ("never heard LOVE DIVE")
# and people who miss one ("where is Wrap Me In Plastic"). So a K-pop list is six songs everyone knows plus ONE people argue about.
KPOP_HITS = 6


def _lead(songs, n, by=('artist',), cap=1, hits=4):
    """n songs of `songs` (freshest first), at least `hits` of them really big ones when there are any"""
    if songs and songs[0]['type'] == 'kpop':
        hits = KPOP_HITS
    big = _distinct([s for t in (3, 2) for s in songs if tier(s) == t], hits, by, cap)
    ks = {s['key'] for s in big}
    return _distinct(big + [s for s in songs if s['key'] not in ks], n, by, cap)


def _spread(by_year, n):
    ys = sorted(by_year)
    return [ys[round(i * (len(ys) - 1) / (n - 1))] for i in range(n)]


def plans(songs, seed=1, last=None, today=None):
    """{id: plan}. last: {song key: last time used}: the songs unused for longest come first, then the famous ones."""
    rng, last, out = random.Random(seed), last or {}, {}
    season, themed = [s for s in songs if s['type'] == 'season'], [s for s in songs if s['type'] == 'theme']
    songs = [s for s in songs if s['type'] not in ('season', 'theme')]
    rng.shuffle(themed)
    rng.shuffle(songs)
    fresh = sorted(songs, key=lambda s: (last.get(s['key'], ''), s['fame']))
    op = [s for s in fresh if s['kind'] == 'op']
    G = {'anime': ('ANIME SONGS', 'Anime songs', [s for s in fresh if s['type'] == 'anime' and s['kind'] != 'ed']),
         'opening': ('ANIME OPENINGS', 'Anime openings', op),
         'jpop': ('JAPANESE SONGS', 'Japanese songs', [s for s in fresh if s['type'] == 'jpop' or (s['type'] == 'anime' and (s['year'] or 0) >= 2019 and s['kind'] != 'ed')]),
         'kpop': ('K-POP SONGS', 'K-pop songs', [s for s in fresh if s['type'] == 'kpop'])}

    def add(pid, kind, items, head, title, label='rank', q='know', tag='#anime'):
        if len(items) >= N and len({s['key'] for s in items[:N]}) == N:
            fixed = label in ('date', 'views') or kind in ('evolution', 'iconic', 'each_year')       # these have an order of their own
            if kind in ('evolution', 'iconic', 'each_year') and (tier(items[0]) < 2 or sum(tier(s) >= 2 for s in items[:3]) < 2):
                return                                       # it would open with songs nobody knows: no such list
            out[pid] = dict(id=pid, kind=kind, songs=items[:N] if fixed else hook_order(items[:N]), head=head, title=f'{title} 🔥 {tag}', label=label, q=q, hook=not fixed)

    for y, q in seasons(today):
        L = sorted([s for s in season if (s['year'], s['season']) == (y, q)], key=lambda s: -s['pop'])[:N]             # the most awaited first (a countdown until 2026-12-28)
        soon = season_start(y, q) > (today or dt.date.today())
        nm = f'{q} {y}'
        add(f"season_{'soon' if soon else 'now'}_{q.lower()}_{y}", 'season', L, ['MOST ANTICIPATED' if soon else 'BEST NEW', 'ANIME', f'OF {nm}' if soon else 'THIS SEASON'],
            f'Most anticipated anime of {nm.capitalize()}' if soon else f'New anime to watch this season ({nm.capitalize()})', label='date', q='watch')
        for th, (nm2, v) in THEMES.items():              # one theme of the season, when it has seven
            L = sorted([s for s in season if (s['year'], s['season']) == (y, q) and th in s.get('themes', [])], key=lambda s: -s['pop'])[:N]
            low = 'overpowered MC' if th == 'overpowered' else th
            add(f"season_{th}_{q.lower()}_{y}", 'season_theme', L, ['MOST ANTICIPATED' if soon else 'NEW', nm2, f'ANIME OF {nm}'],
                f"{'Most anticipated' if soon else 'New'} {low.upper()} anime of {nm.capitalize()}", label='date', q='watch')
    for th, (nm, _) in THEMES.items():
        L = sorted([s for s in themed if th in s['themes']], key=lambda s: last.get(s['key'], ''))
        top = [s for s in L if s in sorted(L, key=lambda s: -(s.get('pop') or 0))[:6]][:4]        # four of the six best known ones, always
        L = top + [s for s in L if s not in top]
        add(f'theme_{th}', 'theme', L, [nm, 'ANIME', 'YOU HAVE TO WATCH'], f"{'OVERPOWERED main character' if th == 'overpowered' else nm} anime you HAVE to watch", label='year', q='seen')
    for g, (H, T, L) in G.items():
        tag = TAG.get(g, '#anime')
        big = [s for s in L if s['fame'] == 1]
        by = ('artist', 'show')
        add(f'known_{g}', 'known', _lead(big, N, by), [H, 'EVERYONE', 'KNOWS'], f'{T} EVERYONE knows', tag=tag)
        add(f'skip_{g}', 'skip', _lead([s for s in L if s['fame'] <= 2], N, by), [H, 'NOBODY', 'SKIPS'], f'{T} NOBODY skips', q='skip', tag=tag)
    for pid, who, head, T, q in (
            ('childhood', lambda s: (s['year'] or 9999) <= 2010, ['ANIME OPENINGS', 'FROM YOUR', 'CHILDHOOD'], 'Anime openings from your CHILDHOOD', 'know'),
            ('newgen', lambda s: (s['year'] or 0) >= 2019, ['NEW GEN', 'ANIME OPENINGS', 'EVERYONE KNOWS'], 'New gen anime openings EVERYONE knows', 'know'),
            ('2010s', lambda s: 2010 <= (s['year'] or 0) <= 2019, ['2010s', 'ANIME OPENINGS', 'NOBODY SKIPS'], '2010s anime openings NOBODY skips', 'skip'),
            ('shonen', lambda s: s['show'] in SHONEN, ['SHONEN', 'ANIME OPENINGS', 'NOBODY SKIPS'], 'SHONEN anime openings NOBODY skips', 'skip'),
            ('chills', lambda s: s['title'] in HYPE, ['ANIME OPENINGS', 'THAT GIVE YOU', 'CHILLS'], 'Anime openings that give you CHILLS', 'best'),
            ('goat', lambda s: tier(s) == 3, ['THE GREATEST', 'ANIME OPENINGS', 'OF ALL TIME'], 'The GREATEST anime openings of all time', 'best')):
        L = _lead([s for s in op if who(s)], N, ('show',))                 # one per show, two where that gives no list
        add(f'opening_{pid}', 'topic', L if len(L) >= N else _lead([s for s in op if who(s)], N, ('show',), 2), head, T, q=q)
    kp = G['kpop'][2]
    for u, who in UNIT.items():
        L = _lead(sorted([s for s in kp if s['artist'] in who], key=lambda s: (last.get(s['key'], ''), s['artist'] != u, s['fame'])), N, ('key',))
        solo = any(s['artist'] != u for s in L[:N])
        big = sum(tier(s) >= 2 for s in L[:N]) >= 4             # else only fans know them ("Gurl nobody knows these"): then it asks for the favourite
        what = 'and solo songs' if solo else 'songs'
        add(f"artist_kpop_{re.sub(r'[^a-z0-9]+', '', u.lower())}", 'artist', L, [u.upper() if len(u) > 5 else u, what.upper(), 'EVERYONE KNOWS'] if big else ['THE BEST', u.upper() if len(u) > 5 else u, what.upper()],
            f'{u} {what} everyone knows' if big else f'The best {u} {what}', q='know' if big else 'best', tag=f"#{re.sub(r'[^a-z0-9]+', '', u.lower())} #kpop")
    for g, who, H in (('girls', GIRLS, 'GIRL GROUP'), ('boys', BOYS, 'BOY GROUP')):
        add(f'group_kpop_{g}', 'group', _lead(sorted([s for s in kp if s['artist'] in who and s['fame'] <= 2], key=lambda s: s['fame']), N, ('artist',)), [f'K-POP {H}', 'SONGS', 'EVERYONE KNOWS'],
            f'K-pop {H.lower()} songs EVERYONE knows', tag='#kpop')
    for g, who in GEN.items():
        add(f'gen_kpop_{g.lower()}', 'gen', _lead(sorted([s for s in kp if s['artist'] in who], key=lambda s: s['fame']), N, ('artist',), 1 if g != '3RD' else 2), [f'{g} GEN', 'K-POP SONGS', 'EVERYONE KNOWS'],
            f'{g.lower()} gen K-pop songs EVERYONE knows', tag='#kpop')
    for show in sorted({s['show'] for s in op}):
        L = _lead([s for s in op if s['show'] == show], N, ('key',))
        nm = "JoJo" if show.startswith('JoJo') else show
        slug = re.sub(r'\W+', '_', nm.lower()).strip('_')
        big = sum(s['fame'] == 1 for s in L) >= 3            # "everyone knows" only where that is true
        add(f'show_{slug}', 'show', L, [nm.upper(), 'OPENINGS', 'EVERYONE KNOWS'] if big else ['THE BEST', nm.upper(), 'OPENINGS'],
            f'{nm} openings EVERYONE knows' if big else f'The best {nm} openings', label='year', q='know' if big else 'best')
    for g, H, T, L in (('opening', 'ANIME OPENINGS', 'anime openings', op), ('kpop', 'K-POP', 'K-pop', G['kpop'][2]),
                       ('jpop', 'JAPANESE MUSIC', 'Japanese music', [s for s in fresh if s['type'] == 'jpop'])):
        by = {}
        for s in sorted(L, key=lambda s: (-tier(s), last.get(s['key'], ''), s['fame'])):      # the big song of each year
            if s['year']:
                by.setdefault(s['year'], []).append(s)
        tag = TAG.get(g, '#anime')
        if len(by) >= N:
            ev = [by[y][0] for y in _spread(by, N)]
            rg = f"{ev[0]['year']} - {ev[-1]['year']}"
            add(f'evolution_{g}', 'evolution', ev, ['EVOLUTION OF', H, rg], f'Evolution of {T} ({rg})', label='year', q='era', tag=tag)
            add(f'iconic_{g}', 'iconic', ev[::-1], ['MOST ICONIC', H, f"{ev[-1]['year']} - {ev[0]['year']}"],
                f"Most iconic {T if g != 'jpop' else 'Japanese songs'} ({ev[-1]['year']} - {ev[0]['year']})", label='year', q='best', tag=tag)
            for y in sorted(by, reverse=True):
                ys = range(y - N + 1, y + 1)
                if all(k in by for k in ys):
                    add(f'each_year_{g}_{ys[0]}', 'each_year', [by[k][0] for k in ys], [H, 'OF EACH YEAR', f'{ys[0]} - {y}'],
                        f"The best {'anime opening' if g == 'opening' else 'K-pop song' if g == 'kpop' else 'Japanese song'} of each year ({ys[0]} - {y})",
                        label='year', q='agree', tag=tag)
        for y, L2 in by.items():
            add(f'year_{g}_{y}', 'year', _lead(L2, N, ('show',) if g == 'opening' else ('artist',)), ['THE BEST', H, f'OF {y}'],
                f"The best {'anime openings' if g == 'opening' else 'K-pop songs' if g == 'kpop' else 'Japanese songs'} of {y}", q='best', tag=tag)
    A = [s for s in fresh if s['type'] == 'anime']
    add('endings', 'endings', _lead([s for s in A if s['kind'] == 'ed'], N, ('show',)), ['ANIME ENDINGS', 'NOBODY', 'SKIPS'], 'Anime ENDINGS nobody skips', q='skip')
    add('fight', 'fight', _lead([s for s in A if 'fight' in s['tags']], N, ('show',), 2), ['ANIME SONGS', 'THAT START', 'A FIGHT'], 'Anime songs that mean the FIGHT is starting', q='best')
    add('underrated', 'underrated', _distinct([s for s in A if 'underrated' in s['tags']], N, ('show',)), ['UNDERRATED', 'ANIME', 'OPENINGS'], 'Most UNDERRATED anime openings')
    # owner 2026-12-27: "anime everyone knows": the openings again, but the SHOW is the name on the card
    NAME = {'JUJUTSU KAISEN': 'Jujutsu Kaisen', 'ONE PIECE': 'One Piece', 'Naruto Shippuden': 'Naruto'}
    shown_ = [{**s, 'show': NAME.get(s['show'], s['show'])} for s in op]     # Naruto and Shippuden are one anime here
    named = lambda L: [{**s, 'title': s['show'], 'show': '', 'artist': ''} for s in L]  # noqa: E731
    big = _lead(named([s for s in shown_ if s['fame'] == 1]), N, ('title',))
    add('anime_known', 'anime', big, ['ANIME', 'EVERYONE', 'KNOWS'], 'Anime EVERYONE knows', q='seen')
    add('anime_must', 'anime', _lead(named([s for s in shown_ if s['fame'] <= 2]), N, ('title',)), ['ANIME YOU', 'HAVE TO SEE', 'BEFORE 2027' if (today or dt.date.today()) < dt.date(2027, 1, 1) else 'ONCE'],
        'Anime you HAVE to see once', q='seen')
    for g, H in (('kpop', 'K-POP VIDEOS'), ('jpop', 'JAPANESE SONGS')):
        # "over 1 BILLION views" is true for every clip in it; "most viewed on YouTube" was only the order of our own clips (until 2026-12-27)
        for v, txt in ((1e9, '1 BILLION'), (5e8, '500 MILLION'), (1e8, '100 MILLION')):
            L = _distinct([s for s in fresh if s['type'] == g and (s.get('views') or 0) >= v], N, ('artist',), 2)
            if len(L) >= N:
                add(f'most_viewed_{g}', 'most_viewed', sorted(L, key=lambda s: s['views']), [H, f'OVER {txt}', 'VIEWS'], f"{'K-pop videos' if g == 'kpop' else 'Japanese songs'} with over {txt} views",
                    label='views', q='best', tag=TAG[g])
                break
    return out


if __name__ == '__main__':
    P = plans(pool() if '--pool' in sys.argv else catalog())
    ks = [s['key'] for s in catalog()]
    assert len(ks) == len(set(ks)), [k for k in ks if ks.count(k) > 1]
    for i, p in P.items():
        print(f"{i:26s} {p['title']}\n{'':28s}" + ' | '.join(f"{s['title']} ({s['year']})" for s in p['songs']))
    print(len(P), 'formats,', len({p['kind'] for p in P.values()}), 'kinds,', len(ks), 'songs')
