#!/usr/bin/env python3
"""Ranking / list compilation from other creators' edits (Zero Yen Otaku, PROTOTYPE, 2026-10-24).

NOT wired into any rotation and never uploads. Study: core/edit/refs/ranking-compilation-study.md.

Format (measured on 4 the_snow00 references): 1080x1440 (3:4) canvas, the source edit (16:9) in a
band in the lower middle, a blurred copy of the same clip fills the frame, a 2-line title on top and a
numbered list (5 slots) that fills in as each entry starts (countdown #5, #4[, #3]; #2 / #1 stay blank);
2-3 entries in ~60 s, each a 15-35 s window of its source edit WITH THAT EDIT'S OWN AUDIO; short dip to
black between entries; no intro / outro. Credits: plain-text @handles in the description (no links).

Pipeline per entry (topic -> ranked entries -> source edit -> segment):
  1. search YouTube (yt-dlp, spare cookies, paced), title must name the entry, landscape, >= 720p,
     views / like gates, not a whole-fight AMV, no explicit words;
  2. download (small, one at a time, paced) and gate: watermark / handle / persistent overlay (OCR +
     static-edge logo map), burned-in subtitles, per-shot safety (NudeNet + SigLIP, hentai blocked);
  3. segment picker: the drop (energy jump on a beat) + motion + cut density, window of the target
     length, never more than MAX_SHARE of the source edit, never its intro / end card;
  4. character check: the entry's character (AniList art from the quiz pools, face crops + SigLIP
     name prompts vs the other list entries / same-show characters) must win the segment's frames;
  5. render: blurred-fill 3:4 layout, list overlay (optional on-screen credit), each edit's own audio
     loudness-normalised, dip to black between entries; description via describe().

    python core/edit/ranking_compilation.py --topic jjk_strongest --out <mp4>
"""
import argparse
import json
import os
import random
import re
import shutil
import unicodedata
import subprocess
import sys
import tempfile
import time
import urllib.parse

os.environ.setdefault('EDIT_THREADS', '4')           # library.Siglip torch threads
os.environ.setdefault('OMP_NUM_THREADS', '4')
import cv2
import numpy as np

cv2.setNumThreads(4)
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import library as L  # noqa: E402  (AnimeFaces, Siglip, face_crops, fetch_image, Cache, EXPLICIT_RE)
import char_refs  # noqa: E402

BANK_MARGIN = float(os.environ.get('RANKING_BANK_MARGIN') or 0.03)
BANK_MIN = float(os.environ.get('RANKING_BANK_MIN') or 0.0)
# a tagger distractor vote is overruled only when the bank prefers the target over THAT distractor by this much
ARB_MARGIN = float(os.environ.get('RANKING_ARB_MARGIN') or 0.03)
# ... and a tagger distractor vote on a frame WITHOUT a face counts only from this tag confidence (unknown target only)
ARB_TAG_MIN = float(os.environ.get('RANKING_ARB_TAG_MIN') or 0.7)


def L_max(a):
    return float(np.max(a)) if len(a) else -1.0
cf = L.cf             # clip_finder (NudeNet)
cj = L.cj             # clip_judge (safety prompts)

FONT = os.path.join(HERE, 'assets', 'fonts', 'Montserrat-Variable.ttf')
W, H, FPS = 1080, 1440, 30
BAND_Y = 590                     # top of the 16:9 clip band (ref: 0.41 of the height)
# Pacing = the references' (owner 2026-10-24: "longer so they can get the feel of the edit"):
# 2-3 entries revealed in ~60 s (#5, #4[, #3]); #2 / #1 stay blank (the comment hook).
REVEAL = (3, 3, 3, 2)            # 3 of the 4 references reveal 3 entries, one reveals 2
TOTAL = 59.5
# entry length: phrase-aligned windows of 18-24 s (3 entries) / 24-34 s (2), balanced (build -> balance)
MAX_CLEAN = 4                    # clean candidates per entry that go to the models (best one wins)
CHAR_MIN = 0.6                   # share of character-voting frames the entry's character must win
# voting frames a pass needs: 6 for the tagger and the reference bank (2026-10-25: a 4-vote bank pass called a Horimiya
# edit "Fragrant Flower"; every true bank pass of the survey had >= 6), 4 only for the old SigLIP fallback
MIN_VOTES = {'wd_tagger': 6, 'tagger_open+bank': 6, 'siglip_art': 4, 'tagger_open+art_margin': 4}
OFFLIST_MIN = 0.6                # tagger prob of an off-list character that counts against the target
OWN_RUN_S = 6.0                 # another character owning this many continuous seconds of a window rejects it
OWN_SHARE = 1 / 3                # ... or this share of the window's frames
SHORT_EDIT_S = 45.0              # owner 2026-11-01: an edit this short is used nearly whole (0.5 s off each end; refs 9-60 s)
SHORT_SEC_MIN = 12.0             # ... and may give a section this short (the 18 s minimum is for cuts of longer edits)
MAX_SHARE = 0.85                 # never the whole edit (its intro / end card stay out), see the study's risk part
# owner 2026-10-27: high-view edits only, >= 6 months old (quality is proven by the audience)
MIN_VIEWS, MIN_LIKE_RATIO = 100_000, 0.015
MIN_AGE_DAYS = 180
MAX_SRC_DUR = 420                # owner 2026-10-28: long edits too; every section is checked on its own (character, gates)
COOKIES = os.environ.get('YT_SPARE_COOKIES', os.path.join(os.path.expanduser('~'), 'yt-cookies.txt'))
PACE_S = float(os.environ.get('RANKING_PACE_S') or 20)   # between YouTube requests (shared spare account); slow local loop: 60

# ---------------------------------------------------------------- topics
# The topic library lives in core/edit/refs/ranking-topics.json (owner-editable; rank 1 = best / strongest), loaded and
# sanity-checked by ranking_topics.py (power lists: canon 'above' pairs + pins; fan lists: AniList favourites; genre lists:
# AniList score). 'chars' = AniList names; genre (kind 'anime') entries list the show's main characters (any of them,
# or any other character of that show, counts as the show).
import ranking_topics as RT  # noqa: E402

TOPICS = RT.load()


def entry_tags(topics=None):
    """AniList character name -> the danbooru tag its topic entry names (single-character entries + couple members)."""
    out = {}
    try:
        for T in (topics or TOPICS).values():
            for e in T.get('entries') or []:
                for m in [e] + list(e.get('members') or []):
                    if len(m.get('chars') or []) == 1 and m.get('tags'):
                        out.setdefault(m['chars'][0], m['tags'][0])
    except Exception:  # noqa: BLE001  (no topics: the name-built tags only)
        pass
    return out


def register_wikis(judge, entry, others=()):
    """Tell the judge which Fandom wiki holds each character's reference pictures (char_refs.Bank)."""
    for e in [entry, *others]:
        for c in e.get('chars') or []:
            if e.get('wiki'):
                judge.wiki.setdefault(c, e['wiki'])
            if e.get('kind', 'character') != 'anime' and len(e.get('chars') or []) == 1:
                judge.alias.setdefault(c, e.get('search'))
            if len(e.get('chars') or []) == 1 and e.get('tags'):
                judge.tags.setdefault(c, e['tags'][0])

# ---------------------------------------------------------------- helpers


MIN_FREE_GB = float(os.environ.get('RANKING_MIN_FREE_GB') or 5.2)   # owner rule; low-memory mode: 1.5


def wait_ram(what, need=MIN_FREE_GB, max_wait=6 * 3600):
    """Block until >= `need` GB RAM is available (owner rule for heavy local work)."""
    import psutil
    t0 = time.time()
    while psutil.virtual_memory().available / 2 ** 30 < need:
        if time.time() - t0 > max_wait:
            raise SystemExit(f'not enough free RAM for {what}')
        log(f'waiting for {need} GB free RAM before {what} '
            f'({psutil.virtual_memory().available / 2 ** 30:.1f} GB now)')
        time.sleep(60)


def idle():
    try:
        import psutil
        # children (ffmpeg) inherit it; MINE_PRIORITY (scripts/local-mine.py LOCAL_MINE_PRIORITY): idle (default) | below | normal
        psutil.Process().nice({'below': psutil.BELOW_NORMAL_PRIORITY_CLASS, 'normal': psutil.NORMAL_PRIORITY_CLASS}.get(
            os.environ.get('MINE_PRIORITY') or 'idle', psutil.IDLE_PRIORITY_CLASS))
    except Exception:
        pass


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


def ytdlp(args, timeout=600, no_cookies=False):
    cmd = [sys.executable, '-m', 'yt_dlp', '--no-warnings', '-q', '--js-runtimes', 'node' if shutil.which('node') else 'deno', '--cookies', COOKIES] + args
    if no_cookies:
        i = cmd.index('--cookies')
        del cmd[i:i + 2]
    # owner 2026-11-08 "can you limit the network in downloading": the slow loop caps the download speed (yt-dlp
    # --limit-rate, e.g. 1M = 1 MB/s); searches / metadata are tiny and unaffected
    if os.environ.get('RANKING_DL_RATE'):
        cmd[5:5] = ['--limit-rate', os.environ['RANKING_DL_RATE']]
        timeout = max(timeout, 1800)
    r = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout)
    if r.stderr and re.search(r'confirm you.re not a bot|sign in to confirm|HTTP Error 429|rate.?limit', r.stderr, re.I):
        log('yt-dlp:', r.stderr.strip()[-300:])            # the local miner's bot check reads this (back-off)
    elif not r.stdout.strip():
        log(f'yt-dlp: nothing (exit {r.returncode}):', r.stderr.strip()[-300:])
    return r.stdout


_last = [0.0]


def mining_busy():
    """True while a GitHub pool-mining run (same spare YouTube account) is queued / running (never inside that run)."""
    if os.environ.get('GITHUB_ACTIONS') == 'true':
        return False
    # 2026-11-15: only a RANKING night uses the spare account (ranking-pool-mine.yml is the only workflow with
    # YT_SPARE_COOKIES); a quiz / sound / slow-mo night blocked the local miner for hours for nothing
    def gh(*args):
        return subprocess.run(['gh', *args], capture_output=True, text=True, timeout=60, cwd=ROOT).stdout or ''
    try:
        runs = json.loads(gh('run', 'list', '--workflow', 'pool-mine-nightly.yml', '-L', '3', '--json',
                             'status,createdAt,databaseId') or '[]')
        for x in runs:
            if x.get('status') not in ('in_progress', 'queued', 'waiting', 'pending'):
                continue
            jobs = [j.get('name') or '' for j in (json.loads(gh('run', 'view', str(x['databaseId']), '--json', 'jobs')
                                                              or '{}').get('jobs') or [])
                    if j.get('conclusion') != 'skipped']          # the other pools' jobs show up as skipped
            mine = [n for n in jobs if re.search(r'ranking|quiz|sound|slow', n, re.I) and not re.search(r'pick|rotation', n, re.I)]
            if mine:
                if any(re.search(r'ranking', n, re.I) for n in mine):
                    return True
                continue
            # not started yet: tonight's pool from MINE_WEEK (repo variable, UTC weekday of the run)
            week = dict(p.split(':') for p in (gh('variable', 'get', 'MINE_WEEK').strip() or
                                               'mon:sound,tue:slowmo,wed:ranking,thu:sound,fri:quiz,sat:slowmo,sun:quiz').split(',')
                        if ':' in p)
            day = time.strftime('%a', time.strptime(x['createdAt'][:10], '%Y-%m-%d')).lower()[:3]
            if week.get(day, 'ranking') == 'ranking':
                return True
        return False
    except Exception:
        return False


def pace():
    while mining_busy():
        log('GitHub pool mining is running on the spare account: waiting before the next YouTube request')
        time.sleep(300)
    w = _last[0] + PACE_S - time.time()
    if w > 0:
        time.sleep(w)
    _last[0] = time.time()


YT_CACHE = [None]          # dir for cached search / info JSON (set by build), 7-day reuse
AVOID = {}                 # mine --avoid: source id -> [(a, b)] seconds a review flagged (a name sting, credits, another lead)
PREFER = set()             # --prefer: source ids the owner approved in an earlier review (rank bonus)
OFFLINE = [False]          # --offline: only cached searches / infos / downloads (no YouTube requests)


def _cached(key, fn):
    if YT_CACHE[0]:
        p = os.path.join(YT_CACHE[0], re.sub(r'[^A-Za-z0-9_-]+', '_', key)[:120] + '.json')
        if os.path.exists(p) and time.time() - os.path.getmtime(p) < 7 * 86400:
            return json.load(open(p, encoding='utf-8'))
    if OFFLINE[0]:
        return None
    v = fn()
    if YT_CACHE[0] and v:
        os.makedirs(YT_CACHE[0], exist_ok=True)
        json.dump(v, open(p, 'w', encoding='utf-8'), ensure_ascii=False)
    return v


def cached_infos():
    """Every cached full info (song popularity: the same song used by several editors)."""
    if not YT_CACHE[0] or not os.path.isdir(YT_CACHE[0]):
        return []
    out = []
    for f in os.listdir(YT_CACHE[0]):
        if f.startswith('i_'):
            try:
                out.append(json.load(open(os.path.join(YT_CACHE[0], f), encoding='utf-8')))
            except Exception:
                pass
    return [x for x in out if x]


def search(q, n=40):
    def run():
        pace()
        out = ytdlp(['--flat-playlist', '-J', f'ytsearch{n}:{q}'])
        try:
            return (json.loads(out or 'null') or {}).get('entries') or []
        except ValueError:
            return []
    return _cached(f's_{q}_{n}', run)


def full_info(vid, need=()):
    """need: keys an older cached info may lack (e.g. 'chapters', kept since 2026-11-15): such an info is fetched again"""
    if need and YT_CACHE[0] and not OFFLINE[0]:
        p = os.path.join(YT_CACHE[0], re.sub(r'[^A-Za-z0-9_-]+', '_', f'i_{vid}')[:120] + '.json')
        try:
            if os.path.exists(p) and any(k not in json.load(open(p, encoding='utf-8')) for k in need):
                os.remove(p)
        except (OSError, ValueError):
            pass

    def run():
        pace()
        out = ytdlp(['-J', '--skip-download', f'https://www.youtube.com/watch?v={vid}'])
        try:
            d = json.loads(out)
        except ValueError:
            return None
        if not isinstance(d, dict):
            return None
        keep = ('id', 'title', 'description', 'tags', 'channel', 'uploader', 'uploader_id', 'channel_id', 'view_count',
                'like_count', 'width', 'height', 'duration', 'upload_date', 'license', 'chapters')
        return {k: d.get(k) for k in keep}
    return _cached(f'i_{vid}', run)


def download(info, dest_dir):
    os.makedirs(dest_dir, exist_ok=True)
    p = os.path.join(dest_dir, info['id'] + '.mp4')
    if os.path.exists(p):
        return p
    if OFFLINE[0]:
        return None
    pace()
    # h264 (avc1) first: an AV1 download could not be decoded by OpenCV on the runner (2026-10-26 run 40247085474:
    # 0 frames -> crash on the first entry); other codecs only as a fallback, re-encoded when unreadable
    # a vertical Short (owner 2026-11-19) is 720-1080 px WIDE (its height is 1280-1920)
    ytdlp(['-f', 'bv*[vcodec^=avc1][height<=1080][height>=720]+ba/bv*[vcodec^=avc1][width<=1080][width>=720][height>1080]+ba/'
                 'bv*[height<=1080][height>=720]+ba/bv*[width<=1080][width>=720][height>1080]+ba/'
                 'b[height<=1080][height>=720]/b[width<=1080][width>=720][height>1080]', '-S', 'vcodec:h264',
           '--merge-output-format', 'mp4',
           '-o', p, f'https://www.youtube.com/watch?v={info["id"]}'], timeout=900)
    if not os.path.exists(p):
        return None
    return p if ensure_decodable(p) else None


def ensure_decodable(p):
    """True when OpenCV reads frames from `p`; else re-encode it to h264 once (ffmpeg), else delete it (False)."""
    def readable(x):
        cap = cv2.VideoCapture(x)
        ok = sum(bool(cap.read()[0]) for _ in range(5)) >= 3
        cap.release()
        return ok
    if readable(p):
        return True
    tmp = p + '.h264.mp4'
    log(f'{os.path.basename(p)}: OpenCV cannot decode it (AV1 / VP9?), re-encoding to h264')
    r = subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', p, '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18',
                        '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '192k', tmp], capture_output=True, timeout=1200)
    if r.returncode == 0 and os.path.exists(tmp) and readable(tmp):
        os.replace(tmp, p)
        return True
    for x in (p, tmp):
        try:
            os.remove(x)
        except OSError:
            pass
    log(f'{os.path.basename(p)}: undecodable, skipped')
    return False


def no_amv(qs):
    """Owner 2026-11-01: never SEARCH for AMVs ('edits are more edit-heavy'); an AMV an edit search finds is still taken.
    'x amv edit' / 'x amv' -> 'x edit' (dropped when that query is already there)."""
    out = []
    for q in qs:
        if re.search(r'\bamvs?\b', q, re.I):
            q = re.sub(r'\bamvs?\b', 'edit', q, flags=re.I)
            q = re.sub(r'\s+', ' ', re.sub(r'\b(edit)(\s+edit)+\b', r'\1', q, flags=re.I)).strip()
        if q not in out:
            out.append(q)
    return out


def queries(entry):
    """the entry's own queries + the plain "<character> edit" / "<anime> edit" searches (owner 2026-10-27);
    an anime search still needs the character's name in the title (prefilter). No AMV searches (no_amv)."""
    q = no_amv(entry['q'])
    for x in (entry.get('search') or entry['name'], entry.get('anime')):
        if x and f'{x.lower()} edit' not in q:
            q.append(f'{x.lower()} edit')
    return q


COMMON_WORDS = {'another', 'world', 'flower', 'voice', 'silent', 'tokyo', 'grand', 'dreaming', 'fighting', 'basketball', 'starting',
                'ultra', 'romantic', 'blessing', 'wonderful', 'jobless', 'reincarnation', 'promised', 'fragrant', 'blooms', 'dignity',
                'entertainment', 'district', 'april', 'maxim', 'crybaby', 'ghoul', 'season', 'attack', 'demon', 'slayer', 'hunter',
                'piece', 'slime', 'solo', 'level', 'leveling', 'darling', 'kaisen', 'saga', 'neverland', 'tensei'}
SHORT_FORMS = {'jujutsu kaisen': ['jjk'], 'demon slayer': ['kimetsu no yaiba'], 'attack on titan': ['aot', 'shingeki'],
               'hunter x hunter': ['hxh'], 'that time i got reincarnated as a slime': ['tensura'], 're:zero': ['rezero', 're zero'],
               'kaguya-sama': ['kaguya'], 'darling in the franxx': ['franxx'], "kuroko's basketball": ['kuroko'],
               'mushoku tensei': ['mushoku'], 'tokyo ghoul': ['tokyo ghoul'], 'one piece': ['one piece']}


def anime_words(entry):
    """Ways a title names the entry's anime: its main title as a phrase ('Jujutsu Kaisen', 'Blue Lock', 'Your lie in April'),
    a distinctive first word ('jujutsu', 'kimetsu', 'gintama'; never a common word like 'world' / 'another') and known
    short forms ('jjk', 'aot', 'franxx')."""
    a = (entry.get('anime') or '').lower()
    main = re.split(r'\s*(?::|\s-|\s(?:season|part)\b|\s\d)', a)[0].strip()
    main = re.sub(r'^the\s+', '', main)
    out = [main] if len(main) >= 5 and main not in COMMON_WORDS else []
    first = re.findall(r"[a-z0-9']+", main)[:1]
    if first and len(first[0]) >= 5 and first[0] not in COMMON_WORDS | {'daily', 'dragon', 'violet', 'rascal', 'misfit', 'steins', 'hajime'}:
        out.append(first[0])
    out += [x for k, v in SHORT_FORMS.items() if k in a for x in v]
    return list(dict.fromkeys(out))


def alias_hit(a, t):
    """An entry alias (a regex) found in a title, starting at a word start: 2026-11-17 the alias 'eren' matched inside
    'Fri-eren' and a Frieren edit was filed as Eren / Attack on Titan. Suffixes stay free ("titans", "eren's").
    2026-11-19: never inside a number either - Zero Two's '02' matched 'New Year 2026 MEP' (filed as Darling in the Franxx)."""
    return re.search(r'(?<![a-z0-9])(?:' + a + r')(?![0-9])', t, re.I) is not None


def prefilter(e, entry, min_views=None):
    """Flat search entry -> (ok, reason)."""
    # NFKC: edit titles in styled letters ('𝐆𝐎𝐉𝐎 𝐒𝐀𝐓𝐎𝐑𝐔', '𝙅𝙐𝙅𝙐𝙏𝙎𝙐 𝙆𝘼𝙄𝙎𝙀𝙉') read as plain text (2026-11-01)
    t = unicodedata.normalize('NFKC', e.get('title') or '')
    if L.EXPLICIT_RE.search(t):
        return False, 'explicit'
    if not any(alias_hit(a, t) for a in entry['alias']):
        # owner 2026-10-31 ("search anime edit, there are lots of sources"): a title that names the anime is enough; every
        # section is checked for the entry's character, and titles naming the character are downloaded first
        if not any(re.search(r'(?<![a-z0-9])' + re.escape(w) + r'(?![a-z0-9])', t, re.I) for w in anime_words(entry)):
            return False, 'title_no_name'
    if any(re.search(p, t, re.I) for p in entry.get('cross') or []):
        return False, 'crossover'          # names another library show (ranking_pool.mine_library sets 'cross')
    d = e.get('duration') or 0
    if not 12 <= d <= entry.get('max_dur', MAX_SRC_DUR):
        return False, f'dur_{d}'
    # owner 2026-11-14: the owner's editors (--prefer ids, e.g. Mila + Purgify) have good edits with smaller audiences; the
    # 100K view bar rejected almost all of them (the 11-13 'editors first' run downloaded none) -> the permit bar for them
    floor = PERMIT_MIN_VIEWS if e.get('id') in PREFER else (MIN_VIEWS if min_views is None else min_views)
    if _style_editor(e):
        floor = 0                          # owner 2026-11-15: the approved editors are human-checked, any upload counts
    if (e.get('view_count') or 0) < floor:
        return False, 'views'
    if re.search(r'twixtor clips|clips for edit|scene ?pack|raw clips', t, re.I) or (
            re.search(r'free clips', t, re.I) and not re.search(r'\bamv\b|\[\s*edit|\bedit\s*[/\]|]', t, re.I)):
        return False, 'clip_pack'          # raw clip packs for editors; an "[Edit/AMV] [+Free Clips]" title is an edit
    if re.search(r'\b(full fight|compilation|ranking|tier ?list|top \d+)\b', t, re.I):
        return False, 'not_an_edit'        # raw fight footage or another list
    if re.search(r'\b(vs\.?|versus)\b', t, re.I) and entry.get('solo', True):
        return False, 'not_solo_edit'      # a vs-fight edit: not "an edit of X" (the library takes it, owner 2026-10-31)
    # owner 2026-11-12 ("that is not even a edit ... we want edits", on "Overlord IV - Opening | HOLLOW HUNGER | Crunchyroll"):
    # official uploads (openings / endings / trailers / episodes from the studio or streaming channels) are not fan edits, and
    # a source must look like an edit in the style of the owner references - every approved source so far had an edit marker
    if OFFICIAL_CH_RE.search(e.get('channel') or e.get('uploader') or '') or OFFICIAL_T_RE.search(t):
        return False, 'official_not_edit'
    if not EDIT_MARK_RE.search(t) and not _style_editor(e):
        return False, 'no_edit_marker'     # the owner's reference editors only post edits: no marker needed
    return True, ''


_STYLE_IDS = []


def _style_editor(e):
    """True for an upload of one of the owner's reference editors (refs/ranking-style-refs.json channels)."""
    if not _STYLE_IDS:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'refs', 'ranking-style-refs.json'), encoding='utf-8') as f:
                ch = json.load(f).get('channels') or {}
        except (OSError, ValueError):
            ch = {}
        _STYLE_IDS.append(({k.lower() for k in ch}, {v.strip().lower() for v in ch.values()}))
    ids, names = _STYLE_IDS[0]
    return (str(e.get('channel_id') or e.get('uploader_id') or '').lower() in ids
            or str(e.get('channel') or e.get('uploader') or '').strip().lower() in names)


OFFICIAL_CH_RE = re.compile(r'crunchyroll|funimation|aniplex|muse ?(asia|indonesia)?\b|ani-?one|netflix|toho animation|'
                            r'kadokawa|tv ?tokyo|bandai|toei animation|mappa|ufotable|pony ?canyon|king ?amusement|'
                            r'avex|sony music|hidive|viz media|medialink|anime ?(times|news)|tms ?entertainment', re.I)
OFFICIAL_T_RE = re.compile(r'\b(opening|ending|op|ed|ncop|nced)\s*\d*\s*[|\-–(\[]|\b(creditless|non-?credit|official '
                           r'(trailer|video|clip|pv)|trailer|teaser|\bpv\s*\d*\b|episode \d+|ep\.? ?\d+ (clip|preview)|'
                           r'(opening|ending) (theme|full|song)|full (opening|ending))\b|^\s*[^|]+-\s*(opening|ending)\b', re.I)
EDIT_MARK_RE = re.compile(r'\b(edit|edits|editz|amv|mmv|4k|twixtor|flow|velocity|badass|aura|cc|quick ?edit)\b|「|」|\[|\]',
                          re.I)


def info_gate(info):
    if not info:
        return False, 'no_info'
    w, h = info.get('width') or 0, info.get('height') or 0
    # owner 2026-11-19: Shorts edits (9:16) are fine too; render_entry gives a vertical edit its own panel
    if min(w, h) < 720:
        return False, f'res_{min(w, h)}'
    v, lk = info.get('view_count') or 0, info.get('like_count') or 0
    # owner 2026-11-15: the owner's approved editors (PREFER) are human-checked: the like ratio does not drop their edits
    if v and lk and lk / v < MIN_LIKE_RATIO and info.get('id') not in PREFER:
        return False, f'like_ratio_{lk / v:.3f}'
    if L.EXPLICIT_RE.search(' '.join([info.get('title') or '', info.get('description') or '', ' '.join(info.get('tags') or [])])):
        return False, 'explicit_meta'
    up = info.get('upload_date')
    if not up or (time.time() - time.mktime(time.strptime(up, '%Y%m%d'))) / 86400 < MIN_AGE_DAYS:
        return False, 'too_new'
    return True, ''


# ---------------------------------------------------------------- analysis of a downloaded edit

def decode(path, step=0.5, width=448):
    """Frames every `step` s (resized), full-video cut list (hist diff at 10 fps)."""
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    every = max(1, int(round(fps * step)))
    frames, motion, cuts, prev_h, prev_g = {}, [], [], None, None
    i = 0
    while True:
        ok = cap.grab()
        if not ok:
            break
        if i % max(1, int(round(fps / 10))) == 0 or i % every == 0:
            ok, f = cap.retrieve()
            if not ok:
                break
            t = i / fps
            if i % every == 0:
                frames[round(t, 3)] = cv2.resize(f, (width, int(f.shape[0] * width / f.shape[1])))
            s = cv2.resize(f, (96, 54))
            g = cv2.cvtColor(s, cv2.COLOR_BGR2GRAY).astype(np.float32)
            hh = cv2.normalize(cv2.calcHist([cv2.cvtColor(s, cv2.COLOR_BGR2HSV)], [0, 1], None, [16, 8],
                                            [0, 180, 0, 256]), None).flatten()
            if prev_h is not None:
                d = 1 - cv2.compareHist(prev_h, hh, cv2.HISTCMP_CORREL)
                if d > 0.45:
                    cuts.append(t)
                motion.append((t, float(np.abs(g - prev_g).mean())))
            prev_h, prev_g = hh, g
        i += 1
    return {'fps': fps, 'dur': n / fps, 'frames': frames, 'motion': motion, 'cuts': cuts}


def content_box(frames):
    """Letterbox-free box (x0, y0, x1, y1) in 0-1 from the mean brightness / variance."""
    if not frames:
        return (0, 0, 1, 1)
    st = np.stack([cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in list(frames.values())[::4]]).astype(np.float32)
    m = st.mean(0) + st.std(0)
    rows, cols = np.where(m.mean(1) > 14)[0], np.where(m.mean(0) > 14)[0]
    h, w = m.shape
    if not len(rows) or not len(cols):
        return (0, 0, 1, 1)
    return (cols[0] / w, rows[0] / h, (cols[-1] + 1) / w, (rows[-1] + 1) / h)


_OCR = [None]


def ocr(img):
    if _OCR[0] is None:
        from rapidocr_onnxruntime import RapidOCR
        _OCR[0] = RapidOCR()
    h, w = img.shape[:2]
    res, _ = _OCR[0](img)
    out = []
    for box, txt, conf in res or []:
        conf = float(conf)           # 2026-11-27: some rapidocr builds (Kaggle) return the score as a string
        if conf < 0.6 or len(txt.strip()) < 2:
            continue
        xs = [p[0] / w for p in box]
        ys = [p[1] / h for p in box]
        out.append((txt.strip(), [min(xs), min(ys), max(xs), max(ys)]))
    return out


HANDLE_RE = re.compile(r'@\w|tik ?tok|instagram|\bIG\b|\byt\b|\.com|subscribe|edit(s|z)?\s*by|\bcc\s*[:@]',
                       re.I)


def text_scan(ana, cbox):
    """OCR every 0.5 s: persistent overlays (same box in many frames / several shots), handles,
    subtitle lines (bottom band, sentence-like, changing), per-time text coverage."""
    ts = sorted(ana['frames'])
    cuts = np.array(ana['cuts'] + [1e9])
    per_t, groups, subs, handles = {}, [], [], []
    for t in ts:
        boxes = ocr(ana['frames'][t])
        per_t[t] = boxes
        shot = int(np.searchsorted(cuts, t))
        for txt, b in boxes:
            if HANDLE_RE.search(txt):
                handles.append((t, txt))
            for g in groups:
                if L.iou(g['box'], b) > 0.4:
                    g['n'] += 1
                    g['shots'].add(shot)
                    g['texts'].add(txt.lower())
                    break
            else:
                groups.append({'box': b, 'n': 1, 'shots': {shot}, 'texts': {txt.lower()}})
            # subtitles: bottom part of the picture, centred, wide-ish, sentence-like
            cy0, cy1 = cbox[1], cbox[3]
            rel_y = (b[1] - cy0) / max(1e-3, cy1 - cy0)
            if rel_y > 0.72 and abs((b[0] + b[2]) / 2 - 0.5) < 0.12 and (b[2] - b[0]) > 0.18 and ' ' in txt and len(txt) >= 8:
                subs.append(t)
    n = max(1, len(ts))
    def mark_sized(b):              # a watermark / handle is small; lyric typography is big
        return (b[2] - b[0]) * (b[3] - b[1]) <= 0.03 and (b[3] - b[1]) <= 0.08

    persistent = [g for g in groups if mark_sized(g['box']) and max(len(t) for t in g['texts']) >= 3 and (
                  (g['n'] >= 0.3 * n and len(g['shots']) >= 3)
                  or (len(g['shots']) >= 3 and len(g['texts']) <= 2 and g['n'] >= 4))]
    return {'per_t': per_t, 'persistent': [{'box': [round(v, 3) for v in g['box']], 'n': g['n'],
                                            'shots': len(g['shots']), 'text': sorted(g['texts'])[:3]} for g in persistent],
            'handles': handles[:10], 'handle_t': sorted({t for t, _ in handles}), 'subs': subs}


def logo_scan(ana, cbox):
    """Non-text logos: edge pixels present in >= 75 % of shots, logo-sized, inside the picture."""
    cuts = np.array(ana['cuts'] + [1e9])
    by_shot = {}
    for t, f in ana['frames'].items():
        by_shot.setdefault(int(np.searchsorted(cuts, t)), []).append(f)
    if len(by_shot) < 5:
        return []
    acc = None
    for fr in by_shot.values():
        g = cv2.cvtColor(fr[len(fr) // 2], cv2.COLOR_BGR2GRAY)
        e = (cv2.morphologyEx(g, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)) > 40).astype(np.float32)
        acc = e if acc is None else acc + e
    P = acc / len(by_shot)
    var = np.stack([cv2.cvtColor(fr[len(fr) // 2], cv2.COLOR_BGR2GRAY).astype(np.float32)
                    for fr in by_shot.values()]).std(0)
    h, w = P.shape
    mask = (P >= 0.75).astype(np.uint8)
    x0, y0, x1, y1 = cbox
    pad = 0.02
    mask[:, :int((x0 + pad) * w)] = 0
    mask[:, int((x1 - pad) * w):] = 0
    mask[:int((y0 + pad) * h), :] = 0
    mask[int((y1 - pad) * h):, :] = 0
    mask = cv2.dilate(mask, np.ones((5, 9), np.uint8))
    num, _, st, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    out = []
    for i in range(1, num):
        bx, by, bw, bh, area = st[i]
        if bw >= 0.025 * w and bh >= 0.012 * h and bw * bh <= 0.08 * w * h and area >= 40:
            # a logo stays put while the picture around it changes; a repeated still (the same
            # close-up used in several shots, manga panels) changes neither -> not a logo
            r0, r1 = max(0, by - bh), min(h, by + 2 * bh)
            c0, c1 = max(0, bx - bw // 2), min(w, bx + bw + bw // 2)
            ring = var[r0:r1, c0:c1].copy()
            inner = var[by:by + bh, bx:bx + bw].copy()
            ring[by - r0:by - r0 + bh, bx - c0:bx - c0 + bw] = np.nan
            if not (np.nanmedian(ring) >= 25 and np.median(inner) < 0.6 * np.nanmedian(ring)):
                continue
            out.append([round(bx / w, 3), round(by / h, 3), round((bx + bw) / w, 3), round((by + bh) / h, 3)])
    return out


def audio_curves(path):
    import librosa
    wav = tempfile.mktemp(suffix='.wav')
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', path, '-vn', '-ac', '1', '-ar', '22050', wav], check=True)
    y, sr = librosa.load(wav, sr=22050)
    os.remove(wav)
    hop = 512
    rms = librosa.feature.rms(y=y, hop_length=hop)[0]
    on = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    _, beats = librosa.beat.beat_track(onset_envelope=on, sr=sr, hop_length=hop)
    tt = librosa.frames_to_time(np.arange(len(rms)), sr=sr, hop_length=hop)
    return {'t': tt, 'rms': rms, 'onset': on[:len(rms)], 'beats': librosa.frames_to_time(beats, sr=sr, hop_length=hop)}


def pick_windows(ana, au, txt, seg_len, k=6):
    """Candidate windows ranked by drop + energy + motion + cut rate - text cover - subtitles."""
    dur = ana['dur']
    L_ = min(seg_len, MAX_SHARE * dur)
    tt, rms, on = au['t'], au['rms'], au['onset']
    db = 20 * np.log10(rms + 1e-5)
    mt = np.array([m[0] for m in ana['motion']])
    mv = np.array([m[1] for m in ana['motion']])
    cuts = np.array(ana['cuts'])
    txt_t = np.array(sorted(txt['per_t']))
    txt_cov = np.array([sum((b[2] - b[0]) * (b[3] - b[1]) for _, b in txt['per_t'][t]) for t in txt_t]) if len(txt_t) else np.zeros(0)
    subs = np.array(txt['subs'])
    lo, hi = min(1.5, 0.08 * dur), dur - max(2.0, 0.1 * dur)      # skip the editor's intro / end card

    def mean_in(x, y, a, b):
        m = (x >= a) & (x < b)
        return float(y[m].mean()) if m.any() else 0.0

    # drops: beats where the next 3 s are much louder than the previous 3 s
    drops = []
    for b in au['beats']:
        if lo + 0.5 < b < hi - 2:
            jump = mean_in(tt, db, b, b + 3) - mean_in(tt, db, b - 3, b)
            drops.append((jump + 0.02 * mean_in(tt, on, b - 0.1, b + 0.2), b))
    drops.sort(reverse=True)
    starts = set()
    for _, b in drops[:8]:
        for pre in (0.0, 0.5 * L_ / 4, 1.0):            # start at / just before the drop
            starts.add(round(max(lo, b - pre), 2))
    for s in np.arange(lo, max(lo, hi - L_) + 0.01, 1.0):
        starts.add(round(float(s), 2))
    cands = []
    m_all = float(np.percentile(mv, 90)) if len(mv) else 1.0
    for s in sorted(starts):
        e = s + L_
        if e > hi + 0.01:
            continue
        energy = mean_in(tt, db, s, e)
        motion = mean_in(mt, mv, s, e) / max(1e-3, m_all)
        cutrate = float(((cuts >= s) & (cuts < e)).sum()) / L_
        drop = max([j for j, b in drops if s <= b <= s + 0.35 * L_] + [0.0])
        tcov = mean_in(txt_t, txt_cov, s, e) if len(txt_t) else 0.0
        sub = float(((subs >= s) & (subs < e)).sum()) / max(1, L_ * 2) if len(subs) else 0.0
        if any(s - 0.6 <= b <= e + 0.6 for b in txt.get('brand_t', [])):
            continue                                 # the editor's name / tag is on screen here
        # clean entry / exit: a cut near the start and the end reads as a deliberate excerpt
        snap = float((np.abs(cuts - s) < 0.3).any()) + float((np.abs(cuts - e) < 0.3).any()) if len(cuts) else 0.0
        score = (0.35 * np.clip(drop / 8, 0, 1) + 0.2 * np.clip((energy + 30) / 20, 0, 1) + 0.2 * np.clip(motion, 0, 1)
                 + 0.15 * np.clip(cutrate / 1.5, 0, 1) + 0.05 * snap - 1.5 * tcov - 1.0 * sub)
        cands.append({'s': round(s, 2), 'e': round(e, 2), 'score': round(float(score), 3), 'drop_db': round(drop, 1),
                      'energy_db': round(energy, 1), 'motion': round(motion, 2), 'cuts_per_s': round(cutrate, 2),
                      'text_cover': round(tcov, 3), 'subs': round(sub, 2)})
    cands.sort(key=lambda c: -c['score'])
    out = []
    for c in cands:                                  # distinct windows only
        if all(abs(c['s'] - o['s']) >= 0.5 * L_ for o in out):
            out.append(c)
        if len(out) >= k:
            break
    return out


# ---------------------------------------------------------------- character match + safety

def show_key(anime):
    """'JUJUTSU KAISEN Season 2' / 'Kimi ni Todoke: From Me to You' -> one key per show."""
    if not anime:
        return ''
    a = re.sub(r':.*$', '', anime.lower())
    return re.sub(r'\s*(season \d+|\d+(st|nd|rd|th) season|part \d+|the movie.*|\d+)$', '', a).strip()


class Tagger:
    """WD ViT tagger v3 (SmilingWolf, Apache-2.0, ONNX, ~380 MB): danbooru character tags. A far stronger
    "is this character on screen" check than SigLIP for the characters it knows (Gojo, Yuji, Sukuna, Megumi,
    Frieren, Kurisu, Robin, Yor, C.C., Marin, Makima, Zero Two ...). Characters it does not know (Toji,
    Yuta, most romance leads) fall back to the SigLIP + AniList-art check. Also gives the rating tags."""
    URL = 'https://huggingface.co/SmilingWolf/wd-vit-tagger-v3/resolve/main/'

    def __init__(self):
        import csv
        import onnxruntime as ort
        d = os.path.join(os.path.expanduser('~'), '.cache', 'wd_tagger')
        os.makedirs(d, exist_ok=True)
        for f in ('model.onnx', 'selected_tags.csv'):
            if not os.path.exists(os.path.join(d, f)):
                urllib.request.urlretrieve(self.URL + f, os.path.join(d, f))
        so = ort.SessionOptions()
        so.intra_op_num_threads = int(os.environ.get('EDIT_THREADS') or 4)
        self.sess = ort.InferenceSession(os.path.join(d, 'model.onnx'), so, providers=['CPUExecutionProvider'])
        self.inp = self.sess.get_inputs()[0]
        self.size = self.inp.shape[1] if isinstance(self.inp.shape[1], int) else 448
        rows = list(csv.reader(open(os.path.join(d, 'selected_tags.csv'), encoding='utf-8')))[1:]
        self.names = [r[1] for r in rows]
        self.cat = np.array([int(r[2]) for r in rows])
        self.char_idx = np.where(self.cat == 4)[0]
        self.rating_idx = np.where(self.cat == 9)[0]

    def has(self, tag):
        return tag in self.names

    def __call__(self, img):
        memo = self.__dict__.setdefault('_memo', {})
        k = (img.shape, hash(img[::23, ::29].tobytes()))     # one tagger pass per frame (library cast attribution)
        if k not in memo:
            if len(memo) > 6000:
                memo.clear()
            memo[k] = self._run(img)
        return memo[k]

    def _run(self, img):
        h, w = img.shape[:2]
        m = max(h, w)
        sq = np.full((m, m, 3), 255, np.uint8)
        sq[(m - h) // 2:(m - h) // 2 + h, (m - w) // 2:(m - w) // 2 + w] = img
        x = cv2.resize(sq, (self.size, self.size), interpolation=cv2.INTER_AREA).astype(np.float32)[None]
        return self.sess.run(None, {self.inp.name: x})[0][0]

    def chars(self, probs, thr=0.5):
        return {self.names[i]: float(probs[i]) for i in self.char_idx if probs[i] >= thr}

    def rating(self, probs):
        return {self.names[i]: float(probs[i]) for i in self.rating_idx}


class Judge:
    def __init__(self, cache_dir):
        self.cache_dir = cache_dir
        self.wiki = {}                  # character name -> Fandom wiki slug (from the topic entry), for the reference bank
        self.alias = {}                 # character name -> the entry's own spelling ("Touji Fushiguro" -> "toji fushiguro")
        # character name -> the topic entry's danbooru tag (2026-11-07): tag_for() built tags from the AniList name only, so
        # 'Yor Forger' (yor_briar), 'Rem' (rem_(re:zero)), 'Zero Two' (zero_two_(darling_in_the_franxx)) came back None and
        # the reference bank vetoed every correct picture as 'someone else' (Yor / Zero Two / Rem banks: 1 picture)
        self.tags = entry_tags()
        self.cache = L.Cache(cache_dir, 2000)
        self.sig = L.Siglip(self.cache)
        cf.load_models()
        p = L.model_path('anime_face')
        self.faces = L.AnimeFaces(p) if p else None
        chars = json.load(open(os.path.join(ROOT, 'core', 'quiz', 'assets', 'anime-characters.json'),
                               encoding='utf-8'))['characters']
        self.by_name = {}
        for c in chars:
            self.by_name.setdefault(c['name'].lower(), c)
        self.chars = chars
        self.safe_t = self.sig.text(cj.UNSAFE + cj.SAFE)
        self.refs = {}

    def char(self, name):
        return self.by_name.get(name.lower())

    def ref_set(self, names):
        """Face-crop embeddings of the AniList art of these characters + name prompt embeddings."""
        key = tuple(names)
        if key in self.refs:
            return self.refs[key]
        crops, owners = [], []
        for i, nm in enumerate(names):
            c = self.char(nm)
            if not c:
                continue
            im = L.fetch_image(c['image'], self.cache)
            if im is None:
                continue
            for cr in (L.face_crops(im, self.faces, 1) or [im]):
                crops.append(cr)
                owners.append(i)
        emb = self.sig.images(crops)
        prompts = [f'an anime screenshot of {nm} from {(self.char(nm) or {}).get("anime", "anime")}' for nm in names]
        self.refs[key] = (emb, np.array(owners), self.sig.text(prompts))
        return self.refs[key]

    def tagger(self):
        if not hasattr(self, '_tagger'):
            try:
                self._tagger = Tagger()
            except Exception as e:      # noqa: BLE001 - no tagger -> SigLIP only
                log(f'WD tagger unavailable: {e}')
                self._tagger = None
        return self._tagger

    def match_tags(self, frames, target_tags):
        """Tagger vote: frames where any known character is tagged (>= 0.5); the target wins a frame when
        its tag is the strongest character tag there. -> (conf, details) or None if no target tag is known."""
        tg = self.tagger()
        tags = [t for t in (target_tags or []) if tg and tg.has(t)]
        if not tags:
            return None
        wins, votes, others, explicit = 0, 0, {}, 0
        labels, expl = [None] * len(frames), [False] * len(frames)
        # owner 2026-11-07 (Gojo x Yuta edit): a person the tagger cannot name (Yuta, Toji, Rika ...) cast no vote, so ~8 s
        # of Yuta at the end of a 'Gojo' section was invisible to the run rule. Recorded per frame (no vote): gap_run
        unknown = [False] * len(frames)
        i_boy, i_girl = tg.names.index('1boy'), tg.names.index('1girl')
        for fi, f in enumerate(frames):
            pr = tg(f)
            r = tg.rating(pr)
            if r.get('explicit', 0) >= 0.5 or r.get('questionable', 0) >= 0.6:
                explicit += 1
                expl[fi] = True
            ch = tg.chars(pr)
            if not ch:
                unknown[fi] = bool(max(pr[i_boy], pr[i_girl]) >= 0.5)
                continue
            votes += 1
            best = max(ch, key=ch.get)
            if best in tags:
                wins += 1
                labels[fi] = 'T'
            else:
                others[best] = others.get(best, 0) + 1
                labels[fi] = best
        conf = wins / votes if votes else 0.0
        return conf, {'method': 'wd_tagger', 'votes': votes, 'wins': wins, 'others': others,
                      'frames': len(frames), 'rating_flags': explicit, 'labels': labels, 'explicit_frames': expl,
                      'unknown': unknown}

    def match(self, frames, target_names, other_names):
        """Share of character frames where a target character beats every other candidate.
        frames: list of BGR images. Returns (confidence 0-1, details)."""
        names = list(target_names) + [n for n in other_names if n not in target_names]
        emb, owners, temb = self.ref_set(names)
        nt = len(target_names)
        wins, votes, other_win = 0, 0, {}
        face_frames = 0
        imgs = []
        for f in frames:
            fc = L.face_crops(f, self.faces, 2) if self.faces else []
            imgs.append((f, fc))
        allimgs = [f for f, _ in imgs]
        fe = self.sig.images(allimgs)
        crop_list = [(i, c) for i, (_, fc) in enumerate(imgs) for c in fc]
        ce = self.sig.images([c for _, c in crop_list]) if crop_list else np.zeros((0, 768), np.float32)
        for i in range(len(imgs)):
            # zero-shot name probability over the whole frame
            lg = self.sig.logits(fe[i:i + 1], temb)[0]
            p = np.exp(lg - lg.max())
            p /= p.sum()
            # face crops vs the art (best crop of the frame)
            face_s = np.zeros(len(names))
            mine = [ce[j] for j, (fi, _) in enumerate(crop_list) if fi == i]
            if mine and len(emb):
                sims = np.stack(mine) @ emb.T                       # crops x refs
                for k in range(len(names)):
                    sel = owners == k
                    if sel.any():
                        face_s[k] = sims[:, sel].max()
                face_frames += 1
            if not mine:
                continue                                            # no face: no vote (scenery, effects)
            fs = (face_s - face_s.mean()) / (face_s.std() + 1e-6)
            score = 0.6 * p / max(1e-6, p.max()) + 0.4 * (fs - fs.min()) / max(1e-6, fs.max() - fs.min())
            best = int(np.argmax(score))
            votes += 1
            if best < nt:
                wins += 1
            else:
                other_win[names[best]] = other_win.get(names[best], 0) + 1
        conf = wins / votes if votes else 0.0
        return conf, {'votes': votes, 'wins': wins, 'face_frames': face_frames, 'others': other_win}

    def tag_for(self, name):
        """The danbooru tag of an AniList name if the WD tagger knows it ('Satoru Gojo' -> gojou_satoru)."""
        tg = self.tagger()
        if not tg:
            return None
        t = (getattr(self, 'tags', None) or {}).get(name)
        if t and tg.has(t):
            return t
        ws = re.sub(r'[^a-z ]', '', name.lower()).split()
        if not ws:
            return None

        def var(w):
            out = {w, w + 'u' if w.endswith('o') else w, re.sub(r'o(?!u)', 'ou', w, count=1), re.sub(r'u(?!u)', 'uu', w, count=1)}
            return out
        import itertools
        bases = []
        for order in (ws[::-1], ws):
            for combo in itertools.product(*[var(w) for w in order]):
                t = '_'.join(combo)
                if tg.has(t):
                    return t
                bases.append(t)
        # a series-qualified tag ('rem_(re:zero)'): only when the qualifier is the character's own show
        anime = re.sub(r'[^a-z0-9]', '', str((self.char(name) or {}).get('anime') or '').lower())
        if anime:
            if not hasattr(tg, '_qual'):
                tg._qual = {}
                for n in tg.names:
                    m_ = re.match(r'^(.+?)_\((.+)\)$', n)
                    if m_:
                        tg._qual.setdefault(m_.group(1), []).append((n, re.sub(r'[^a-z0-9]', '', m_.group(2))))
            for b in dict.fromkeys(bases + [w for w in ws if len(w) >= 3]):     # + one name word: anya_(spy_x_family)
                hit = [n for n, q in tg._qual.get(b, []) if q and (q in anime or anime in q)]
                if len(hit) == 1:
                    return hit[0]
        return None

    def match_open(self, frames, target_names, other_names, extra_tags=(), companions=()):
        """Character check for a target the WD tagger does NOT know (Toji, Yuta, Madara, most romance leads):
        1. frames where the tagger sees a KNOWN distractor of the same show / list (Gojo, Megumi, Sasuke ...)
           vote for that distractor (tags of other franchises are tagger confusions, ignored) - unless the face bank
           clearly prefers the target over that distractor (ARB_MARGIN): the tagger reads unknown characters as their
           known look-alikes (2026-10-26: Madara -> uchiha_sasuke 0.94 on a Madara close-up);
        2. frames with only the other gender vote 'other_gender' - only with a face the bank does not give to the
           target (the tagger calls long-haired Madara and explosions '1girl'), and never when the entry has a companion
           of that gender (Rika in Yuta edits): those frames abstain;
        3. the remaining person frames go to the face bank among the target, the same-show characters the tagger does
           not know (Toji vs Yuta vs Maki ...) and the entry's companions (a companion's frame abstains).
        -> (conf, details), same rule as the tagger: >= 60 % and >= 2x any other."""
        tg = self.tagger()
        if tg is None:
            conf, det = self.match(frames, target_names, other_names)
            det['method'] = 'siglip_art'
            return conf, det
        comp = [c for c in dict.fromkeys(companions or ()) if c not in target_names]
        other_names = [n for n in other_names if n not in comp]
        dis, tag_name = {t for t in extra_tags if tg.has(t)}, {}
        unknown = []
        for n in other_names:
            t = self.tag_for(n)
            if t:
                dis.add(t)
                tag_name.setdefault(t, n)
            else:
                unknown.append(n)
        # the other-gender vote only when every target has the same gender (a genre entry targets a whole show's cast)
        gs = {((self.char(t) or {}).get('gender') or '').lower() for t in target_names}
        g = gs.pop() if len(gs) == 1 else ''
        comp_g = {((self.char(c) or char_refs.anilist_char(c, self.cache_dir) or {}).get('gender') or '').lower()
                  for c in comp}
        i_boy, i_girl = tg.names.index('1boy'), tg.names.index('1girl')
        v1 = os.environ.get('RANKING_CHARCHECK') == 'v1'      # the old single-AniList-picture check (evaluation only)
        names = list(dict.fromkeys(list(target_names) + [n for n in unknown if n not in target_names] + comp))
        nt = len(dict.fromkeys(target_names))
        if v1:
            emb, owners, _ = self.ref_set(names)
            refs = [emb[owners == k] for k in range(len(names))]
        else:
            bank = self.bank()
            refs = [bank.build(n, wiki=self.wiki.get(n), alias=self.alias.get(n))['emb'] for n in names]
        margin, top = (0.02, 1) if v1 else (BANK_MARGIN, 3)
        if not len(refs[0]) and nt == 1:
            return 0.0, {'method': 'bank', 'votes': 0, 'wins': 0, 'others': {}, 'frames': len(frames), 'rating_flags': 0,
                         'why': 'no reference pictures'}
        tag_refs = {}

        def tref(t):                    # the bank of a tagger-known distractor (arbitration only)
            if t not in tag_refs:
                n = tag_name.get(t)
                tag_refs[t] = (self.bank().build(n, wiki=self.wiki.get(n), alias=self.alias.get(n))['emb']
                               if n and not v1 else np.zeros((0, 1), np.float32))
            return tag_refs[t]

        def crops_emb(f):
            fc = L.face_crops(f, self.faces, 2) if self.faces else []
            return self.sig.images(fc) if fc else None

        last = [None]

        def bank_pick(ce):
            """-> the index (into names) of a clear bank winner, or None (ambiguous / implausible)"""
            sc = np.array([L_max(char_refs.Bank.score(ce, r, top)) for r in refs])
            order = np.argsort(-sc)
            last[0] = (round(float(sc[0]), 3), round(float(sc[order[0]]), 3), names[int(order[0])])
            if nt > 1 and not v1:
                # a genre / show check (2026-11-01): the margin is target GROUP vs the rest; Gojo vs Geto is no ambiguity
                # for "is this a Jujutsu Kaisen frame" (the per-pair margin made 95 % of a 34M-view JJK AMV abstain)
                bt = int(np.argmax(sc[:nt]))
                bo = float(np.max(sc[nt:])) if len(sc) > nt else -1.0
                if sc[bt] >= BANK_MIN and sc[bt] - bo >= margin:
                    return bt
                if len(sc) > nt and bo >= BANK_MIN and bo - sc[bt] >= margin:
                    return nt + int(np.argmax(sc[nt:]))
                return None
            if sc[order[0]] < BANK_MIN or (len(sc) > 1 and sc[order[0]] - sc[order[1]] < margin):
                return None
            return int(order[0])
        others, votes, wins, arb = {}, 0, 0, 0
        labels = [None] * len(frames)        # per frame: 'T' (target), another character's name, or None (abstains)
        diag = [None] * len(frames)          # per abstaining frame: why (no person / no face / bank ambiguous + scores)
        tgt_tags = {self.tag_for(n) for n in target_names} - {None}
        for fi, f in enumerate(frames):
            pr = tg(f)
            allch = tg.chars(pr)
            ch = {k: v for k, v in allch.items() if k in dis}
            boy, girl = pr[i_boy], pr[i_girl]
            if nt > 1 and not v1 and tgt_tags:
                # genre / show check: the tagger NAMING one of the show's characters (and no distractor stronger) is a target
                # vote by itself (2026-11-01: those frames went to the face bank and mostly abstained)
                tt = {k: v for k, v in allch.items() if k in tgt_tags and v >= ARB_TAG_MIN}
                if tt and max(tt.values()) >= max(ch.values(), default=0.0):
                    votes += 1
                    wins += 1
                    labels[fi] = 'T'
                    continue
            if ch:
                b = max(ch, key=ch.get)
                if not v1 and nt == 1:
                    ce = crops_emb(f)
                    tr = tref(b)
                    if ce is not None and len(tr):
                        st = L_max(char_refs.Bank.score(ce, refs[0], top))
                        sd = L_max(char_refs.Bank.score(ce, tr, top))
                        if bank_pick(ce) == 0 and st - sd >= ARB_MARGIN:
                            votes += 1
                            wins += 1
                            arb += 1
                            labels[fi] = 'T'
                            continue
                    elif ce is None and ch[b] < ARB_TAG_MIN:
                        continue                # a weak look-alike tag on a frame without a face: no vote
                votes += 1
                others[b] = others.get(b, 0) + 1
                labels[fi] = b
                continue
            # an OFF-LIST character: the tagger names a character that is neither the target nor on the topic's list
            # (Cha Hae-In in a Sung Jinwoo edit, 2026-10-27): it counts against the target unless the face bank clearly
            # gives the frame to the target
            off = {k: v for k, v in allch.items() if k not in dis and k not in tgt_tags and v >= OFFLIST_MIN}
            if off and not v1 and nt == 1:
                ce = crops_emb(f)
                if ce is None or bank_pick(ce) != 0:
                    b = 'offlist:' + max(off, key=off.get)
                    votes += 1
                    others[b] = others.get(b, 0) + 1
                    labels[fi] = b
                    continue
            other_g = (g == 'male' and girl >= 0.5 and boy < 0.35) or (g == 'female' and boy >= 0.5 and girl < 0.35)
            if other_g and not v1:
                if comp_g & ({'female'} if g == 'male' else {'male'}):
                    continue                    # the entry's companion (Rika) is that gender: no vote
                ce = crops_emb(f)
                if ce is None:
                    continue                    # no face (an explosion, a sky): no vote
                k = bank_pick(ce)
                votes += 1
                if k is not None and k < nt:
                    wins += 1
                    labels[fi] = 'T'
                else:
                    others['other_gender'] = others.get('other_gender', 0) + 1
                    labels[fi] = 'other_gender'
                continue
            if other_g:
                votes += 1
                others['other_gender'] = others.get('other_gender', 0) + 1
                labels[fi] = 'other_gender'
                continue
            if max(boy, girl) < 0.5:
                diag[fi] = ('noperson',)
                continue
            # 3. face crops vs the multi-image reference bank (char_refs.Bank: AniList art + our quiz-pool pictures + the
            #    show's wiki files, one face per picture, tagger-vetoed and consistency-filtered). Per candidate the mean
            #    of its top-3 reference similarities; a frame votes only with a clear margin (BANK_MARGIN) and a
            #    plausible absolute similarity (BANK_MIN); ambiguous frames abstain.
            ce = crops_emb(f)
            if ce is None:
                diag[fi] = ('noface', round(float(boy), 2), round(float(girl), 2))
                continue
            last[0] = None
            k = bank_pick(ce)
            if k is None or names[k] in comp:
                diag[fi] = ('ambig', last[0])
                continue
            votes += 1
            if k < nt:
                wins += 1
                labels[fi] = 'T'
            else:
                others[names[k]] = others.get(names[k], 0) + 1
                labels[fi] = names[k]
        conf = wins / votes if votes else 0.0
        return conf, {'method': 'tagger_open+bank', 'votes': votes, 'wins': wins, 'others': others,
                      'frames': len(frames), 'rating_flags': 0, 'arbitrated': arb, 'labels': labels, 'diag': diag}

    def bank(self):
        if not hasattr(self, '_bank'):
            self._bank = char_refs.Bank(self, self.cache_dir)
        return self._bank

    def safe(self, frames):
        """(ok, reason): NudeNet per frame + SigLIP suggestive check (gore allowed since 2026-10-12)."""
        # NudeNet alone misfires on stylised action frames (2026-10-25: a Gojo eye close-up, rated 'general'
        # 0.95 by the WD tagger, vetoed the owner-approved Starboy edit). A hit counts only when the tagger
        # confirms it on that frame (questionable + explicit >= 0.35); without the tagger every hit counts.
        tg = self.tagger()
        for f in frames:
            if cf.nude(f):
                if tg is None:
                    return False, 'nudenet'
                r = tg.rating(tg(f))
                if r.get('questionable', 0) + r.get('explicit', 0) >= 0.35:
                    return False, 'nudenet'
        e = self.sig.images(frames)
        lg = self.sig.logits(e, self.safe_t)
        nu = len(cj.UNSAFE)
        p_unsafe = 1 / (1 + np.exp(-lg[:, :nu])).max(1)
        if (p_unsafe > 0.5).mean() > 0.15:
            return False, f'siglip_unsafe_{float((p_unsafe > 0.5).mean()):.2f}'
        return True, ''

    def unsafe_times(self, frames, ts):
        """the times of the frames safe() would object to (NudeNet confirmed by the tagger, SigLIP unsafe > 0.5): a named
        editor's whole edit keeps its longest clean stretch instead of being dropped (owner 2026-11-17)"""
        tg = self.tagger()
        bad = set()
        for t, f in zip(ts, frames):
            if cf.nude(f):
                r = tg.rating(tg(f)) if tg is not None else {'explicit': 1.0}
                if r.get('questionable', 0) + r.get('explicit', 0) >= 0.35:
                    bad.add(t)
        e = self.sig.images(frames)
        lg = self.sig.logits(e, self.safe_t)
        p_unsafe = 1 / (1 + np.exp(-lg[:, :len(cj.UNSAFE)])).max(1)
        bad |= {t for t, p in zip(ts, p_unsafe) if p > 0.5}
        return sorted(bad)


# ---------------------------------------------------------------- source finding per entry

# '[Edit/AMV]', '「AMV/Edit」', '[ AMV | EDIT ]', '[Edit]', '[AMV]' (the 30 owner refs, refs/ranking-style-refs.json)
STYLE_RE = re.compile(r'edit\s*[/|]\s*amv|amv\s*[/|]\s*edit|[\[「(]\s*(edit|amv)\s*[\]」)]', re.I)


def style_match(e):
    """The owner's reference style (2026-11-01: 'Gojo - Starboy [Edit/AMV]!', 'Alisa - ESPRESSO [Edit/AMV] 4K!', 19-60 s):
    an '[Edit/AMV]'-tagged edit of at most 65 s."""
    return bool(STYLE_RE.search(unicodedata.normalize('NFKC', e.get('title') or ''))) and 12 <= (e.get('duration') or 0) <= 65


def title_names(title, entries):
    """The entries a title names (owner 2026-11-01: 'if the title names a character, trust the edit is about that person;
    the others in it just back them up')."""
    t = unicodedata.normalize('NFKC', title or '')
    # 'Sung Jin-Woo' must match the aliases 'jinwoo' / 'jin woo' (2026-11-10: a hyphenated name lost its title trust)
    ts = {t, re.sub(r'(?<=\w)-(?=\w)', '', t), re.sub(r'(?<=\w)-(?=\w)', ' ', t)}
    return [e for e in entries if any(alias_hit(a, x) for a in e.get('alias') or [] for x in ts)]


def find_source(entry, others, get_judge, work, seg_len, used, report, max_dl=6, pre=None):
    """Best source edit + window for one entry, or None. Downloads up to `max_dl` candidates (most
    viewed first), runs the cheap watermark / text gates on all of them (that is the measured
    watermark-free rate), then the models (safety + character match + windows) on the clean ones."""
    if pre is not None:
        # evaluate every clean candidate and keep the STRONGEST (owner: "yuji edit can be better"):
        # highest character share first, then the source priority (old / idle / permitted)
        best = None
        for res, row in pre:
            res = evaluate(res, entry, others, get_judge(), seg_len, entry.get('pace', 'action'),
                           all_infos=cached_infos(), theme=entry.get('theme'))
            row.update({k: res.get(k) for k in ('verdict', 'why', 'conf', 'window', 'match', 'quality')})
            row['windows'] = [{k: w.get(k) for k in ('s', 'e', 'len', 'eventful', 'song', 'song_pop', 'song_name',
                                                      'quality', 'conf', 'ref_score', 'manga', 'reject')} for w in res.get('windows', [])[:6]]
            if res['verdict'] == 'ok':
                # strongest edit wins (owner 2026-10-25: eventful + strong song), the source rules as a bonus:
                # old (>= 1 y) +1, idle channel +0.5 (the free-to-use bonus is dropped, owner 2026-10-25 late),
                # the reference-profile closeness, anime footage over manga panels
                rt = res.get('rights') or {}
                w = res.get('window') or {}
                bonus = (1.0 * bool((rt.get('age_days') or 0) >= OLD_DAYS)
                         + 0.5 * bool((rt.get('channel_idle_days') or 0) >= INACTIVE_DAYS)
                         + 0.5 * (w.get('ref_score') or 0) - 3.0 * bool(w.get('manga'))
                         + 3.0 * (res['id'] in PREFER))          # owner-approved edit (--prefer)
                res['rank_score'] = round(res['quality'] + bonus, 2)
                row['rank_score'] = res['rank_score']
                if best is None or res['rank_score'] > best[0]:
                    best = (res['rank_score'], res)
        return best[1] if best else None
    seen, cands = set(), []
    # the reference editors' own uploads (entry['extra'], ranking_pool.style_uploads) are candidates like search results
    # owner 2026-11-15 ("I thought we were downloading from the channels I human checked"): entry['no_search'] = only the
    # approved editors' uploads, never a random search result
    for q in ([] if entry.get('no_search') else queries(entry)) + ['__extra__']:
        for e in ((entry.get('extra') or []) if q == '__extra__' else (search(q) or [])):
            if e.get('id') in seen or e.get('id') in used:
                continue
            seen.add(e.get('id'))
            ok, why = prefilter(e, entry)
            report['searched'] += 1
            if not ok:
                report['reject'][why] = report['reject'].get(why, 0) + 1
                continue
            cands.append(e)
    named = lambda e: any(alias_hit(a, unicodedata.normalize('NFKC', e.get('title') or '')) for a in entry['alias'])
    # owner-approved first, then the owner's reference style (owner 2026-11-01: short 4K '[Edit/AMV]' edits, 19-60 s, used
    # nearly whole), then edits naming the character, then popularity
    cands.sort(key=lambda e: (e.get('id') not in PREFER, not style_match(e), not named(e), -(e.get('view_count') or 0)))
    # rights + priority on the infos first (old edits / inactive editors / permitted first; vetoed and
    # blocklisted editors skipped), then download in that order
    ranked = []
    for e in cands[:max(8, 2 * max_dl)]:
        info = full_info(e['id'])
        if info is None and OFFLINE[0]:
            continue                                  # not fetched yet; offline run
        ok, why = info_gate(info)
        if not ok:
            report['reject'][why] = report['reject'].get(why, 0) + 1
            continue
        rt = rights(info, fetch_extra=not OFFLINE[0])
        rt['entry'] = entry['name']
        save_proof(rt, work)
        if not rt['usable']:
            why = 'blocklisted' if rt['blocked'] else 'editor_forbids_repost'
            report['reject'][why] = report['reject'].get(why, 0) + 1
            continue
        ranked.append((rt['priority'], info, rt))
    ranked.sort(key=lambda x: -(x[0] + 10 * (x[1]['id'] in PREFER)))
    clean = []
    for _, info, rt in ranked:
        if len(clean) >= MAX_CLEAN or report['_dl'].get(entry['name'], 0) >= max_dl:
            break
        report['_dl'][entry['name']] = report['_dl'].get(entry['name'], 0) + 1
        path = download(info, os.path.join(work, 'src'))
        if not path and OFFLINE[0]:
            report['_dl'][entry['name']] -= 1
            continue
        if not path:
            report['reject']['download'] = report['reject'].get('download', 0) + 1
            continue
        report['downloaded'] += 1
        res = text_gate(path, info)          # never raises (a broken candidate = reject gate_error_*)
        res['_info'] = info
        res['rights'] = {k: rt.get(k) for k in ('permitted', 'type', 'age_days', 'channel_idle_days', 'priority',
                                                 'onscreen_credit', 'reason')}
        row = {k: res.get(k) for k in ('id', 'title', 'channel', 'handle', 'views', 'verdict', 'why', 'persistent', 'marks', 'logos',
                                       'handles', 'subs_n')}
        row['entry'] = entry['name']
        row['rights'] = res['rights']
        report['evaluated'].append(row)
        row['brand_n'] = res.get('brand_n')
        if res['verdict'] == 'reject':
            continue
        report['watermark_free'] += 1
        clean.append((res, row))
    if get_judge is None:
        return clean                          # prefetch phase: network + cheap gates only
    for res, row in clean:
        res = evaluate(res, entry, others, get_judge(), seg_len, entry.get('pace', 'action'), all_infos=cached_infos(),
                       theme=entry.get('theme'))
        row.update({k: res.get(k) for k in ('verdict', 'why', 'conf', 'window', 'match')})
        if res['verdict'] == 'ok':
            return res
    return None


def mark_scan(path, step=0.5, width=960, ncc_min=0.35, share_min=0.5):
    """Semi-transparent / small watermarks ("SANCHEZ" in a corner, "nsnlxd" across the picture) that
    per-frame OCR misses: average the gradient over the whole edit (moving content washes out, a mark
    that never moves stays crisp), OCR that average, then keep only text whose pattern is really
    present in >= `share_min` of the frames (long lyric / caption lines are there far less often).
    The editor's end card (last 10 %) is skipped: the excerpt never comes from there."""
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    every = max(1, int(round(fps * step)))
    gacc, macc, small, i = None, None, [], 0
    while True:
        if not cap.grab():
            break
        if i % every == 0 and i < 0.9 * n:
            ok, f = cap.retrieve()
            if not ok:
                break
            f = cv2.resize(f, (width, int(f.shape[0] * width / f.shape[1])))
            g = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)
            gm = cv2.morphologyEx(g, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
            gacc = gm.astype(np.float32) if gacc is None else gacc + gm
            macc = f.astype(np.float32) if macc is None else macc + f
            small.append(gm)
        i += 1
    if not small:
        return []
    k = len(small)
    gmean = gacc / k
    gimg = 255 - np.clip(gmean / max(1e-3, np.percentile(gmean, 99.7)) * 255, 0, 255).astype(np.uint8)
    H, W_ = gimg.shape
    # the 25th-percentile gradient: moving content (and the bright lines of a sketch / lyric text) drops out, a big flat
    # semi-transparent mark ("@Z3NN28" tiled over the whole picture, 2026-10-27) stays as crisp outlines the mean hides
    p25 = np.zeros((H, W_), np.float32)
    for r0 in range(0, H, 90):
        p25[r0:r0 + 90] = np.percentile(np.stack([g_[r0:r0 + 90] for g_ in small]), 25, axis=0)
    pimg = 255 - np.clip(p25 / max(1e-3, np.percentile(p25, 99.5)) * 255, 0, 255).astype(np.uint8)
    hits = []
    for img, src in ((cv2.cvtColor(gimg, cv2.COLOR_GRAY2BGR), gmean), (np.clip(macc / k, 0, 255).astype(np.uint8), gmean),
                     (cv2.cvtColor(pimg, cv2.COLOR_GRAY2BGR), p25)):
        for txt, b in ocr(img):
            if len(re.sub(r'[^A-Za-z0-9]', '', txt)) < 3:
                continue
            if all(L.iou(b, h['box']) < 0.3 for h in hits):
                hits.append({'text': txt, 'box': b, 'src': src, 'p25': src is p25})
    out = []
    for h in hits:
        x0, y0, x1, y1 = [int(round(v)) for v in (h['box'][0] * W_, h['box'][1] * H, h['box'][2] * W_, h['box'][3] * H)]
        x0, y0, x1, y1 = max(0, x0 - 2), max(0, y0 - 2), min(W_, x1 + 2), min(H, y1 + 2)
        if x1 - x0 < 8 or y1 - y0 < 6:
            continue
        if h['p25'] and len(re.sub(r'[^A-Za-z]', '', h['text'])) < 2:
            continue                              # digits / noise
        if h['p25']:
            # text readable in the 25th-percentile gradient is present in >= 75 % of the frames by construction
            out.append({'text': h['text'], 'box': [round(v, 3) for v in h['box']], 'share': 0.75, 'via': 'p25'})
            continue
        tpl = h['src'][y0:y1, x0:x1]
        tpl = (tpl - tpl.mean()) / (tpl.std() + 1e-6)
        pres = 0
        for gm in small:
            p_ = gm[y0:y1, x0:x1].astype(np.float32)
            p_ = (p_ - p_.mean()) / (p_.std() + 1e-6)
            if float((p_ * tpl).mean()) >= ncc_min:
                pres += 1
        share = pres / k
        tag_like = len(h['text'].split()) <= 2 and len(h['text']) <= 16       # a name / handle, not a lyric line
        if share >= share_min or (tag_like and share >= 0.25):
            out.append({'text': h['text'], 'box': [round(v, 3) for v in h['box']], 'share': round(share, 2)})
    return out


# editor tags / name cards / end cards (2026-10-25, the PJUNKIE miss: xlPSek4600U ends on an "OVO EDITORS" group card and the
# editor's own logo on black at 29.5-33 s, while the 10 % end-card margin only kept out the last 3.3 s; its OCR never read
# "PJUNKIE", and Flimzys' "10FLMZY" / maztrae's "MAZT" tags missed the exact channel-name match)
TAG_RE = re.compile(r"\bedit(or)?s?\b|\beditz\b|\bamvs?\b|\bv?fx\b|\bprod\b|\bpresents?\b|th(a|e)nk\w* *(you|u|yew|yow)? *(for|fov|4)? *w|"
                    r"thanks? for|follow (me|my)|channel|subscri|\bsub\b|\bteam\b|\bcollab", re.I)


def _handle_keys(res):
    import difflib  # noqa: F401
    return {k for k in re.split(r'[^a-z0-9]+', ((res.get('channel') or '') + ' ' + (res.get('handle') or '')).lower())
            if len(k) >= 4 and k not in ('edit', 'edits', 'editz', 'amvs', 'anime', 'official', 'channel')}


def fuzzy_handle(text, keys):
    """OCR text that looks like the editor's name: substring either way, or >= 0.75 similar (prefix-aware)."""
    import difflib
    for t in re.split(r'[^a-z0-9]+', text.lower()):
        t = re.sub(r'^\d+', '', t)
        if len(t) < 4:
            continue
        for k in keys:
            if ((t in k and len(t) >= 0.5 * len(k)) or (k in t and len(k) >= 5 and len(t) <= len(k) + 6)
                    or difflib.SequenceMatcher(None, t, k).ratio() >= 0.78
                    or (k[:4] == t[:4] and difflib.SequenceMatcher(None, t, k[:len(t)]).ratio() >= 0.8)):
                return True
    return False


def card_frame(f):
    """A logo / name card on black: >= 85 % dark pixels with a small bright centred element."""
    g = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)
    if (g < 28).mean() < 0.85:
        return False
    m = g > 150
    if m.mean() < 0.002:
        return False
    ys, xs = np.nonzero(m)
    h, w = g.shape
    cx, cy = xs.mean() / w, ys.mean() / h
    return abs(cx - 0.5) < 0.2 and abs(cy - 0.5) < 0.25 and (xs.max() - xs.min()) < 0.6 * w


def dead_frame(f):
    """Near-black (a title card / lyric word on black) or near-white (a white-out / washed blank) picture."""
    g = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)
    return float((g < 35).mean()) > 0.85 or float((g > 225).mean()) > 0.80


def dead_runs(ana, min_run=1.5, step=0.5):
    """Times of the frames in runs of >= min_run s of dead frames; single flash frames (an edit effect) stay usable."""
    ts = sorted((ana or {}).get('frames', {}))
    out, run = [], []
    for t in ts + [None]:
        if t is not None and dead_frame(ana['frames'][t]) and (not run or t - run[-1] <= step + 0.01):
            run.append(t)
            continue
        if run and run[-1] - run[0] + step >= min_run:
            out += run
        run = [t] if t is not None and dead_frame(ana['frames'][t]) else []
    return [float(t) for t in out]


def editor_tags(txt, res, ana, dur, lo, hi):
    """-> (tags [{t, why, text}], lo, hi): seconds that show an editor / group tag, a thanks-for-watching card or a logo
    card on black never enter a window; such a mark in the last 40 % of the edit ends the usable part there (an end
    card sequence), in the first 25 % it starts after it (an intro card)."""
    keys = _handle_keys(res)
    tags = []
    for t, boxes in (txt.get('per_t') or {}).items():
        for tx, b in boxes:
            area = round((b[2] - b[0]) * (b[3] - b[1]), 4) if b else None
            if TAG_RE.search(tx):
                tags.append({'t': float(t), 'why': 'tag_word', 'text': tx, 'area': area})
            elif keys and fuzzy_handle(tx, keys):
                tags.append({'t': float(t), 'why': 'editor_name', 'text': tx, 'area': area})
    per_t = txt.get('per_t') or {}
    for t, f in (ana or {}).get('frames', {}).items():
        # a non-text logo on black, only in the edit's head / tail (a lyric word on black has OCR text: not a card)
        if (t >= 0.8 * dur or t <= 0.1 * dur) and not per_t.get(t) and card_frame(f):
            tags.append({'t': float(t), 'why': 'logo_card', 'text': ''})
    # the editor's name at two or more moments >= 5 s apart inside the edit = a recurring watermark tag
    # (teRmyO3US4A: "SANCHEZ" at 20.5 s and 28.5 s; Blubzz / Floby / Zeno / ZARKX the same pattern)
    # a SMALL name (< 1 % of the picture) mid-edit is a faint corner tag that OCR caught once: the edit carries a watermark
    mid = sorted(t['t'] for t in tags if t['why'] == 'editor_name' and 0.12 * dur < t['t'] < 0.85 * dur)
    small = [t for t in tags if t['why'] == 'editor_name' and 0.12 * dur < t['t'] < 0.85 * dur and (t.get('area') or 1) < 0.01]
    # owner 2026-10-31: a name sting at a few moments is cut around (tags are skip seconds); only a faint SMALL name mid-edit
    # (a low-contrast corner watermark OCR caught once) or a name on most of the edit drops it
    if small or (len(mid) > max(8, 0.25 * dur / 0.5)):
        return sorted(tags, key=lambda x: x['t']), lo, lo          # nothing usable
    for tg in tags:
        if tg['t'] >= 0.6 * dur:
            hi = min(hi, tg['t'] - 0.5)
        elif tg['t'] <= 0.25 * dur:
            lo = max(lo, tg['t'] + 0.5)
    return sorted(tags, key=lambda x: x['t']), lo, hi


STING_RE = re.compile(r"\bedit(or)?s?\b|\bamvs?\b|thanks? for|follow (me|my)|subscri", re.I)


def sting_ratio(text, keys):
    """Loose similarity of OCR text to the editor's name (a stylised 3D / animated name sting is OCR'd as 'PUNNE' /
    'AKCHEI' / 'HENZUMA'): the best difflib ratio over the tokens, 0 when there is no key."""
    import difflib
    best = 0.0
    for t in re.split(r'[^a-z0-9]+', text.lower()):
        t = re.sub(r'^\d+', '', t)
        if len(t) < 4:
            continue
        for k in keys:
            best = max(best, difflib.SequenceMatcher(None, t, k).ratio(), 0.8 * (k in t and len(k) >= 5))
    return best


def sting_scan(path, t0, t1, res, step=0.1, cache=None, times=None):
    """Dense full-resolution OCR of [t0, t1] (the editor's name sting lasts 0.15-0.4 s: 2 fps OCR and even 0.5 s steps miss
    it; 2026-10-27: PJUNKIE read at 26.08-26.20 s only, HENZUMA at 21.25 s only, SANCHEZ at 20.05 / 20.35 s). -> reasons (empty =
    clean): one clear name match (ratio >= 0.75, handle, tag word) or >= 2 loose ones (ratio >= 0.6 against the channel /
    handle keys). `cache` {frame index: [texts]} is shared between the windows of one source."""
    keys = _handle_keys(res)
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    every = max(1, int(round(fps * step)))
    i0 = int(t0 * fps)
    i1 = min(int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0), int(t1 * fps))
    cap.set(cv2.CAP_PROP_POS_FRAMES, i0)
    strong, loose = [], []
    i = i0
    cache = cache if cache is not None else {}
    while i < i1:
        ok = cap.grab()
        if not ok:
            break
        if (i - i0) % every == 0:
            if i not in cache:
                ok, f = cap.retrieve()
                if not ok:
                    break
                if f.shape[1] > 1920:
                    f = cv2.resize(f, (1920, int(f.shape[0] * 1920 / f.shape[1])))
                cache[i] = [tx for tx, _ in ocr(f)]
            for tx in cache[i]:
                if HANDLE_RE.search(tx) or STING_RE.search(tx) or (keys and fuzzy_handle(tx, keys)):
                    strong.append((i / fps, tx))
                elif keys and sting_ratio(tx, keys) >= 0.6:
                    loose.append((i / fps, tx))
        i += 1
    cap.release()
    if times is not None:   # every flash time (not just the 3 reported): the window search steps around all of them
        times.extend(round(t, 2) for t, _ in (strong or (loose if len(loose) >= 2 else [])))
    if strong:
        return [f'name / tag "{tx}" at {t:.1f}s' for t, tx in strong[:3]]
    if len(loose) >= 2:
        return [f'name-like "{tx}" at {t:.1f}s' for t, tx in loose[:3]]
    return []


MARK_WHYS = ('handle', 'watermark_mean', 'watermark', 'logo')


def keep_marks(res):
    """Owner 2026-11-10 ('either blur it or just keep it no matter' -> 'we prioritise cutting but if we can't we keep the
    tag'; goal: more clips per download): an editor's mark that sits on the whole edit (burned-in handle, watermark, logo)
    cannot be cut around, so the edit is kept with it (never blurred: hiding the creator's name = DMCA 1202 + strike
    risk). The mark is recorded (kept_mark) for the review. RANKING_KEEP_MARKS=0 restores the old reject."""
    if (res.get('verdict') == 'reject' and res.get('why') in MARK_WHYS
            and os.environ.get('RANKING_KEEP_MARKS', '1') != '0'):
        res = dict(res, verdict='clean', kept_mark=res['why'])
        res.pop('why', None)
    return res


def text_gate(path, info):
    """Watermark / handle / logo / persistent overlay gate (no models). The OCR results are cached per
    source (cache/tg/<id>.json next to src/): a rejected edit is not decoded again; a clean one is only
    re-decoded for its frames."""
    cp = os.path.join(os.path.dirname(os.path.dirname(path)), 'cache', 'tg2', info['id'] + '.json')   # tg2: 2026-10-31 one-off handles / name stings = skip seconds
    if os.path.exists(cp):
        c = json.load(open(cp, encoding='utf-8'))
        c['_txt']['per_t'] = {float(k): [(t, b) for t, b in v] for k, v in c['_txt']['per_t'].items()}
        c['path'] = path
        return keep_marks(c)          # frames are decoded lazily in evaluate() (low-memory mode)
    try:
        res = keep_marks(_text_gate(path, info))
    except Exception as ex:  # noqa: BLE001  (one bad candidate never kills the run)
        log(f'{info.get("id")}: text gate failed: {type(ex).__name__}: {ex}')
        return {'id': info['id'], 'title': info.get('title'), 'path': path, 'verdict': 'reject',
                'why': f'gate_error_{type(ex).__name__}', '_txt': {'per_t': {}, 'subs': []}}
    os.makedirs(os.path.dirname(cp), exist_ok=True)
    res.pop('_ana', None)             # ~60 MB of frames per edit: decoded again lazily in evaluate()
    json.dump(res, open(cp, 'w', encoding='utf-8'), default=str)
    return res


def _text_gate(path, info):
    res = {'id': info['id'], 'title': info.get('title'), 'channel': info.get('channel') or info.get('uploader'),
           'handle': info.get('uploader_id'), 'path': path, 'views': info.get('view_count'),
           'likes': info.get('like_count'), 'height': info.get('height'), 'dur': info.get('duration'), 'verdict': 'clean'}
    ana = decode(path)
    if len(ana['frames']) < 10:                       # undecodable / broken file: skip it, never crash
        res.update(verdict='reject', why='no_frames', _txt={'per_t': {}, 'subs': []})
        return res
    cbox = content_box(ana['frames'])
    txt = text_scan(ana, cbox)
    logos = logo_scan(ana, cbox)
    # the editor's own name burned in (a name card, a corner tag): OCR text matching the channel
    # name / handle. Those seconds can never be in our excerpt (pick_windows skips them).
    keys = {k for k in re.split(r'[^a-z0-9]+', ((res['channel'] or '') + ' ' + (res['handle'] or '')).lower())
            if len(k) >= 4 and k not in ('edit', 'edits', 'editz', 'amvs', 'anime', 'official', 'channel')}
    brand = []
    for t, boxes in txt['per_t'].items():
        for tx, _ in boxes:
            norm = re.sub(r'[^a-z0-9]', '', tx.lower())
            if any(k in norm for k in keys):
                brand.append(t)
    txt['brand_t'] = sorted(set(brand) | set(txt.get('handle_t') or []))
    res['brand_n'] = len(txt['brand_t'])
    res.update(persistent=txt['persistent'], logos=logos, handles=txt['handles'], subs_n=len(txt['subs']), cbox=cbox,
               _ana=ana, _txt=txt)
    marks = mark_scan(path)
    res['marks'] = marks
    # owner 2026-10-31: a one-off @handle / "edit by" is cut around (its seconds never enter a section); only a handle on
    # many frames (a burned-in tag) drops the edit
    ht = txt.get('handle_t') or [t for t, _ in txt['handles']]
    if txt['handles'] and len(ht) > max(6, 0.15 * len(ana['frames'])):
        res.update(verdict='reject', why='handle')
    elif marks:
        res.update(verdict='reject', why='watermark_mean')
    elif txt['persistent']:
        res.update(verdict='reject', why='watermark')
    elif logos:
        res.update(verdict='reject', why='logo')
    return res


# eventful / song gates (ranking_score.py, calibrated 2026-10-25 on the refs + PREVIEW2: Toji 8.1 / Gojo 9.7
# eventful = owner "good", Yuji 2.8 = owner "not eventful enough"). Romance / beauty edits are calmer by
# nature (the romance refs' segments score 2.6-8.2, median ~4), so the gate depends on the topic's pace.
EVENT_MIN = {'action': 6.0, 'calm': 3.5, 'lib': 2.0}   # lib: owner 2026-11-01 'calm edits are fine' (only near-static footage out)
SONG_MIN = 4.0


def quality(w, pop):
    """One number per window: 0.6 eventful + 0.25 song (audio) + 0.15 song popularity (0-10 scale) + the build-up into the
    drop (owner 2026-11-01: the ideal section; ranking_score.window_metrics 'buildup' 0-1, worth up to 2.5 points)."""
    return round(0.6 * w['eventful'] + 0.25 * w['song'] + 1.5 * pop + 2.5 * (w.get('buildup') or 0.0), 2)


def targets_and_distractors(judge, entry, others):
    """Character entry: the entry's character(s) vs the other entries' characters + the 10 most-favourited other
    characters of the same show. Genre (kind 'anime') entry: ANY character of that show is a target (the main
    characters + every quiz-pool character of the show), the other entries' shows are the distractors."""
    register_wikis(judge, entry, others)
    tgt = list(entry['chars'])
    oth = [c for o in others for c in o['chars'] if c not in tgt]
    show = show_key((judge.char(tgt[0]) or {}).get('anime') if tgt else '') or show_key(entry.get('anime'))
    if entry.get('kind') == 'anime':
        keys = {show_key(entry.get('anime'))} | {show_key((judge.char(c) or {}).get('anime')) for c in tgt}
        keys.discard('')
        tgt += [c['name'] for c in sorted(judge.chars, key=lambda c: -(c.get('favourites') or 0))
                if show_key(c.get('anime')) in keys and c['name'] not in tgt][:6]
        for o in others:
            ok = {show_key(o.get('anime'))} | {show_key((judge.char(c) or {}).get('anime')) for c in o['chars']}
            # a show the source's title names ('Demon Slayer x Jujutsu Kaisen') brings its whole popular cast (distract_n,
            # ranking_pool.mine_library): with only its top 2, Tengen / Daki frames passed as JJK (2026-11-01)
            oth += [c['name'] for c in sorted(judge.chars, key=lambda c: -(c.get('favourites') or 0))
                    if show_key(c.get('anime')) in ok and c['name'] not in oth and c['name'] not in tgt][:o.get('distract_n', 2)]
    elif show:
        same = sorted([c for c in judge.chars if show_key(c.get('anime')) == show and c['name'] not in tgt],
                      key=lambda c: -(c.get('favourites') or 0))[:10]
        oth += [c['name'] for c in same if c['name'] not in oth]
    for c in tgt + oth:
        if entry.get('wiki') and (c in tgt or show_key((judge.char(c) or {}).get('anime')) == show):
            judge.wiki.setdefault(c, entry['wiki'])
    oth = list(dict.fromkeys(oth))
    return list(dict.fromkeys(tgt)), oth


def own_check(ts, labs, step=0.5):
    """Window-level "main character" rule (owner 2026-10-27). labs = per-frame labels ('T' target, another character's name /
    'offlist:...' / 'other_gender', None abstains). -> a reject reason or None:
      * others (anything that is not the target) hold more than OWN_SHARE of the window's frames;
      * others own a continuous stretch of >= OWN_RUN_S seconds (a stretch is broken only by a target frame; abstaining
        frames inside it count, a long action without the face is not the target's)."""
    n = len(labs)
    if not n:
        return None
    non = sum(1 for l in labs if l not in (None, 'T'))
    if non / n > OWN_SHARE:
        return f'others_share_{non}_{n}'
    first = last = None
    for t, l in zip(ts, labs):
        if l == 'T':
            first = last = None
        elif l is not None:
            first = t if first is None else first
            last = t
            if last - first + step >= OWN_RUN_S:
                return f'others_run_{last - first + step:.1f}s'
    return None


def others_run(ts, labs, step=0.5):
    """the longest continuous stretch other characters own in a window (own_check's stretch rule: broken only by a target
    frame) in seconds; 0.0 when the target is never off screen that long. owner 2026-11-07: a main-character edit may cut to
    an opponent for a second ("they don't stand a chance"); a sustained sub-edit of another character is a shared edit."""
    best, first, last = 0.0, None, None
    for t, l in zip(ts, labs or []):
        if l == 'T':
            first = last = None
        elif l is not None:
            first = t if first is None else first
            last = t
            best = max(best, last - first + step)
    return round(best, 2)


def gap_run(ts, labs, unknown, step=0.5):
    """others_run with the unnamed-person frames counted as not-the-target (tagger-known targets only: the tagger names
    Gojo on nearly every Gojo frame, so a long stretch of people it cannot name and no Gojo is someone else's sub-edit)."""
    return others_run(ts, [l if l is not None else ('?' if u else None) for l, u in zip(labs, unknown)], step)


THEMES = ('action', 'beauty', 'romance')


def attribute(judge, cast, frames, ts, runs=None, gaps=None):
    """Library mining (owner 2026-10-31): which of the show's ranking characters OWN this section, by the character-entry
    rule (>= CHAR_MIN of the voting frames, >= 2x any other character, MIN_VOTES, no long stretch of another one).
    -> ({name: share}, [owner names]); a section nobody owns still serves the show's genre lists."""
    shares, mains = {}, []
    for c in cast:
        rest = [o for o in cast if o is not c]
        mt = judge.match_tags(frames, c.get('tags'))
        if mt is None:
            tgt, oth = targets_and_distractors(judge, c, rest)
            mt = judge.match_open(frames, tgt, oth, [t for o in rest for t in o.get('tags', [])], c.get('companions', ()))
        conf, det = mt
        shares[c['name']] = round(conf, 2)
        if runs is not None and det.get('labels') is not None:
            runs[c['name']] = others_run(ts, det['labels'])
        if gaps is not None and det.get('unknown') is not None:
            gaps[c['name']] = gap_run(ts, det['labels'], det['unknown'])
        top = max(det['others'].values()) if det.get('others') else 0
        if (det.get('votes', 0) >= MIN_VOTES.get(det.get('method'), 6) and conf >= CHAR_MIN and det.get('wins', 0) >= 2 * top
                and (det.get('labels') is None or not own_check(ts, det['labels']))):
            mains.append(c['name'])
    return shares, sorted(mains, key=lambda n: -shares[n])


END_CHAPTER_RE = re.compile(r'^\W*(end|ending tag|outro|credits?|tag|end ?card|endcard)\W*$', re.I)
TRUSTED_TAIL_S = 2.5               # an editor with no tag profile and no 'End' chapter: the last seconds are taken as the tag
TRUSTED_HINT_S = (9.0, 19.5)       # the hint windows inside a whole named edit (assemble's per-entry length range)

# ------------------------------------------------------------------ the named editors' end tag (owner 2026-11-17)
# "just try to not get the tag in". Study of 8 edits (2026-11-17): Purgify ends on a spade logo card (dark gradient + light
# leak, 4-6 s, background colour varies), Mila on a round 'MILA' logo card (~2 s, it zooms in), Kimyo on content or black,
# Xyuno on ~6 s of black. Each editor's card is the same in every video: templates (64x36 grey frames of the card, from
# sample edits) are matched in the last seconds, zoom-tolerant, normalised (colour / brightness free); trailing black is cut
# too. refs 'trusted' <channel>.tag = {"kind": "card" | "black" | "none", "lead": s cut before the detected card start (the
# card pops in over the last shot, and a zooming card matches late: Purgify 0.6, Mila 1.5)}.
TAG_DIR = os.path.join(HERE, 'refs', 'trusted_tags')
STYLE_REFS = os.path.join(HERE, 'refs', 'ranking-style-refs.json')


def rj(p, default=None):
    try:
        return json.load(open(p, encoding='utf-8'))
    except (OSError, ValueError):
        return default
TAG_FPS, TAG_TAIL_S, TAG_THR, TAG_BLACK = 4.0, 14.0, 0.8, 12.0
TAG_SCALES = (1.0, 1.15, 1.3, 1.5, 1.75)
TAG_CARD_MAX_S = 9.0               # a 'card' longer than this is not a card (the walk stops)


def _grey_frames(path, t0, t1=None, fps=TAG_FPS):
    """(t, 36x64 float32 grey) every 1/fps s from t0 (to t1): one ffmpeg pass (seeking per frame in OpenCV is slow)"""
    cmd = ['ffmpeg', '-v', 'error', '-ss', f'{max(0.0, t0):.3f}', '-i', path]
    if t1 is not None:
        cmd += ['-t', f'{max(0.1, t1 - t0):.3f}']
    raw = subprocess.run(cmd + ['-vf', f'fps={fps},scale=64:36:flags=area,format=gray', '-f', 'rawvideo', '-'],
                         capture_output=True, timeout=300).stdout
    a = np.frombuffer(raw, np.uint8)
    a = a[:len(a) // 2304 * 2304].reshape(-1, 36, 64).astype(np.float32)
    return [(round(max(0.0, t0) + i / fps, 3), g) for i, g in enumerate(a)]


def _is_black(g):
    """really black: dim AND no visible detail (a dark shot with a lit figure - Purgify's Bakugo intro - is the edit)"""
    return g.mean() < TAG_BLACK and float(np.percentile(g, 98)) < 35


def _is_dark(g):
    """black, or a small logo / text line on black (an editor's logo card or credit, see trusted_tag)"""
    return g.mean() < 16 and float(np.percentile(g, 90)) < 45


def _tag_norm(g):
    v = g.flatten() - g.mean()
    return v / (np.linalg.norm(v) + 1e-6)


def _tag_zooms(g):
    out = [g]
    for z in TAG_SCALES[1:]:
        w, h = int(round(64 / z)), int(round(36 / z))
        x, y = (64 - w) // 2, (36 - h) // 2
        out.append(cv2.resize(g[y:y + h, x:x + w], (64, 36), interpolation=cv2.INTER_LINEAR))
    return out


def tag_templates(channel_id, intro=False):
    """the editor's END card templates (<channel>.npy), or with intro=True his INTRO card ones (<channel>.intro.npy)"""
    p = os.path.join(TAG_DIR, f'{channel_id}{".intro" if intro else ""}.npy')
    if not channel_id or not os.path.exists(p):
        return None
    return np.stack([_tag_norm(g.astype(np.float32)) for g in np.load(p)])


def add_tag_template(channel_id, path, start, end=None, intro=False):
    """the editor's card frames of one sample edit (start = where the card begins, read off a contact sheet) -> appended
    to refs/trusted_tags/<channel>.npy (uint8 36x64 grey; near-black frames left out); intro=True: <channel>.intro.npy"""
    fr = [g for t, g in _grey_frames(path, start, end) if g.mean() >= TAG_BLACK]
    if not fr:
        return 0
    os.makedirs(TAG_DIR, exist_ok=True)
    p = os.path.join(TAG_DIR, f'{channel_id}{".intro" if intro else ""}.npy')
    new = np.stack(fr).round().clip(0, 255).astype(np.uint8)
    np.save(p, np.concatenate([np.load(p), new]) if os.path.exists(p) else new)
    return len(fr)


def intro_tag(path, dur, channel_id, max_s=8.0):
    """A named editor's INTRO card (owner 2026-12-03: name / logo / avatar card before the edit starts, same treatment as the
    end): walk forward from 0 over black and frames matching his intro templates (one miss allowed) -> the end of the card
    (seconds; 0.0 = none). Only template frames count: the edit's own stylised opening never matches."""
    T = tag_templates(channel_id, intro=True)
    if T is None or dur <= 0:
        return 0.0
    fr = _grey_frames(path, 0.0, min(max_s, dur))
    end, miss = 0.0, 0
    for t, g in fr:
        if _is_black(g):
            continue
        if max(float((T @ _tag_norm(z)).max()) for z in _tag_zooms(g)) >= TAG_THR:
            end, miss = t + 1.0 / TAG_FPS, 0
        else:
            miss += 1
            if miss > 1:
                break
    return round(end, 2)


def trusted_tag(path, dur, channel_id, end_chapter=None, profile=None):
    """Where a named editor's tag starts -> {'start', 'lead_in', 'how', 'card', 'black'}: the section is lead_in .. start.
    Walk back from the end: trailing black, then the editor's card (template match, one miss allowed); the black BEFORE
    a card is the edit's own (Purgify's 'they used to call us a joke' text on black) and stays. No profile: the old
    TRUSTED_TAIL_S guess. The 'End' chapter (when there is one) caps it."""
    prof = profile if profile is not None else ((rj(STYLE_REFS, {}).get('trusted') or {}).get(channel_id) or {}).get('tag') or {}
    kind, lead = prof.get('kind'), float(prof.get('lead', 0.5))
    fr = _grey_frames(path, dur - TAG_TAIL_S) if dur > 0 else []
    res = {'how': None, 'card': None, 'black': None}
    i = len(fr) - 1
    while i >= 0 and _is_black(fr[i][1]):
        i -= 1
    if i < len(fr) - 1:
        res['black'] = fr[i + 1][0]
    T = tag_templates(channel_id) if kind == 'card' else None
    if T is not None and i >= 0:
        j, miss, card = i, 0, None
        while j >= 0 and fr[i][0] - fr[j][0] <= TAG_CARD_MAX_S:
            if card is None and _is_dark(fr[j][1]):   # logos on black between the card and the black (Minatox): walk on
                j -= 1
                continue
            if max(float((T @ _tag_norm(z)).max()) for z in _tag_zooms(fr[j][1])) >= TAG_THR:
                card, miss = fr[j][0], 0
            else:
                miss += 1
                if miss > 1:
                    break
            j -= 1
        res['card'] = card
    cands = []
    if res['card'] is not None:
        cands.append((res['card'] - lead, f'card-{lead}'))
    if res['black'] is not None:
        cands.append((res['black'] - 0.1, 'black'))
    if end_chapter:
        cands.append((end_chapter - 0.2, 'end_chapter'))
    if not cands and kind not in ('card', 'black', 'none'):
        cands.append((dur - TRUSTED_TAIL_S, 'tail_guess'))           # an editor never profiled: the old guess
    start, how = min(cands) if cands else (dur - 0.3, 'none')
    start = max(0.0, min(start, dur - 0.3))
    # 2026-11-18: a logo / credit on black right before the cut is tag too (Minatox's three logos and 'by Minatox' credit,
    # Purgify's spade forming on black - the 11-17 review). Such frames stay dark: mean < 16 and 90 % of the pixels < 45,
    # where an anime shot almost never is. Walk back over them (one brighter frame allowed) and cut where they begin.
    k = max((n for n, (t, _) in enumerate(fr) if t < start), default=-1)
    dark, miss = None, 0
    while k >= 0 and start - fr[k][0] <= TAG_CARD_MAX_S:
        if _is_dark(fr[k][1]):
            dark, miss = fr[k][0], 0
        else:
            miss += 1
            if miss > 1:
                break
        k -= 1
    if dark is not None and start - dark >= 0.4:
        start, how = max(0.0, dark - 0.05), f'{how}+dark'
    res.update(start=round(start, 2), how=how, dark=dark)
    # the edit's first frame that is not pure black
    head = _grey_frames(path, 0.0, min(4.0, dur))
    res['lead_in'] = next((t for t, g in head if g.mean() >= 3.0), 0.0)   # only true black (a dark shot is the edit)
    return res


# ------------------------------------------------------------------ generic end credit / tag card (owner 2026-12-03)
# "every ranking clip must have the editor's END credit / tag screen removed ... you should cut those out already when you
# upload the clips": 39E9PnqJai0 ended on Xyuno's 'XYUNO' name card (his profile said 'black, no logo', and a named edit's
# span ignored the OCR'd name). This works for EVERY editor, profiled or not: walk back from the end over black, logos /
# credits on black, and frames whose OCR text is the editor's name / a handle / 'thanks for watching' / 'subscribe' shown
# as a CARD (a still picture, or big / centred text - a small corner watermark over moving footage is the edit's own and
# stays), plus the still frames of the same card. The head gets the same check (a name card before the edit starts).
END_CARD_TAIL_S, END_CARD_HEAD_S, END_CARD_FPS = 10.0, 4.0, 8.0   # 8 fps: a card can be the last 2-3 frames
END_CARD_STILL = 3.0               # mean abs grey difference (64x36, 0-255) under which two frames are the same picture
END_CARD_WORDS = re.compile(r"th(a|e)nk\w* *(you|u)? *(for|4) *w|thanks? for|subscri|follow (me|my)|\bsub\b|"
                            r"\bed\w{1,4} *by|for watch|\bmade by|\bby\s*@|\bcc\s*[:@]|tik ?tok|instagram|\.com\b|@\w", re.I)
# a small 'Copyright @xyuno.mp4 All Rights Reserved' line runs through a whole edit: a watermark, never a card
END_CARD_WATERMARK = re.compile(r'copyright|rights reserved|\(c\)|©', re.I)


def _end_card_frames(path, t0, t1, fps=END_CARD_FPS, width=640):
    """(t, bgr width-640 frame, 36x64 float grey) every 1/fps s in [t0, t1): one ffmpeg pass"""
    pr = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height',
                         '-of', 'csv=p=0', path], capture_output=True, text=True)
    try:
        W, H = [int(x) for x in pr.stdout.strip().split('\n')[0].split(',')[:2]]
    except ValueError:
        return []
    h = max(2, int(round(H * width / W / 2)) * 2)
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{max(0.0, t0):.3f}', '-i', path, '-t', f'{max(0.1, t1 - t0):.3f}',
                          '-vf', f'fps={fps},scale={width}:{h}', '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-'],
                         capture_output=True, timeout=300).stdout
    n = len(raw) // (width * h * 3)
    a = np.frombuffer(raw[:n * width * h * 3], np.uint8).reshape(n, h, width, 3)
    out = []
    for i, f in enumerate(a):
        g = cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (64, 36), interpolation=cv2.INTER_AREA).astype(np.float32)
        out.append((round(max(0.0, t0) + i / fps, 3), f, g))
    return out


def _card_text(f, keys):
    """OCR of one frame -> ([(text, box, big)] that read as an editor credit: the editor's name, a handle, a credit word],
    other text: a lyric / subtitle line)"""
    hits, other = [], []
    for tx, b in ocr(f):
        if len(re.sub(r'[^A-Za-z]', '', tx)) < 3:
            continue
        if END_CARD_WATERMARK.search(tx):
            continue
        if END_CARD_WORDS.search(tx) or (keys and fuzzy_handle(tx, keys)):
            cx = 0.5 * (b[0] + b[2])
            big = (b[2] - b[0]) * (b[3] - b[1]) >= 0.012 or (0.3 <= cx <= 0.7 and (b[3] - b[1]) >= 0.05)
            hits.append((tx, b, big))
        else:
            other.append(tx)
    return hits, other


def _flat(f):
    """share of the picture within +-12 grey levels of its most common level (a plain card background)"""
    g = cv2.cvtColor(cv2.resize(f, (160, 90), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    hist = np.bincount((g // 8).ravel(), minlength=32)
    k = int(hist.argmax())
    return float(hist[max(0, k - 1):k + 2].sum()) / g.size


def _logo_on_black(f):
    """a logo / avatar on black: >= 80 % near-black, a lit element (luma > 80) of 0.2-25 % of the picture, centred
    (card_frame wants a > 150 element: Minatox's blue avatar ring stays under it)"""
    g = cv2.cvtColor(cv2.resize(f, (160, 90), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    if (g < 28).mean() < 0.8:
        return False
    m = g > 80
    if not 0.002 <= m.mean() <= 0.25:
        return False
    ys, xs = np.nonzero(m)
    return abs(xs.mean() / 160 - 0.5) < 0.2 and abs(ys.mean() / 90 - 0.5) < 0.25 and (xs.max() - xs.min()) < 0.6 * 160


def _card_class(fr, i, keys, memo, head=False):
    """frame i: 'black' / 'dark' / 'card' (credit text shown as a card) / 'still' (no motion) / None, + OCR evidence.
    Lazy (memo): the walk OCRs only the frames it visits, so a clean ending costs 2-3 OCR calls."""
    if i in memo:
        return memo[i]
    t, f, g = fr[i]
    d = [float(np.abs(g - fr[j][2]).mean()) for j in (i - 1, i + 1) if 0 <= j < len(fr)]
    still = bool(d) and min(d) < END_CARD_STILL
    if _is_black(g):
        memo[i] = ('black', None)
        return memo[i]
    hits, other = _card_text(f, keys)
    dark = _is_dark(g)
    # 2026-12-03 audit: the name over the edit's own footage (Kimyo's opening title, Xyuno's copyright line) is the edit;
    # a CARD is the credit on black / on a plain background
    plain = dark or _flat(f) >= 0.5
    dim = dark or (g.mean() < 24 and _flat(f) >= 0.7)
    # the credit must be the card's subject: big text on a plain picture, or centred text on black (a small corner
    # 'Purgify' over a shot fading out is the watermark)
    cen = [h for h in hits if 0.25 <= 0.5 * (h[1][0] + h[1][2]) <= 0.75]
    if (plain and not head and any(h[2] for h in hits)) or (dark and cen):   # head: on black only (titles over shots stay)
        memo[i] = ('card', (cen or hits)[0][0])
    elif not hits and not other and (card_frame(f) or _logo_on_black(f)):   # a logo on black (no text); a dim fade-out of a shot is not one
        memo[i] = ('dark', None)
    elif dim:
        # near-black with faint / mis-read text (a credit OCR missed in this frame, or the edit's own lyrics on black):
        # part of a run, never the evidence for one
        memo[i] = ('lyric' if other else 'dim', None)
    elif still:
        memo[i] = ('still', None)
    else:
        memo[i] = (None, None)
    return memo[i]


def end_card(path, dur, keys=(), tail=END_CARD_TAIL_S, head=END_CARD_HEAD_S):
    """Generic end credit / tag card of ANY edit -> {'start': cut time (= dur when the end is clean), 'how', 'text',
    'lead_in': first frame after an intro name card / black (0.0 when clean), 'intro'}. See END_CARD_* above."""
    keys = set(keys or ())
    res = {'start': round(float(dur), 2), 'how': None, 'text': None, 'lead_in': 0.0, 'intro': None}
    fr = _end_card_frames(path, max(0.0, dur - tail), dur)
    memo = {}
    i, miss, first, card, dark_n = len(fr) - 1, 0, None, None, 0
    while i >= 0:
        k, ev = _card_class(fr, i, keys, memo)
        # a still frame belongs to the card only when it is the same picture as the card frame next to it in the run
        same = k == 'still' and first is not None and float(np.abs(fr[i][2] - fr[first][2]).mean()) < 2 * END_CARD_STILL
        if k in ('black', 'dark', 'card', 'dim', 'lyric') or same:
            first, miss = i, 0
            if k == 'card':
                card = card or ev
            dark_n += k == 'dark'
        else:
            miss += 1
            if miss > 1:
                break
        i -= 1
    while first is not None and first < len(fr) and _card_class(fr, first, keys, memo)[0] in ('dim', 'lyric') and card:
        first += 1                     # the run starts at its first black / logo / credit frame, not a dim lead-in
    # the card before its text is readable (Minatox's avatar pops in 0.4 s before 'minatox' shows): the same picture
    while card and first is not None and first > 0 and float(np.abs(fr[first - 1][2] - fr[first][2]).mean()) < 4 * END_CARD_STILL:
        first -= 1
    if first is not None:
        if card or dark_n / END_CARD_FPS >= 0.4:
            res['start'] = round(max(0.0, fr[first][0] - 1.0 / END_CARD_FPS), 2)   # a card fades / pops in: one frame of slack
            res['how'] = 'card' if card else 'dark'
            res['text'] = card
    if res['how'] is None:
        # no credit read: the edit ends where the picture drops to black / near-black without text (a logo too faint to
        # read, the black after the edit); lyrics on black stop the walk (Purgify ends on them: the edit's own)
        k = len(fr) - 1
        while k >= 0 and _card_class(fr, k, keys, memo)[0] in ('black', 'dim', 'dark'):
            k -= 1
        if k < len(fr) - 1 and dur - fr[k + 1][0] >= 0.1:
            res['start'] = round(max(0.0, fr[k + 1][0] - 0.5 / END_CARD_FPS), 2)
            res['how'] = 'black'
    # the head: black, then a name card (the editor's name / handle on a still or dark picture) before the edit begins
    hf = _end_card_frames(path, 0.0, min(head, dur * 0.25))
    hm = {}
    hc = lambda x: _card_class(hf, x, keys, hm, head=True)   # noqa: E731
    j, last, hcard = 0, None, None
    # after a credit is read, its fade-out (dim / unreadable text on black) belongs to the card too (Minatox 'edited by')
    while j < len(hf) and (hc(j)[0] in ('black', 'dark', 'card') or (hc(j)[0] == 'still' and last is not None)
                           or (hc(j)[0] in ('dim', 'lyric') and hcard)):
        if hc(j)[0] == 'card':                  # a lyric word on black ('TONIGHT') opens many edits: only a credit counts
            hcard = hcard or hc(j)[1]
        last = j
        j += 1
    if last is not None and hcard:            # leading black alone is the edit's own (owner: everything else untouched)
        res['lead_in'] = round(hf[last][0] + 1.0 / END_CARD_FPS, 2)
        res['intro'] = hcard
    return res


def evaluate(res, entry, others, judge, seg_len, pace_kind='action', max_pass=3, all_infos=(), theme=None, distinct=False,
             cast=None, approved=False, named=False):
    """Phrase-aligned 18-24 s windows (ranking_score.phrase_windows) -> text / subtitle / eventful / song
    gates -> safety -> character match. Keeps up to `max_pass` passing windows (best quality first) so the
    builder can balance the entry lengths. seg_len (old fixed length) only caps the window: (min, max).
    distinct=True (the pool miner): the passing windows do not overlap, each is its own section of the edit.
    Library mode (owner 2026-10-31): entry = the SHOW (kind anime: any of its characters owns the window), theme 'any'
    (every theme the section passes is recorded), cast = the show's ranking characters: each passed window records
    which of them own it (attribute).
    approved=True (owner 2026-11-15: an edit of an approved editor - refs/ranking-style-refs.json - must give a section): when
    no window passes, the best windows pass with the soft gates relaxed (subtitles, eventful, song, character, main
    character, reference theme, name sting); each relaxed window lists the gates it failed in w['relaxed'] for the review.
    Safety, rating and overlap stay hard.
    named=True (owner 2026-11-15, the editors the owner named - refs 'trusted': "keep all, they are the best sources",
    "don't reject any except if not anime"): no quality / character / theme / name gates at all, only safety; the sections
    end before the editor's 'End' / 'Outro' chapter (owner: "there is a marker for End and that is when they plug the tag")."""
    import ranking_score as RS
    txt, path = res['_txt'], res['path']
    ana = res.get('_ana')
    v, a = RS.curves(path, os.path.join(os.path.dirname(os.path.dirname(path)), 'cache', 'ev'))
    dur = a['dur']
    lo, hi = min(1.5, 0.08 * dur), dur - max(2.0, 0.1 * dur)           # skip the editor's intro / end card
    if dur <= SHORT_EDIT_S:
        # owner 2026-11-01 (a 26 s 'Alisa - ESPRESSO [Edit/AMV]'): a short edit is used straight out of the box, nearly whole
        lo, hi = 0.5, dur - 0.5
    ana = ana if ana is not None else decode(path)
    lo0, hi0 = lo, hi
    tags, lo, hi = editor_tags(txt, res, ana, dur, lo, hi)
    res['editor_tags'] = tags
    if hi <= lo and os.environ.get('RANKING_KEEP_NAMES', '1') != '0':
        lo, hi = lo0, hi0             # the editor's tags fill the edit: keep them (owner 2026-11-10), windows still avoid them first
        res['name_kept'] = True
    if named:
        chs = (res.get('_info') or {}).get('chapters') or []
        tag_t = [float(c.get('start_time') or 0) for c in chs
                 if END_CHAPTER_RE.search(c.get('title') or '') and float(c.get('start_time') or 0) > 0.3 * dur]
        if tag_t:
            res['end_chapter'] = min(tag_t)
        res['chapters'] = [(c.get('start_time'), c.get('title')) for c in chs][:12]
        # owner 2026-11-17 "keep the whole edit, the ranking video decides how long and where; just try to not get the tag
        # in": the span is the edit's first frame .. the editor's tag (trusted_tag: card template / black / 'End' chapter).
        # Names and watermarks inside stay (never blurred).
        tg = trusted_tag(path, dur, (res.get('_info') or {}).get('channel_id'), min(tag_t) if tag_t else None)
        # owner 2026-12-03: the generic end credit check too (Xyuno's 'XYUNO' card passed a profile that said 'black')
        ec = end_card(path, dur, _handle_keys(res))
        res['end_card'] = ec
        if ec['start'] < tg['start'] - 0.05:
            tg.update(start=ec['start'], how=f'{tg.get("how")}+endcard', end_card=ec.get('text') or ec.get('how'))
        if ec['lead_in'] > tg['lead_in']:
            tg['lead_in'] = ec['lead_in']
        res['tag'] = tg
        lo, hi = tg['lead_in'], tg['start']
        if hi - lo < 6.0:
            lo, hi = 0.0, tg['start']
        if res.get('_use'):                      # refs/ranking-picks.json: only the seconds that were looked at and found good
            lo, hi = max(lo, float(res['_use'][0])), min(hi, float(res['_use'][1]))
    else:
        # owner 2026-12-03 "every ranking clip must have the editor's END credit removed", for EVERY editor: no window
        # (nor its stored margin, see stage_item) reaches the end card; an intro name card is skipped the same way
        ec = end_card(path, dur, _handle_keys(res))
        res['end_card'] = ec
        hi = min(hi, ec['start'] - 0.05)
        lo = max(lo, ec['lead_in'])
    if hi <= lo:
        res.update(verdict='reject', why='editor_tag', windows=[], quality=0, conf=0, match=None)
        res.pop('_ana', None)
        return res
    seg = seg_len if isinstance(seg_len, tuple) else (RS.SEG_MIN, min(RS.SEG_MAX, seg_len or RS.SEG_MAX))
    seg_hi = seg[1]
    seg = (seg[0], min(seg[1], (dur - 1.0) if dur <= SHORT_EDIT_S else MAX_SHARE * dur))
    if dur <= SHORT_EDIT_S:   # owner refs are 9-60 s: a short edit gives one section of 12 s .. the whole edit (- 1 s)
        seg = (SHORT_SEC_MIN, max(SHORT_SEC_MIN, min(seg_hi, dur - 1.0)))   # under 13 s: nothing fits (too short)
    if named:
        # the whole edit is the section; these windows are only HINTS where the ranking video may cut it (assemble picks
        # the length: 9 s .. ~19 s per entry), so they span that range
        seg = (min(TRUSTED_HINT_S[0], hi - lo - 0.05), min(TRUSTED_HINT_S[1], hi - lo))
    # owner 2026-10-28: a bad stretch (title cards on black, a white-out) is no reason to drop the edit: it costs the
    # window quality, so a clean section of the same edit wins, and a short edit still keeps its best section
    dead = np.array(dead_runs(ana))
    res['dead_t'] = dead.tolist()
    avoid = [float(x) for a_, b_ in AVOID.get(res.get('id'), ()) for x in np.arange(a_, b_ + 0.01, 0.5)]
    skip = sorted(set(txt.get('brand_t', [])) | {t['t'] for t in tags} | set(avoid))
    if named:
        skip = sorted(set(avoid))            # names are kept in a named editor's edit: they never split the hints
    def mkwins(lo_, k=24):
        ws = (RS.phrase_windows(v, a, lo_, hi, seg=seg, target=0.5 * (seg[0] + seg[1]), k=k, skip=skip)
              if hi - lo_ >= seg[0] else [])
        pop_, song_ = RS.song_popularity(res.get('_info') or {}, all_infos)
        txt_t = np.array(sorted(txt['per_t']))
        txt_cov = (np.array([sum((b[2] - b[0]) * (b[3] - b[1]) for _, b in txt['per_t'][t]) for t in txt_t])
                   if len(txt_t) else np.zeros(0))
        subs = np.array(txt['subs'])
        for w in ws:
            m = (txt_t >= w['s']) & (txt_t < w['e'])
            w['text_cover'] = round(float(txt_cov[m].mean()) if m.any() else 0.0, 3)
            w['subs'] = round(float(((subs >= w['s']) & (subs < w['e'])).sum()) / max(1, w['len'] * 2) if len(subs) else 0.0, 2)
            w['song_pop'], w['song_name'] = pop_, song_
            w['dead_s'] = round(0.5 * float(((dead >= w['s']) & (dead < w['e'])).sum()), 1) if len(dead) else 0.0
            w['quality'] = round(quality(w, pop_) - 15 * w['text_cover'] - 0.6 * w['dead_s'], 2)
        return ws
    wins = mkwins(lo)
    wins.sort(key=lambda w: -w['quality'])
    # the owner's named editors: no character check (their edits are kept whatever the show) -> no targets needed
    tgt, oth = ([], []) if named else targets_and_distractors(judge, entry, others)
    fr_t = sorted(ana['frames'])
    other_tags = [t for o in others for t in o.get('tags', [])]
    lab_cache, expl_cache, diag_cache, meth = {}, {}, {}, ['']

    def labels_for(ts):
        """Per-frame character labels (cached per source): 'T' target, another character, None abstains.
        -> (labels, None), or (None, details) when the check has no per-frame labels (SigLIP fallback)."""
        miss = [t for t in ts if t not in lab_cache]
        if miss:
            fr = [ana['frames'][t] for t in miss]
            mt = judge.match_tags(fr, entry.get('tags'))
            if mt is None:
                mt = judge.match_open(fr, tgt, oth, other_tags, entry.get('companions', ()))
            conf_, det = mt
            meth[0] = det.get('method')
            if det.get('labels') is None:
                return None, mt
            for t, l in zip(miss, det['labels']):
                lab_cache[t] = l
            for t, x in zip(miss, det.get('explicit_frames') or [False] * len(miss)):
                expl_cache[t] = x
            for t, x in zip(miss, det.get('diag') or [None] * len(miss)):
                diag_cache[t] = x
        return [lab_cache[t] for t in ts], None

    passed = []
    keep_names = [False]   # the last resort below: windows with an editor-name flash pass (the name stays)
    relax = [False]        # approved editor, nothing passed: soft gates only record what failed (w['relaxed'])

    def soft(w, why):
        """a soft gate failed: reject, or (relaxed pass) note it and go on"""
        if relax[0]:
            w.setdefault('relaxed', []).append(why)
            return False
        w['reject'] = why
        return True
    # owner 2026-11-01: 'if the title names the character, trust the edit is about that person' (a character entry: the
    # who-owns-the-window gates are skipped; safety, rating, quality and the reference gate still apply)
    trusted = entry.get('kind') != 'anime' and bool(title_names(res.get('title'), [entry]))
    style = style_match({'title': res.get('title'), 'duration': dur})   # the owner's reference style (short '[Edit/AMV]')

    def trusted_window(w):
        """a named editor's window: safety only; themes / characters are recorded for the lists, never gate"""
        wait_ram('the next window', need=min(MIN_FREE_GB, 0.7))
        ts = [t for t in fr_t if w['s'] <= t < w['e']]
        frames = [ana['frames'][t] for t in ts]
        if not frames:
            w['reject'] = 'no_frames'
            return False
        ok, why = judge.safe(frames)
        if not ok:
            w['reject'] = why
            return False
        w['conf'], w['match'], w['trusted_editor'] = 1.0, {'method': 'trusted_editor', 'votes': 0, 'wins': 0, 'others': {}}, True
        w['themes'] = ['action']
        if theme and os.environ.get('RANKING_REF_GATE', '1') != '0':
            try:
                import ranking_profile as RP
                f = RP.measure(path, w['s'], w['e'], per_t={t: txt['per_t'][t] for t in txt['per_t'] if w['s'] <= t < w['e']},
                               audio=a)
                f['manga_siglip'] = RP.manga_siglip(judge.sig, frames)
                gs = {th: RP.gate(f, th) for th in (THEMES if theme == 'any' else (theme,))}
                ok_th = [th for th in gs if gs[th]['ok']]
                th = max(ok_th or list(gs), key=lambda k: gs[k]['ref_score'] or 0)
                w.update(theme=th, themes=ok_th or [th], ref_score=gs[th]['ref_score'], ref_groups=gs[th]['ref_groups'],
                         manga=gs[th]['manga'], manga_share=gs[th].get('manga_share'))
            except Exception as ex:  # noqa: BLE001  (the themes are only tags here)
                log(f'ref profile failed: {ex}')
        if cast:
            try:
                w['cast_runs'], w['cast_gaps'] = {}, {}
                w['cast'], w['mains'] = attribute(judge, cast, frames, ts, runs=w['cast_runs'], gaps=w['cast_gaps'])
            except Exception as ex:  # noqa: BLE001
                log(f'attribute failed: {ex}')
        passed.append(w)
        return True

    def try_window(w):
        if distinct and any(min(w['e'], p['e']) - max(w['s'], p['s']) > 2.0 for p in passed):
            w['reject'] = 'overlaps_a_section'          # owner 2026-10-28: several sections of one edit, never the same twice
            return False
        if named:
            return trusted_window(w)
        if w['subs'] > 0.15 and soft(w, 'subtitles'):
            return False
        # the owner's reference style includes calm edits ('Gojo Eyes - Fluxxwave「AMV」' 2.8): a short '[Edit/AMV]' edit
        # gets 1 point of slack (2026-11-01)
        if w['eventful'] < EVENT_MIN[pace_kind] - (1.0 if style else 0.0) and soft(w, f'not_eventful_{w["eventful"]}'):
            return False
        if w['song'] < SONG_MIN and soft(w, f'weak_song_{w["song"]}'):
            return False
        # models are already resident here; one window adds ~0.1 GB. Waiting for the full threshold while this
        # process itself holds ~3 GB of models deadlocked on the 16 GB PC (2026-10-25), so the per-window
        # pause uses a lower floor; loading models / rendering still wait for MIN_FREE_GB
        wait_ram('the next window', need=min(MIN_FREE_GB, 0.7))
        ts = [t for t in fr_t if w['s'] <= t < w['e']]                     # 2 fps
        frames = [ana['frames'][t] for t in ts]
        if not frames:
            return False
        ok, why = judge.safe(frames)
        if not ok:
            w['reject'] = why
            return False
        labs, mt = labels_for(ts)
        if labs is not None:
            cnt = {}
            for l in labs:
                if l not in (None, 'T'):
                    cnt[l] = cnt.get(l, 0) + 1
            votes, wn = sum(l is not None for l in labs), sum(l == 'T' for l in labs)
            det = {'method': meth[0], 'votes': votes, 'wins': wn, 'others': cnt, 'frames': len(frames),
                   'rating_flags': sum(bool(expl_cache.get(t)) for t in ts)}
            conf = wn / votes if votes else 0.0
            if os.environ.get('RANKING_DIAG'):
                w['diag'] = [(t, diag_cache.get(t)) for t in ts]
            w['labels'] = ''.join('T' if l == 'T' else '.' if l is None else 'x' for l in labs)
        else:
            conf, det = mt
        if det.get('method') == 'wd_tagger' and det['rating_flags'] > 0.1 * len(frames):
            w['reject'] = 'rating'
            return False
        w['conf'], w['match'] = round(conf, 2), det
        top_other = max(det['others'].values()) if det['others'] else 0
        # the entry's character must clearly own the window: >= 60 % of the voting frames and at least twice
        # any other single character (0.5 / near-ties let Yuta-heavy windows pass as Toji in the preview)
        if trusted:
            w['title_trusted'] = True
        elif (not (det['votes'] >= MIN_VOTES.get(det.get('method'), 6) and conf >= CHAR_MIN and det['wins'] >= 2 * top_other)
              and soft(w, 'character')):
            return False
        # owner 2026-10-27: the entry's character must be the MAIN character of the section: no other character (off-list
        # and unknown ones included) owns a long continuous stretch or more than a third of it
        if labs is not None and not trusted:
            why = own_check(ts, labs)
            if why and soft(w, why):
                return False
        # owner 2026-10-25 late: ON PAR with ALL our analysed reference edits in quality + the theme's vibe
        # (ranking_profile: effects / camera + 3D / text / sync / rhythm / grade vs the theme's reference profile);
        # manga-panel edits are only a fallback (flagged, ranked below anime-footage edits)
        if theme and os.environ.get('RANKING_REF_GATE', '1') != '0':
            import ranking_profile as RP
            try:
                f = RP.measure(path, w['s'], w['e'], per_t={t: txt['per_t'][t] for t in txt['per_t']
                                                             if w['s'] <= t < w['e']}, audio=a)
                f['manga_siglip'] = RP.manga_siglip(judge.sig, frames)
                # theme 'any' (the library, owner 2026-10-31): every theme the section is on par with (one section can
                # serve strongest lists AND waifu / romance lists); the best-scoring passing theme is its own
                gs = {th: RP.gate(f, th) for th in (THEMES if theme == 'any' else (theme,))}
            except Exception as ex:  # noqa: BLE001
                log(f'ref profile failed: {ex}')
                gs = {th: {'ref_score': None, 'ref_groups': {}, 'manga': False, 'ok': True, 'why': 'error'}
                      for th in (THEMES if theme == 'any' else (theme,))}
            ok_th = [th for th in gs if gs[th]['ok']]
            th = max(ok_th or list(gs), key=lambda k: gs[k]['ref_score'] or 0)
            g = gs[th]
            w.update(theme=th, themes=ok_th, ref_score=g['ref_score'], ref_groups=g['ref_groups'], manga=g['manga'],
                     manga_share=g.get('manga_share'))
            if not ok_th:
                if soft(w, g['why']):
                    return False
                w['themes'] = [th]        # relaxed: the closest theme carries it
        if os.environ.get('RANKING_STING', '1') != '0':
            st_t = []
            marks = sting_scan(path, w['s'], w['e'], res, cache=res.setdefault('_sting', {}), times=st_t)
            if marks:
                w['sting'], w['sting_t'] = marks, st_t
                if not keep_names[0] and not relax[0]:
                    w['reject'] = 'name_sting'
                    return False
                w['name_kept'] = True   # owner 2026-11-10: no clean cut fits -> the editor's name stays (never blurred)
        if cast:
            w['cast_runs'], w['cast_gaps'] = {}, {}
            w['cast'], w['mains'] = attribute(judge, cast, frames, ts, runs=w['cast_runs'], gaps=w['cast_gaps'])
        passed.append(w)
        return True

    if named:
        # owner 2026-11-17: ONE section = the whole edit up to the tag; the best phrase windows inside go along as hints
        # (assemble starts the entry at the best one and picks the length). Safety over the whole edit is the only gate.
        best = wins[0] if wins else {}
        wf = {k: best.get(k) for k in ('eventful', 'song', 'song_pop', 'song_name', 'text_cover', 'subs', 'dead_s')}
        wf.update(s=round(lo, 2), e=round(hi, 2), len=round(hi - lo, 2), quality=best.get('quality') or 0.0, whole_edit=True,
                  hints=[{'s': round(w['s'], 2), 'e': round(w['e'], 2), 'q': w['quality']} for w in wins[:6]])
        if not trusted_window(wf) and str(wf.get('reject') or '').startswith(('nudenet', 'siglip_unsafe')):
            # an unsafe moment drops only itself: the longest clean stretch (>= TRUSTED_HINT_S[0], 1 s clear of every
            # flagged frame) is the section, checked again in full
            ts = [t for t in fr_t if lo <= t < hi]
            bad = judge.unsafe_times([ana['frames'][t] for t in ts], ts)
            edges = [lo] + [x for t in bad for x in (t - 1.0, t + 1.0)] + [hi]
            spans = [(max(lo, edges[i]), min(hi, edges[i + 1])) for i in range(0, len(edges) - 1, 2)]
            spans = [sp for sp in spans if sp[1] - sp[0] >= TRUSTED_HINT_S[0]]
            if spans:
                s1, e1 = max(spans, key=lambda sp: sp[1] - sp[0])
                was = wf.pop('reject')
                wf.update(s=round(s1, 2), e=round(e1, 2), len=round(e1 - s1, 2), unsafe_cut=[round(t, 1) for t in bad][:20],
                          hints=[h for h in wf['hints'] if h['s'] >= s1 - 0.01 and h['e'] <= e1 + 0.01])
                log(f'{res.get("id")}: {was} at {[round(t, 1) for t in bad][:8]} -> the clean stretch {s1:.1f}-{e1:.1f}s')
                trusted_window(wf)
        res['windows'] = [wf]
        res.pop('_ana', None)
        res.pop('_sting', None)
        if passed:
            res.update(verdict='ok', why='', window=wf, conf=1.0, match=wf['match'], passed=[wf], quality=wf['quality'])
        else:
            res.update(verdict='reject', why=wf.get('reject') or 'unsafe', quality=wf['quality'], conf=0, match=None)
        return res

    for w in wins:
        if len(passed) >= max_pass:
            break
        try_window(w)
    # a window rejected because ANOTHER character owns part of it: the target's own section may start later. Anchor
    # candidate windows where the target's span starts (first phrase boundary after it) so the later section can win.
    if not named and len(passed) < max_pass and any(w.get('reject') == 'character' or str(w.get('reject', '')).startswith('others_')
                                                     for w in wins):
        ts_all = [t for t in fr_t if lo <= t < hi]
        labs_all, _ = labels_for(ts_all) if ts_all else (None, None)
        if labs_all is not None:
            T = [t for t, l in zip(ts_all, labs_all) if l == 'T']
            starts = []
            for t in T:
                ahead = sum(1 for x in T if t <= x < t + 6.0)
                behind = sum(1 for x in T if t - 3.0 <= x < t)
                if ahead >= 4 and behind <= 1 and all(abs(t - s_) > 3.0 for s_ in starts):
                    starts.append(t)
            seen = {(w['s'], w['e']) for w in wins}
            extra = []
            for s0 in starts[:3]:
                for w in mkwins(max(lo, s0 - 1.0), k=3):
                    if (w['s'], w['e']) not in seen and w['s'] >= s0 - 1.01:
                        seen.add((w['s'], w['e']))
                        w['anchored'] = round(s0, 1)
                        extra.append(w)
            extra.sort(key=lambda w: -w['quality'])
            for w in extra:
                if len(passed) >= max_pass:
                    break
                try_window(w)
            wins += extra
    # a window that failed on an editor-name flash the 2 fps text gate missed (name_sting): the edit usually has a clean
    # stretch before / after it. Owner 2026-11-10 asked to blur the name instead -> no (hiding the creator's name =
    # DMCA 1202 + the editor's strike risk): the flash times join `skip` and the windows around them are tried (up to 3
    # rounds: a new window may hit another flash). Short edits (<= 45 s) may give 12 s sections here too.
    for _ in range(3):
        if len(passed) >= max_pass:
            break
        new_t = {t for w in wins for t in w.get('sting_t', ())} - set(skip)
        if not new_t:
            break
        skip = sorted(set(skip) | new_t)
        seen = {(w['s'], w['e']) for w in wins}
        extra = [w for w in mkwins(lo) if (w['s'], w['e']) not in seen]
        if not extra:
            break
        extra.sort(key=lambda w: -w['quality'])
        for w in extra:
            if len(passed) >= max_pass:
                break
            w['around_sting'] = True
            try_window(w)
        wins += extra
    # owner 2026-11-10 "we prioritise cutting but if we can't we keep the tag" (more clips per download): no clean section
    # at all -> the windows that only failed on a name flash, and the windows the name seconds blocked, pass with the
    # editor's name in them (flagged name_kept for the review)
    if not passed and os.environ.get('RANKING_KEEP_NAMES', '1') != '0':
        keep_names[0] = True
        skip = sorted(set(avoid))            # review-flagged spans stay out; the editor-name seconds no longer do
        seen = {(w['s'], w['e']) for w in wins}
        fresh = sorted([w for w in mkwins(lo) if (w['s'], w['e']) not in seen], key=lambda w: -w['quality'])
        retry = sorted([w for w in wins if w.get('reject') == 'name_sting'], key=lambda w: -w['quality'])
        for w in retry + fresh:
            if len(passed) >= max_pass:
                break
            w.pop('reject', None)
            try_window(w)
        wins += fresh
    # owner 2026-11-15 ("I human checked [the channels] ... every download should give a section"): an approved editor's
    # edit never comes back empty when a window exists. The best windows (fewest soft failures, then quality) pass with the
    # soft gates relaxed; at most APPROVED_RELAXED_MAX of them, flagged for the review.
    if not passed and approved and wins and os.environ.get('RANKING_APPROVED_RELAX', '1') != '0':
        relax[0] = keep_names[0] = True
        n_max = min(max_pass, int(os.environ.get('RANKING_APPROVED_RELAXED_MAX', '3')))
        hard = ('overlaps_a_section', 'rating', 'nudenet')
        cand = [w for w in wins if w.get('reject') not in hard and not str(w.get('reject') or '').startswith('siglip_unsafe')]
        cand.sort(key=lambda w: (w.get('reject') is not None and w.get('reject') != 'character', -w['quality']))
        for w in cand:
            if len(passed) >= n_max:
                break
            was = w.pop('reject', None)
            w.pop('relaxed', None)
            if not try_window(w) and 'reject' not in w and was:
                w['reject'] = was            # a hard gate refused it again: keep the old reason on the sheet
        if passed:
            res['relaxed'] = True
    res['windows'] = wins
    res.pop('_ana', None)
    res.pop('_sting', None)
    if passed:
        passed.sort(key=lambda w: (bool(w.get('manga')), -w['quality']))      # anime footage first
        best = passed[0]
        res.update(verdict='ok', why='', window=best, conf=best['conf'], match=best['match'], passed=passed,
                   quality=best['quality'])
        return res
    res.update(verdict='reject', why='no_window', quality=max([w['quality'] for w in wins] + [0]),
               conf=max([w.get('conf', 0) for w in wins] + [0]), match=[w.get('match') for w in wins][:3])
    return res


# ---------------------------------------------------------------- render

def font(size, weight=800):
    from PIL import ImageFont
    f = ImageFont.truetype(FONT, size)
    try:
        f.set_variation_by_axes([weight])
    except Exception:
        pass
    return f


def overlay_png(path, title, names, shown, credit, label=''):
    """The list overlay: 2-line title, 5 numbered slots (filled when shown), small credit."""
    from PIL import Image, ImageDraw, ImageFilter
    im = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    sh = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    d, ds = ImageDraw.Draw(im), ImageDraw.Draw(sh)
    ft, fn, fe, fc = font(72, 800), font(52, 800), font(38, 800), font(27, 700)

    def put(xy, s, f, anchor='la', fill=(255, 255, 255, 255)):
        ds.text((xy[0] + 3, xy[1] + 4), s, font=f, anchor=anchor, fill=(0, 0, 0, 200))
        d.text(xy, s, font=f, anchor=anchor, fill=fill)

    put((W // 2, 32), title[0], ft, 'ma')
    put((W // 2, 128), title[1], ft, 'ma')
    y0, dy = 250, 66
    for i in range(len(names)):
        y = y0 + i * dy
        put((182, y), f'{i + 1}.', fn)
        if i in shown:
            fz, sz = fe, 38
            while fz.getlength(names[i]) > W - 250 - 40 and sz > 22:      # long names shrink to fit the frame
                sz -= 2
                fz = font(sz, 800)
            put((250, y + 8 + (38 - sz) // 2), names[i], fz)
    if credit:                     # small, in the band's lower-right corner: readable, unobtrusive
        put((W - 22, BAND_Y + 608 - 14), credit, fc, 'rd', fill=(255, 255, 255, 215))
    if label:                      # e.g. PREVIEW - not permission-checked, never upload
        put((W // 2, H - 70), label, fc, 'ma', fill=(255, 60, 60, 255))
    sh = sh.filter(ImageFilter.GaussianBlur(5))
    Image.alpha_composite(sh, im).save(path)


# Owner 2026-11-19: Shorts edits (9:16) are sources too. A vertical edit cannot fill the 16:9 band (it would be a third
# of its height), so it gets a 4:5 panel from the band's top to the canvas bottom, centred (the list stays clear above it):
# the middle of the Short, cut a little above centre (faces / the subject sit high in vertical edits).
VPANEL_H = H - BAND_Y - 14                        # 836
VPANEL_W = int(VPANEL_H * 4 / 5) // 2 * 2         # 668
VPANEL_TOP = 0.42                                 # share of the cropped-away height taken from the top


def is_vertical(src):
    try:
        r = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height:stream_side_data=rotation',
                            '-of', 'json', src], capture_output=True, text=True, timeout=60)
        st = (json.loads(r.stdout or '{}').get('streams') or [{}])[0]
        w, h = int(st.get('width') or 0), int(st.get('height') or 0)
        if any(abs(int(float(d.get('rotation') or 0))) in (90, 270) for d in st.get('side_data_list') or []):
            w, h = h, w
        return h > w
    except Exception:  # noqa: BLE001
        return False


def render_entry(src, win, png, out, threads=4, fade_in=0.2):
    """fade_in 0 = the first section of the video: its first frame is the picture, never black (2026-12-24)"""
    s, dur = win['s'], win['e'] - win['s']
    fg_h = 608
    if is_vertical(src):
        crop = (f"crop=iw:'min(ih,iw*5/4)':0:'(ih-min(ih,iw*5/4))*{VPANEL_TOP}',"
                f"scale={VPANEL_W}:{VPANEL_H}:force_original_aspect_ratio=increase,crop={VPANEL_W}:{VPANEL_H}")
        fg, pos = f'[b]{crop}[fg];', f'{(W - VPANEL_W) // 2}:{BAND_Y}'
    else:
        fg, pos = f'[b]scale={W}:{fg_h}:force_original_aspect_ratio=increase,crop={W}:{fg_h}[fg];', f'0:{BAND_Y}'
    fin = f'fade=t=in:st=0:d={fade_in},' if fade_in else ''
    fc = (f'[0:v]fps={FPS},split=2[a][b];'
          f'[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=22:2,eq=brightness=-0.04[bg];'
          f'{fg}'
          f'[bg][fg]overlay={pos},{fin}fade=t=out:st={dur - 0.15:.3f}:d=0.15[c];[c][1:v]overlay=0:0,format=yuv420p[v];'
          f'[0:a]aresample=48000,afade=t=in:d=0.04,afade=t=out:st={dur - 0.12:.3f}:d=0.12,'
          f'loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a2]')
    cmd = ['ffmpeg', '-v', 'error', '-y', '-threads', str(threads), '-ss', f'{s:.3f}', '-t', f'{dur:.3f}', '-i', src,
           '-loop', '1', '-t', f'{dur:.3f}', '-i', png, '-filter_complex', fc, '-map', '[v]', '-map', '[a2]',
           '-c:v', 'libx264', '-preset', 'medium', '-crf', '18', '-threads', str(threads), '-r', str(FPS),
           '-c:a', 'aac', '-b:a', '192k', '-ar', '48000', '-t', f'{dur:.3f}', out]
    subprocess.run(cmd, check=True)


def concat(parts, out):
    lst = out + '.txt'
    with open(lst, 'w', encoding='utf-8') as f:
        for p in parts:
            f.write(f"file '{os.path.abspath(p)}'\n")
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', lst, '-c', 'copy',
                    '-movflags', '+faststart', out], check=True)
    os.remove(lst)


LINK_RE = re.compile(r'https?://|www\.|\.(com|net|org|io|tv|gg|ly|me)(/|\s|$)', re.I)


def describe(title, entries):
    """Plain-text description (owner 2026-10-24): one line per entry, the original editor's channel
    handle as PLAIN TEXT (no URL; rule no-external-links), countdown order as in the video."""
    lines = [f'{" ".join(title).title()} (our ranking)', '']
    for e in sorted([e for e in entries if e.get('source')], key=lambda e: -e['rank']):
        who = e.get('handle') or e.get('channel') or 'unknown editor'
        if not str(who).startswith('@'):
            who = e.get('channel') or who
        lines.append(f'#{e["rank"]} {e["name"].title()} — edit by {who}')
    lines += ['', 'All edits belong to their original editors; clips and songs to their rights holders.']
    text = '\n'.join(lines)
    if LINK_RE.search(text):
        raise ValueError('description contains a link')
    return text


def balance(picks, report, max_total=63.0):
    """Entries similar in length (owner 2026-10-25: none drags, none feels cut short): over each pick's passing
    phrase-aligned windows choose the combination with the best summed quality minus a length-spread penalty,
    total <= max_total."""
    import itertools
    keys = sorted(picks)
    opts = [picks[k].get('passed') or [picks[k]['window']] for k in keys]
    best = None
    for combo in itertools.product(*opts):
        lens = [w['len'] for w in combo]
        if sum(lens) > max_total and best is not None:
            continue
        sc = sum(w['quality'] for w in combo) - 1.0 * float(np.std(lens)) - 0.5 * max(0.0, sum(lens) - max_total)
        if best is None or sc > best[0]:
            best = (sc, combo)
    for k, w in zip(keys, best[1]):
        picks[k]['window'] = w
        picks[k]['conf'] = w.get('conf', picks[k].get('conf'))
        for ent in report['entries']:
            if ent.get('source') == picks[k]['id']:
                ent['window'], ent['conf'] = w, picks[k]['conf']


def build(topic, out, work, n_show=None, seed=None, onscreen_credit=False, label=''):
    T = TOPICS[topic]
    rng = random.Random(seed)
    entries = T['entries'][:5]
    n_show = n_show or rng.choice(REVEAL)
    names = [e['name'] for e in entries]
    idle()
    YT_CACHE[0] = os.path.join(work, 'cache', 'yt')
    jh = {}

    def get_judge():
        if 'j' not in jh:
            wait_ram('the SigLIP / analysis models')
            jh['j'] = Judge(os.path.join(work, 'cache'))
        return jh['j']
    report = {'topic': topic, 'searched': 0, 'downloaded': 0, 'watermark_free': 0, 'reject': {}, 'evaluated': [],
              'entries': [], '_dl': {}}
    picks, used = {}, set()
    # countdown: the lowest rank plays first, #1 last
    order = list(range(len(entries)))[::-1]      # #5 first; at most n_show revealed, never #1
    cand_order = order[:n_show + 1]               # one spare rank (#2) if an entry finds no source
    pre = {}
    for i in cand_order:                        # phase 1: search, download, watermark gate (no models, low RAM)
        e = entries[i]
        log(f'#{i + 1} {e["name"]}: searching')
        pre[i] = find_source(e, None, None, work, 0, used, report)
        log(f'#{i + 1} {e["name"]}: {len(pre[i])} clean candidates')
    for i in cand_order:                   # phase 2: models (waits for free RAM)
        if len(picks) >= n_show:
            break
        e = entries[i]
        seg_len = (18.0, 24.0) if n_show == 3 else (24.0, 34.0)      # phrase-aligned, balanced below
        others = [o for o in entries if o is not e]
        r = find_source(e, others, get_judge, work, seg_len, used, report, pre=pre[i])
        if not r:
            log(f'#{i + 1} {e["name"]}: NO SOURCE passed the gates')
            report['entries'].append({'rank': i + 1, 'name': e['name'], 'source': None})
            continue
        used.add(r['id'])
        picks[i] = r
        log(f'#{i + 1} {e["name"]}: {r["id"]} by {r["channel"]} window {r["window"]["s"]}-{r["window"]["e"]} conf {r["conf"]}')
        report['entries'].append({'rank': i + 1, 'name': e['name'], 'source': r['id'], 'channel': r['channel'],
                                  'handle': r.get('handle'), 'title': r['title'], 'views': r['views'], 'window': r['window'],
                                  'conf': r['conf'], 'match': r['match'], 'source_dur': r['dur'],
                                  'rights': r.get('rights')})
        json.dump(report, open(os.path.splitext(out)[0] + '.report.json', 'w', encoding='utf-8'), indent=1,
                  ensure_ascii=False, default=str)
    balance(picks, report)
    parts, shown = [], set()
    for i in cand_order:
        if i not in picks:
            continue
        r = picks[i]
        shown.add(i)
        png = os.path.join(work, f'ov_{i}.png')
        # on-screen credit: off by default as in the references (owner: credit in the description)
        overlay_png(png, T['title'], names, shown, f'edit: {r.get("handle") or r["channel"]}' if onscreen_credit else '',
                    label)
        part = os.path.join(work, f'part_{i}.mp4')
        wait_ram('rendering')
        render_entry(r['path'], r['window'], png, part)
        parts.append(part)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    concat(parts, out)
    report['description'] = describe(T['title'], report['entries'])
    json.dump(report, open(os.path.splitext(out)[0] + '.report.json', 'w', encoding='utf-8'), indent=1,
              ensure_ascii=False, default=str)
    log('wrote', out)
    return report


# ---------------------------------------------------------------- permission (owner 2026-10-24: permitted edits ONLY)
# "use only edits whose editors gave permission ... even if they allow permission the quality must still be up there".
# A source enters the pool only with a STORED proof (exact text / licence + date). Types:
#   cc_by      YouTube licence "Creative Commons Attribution licence (reuse allowed)" (yt-dlp `license`)
#   explicit   the editor's own description / pinned comment clearly allows reposting / using the edit
#   allowlist  the editor granted permission directly (core/edit/refs/ranking-editor-allowlist.json, owner-kept)
# NOT permission (recorded with the reason, never used):
#   "no copyright intended" / fair-use disclaimers (a disclaimer, not a grant);
#   paid project files / shops (Payhip, Boosty, Gumroad...): buying a project lets YOU make an edit, it does not
#   let you repost the editor's render;
#   conditional wording ("do not reupload unless transformative", "credit me if you use clips"): only clips /
#   only transformative use, a ranking re-post is not clearly covered;
#   any "do not reupload / repost / steal" anywhere in the text vetoes the explicit grant.
ALLOWLIST = os.path.join(HERE, 'refs', 'ranking-editor-allowlist.json')
PERMIT_MIN_VIEWS = 5_000          # permitted edits are rare: a lower bar here, quality is still gated by res /
                                  # watermark / character / safety / by-eye review
CC_SEARCH_SP = 'EgIwAQ%253D%253D'      # YouTube search filter "Creative Commons"
GRANT_RE = re.compile(
    r"(free to (use|repost|re-?upload|post)|feel free to (use|repost|re-?upload|post|share)|"
    r"you (can|may|are allowed to) (use|repost|re-?upload|post) (this|my|these|it)|"
    r"(repost|re-?upload)s? (are |is )?(allowed|welcome|ok|fine)|"
    r"(use|repost|re-?upload) (it |this |my edits? )?with credit|"
    r"allowed to (use|repost|re-?upload)|copyright[- ]free edit|free edits? to use|"
    r"credit me if you (use|repost|re-?upload|post) (this|it|my edit))", re.I)
VETO_RE = re.compile(r"(do ?n[o']?t|please don.?t|no) (re-?upload|repost|steal|use)|"
                     r"without (my )?permission|re-?uploads? (are )?not allowed|unless (it.?s )?transformative", re.I)
DISCLAIMER_RE = re.compile(r"no copyright intended|no copyright infringement|fair use|section 107|"
                           r"all rights (to|belong)|don.?t own", re.I)
SHOP_RE = re.compile(r"payhip|boosty|gumroad|ko-?fi|patreon|project files?|\bpf\b|\.aep|editing shop", re.I)


def search_cc(q, n=20):
    """YouTube search restricted to Creative Commons uploads."""
    def run():
        pace()
        url = f'https://www.youtube.com/results?search_query={urllib.parse.quote_plus(q)}&sp={CC_SEARCH_SP}'
        out = ytdlp(['--flat-playlist', '-J', '--playlist-end', str(n), url])
        try:
            return (json.loads(out or 'null') or {}).get('entries') or []
        except ValueError:
            return []
    return _cached(f'cc_{q}_{n}', run)


def find_permitted(topic, ranks=(5, 4, 3, 2), per_entry_info=8, pinned_top=4):
    """Permission survey + proofs for one topic: CC-licensed edits and edits whose editor publicly allows
    reuse. Writes every proof (permitted or not, with the reason) to $EDIT_POOL_DIR/ranking/_permissions/.
    Returns {rank: [permitted proofs]} and a summary."""
    T = TOPICS[topic]
    out, summary = {}, {'checked': 0, 'permitted': 0, 'types': {}, 'not_permitted_reasons': {}}
    for rank in ranks:
        e = T['entries'][rank - 1]
        name = e['name'].lower()
        cands, seen = [], set()
        lists = [search_cc(f'{name} edit'), search_cc(f'{name} amv')]
        for q in (f'{name} edit free to use', f'{name} edit no copyright free to use'):
            lists.append(search(q) or [])
        for lst in lists:
            for c in lst or []:
                if c.get('id') in seen:
                    continue
                seen.add(c.get('id'))
                ok, why = prefilter(c, e, min_views=PERMIT_MIN_VIEWS)
                if ok:
                    cands.append(c)
        cands.sort(key=lambda c: -(c.get('view_count') or 0))
        got = []
        for k, c in enumerate(cands[:per_entry_info]):
            info = full_info(c['id'])
            if not info:
                continue
            ok, why = info_gate(info)
            if not ok:
                continue
            proof = permission(info, fetch_pinned=k < pinned_top)
            proof['entry'] = e['name']
            proof['topic'] = topic
            proof['title'] = info.get('title')
            save_proof(proof, None)
            summary['checked'] += 1
            if proof['permitted']:
                got.append(proof)
                summary['permitted'] += 1
                summary['types'][proof['type']] = summary['types'].get(proof['type'], 0) + 1
            else:
                r = proof['reason'][:50]
                summary['not_permitted_reasons'][r] = summary['not_permitted_reasons'].get(r, 0) + 1
        out[rank] = got
        log(f'{topic} #{rank} {e["name"]}: {len(got)} permitted of {min(len(cands), per_entry_info)} checked')
    return out, summary


# ---------------------------------------------------------------- source rules (owner 2026-10-24, final)
# "instead lets do we credit them and prioritise old ones like 1 year old" (the owner heard the risk and decided):
# * any edit that passes the quality bar may be used WITH credit (@handle in the description + on-screen);
# * edits >= 1 year old first, then editors whose channel looks inactive (no upload for ~6 months);
# * HARD SKIP editors who say "don't repost / reupload / use my edits" (description, pinned comment, channel
#   about) and editors on the takedown blocklist; the checked text is stored as a snapshot per source;
# * CC / free-to-use edits rank above the rest (permission() above, now a bonus).
BLOCKLIST = os.path.join(HERE, 'refs', 'ranking-editor-blocklist.json')
OLD_DAYS, INACTIVE_DAYS = 365, 182


def load_blocklist():
    try:
        return {k.lower() for k in json.load(open(BLOCKLIST, encoding='utf-8')).get('editors', {})}
    except Exception:
        return set()


def channel_meta(info):
    """Channel 'about' text + the newest upload's (approximate) date: one small request, cached."""
    cid = info.get('channel_id')
    if not cid:
        return {}

    def run():
        pace()
        out = ytdlp(['--flat-playlist', '-J', '--playlist-end', '2', '--extractor-args', 'youtubetab:approximate_date',
                     f'https://www.youtube.com/channel/{cid}/videos'])
        try:
            d = json.loads(out)
        except ValueError:
            return None
        if not isinstance(d, dict):
            return None
        ts = [e.get('timestamp') for e in (d.get('entries') or []) if e.get('timestamp')]
        return {'about': d.get('description') or '', 'latest_ts': max(ts) if ts else None,
                'followers': d.get('channel_follower_count')}
    return _cached(f'ch_{cid}', run) or {}


def rights(info, fetch_extra=True):
    """Snapshot of what the editor says + the priority signals. -> dict (stored per source)."""
    proof = permission(info, fetch_pinned=fetch_extra)          # CC / explicit grant / allow-list / veto
    ch = channel_meta(info) if fetch_extra else {}
    about = ch.get('about') or ''
    veto = VETO_RE.search(about)
    if veto and not proof.get('permitted'):
        proof['reason'] = f'channel about forbids it: "{veto.group(0)}"'
        proof['evidence'] = {'where': 'channel_about', 'text': _snip(about, veto)}
    handle = (info.get('uploader_id') or '').lower()
    now = time.time()
    up = info.get('upload_date')
    age_days = (now - time.mktime(time.strptime(up, '%Y%m%d'))) / 86400 if up else None
    last = ch.get('latest_ts')
    idle_days = (now - last) / 86400 if last else None
    forbids = bool(re.search(r'forbids', proof.get('reason') or ''))
    proof.update({
        'blocked': handle in load_blocklist(),
        'forbids_repost': forbids,
        'age_days': round(age_days) if age_days is not None else None,
        'channel_idle_days': round(idle_days) if idle_days is not None else None,
        'snapshot': {'description': (info.get('description') or '')[:4000], 'about': about[:2000],
                     'pinned': (_cached(f'c_{info.get("id")}', lambda: None) or {}).get('pinned')},
    })
    proof['usable'] = not proof['blocked'] and not forbids
    # priority: old (>= 1 year) > inactive channel > popularity (owner 2026-10-25 late: the free-to-use / CC preference is
    # dropped; `permitted` is still recorded as proof)
    proof['priority'] = (2.0 * bool(age_days and age_days >= OLD_DAYS)
                         + 1.0 * bool(idle_days and idle_days >= INACTIVE_DAYS)
                         + 0.1 * np.log10(1 + (info.get('view_count') or 0)))
    return proof


def survey(topic, ranks=(5, 4, 3, 2), per_entry=12):
    """Pool-size survey under the final source rules (no downloads): per rank, search candidates that pass
    the title / length / views gates, then the info gates (landscape, >= 720p, like ratio) and the rights
    check (veto / blocklist, CC / free-to-use bonus, age, channel idle). Proof snapshots are stored."""
    T = TOPICS[topic]
    out = {'topic': topic, 'ranks': {}}
    for rank in ranks:
        e = T['entries'][rank - 1]
        seen, cands = set(), []
        lists = [search(q) or [] for q in e['q']]
        lists.append(search_cc(f'{e["name"].lower()} edit') or [])
        for lst in lists:
            for c in lst:
                if c.get('id') in seen:
                    continue
                seen.add(c.get('id'))
                if prefilter(c, e)[0]:
                    cands.append(c)
        cands.sort(key=lambda c: -(c.get('view_count') or 0))
        row = {'name': e['name'], 'search_pass': len(cands), 'info_pass': 0, 'usable': 0, 'old_1y': 0,
               'idle_6m': 0, 'permitted': 0, 'vetoed': 0, 'blocked': 0, 'ids': []}
        for c in cands[:per_entry]:
            info = full_info(c['id'])
            if not info or not info_gate(info)[0]:
                continue
            row['info_pass'] += 1
            rt = rights(info, fetch_extra=not OFFLINE[0])
            rt['entry'], rt['topic'] = e['name'], topic
            save_proof(rt, None)
            row['vetoed'] += bool(rt['forbids_repost'])
            row['blocked'] += bool(rt['blocked'])
            if rt['usable']:
                row['usable'] += 1
                row['old_1y'] += bool(rt['age_days'] and rt['age_days'] >= OLD_DAYS)
                row['idle_6m'] += bool(rt['channel_idle_days'] and rt['channel_idle_days'] >= INACTIVE_DAYS)
                row['permitted'] += bool(rt.get('permitted'))
                row['ids'].append((info['id'], info.get('uploader_id'), rt['age_days'], round(rt['priority'], 2)))
        out['ranks'][rank] = row
        log(f'{topic} #{rank} {e["name"]}: search {row["search_pass"]}, info {row["info_pass"]}, usable '
            f'{row["usable"]} (>=1y {row["old_1y"]}, idle {row["idle_6m"]}, permitted {row["permitted"]}, vetoed {row["vetoed"]})')
    return out


def deep_survey(topic, work, ranks=(5, 4, 3, 2), max_dl=5):
    """Full-gate survey: per rank, download up to `max_dl` usable candidates (source priority order) and run
    every gate (watermark / text, subtitles, eventful + song, safety, character). -> per rank: counts per gate
    and the top 3 candidates by rank score (quality + source bonus), for the review sheet."""
    T = TOPICS[topic]
    YT_CACHE[0] = os.path.join(work, 'cache', 'yt')
    jh = {}

    def get_judge():
        if 'j' not in jh:
            wait_ram('the SigLIP / analysis models')
            jh['j'] = Judge(os.path.join(work, 'cache'))
        return jh['j']
    out = {'topic': topic, 'ranks': {}}
    for rank in ranks:
        e = T['entries'][rank - 1]
        others = [o for o in T['entries'] if o is not e]
        report = {'searched': 0, 'downloaded': 0, 'watermark_free': 0, 'reject': {}, 'evaluated': [], '_dl': {}}
        pre = find_source(e, None, None, work, 0, set(), report, max_dl=max_dl)
        cands = []
        for res, row in pre:
            res = evaluate(res, e, others, get_judge(), (18.0, 24.0), e.get('pace', 'action'), all_infos=cached_infos())
            rt = res.get('rights') or {}
            bonus = (1.0 * bool((rt.get('age_days') or 0) >= OLD_DAYS)
                     + 0.5 * bool((rt.get('channel_idle_days') or 0) >= INACTIVE_DAYS) + 1.5 * bool(rt.get('permitted')))
            ws = res.get('windows') or []
            best = res.get('window') or (ws[0] if ws else {})
            cands.append({'id': res['id'], 'handle': res.get('handle'), 'title': res.get('title'), 'views': res.get('views'),
                          'age_days': rt.get('age_days'), 'verdict': res['verdict'],
                          'why': res.get('why') or '' if res['verdict'] == 'ok' else
                          ','.join(sorted({re.sub(r'_[\d.]+$', '', w.get('reject') or 'not_checked') for w in ws[:4]})) or 'no_window',
                          'window': {k: best.get(k) for k in ('s', 'e', 'len', 'eventful', 'song', 'song_pop', 'song_name',
                                                               'quality', 'conf')},
                          'rank_score': round((best.get('quality') or 0) + bonus, 2), 'path': res.get('path')})
        cands.sort(key=lambda c: (c['verdict'] != 'ok', -c['rank_score']))
        row = {'name': e['name'], 'searched': report['searched'], 'downloaded': report['downloaded'],
               'watermark_free': report['watermark_free'], 'pass_all': sum(c['verdict'] == 'ok' for c in cands),
               'reject': report['reject'], 'top': cands[:3], 'all': cands}
        out['ranks'][rank] = row
        log(f'{topic} #{rank} {e["name"]}: downloaded {row["downloaded"]}, watermark-free {row["watermark_free"]}, '
            f'pass all gates {row["pass_all"]}')
    return out


def review_sheet(survey_json, out_png):
    """Review sheet: one row per rank, the top 3 candidates with 4 frames from their best window and the
    scores (eventful / song / popularity / quality / character share / source age / verdict)."""
    from PIL import Image, ImageDraw
    d = json.load(open(survey_json, encoding='utf-8')) if isinstance(survey_json, str) else survey_json
    ranks = sorted(d['ranks'], key=lambda r: -int(r))
    cw, th = 640, 180
    rh = 2 * th + 150
    im = Image.new('RGB', (3 * cw + 200, 60 + rh * len(ranks)), (18, 18, 22))
    dr = ImageDraw.Draw(im)
    f1, f2 = font(30, 800), font(19, 600)
    dr.text((20, 14), f'{TOPICS[d["topic"]]["title"][0]} {TOPICS[d["topic"]]["title"][1]}: top 3 per entry', font=f1,
            fill=(255, 255, 255))
    for ri, r in enumerate(ranks):
        row = d['ranks'][r]
        y0 = 60 + ri * rh
        dr.text((16, y0 + 10), f'#{r}', font=f1, fill=(255, 210, 80))
        dr.text((16, y0 + 50), row['name'][:12], font=f2, fill=(255, 255, 255))
        dr.text((16, y0 + 80), f'pass {row["pass_all"]}/{row["downloaded"]}', font=f2, fill=(180, 220, 180))
        for ci, c in enumerate(row['top']):
            x0 = 200 + ci * cw
            w = c['window'] or {}
            if c.get('path') and os.path.exists(c['path']) and w.get('s') is not None:
                cap = cv2.VideoCapture(c['path'])
                for k in range(4):
                    t = w['s'] + (k + 0.5) * (w['e'] - w['s']) / 4
                    cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
                    ok, f = cap.read()
                    if ok:
                        f = cv2.resize(f, (cw // 2 - 6, th))
                        im.paste(Image.fromarray(cv2.cvtColor(f, cv2.COLOR_BGR2RGB)),
                                 (x0 + (k % 2) * (cw // 2), y0 + (k // 2) * th))
                cap.release()
            ok = c['verdict'] == 'ok'
            lines = [f'{c["handle"]}  {c["id"]}  age {c.get("age_days")} d  {(c.get("views") or 0) // 1000} k views',
                     f'window {w.get("s")}-{w.get("e")} ({w.get("len")} s)  quality {w.get("quality")}  rank {c["rank_score"]}',
                     f'eventful {w.get("eventful")}  song {w.get("song")}  pop {w.get("song_pop")}  char {w.get("conf")}',
                     f'song: {(w.get("song_name") or "?")[:40]}',
                     ('PASS' if ok else f'REJECT {c.get("why")}')]
            for li, tx in enumerate(lines):
                dr.text((x0 + 4, y0 + 2 * th + 6 + li * 27), tx, font=f2,
                        fill=((120, 255, 120) if ok else (255, 120, 120)) if li == 4 else (230, 230, 230))
    im.save(out_png, quality=88)
    return out_png


def load_allowlist():
    try:
        return json.load(open(ALLOWLIST, encoding='utf-8')).get('editors', {})
    except Exception:
        return {}


def pinned_comment(vid):
    """The uploader's pinned comment text (one small request), cached like the infos."""
    def run():
        pace()
        out = ytdlp(['-J', '--skip-download', '--write-comments', '--extractor-args',
                     'youtube:max_comments=10,all,0,0;comment_sort=top', f'https://www.youtube.com/watch?v={vid}'])
        try:
            cs = (json.loads(out or 'null') or {}).get('comments') or []
        except ValueError:
            return {'pinned': None}
        pin = [c for c in cs if c.get('is_pinned') and c.get('author_is_uploader')]
        return {'pinned': pin[0].get('text') if pin else ''}
    r = _cached(f'c_{vid}', run)
    return (r or {}).get('pinned')


def _snip(text, m, pad=140):
    a, b = max(0, m.start() - pad), min(len(text), m.end() + pad)
    return text[a:b].replace('\n', ' | ')


def permission(info, fetch_pinned=True):
    """-> proof dict {permitted, type, evidence, reason, checked_at, ...}. Never raises."""
    now = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    base = {'source_id': info.get('id'), 'editor_handle': info.get('uploader_id'), 'channel': info.get('channel'),
            'license': info.get('license'), 'checked_at': now, 'permitted': False, 'type': None,
            'evidence': None, 'reason': ''}
    allow = load_allowlist()
    h = (info.get('uploader_id') or '').lower()
    for k, v in allow.items():
        if k.lower() == h:
            return dict(base, permitted=True, type='allowlist', evidence=v,
                        reason='editor granted permission directly (owner allow-list)',
                        onscreen_credit=bool(v.get('credit_onscreen')))
    lic = info.get('license') or ''
    if 'creative commons' in lic.lower():
        return dict(base, permitted=True, type='cc_by', evidence=lic,
                    reason='YouTube CC BY licence: reuse allowed with attribution', onscreen_credit=False)
    texts = [('description', info.get('description') or '')]
    if fetch_pinned:
        pc = pinned_comment(info['id'])
        if pc:
            texts.append(('pinned_comment', pc))
    for where, t in texts:
        veto = VETO_RE.search(t)
        g = GRANT_RE.search(t)
        if g and not veto:
            return dict(base, permitted=True, type='explicit', evidence={'where': where, 'text': _snip(t, g)},
                        reason=f'the editor\'s {where} allows reuse: "{g.group(0)}"',
                        onscreen_credit=bool(re.search(r'credit', _snip(t, g), re.I)))
        if veto:
            return dict(base, reason=f'{where} forbids it: "{veto.group(0)}"',
                        evidence={'where': where, 'text': _snip(t, veto)})
    for where, t in texts:
        if DISCLAIMER_RE.search(t):
            m = DISCLAIMER_RE.search(t)
            return dict(base, reason='only a copyright disclaimer (not a grant)', evidence={'where': where, 'text': _snip(t, m)})
        if SHOP_RE.search(t):
            m = SHOP_RE.search(t)
            return dict(base, reason='sells project files / edits (a paid project is not a repost licence)',
                        evidence={'where': where, 'text': _snip(t, m)})
    return dict(base, reason='no permission statement found')


def save_proof(proof, work):
    d = PROOF_DIR[0] or os.path.join(pool_dir(True), 'proofs')
    os.makedirs(d, exist_ok=True)
    json.dump(proof, open(os.path.join(d, f'{proof["source_id"]}.json'), 'w', encoding='utf-8'), indent=1,
              ensure_ascii=False, default=str)


# ---------------------------------------------------------------- pool
# The production pool path (candidates -> mining -> staging -> review -> import -> weekly assembly) is
# core/edit/ranking_pool.py (2026-10-25). The builder here keeps the gates, the models and the renderer.
PROOF_DIR = [None]          # where save_proof() writes (ranking_pool sets the staging dir)


def window_marks(clip, res, t0=0.0, t1=None, step=0.5, corner=(0.22, 0.2)):
    """Full-resolution watermark check of the cut excerpt's window [t0, t1] (2026-10-25 review: a tiny "a.editorx" tag and a
    semi-transparent key icon passed the 448 px / 960 px scans). -> list of reasons (empty = clean).
      * OCR every `step` s at full resolution: the editor's name (fuzzy), a handle / tag word -> reject;
      * corner logo: per pixel, the share of frames with a strong edge; a compact blob present in >= 40 % of the frames,
        not touching the region border (letterbox lines), while the picture around it changes (luma std) -> reject.
    Stylised 3D name logos ("FL!CK") are not readable by OCR: the by-eye review stays the last gate."""
    cap = cv2.VideoCapture(clip)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    i0, i1 = int(t0 * fps), min(n, int((t1 if t1 is not None else n / fps) * fps))
    keys = _handle_keys(res)
    reasons, grads, lumas = [], [], []
    for i in range(i0, i1, max(1, int(round(fps * step)))):
        cap.set(cv2.CAP_PROP_POS_FRAMES, i)
        ok, f = cap.read()
        if not ok:
            break
        if f.shape[1] > 1920:
            f = cv2.resize(f, (1920, int(f.shape[0] * 1920 / f.shape[1])))
        for tx, _ in ocr(f):
            if HANDLE_RE.search(tx) or TAG_RE.search(tx) or (keys and fuzzy_handle(tx, keys)):
                reasons.append(f'text "{tx}" at {i / fps:.1f}s')
        g = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)
        small = cv2.resize(g, (g.shape[1] // 2, g.shape[0] // 2), interpolation=cv2.INTER_AREA)
        grads.append(cv2.morphologyEx(small, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)) > 20)
        lumas.append(small)
    cap.release()
    if len(grads) >= 8:
        G = np.stack(grads)
        Lm = np.stack(lumas).astype(np.float32)
        H, W_ = G.shape[1:]
        cw, ch = int(W_ * corner[0]), int(H * corner[1])
        for name, (x0, y0) in {'top-left': (0, 0), 'top-right': (W_ - cw, 0), 'bottom-left': (0, H - ch),
                               'bottom-right': (W_ - cw, H - ch)}.items():
            pres = G[:, y0:y0 + ch, x0:x0 + cw].mean(0)
            lstd = Lm[:, y0:y0 + ch, x0:x0 + cw].std(0)
            mask = cv2.dilate((pres >= 0.4).astype(np.uint8), np.ones((3, 3), np.uint8))
            num, _, st, _ = cv2.connectedComponentsWithStats(mask, 8)
            for j in range(1, num):
                bx, by, bw, bh, area = st[j]
                if not (8 <= bw <= 0.6 * cw and 6 <= bh <= 0.6 * ch and area >= 30):
                    continue
                if bx <= 1 or by <= 1 or bx + bw >= cw - 1 or by + bh >= ch - 1:
                    continue                                    # letterbox lines / frame edges
                ring = lstd[max(0, by - bh):by + 2 * bh, max(0, bx - bw):bx + 2 * bw]
                if np.median(ring) >= 15:                        # the picture around it moves: a fixed overlay
                    reasons.append(f'logo {name} ({2 * bw}x{2 * bh}px, edge in >= 40 % of {len(G)} frames)')
                    break
    return reasons


def cut_clip(src, s, e, out):
    """The stored excerpt: only [s, e] of the source edit (re-encoded, high quality, its own audio)."""
    os.makedirs(os.path.dirname(out), exist_ok=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-threads', '4', '-ss', f'{s:.3f}', '-t', f'{e - s:.3f}', '-i', src,
                    '-c:v', 'libx264', '-crf', '19', '-preset', 'medium', '-threads', '4', '-c:a', 'aac', '-b:a', '192k',
                    '-movflags', '+faststart', out], check=True)


def pool_dir(staged=False):
    root = os.path.abspath(os.environ.get('EDIT_POOL_DIR') or os.path.join(ROOT, 'output', 'edit-pools'))
    return os.path.join(root, '_staged', 'ranking') if staged else os.path.join(root, 'ranking', 'pool')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--topic', default='jjk_strongest', choices=sorted(TOPICS))
    ap.add_argument('--out', help='output mp4 (build / assemble)')
    ap.add_argument('--work', default=os.path.join(ROOT, 'output', 'ranking-proto'))
    ap.add_argument('--show', type=int, choices=(2, 3), help='entries revealed (default: random as the references)')
    ap.add_argument('--seed', type=int)
    ap.add_argument('--offline', action='store_true', help='cached searches / downloads only (e.g. while GitHub mining runs)')
    ap.add_argument('--onscreen-credit', action='store_true', help='small "edit: @handle" line in the band corner (owner 2026-10-24: OFF, description credit only)')
    ap.add_argument('--describe', help='print the description from an existing .report.json and exit')
    ap.add_argument('--mode', default='build', choices=('build', 'permits', 'survey', 'deep-survey'),
                    help='build = one-off prototype (search + render); the pool path is core/edit/ranking_pool.py')
    ap.add_argument('--label', default='', help='burned-in label, e.g. "PREVIEW - not permission-checked, never upload"')
    ap.add_argument('--prefer', default='', help='build: comma-separated source ids to pin (owner-approved, or the reviewed top candidate from deep-survey): searched first + rank bonus')
    a = ap.parse_args()
    if a.mode == 'survey':
        YT_CACHE[0] = os.path.join(a.work, 'cache', 'yt')
        OFFLINE[0] = a.offline
        idle()
        print(json.dumps(survey(a.topic), ensure_ascii=False, indent=1, default=str))
        return
    if a.mode == 'deep-survey':
        OFFLINE[0] = a.offline
        idle()
        res = deep_survey(a.topic, a.work)
        p = a.out or os.path.join(a.work, f'deep-survey-{a.topic}.json')
        json.dump(res, open(p, 'w', encoding='utf-8'), indent=1, ensure_ascii=False, default=str)
        print(p, review_sheet(json.load(open(p, encoding='utf-8')), os.path.splitext(p)[0] + '-sheet.jpg'))
        return
    if a.mode == 'permits':
        YT_CACHE[0] = os.path.join(a.work, 'cache', 'yt')
        OFFLINE[0] = a.offline
        idle()
        res, summ = find_permitted(a.topic)
        print(json.dumps({'topic': a.topic, 'summary': summ,
                          'permitted': {r: [(p['source_id'], p['editor_handle'], p['type']) for p in v] for r, v in res.items()}},
                         ensure_ascii=False, indent=1))
        return
    if a.describe:
        rep = json.load(open(a.describe, encoding='utf-8'))
        print(describe(TOPICS[rep['topic']]['title'], rep['entries']))
        return
    os.makedirs(a.work, exist_ok=True)
    OFFLINE[0] = a.offline
    PREFER.update(filter(None, a.prefer.split(',')))
    build(a.topic, a.out, a.work, a.show, a.seed, a.onscreen_credit, a.label)


if __name__ == '__main__':
    main()
