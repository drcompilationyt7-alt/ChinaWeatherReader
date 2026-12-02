"""
K-pop idols in Christmas / winter looks: the photo pool of the K-pop Christmas idol quiz (themes.json kpop_xmas, format idol;
owner 2026-12-03, option 2 of the K-pop Christmas plan). Pool file: core/quiz/assets/kpop-xmas-idols.json (`idols`).

Source: the Kpop Wiki (kpop.fandom.com) file pages of official Christmas / winter releases (concept and teaser photos: TWICE 'Merry & Happy', Stray Kids 'Christmas EveL', aespa / Red Velvet 'Beautiful Christmas', the Winter SMTOWN
albums, EXO winter albums, NCT DREAM 'Candy' ...). Commons has almost no idol photos with a visible Christmas look (searched
2026-12-03: date matches only). The pictures are official promo photos (like the VTuber wiki portraits); the quiz shows them with
the idol's name, no link. A copy of every reviewed picture sits in core/quiz/assets/pop2/mirror (media.mirror_file, keyed by the
image URL), so the render never fetches from the wiki.

Every item: name (the stage name the quiz says), group, id, image (wiki file URL), page (wiki file page), release, source,
face {score, ref}: the identity check (core/quiz/idol_face.py: the main face matches the idol's Wikidata / Commons reference
portrait), difficulty (1-3, the plain idol quiz's scale), review 'ok' + reviewed date (only reviewed items reach the quiz).

Nightly growth: quiz_pool_grow.py category kpop_xmas_idol (light shard), only while a theme with this pool is in season (its date
window open or opening within 21 days); candidates are staged with thumbnails and reviewed like every other category.

    python core/quiz/kpop_xmas_idols.py search [--groups TWICE,aespa] --out cands.json     (list candidate files, no download)
"""
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, 'assets')
POOL_FILE = os.path.join(ASSETS, 'kpop-xmas-idols.json')
WIKI_API = 'https://kpop.fandom.com/api.php'
UA = 'AsianPopQuizRenderer/1.0 (quiz video renderer; python-urllib)'
SOURCE = 'Kpop Wiki (Fandom), official promo photo'

# group -> (Wikidata id, difficulty of its members, [(wiki name, quiz name)]): popular groups first. The wiki names a file
# '<Group> <Member> <Release> concept photo (n)'.
GROUPS = {
    'TWICE': ('Q20645861', 1, ['Nayeon', 'Jeongyeon', 'Momo', 'Sana', 'Jihyo', 'Mina', 'Dahyun', 'Chaeyoung', 'Tzuyu']),
    'aespa': ('Q100877982', 1, ['Karina', 'Giselle', 'Winter', 'Ningning']),
    'Stray Kids': ('Q46134670', 1, ['Bang Chan', 'Lee Know', 'Changbin', 'Hyunjin', 'Han', 'Felix', 'Seungmin', 'I.N']),
    'BTS': ('Q13580495', 1, ['RM', 'Jin', 'Suga', 'J-Hope', 'Jimin', 'V', 'Jungkook']),
    'BLACKPINK': ('Q25056945', 1, ['Jisoo', 'Jennie', 'Rosé', 'Lisa']),
    'NewJeans': ('Q113189277', 1, ['Minji', 'Hanni', 'Danielle', 'Haerin', 'Hyein']),
    'IVE': ('Q109375061', 2, ['Yujin', 'Gaeul', 'Rei', 'Wonyoung', 'Liz', 'Leeseo']),
    'LE SSERAFIM': ('Q111381707', 2, ['Sakura', 'Chaewon', 'Yunjin', 'Kazuha', 'Eunchae']),
    'SEVENTEEN': ('Q14524548', 2, ['S.Coups', 'Jeonghan', 'Joshua', 'Jun', 'Hoshi', 'Wonwoo', 'Woozi', 'DK', 'Mingyu', 'The8', 'Seungkwan',
                                   'Vernon', 'Dino']),
    'EXO': ('Q494717', 2, ['Xiumin', 'Suho', 'Lay', 'Baekhyun', 'Chen', 'Chanyeol', 'D.O.', 'Kai', 'Sehun']),
    'Red Velvet': ('Q17466114', 2, ['Irene', 'Seulgi', 'Wendy', 'Joy', 'Yeri']),
    'NCT': ('Q23725822', 2, ['Taeyong', 'Mark', 'Jaehyun', 'Doyoung', 'Ten', 'Yuta', 'Haechan', 'Jaemin', 'Jeno', 'Renjun', 'Chenle',
                             'Jisung', 'Johnny', 'Jungwoo', 'Taeil']),
    'SHINee': ('Q269836', 2, ['Onew', 'Key', 'Minho', 'Taemin']),
    "Girls' Generation": ('Q20153', 2, ['Taeyeon', 'Sunny', 'Tiffany', 'Hyoyeon', 'Yuri', 'Sooyoung', 'Yoona', 'Seohyun']),
    'ITZY': ('Q60732823', 2, ['Yeji', 'Lia', 'Ryujin', 'Chaeryeong', 'Yuna']),
    '(G)I-DLE': ('Q51885404', 2, ['Miyeon', 'Minnie', 'Soyeon', 'Yuqi', 'Shuhua']),
    'TXT': ('Q60550265', 2, ['Yeonjun', 'Soobin', 'Beomgyu', 'Taehyun', 'Hueningkai']),
    'ENHYPEN': ('Q99479445', 3, ['Jungwon', 'Heeseung', 'Jay', 'Jake', 'Sunghoon', 'Sunoo', 'Ni-ki']),
    'NMIXX': ('Q109307762', 3, ['Lily', 'Haewon', 'Sullyoon', 'Bae', 'Jiwoo', 'Kyujin']),
}
# NCT sub-units and the wiki's other spellings of a group at the start of a file name
GROUP_ALIASES = {'NCT': ['NCT DREAM', 'NCT 127', 'NCT U', 'WayV', 'NCT'], 'aespa': ['aespa', 'Aespa'],
                 "Girls' Generation": ["Girls' Generation", "Girls' Generation-TTS", "Girls' Generation-Oh!GG"], 'TXT': ['TXT', 'TOMORROW X TOGETHER']}
# the most-known members are easier (difficulty 1 in a difficulty-2 group)
EASY = {'Karina', 'Winter', 'Wonyoung', 'Yujin', 'Taeyeon', 'Hyunjin', 'Felix', 'Bang Chan', 'Jennie', 'Lisa', 'Jisoo', 'Rosé', 'Sana', 'Nayeon',
        'Tzuyu', 'Baekhyun', 'Kai', 'Taemin', 'Irene', 'Mingyu', 'Jungkook', 'V', 'Jimin'}
# a Christmas / winter release or photo set (searched after the member name in the file title). Season's greetings sets are not in:
# reviewed 2026-12-03, almost all of them are office / garden / beach themes without a Christmas look
RELEASE = re.compile(r'christmas|merry|santa|smcu|winter smtown|\bsmtown\b|\bcandy\b|miracles in december|sing for you|'
                     r'for life|\buniverse\b|dear santa|\bevel\b|holiday remix|\bsnow|winter (is coming|special|package)|\bxmas\b', re.I)
# not a Christmas look: summer 'Holiday Night', fashion 'Fall Winter' shoots, merch / DVD scans, magazine sets named for the month
NOT_RELEASE = re.compile(r'holiday night|fall.?winter|s cawaii|sense china|merch|dvd|packaging|album cover|cover art|track ?list|poster|'
                         r'scheduler|logo|banner|lyric|summer', re.I)
NOT_SOLO = re.compile(r'\bgroup\b|\bunit\b|\bwith\b|\.gif$|\.webm$', re.I)   # '&' is fine: TWICE 'Merry & Happy'
QUERY_WORDS = ['Christmas', 'Merry', 'Santa', 'SMCU', 'Winter SMTOWN', 'Candy', 'Miracles in December', 'Sing For You',
               'For Life', 'Universe', 'EveL', 'winter', 'snow']


def http_json(url, params, tries=4):
    params = dict(params, format='json')
    full = url + '?' + urllib.parse.urlencode(params)
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(full, headers={'User-Agent': UA}), timeout=40) as r:
                return json.load(r)
        except Exception:  # noqa: BLE001
            time.sleep(3 * (k + 1))
    return {}


def fetch(url, tries=4):
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA}), timeout=60) as r:
                return r.read()
        except Exception:  # noqa: BLE001
            time.sleep(3 * (k + 1))
    return None


def parse_title(title):
    """'File:TWICE Mina Merry & Happy concept photo (2).png' -> (group, member, release) when it is one idol's Christmas / winter photo."""
    t = title[5:] if title.startswith('File:') else title
    if NOT_RELEASE.search(t):
        return None
    for g, (_, _, members) in GROUPS.items():
        for alias in sorted(GROUP_ALIASES.get(g, [g]), key=len, reverse=True):
            if not t.lower().startswith(alias.lower() + ' '):
                continue
            rest = t[len(alias) + 1:]
            for m in sorted(members, key=len, reverse=True):
                if rest.startswith(m + ' '):
                    release = re.split(r'\s+(concept|teaser|promo|promotional|profile|photo|image|official)\b', rest[len(m) + 1:], 1, flags=re.I)[0].strip()
                    # 'Winter' is an aespa member: the season word must be in the release part, not the name
                    if RELEASE.search(release) and not NOT_SOLO.search(rest):
                        return g, m, release
            return None
    return None


def search(groups=None, words=None, pause=0.3, deadline=None):
    """{file title: (group, member, release)} from the wiki's file search ('<group> <word>')."""
    out = {}
    for g in groups or list(GROUPS):
        for w in words or QUERY_WORDS:
            if deadline and time.time() > deadline:
                return out
            for off in (0, 50):
                d = http_json(WIKI_API, {'action': 'query', 'list': 'search', 'srnamespace': 6, 'srlimit': 50, 'sroffset': off, 'srsearch': f'{g} {w}'})
                hits = (d.get('query') or {}).get('search') or []
                for h in hits:
                    p = parse_title(h['title'])
                    if p and p[0] == g:
                        out[h['title']] = p
                time.sleep(pause)
                if len(hits) < 50:
                    break
    return out


def image_info(titles, width=1280):
    """{title: {url, thumb, page, w, h}} (batches of 50)."""
    out = {}
    titles = list(titles)
    for i in range(0, len(titles), 50):
        d = http_json(WIKI_API, {'action': 'query', 'titles': '|'.join(titles[i:i + 50]), 'prop': 'imageinfo', 'iiprop': 'url|size',
                                 'iiurlwidth': width})
        q = d.get('query') or {}
        norm = {n['to']: n['from'] for n in q.get('normalized', [])}
        for p in (q.get('pages') or {}).values():
            ii = (p.get('imageinfo') or [{}])[0]
            if ii.get('url'):
                out[norm.get(p['title'], p['title'])] = {'url': ii['url'], 'thumb': ii.get('thumburl') or ii['url'],
                                                         'page': ii.get('descriptionurl'), 'w': ii.get('width'), 'h': ii.get('height')}
    return out


def clean_url(u):
    """Stable image URL (the wiki appends a cache-buster ?cb=...): the reuse key and the mirror key are this."""
    return re.sub(r'\?cb=\d+.*$', '', str(u or ''))


def difficulty(group, member):
    base = GROUPS[group][1]
    return 1 if member in EASY else base


def load_pool():
    try:
        return json.load(open(POOL_FILE, encoding='utf-8'))
    except Exception:  # noqa: BLE001
        return {'idols': []}


_wd = {}


def wikidata_members(group, member):
    """[(qid, P18 file)] of the group's members (Wikidata P463 = the group) named `member`: label / alias (en or mul) equal to the
    name, else ONE member whose name has it as a word ('Mark' -> 'Mark Lee'; two such members -> none)."""
    qid = GROUPS[group][0]
    if qid not in _wd:
        d = http_json('https://www.wikidata.org/w/api.php', {'action': 'query', 'list': 'search', 'srlimit': 50,
                                                             'srsearch': f'haswbstatement:P463={qid}'})
        ids = [h['title'] for h in (d.get('query') or {}).get('search', [])]
        ents = {}
        for i in range(0, len(ids), 50):
            e = http_json('https://www.wikidata.org/w/api.php', {'action': 'wbgetentities', 'ids': '|'.join(ids[i:i + 50]),
                                                                 'props': 'labels|aliases|claims', 'languages': 'en|mul'})
            ents.update(e.get('entities') or {})
            time.sleep(1)
        if ents:
            _wd[qid] = ents
    fold = lambda s: re.sub(r'[^a-z0-9]', '', re.sub(r'\s*\(.*\)', '', s.lower()))
    words = lambda s: {re.sub(r'[^a-z0-9]', '', w) for w in re.sub(r'\s*\(.*\)', '', s.lower()).replace('-', '').split()}
    exact, word = [], []
    for q, e in (_wd.get(qid) or {}).items():
        names = [v.get('value') or '' for v in (e.get('labels') or {}).values()]
        names += [a['value'] for al in (e.get('aliases') or {}).values() for a in al]
        img = [c['mainsnak']['datavalue']['value'] for c in (e.get('claims') or {}).get('P18', [])[:1]]
        row = (q, img[0] if img else None)
        if any(fold(n) == fold(member) for n in names if n):
            exact.append(row)
        elif any(fold(member) in words(n) for n in names if n):
            word.append(row)
    return exact or (word if len(word) == 1 else [])


def references(group, member):
    """Reference picture URLs for the face check, all of the SAME person as Wikidata says (2026-12-03: the live idol pool's 'Hyunjin
    (Stray Kids)' photo is Hyunjin of Loossemble, so a name match alone is not trusted): the member's Wikidata P18 portrait, the live
    idol pool's photos with that Wikidata id, then reviewed Christmas pool photos of the idol."""
    people = wikidata_members(group, member)
    qids = {q for q, _ in people}
    refs = ['https://commons.wikimedia.org/wiki/Special:FilePath/' + urllib.parse.quote(f.replace(' ', '_')) + '?width=800'
            for _, f in people if f]
    try:
        live = json.load(open(os.path.join(ASSETS, 'kpop-idols.json'), encoding='utf-8')).get('idols', [])
    except Exception:  # noqa: BLE001
        live = []
    refs += [i['image'] for i in live if i.get('wikidata') in qids and i['image'] not in refs]
    refs += [it['image'] for it in load_pool().get('idols', []) if it.get('group') == group and it.get('name') == member
             and it.get('review') == 'ok']
    return refs[:4]


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'search':
        gs = sys.argv[sys.argv.index('--groups') + 1].split(',') if '--groups' in sys.argv else None
        res = search(gs)
        out = sys.argv[sys.argv.index('--out') + 1] if '--out' in sys.argv else None
        if out:
            json.dump(res, open(out, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        print(json.dumps({'files': len(res)}))
    else:
        print(__doc__)
