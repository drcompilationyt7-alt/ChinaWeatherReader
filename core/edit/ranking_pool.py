#!/usr/bin/env python3
"""Ranking compilation: candidates -> mining -> staging -> review -> import -> weekly assembly (2026-10-25).

The daily video never downloads. Mining (one light GitHub job a week in pool-mine-nightly's rotation, or the PC idle
miner) searches candidate edits per ENTRY, runs every gate, cuts only the chosen phrase window (+ MARGIN s each side) and
STAGES it with its proof. The owner reviews; import moves the item into the live pool; the daily job (weekly slot,
pipeline/newtype-pipeline.js runRanking) assembles a topic only from reviewed items.

Layout ($EDIT_POOL_DIR; the live pool travels in the release "edit-pools" as pool-ranking-pool.tar via
scripts/edit-pools-store.js, preset "ranking"):
  ranking/pool/clips.json          live items (status reviewed); clips/<id>.mp4 = the window + margin
  _staged/ranking/clips.json       staged items (status staged / rejected), clips/, sheets/<id>.jpg, proofs/<source>.json
  _staged/ranking/state.json       candidate URL lists per entry (metadata only) + every checked source's verdict
                                   (CI: the asset ranking-state.json on the release edit-pools-staging)
Entries are pooled by ENTRY KEY (name + show), so a Gojo segment serves every list that has Gojo. Library mining (default,
owner 2026-10-31): per SHOW, whole edits, every good section tagged: serves = the characters that OWN it + the show's genre
entry, themes = every theme it is on par with (action / beauty / romance); a list picks by key + its theme (usable).

Item: {id, entry_key, entry_name, kind, anime, file, start, end (in the source), clip_in, clip_out (the window inside the
clip), source_id, source_title, source_channel, editor_handle, upload_date, age_days, views, char_conf, char_method,
char_votes, eventful, song, song_name, quality, rank_score, safety, watermark, editor_tags, rights, proof, status, added,
reviewed_by}

    python core/edit/ranking_pool.py plan                         # which entries block which topics (mining order)
    python core/edit/ranking_pool.py plan-shows                   # library mining order (shows whose sections unblock most)
    python core/edit/ranking_pool.py mine --budget-min 60         # search + gates + stage (YouTube, spare cookies, paced)
    python core/edit/ranking_pool.py publish --dest DIR --label ci   # staged batch -> ranking-cand-<date>-<label>-n<N>.tar
    python core/edit/ranking_pool.py pull-staged                  # PC: the release's cand tars -> _staged/ranking
    python core/edit/ranking_pool.py review                       # staged items + their sheets
    python core/edit/ranking_pool.py import --ids a,b --reject c [--by owner]
    python core/edit/ranking_pool.py push-state                   # PC: decisions -> ranking-state.json on the release
    python core/edit/ranking_pool.py eligible [--json]            # topics the daily job may build now
    python core/edit/ranking_pool.py assemble --topic T --out f.mp4 [--mark-used]   (--topic auto = the weekly rotation)
"""
import argparse
import glob
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tarfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import ranking_topics as RT  # noqa: E402

PUB_MAX_MB = 1800             # one staging tar stays under the release's 2 GiB per-file limit
MARGIN = 1.5                 # s kept on each side of the chosen window (re-cut room), the rest of the edit is never stored
SEG = (12.0, 20.0)           # phrase-aligned window per entry; owner 2026-11-10 "we dont need super long ones" (was 18-24 s):
                             # 3-5 entries per video, and a short section fits between an edit's name flashes
SECTIONS = 4                 # good non-overlapping sections staged per edit (owner 2026-10-28)
LIB_SECTIONS = 6             # library mining: every good section of a whole edit (owner 2026-10-31)
REUSE_GAP = 8                # an edit (source) is not reused within the next 8 ranking uploads
RANK_JITTER = float(os.environ.get('RANKING_RANK_JITTER', '1.6'))  # consensus order +- this (places, max 2 moved); 0 = off
FAMILY = 'romance'
FAMILY_SHARE = float(os.environ.get('RANKING_ROMANCE_SHARE') or 0.5)   # share of the ranking videos that are romance / couple lists
TOPIC_GAP = 4                # a topic is not repeated within the next 4 ranking uploads (when another is eligible)
PER_ENTRY_TARGET = 2         # reviewed + staged items wanted per entry (variety under the reuse gap)
CHAR_MIN = 0.6
CAST_MIN_STRONG = float(os.environ.get('RANKING_CAST_MIN_STRONG', '0.5'))   # strongest lists: the entry's screen share
COUPLE_MEMBER_MIN = float(os.environ.get('RANKING_COUPLE_MEMBER_MIN', '0.1'))   # couples: each member's screen share
COUPLE_SUM_MIN = float(os.environ.get('RANKING_COUPLE_SUM_MIN', '0.45'))        # ... and both together
GAP_MAX_STRONG = float(os.environ.get('RANKING_GAP_MAX_STRONG', '4.0'))    # ... nor a stretch of people the tagger cannot name
RUN_MAX_STRONG = float(os.environ.get('RANKING_RUN_MAX_STRONG', '2.5'))    # ... and no other character's run longer than this (s)
STATUS_RANK = {'gate_reject': 0, 'candidate': 0, 'staged': 1, 'rejected': 2, 'reviewed': 3}


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, file=sys.stderr, flush=True)


def rj(p, d):
    try:
        return json.load(open(p, encoding='utf-8'))
    except Exception:  # noqa: BLE001
        return d


def wj(p, d):
    os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
    tmp = p + '.tmp'
    json.dump(d, open(tmp, 'w', encoding='utf-8'), indent=1, ensure_ascii=False, default=str)
    os.replace(tmp, p)


def pool_root():
    return os.path.abspath(os.environ.get('EDIT_POOL_DIR') or os.path.join(ROOT, 'output', 'edit-pools'))


def live_dir():
    return os.path.join(pool_root(), 'ranking', 'pool')


def staged_dir():
    return os.path.join(pool_root(), '_staged', 'ranking')


def entry_key(e):
    import char_refs
    show = e.get('anime') or ''
    return char_refs.key_of(f'{e["name"]}__{RT_show(show)}') if e.get('kind') != 'anime' else char_refs.key_of(f'anime__{RT_show(show)}')


def RT_show(anime):
    a = re.sub(r':.*$', '', (anime or '').lower())
    a = re.sub(r'\s*(season \d+|\d+(st|nd|rd|th) season|part \d+|the movie.*|\d+)$', '', a).strip()
    return re.sub(r'\s*(-.*-|\(.*\))\s*$', '', a).strip()


_BASE = {}      # id(manifest dict) -> {item id: the item's JSON when it was loaded} (the 3-way merge base of save_manifest)


def _ijson(it):
    return json.dumps(it, sort_keys=True, ensure_ascii=False)


def manifest(d):
    m = rj(os.path.join(d, 'clips.json'), {'version': 2, 'items': []})
    _BASE[id(m)] = {it['id']: _ijson(it) for it in m.get('items') or [] if isinstance(it, dict) and it.get('id')}
    return m


def save_manifest(d, m):
    """2026-11-19: a 3-way merge with the file as it is NOW. A long job (mine-trusted) loads the manifest at its start and
    saved its whole copy at the end, wiping what other processes wrote meanwhile (75 pulled + reviewed items vanished from
    the staging manifest). Items this process changed win; items it did not touch take the version on disk; items another
    process added stay; items this process removed stay removed."""
    base = _BASE.get(id(m))
    if base is not None:
        disk = rj(os.path.join(d, 'clips.json'), {'version': 2, 'items': []}).get('items') or []
        ours = {it['id']: it for it in m['items'] if isinstance(it, dict) and it.get('id')}
        merged, seen = [], set()
        for it in disk:
            i = it.get('id') if isinstance(it, dict) else None
            if not i:
                continue
            if i in ours:
                merged.append(ours[i] if base.get(i) != _ijson(ours[i]) else it)
            elif i not in base:
                merged.append(it)                      # added by another process since we loaded
            seen.add(i)
        merged += [it for i, it in ours.items() if i not in seen]
        m['items'] = merged
    m['built'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    wj(os.path.join(d, 'clips.json'), m)
    _BASE[id(m)] = {it['id']: _ijson(it) for it in m.get('items') or [] if isinstance(it, dict) and it.get('id')}


def ledger():
    p = os.path.join(os.environ.get('MEMORY_DIR') or os.path.join(ROOT, 'memory'), 'edit-pool-used.json')
    return p, rj(p, {'version': 1, 'items': {}, 'moments': {}})


def blocklist():
    p = os.path.join(HERE, 'refs', 'ranking-editor-blocklist.json')
    return {k.lower().lstrip('@') for k in (rj(p, {}).get('editors') or {})}


def all_entries(topics=None):
    """entry_key -> (an entry dict, [topics it appears in])"""
    topics = topics or RT.load()
    out = {}
    for tk, T in topics.items():
        for e in T['entries']:
            k = entry_key(e)
            if k not in out:
                out[k] = (e, [])
            out[k][1].append(tk)
    return out


# ------------------------------------------------------------------ eligibility / planning

def lib_show(anime):
    """One key per show for the library ('ATTACK ON TITAN Season 3' = 'Attack on Titan', 'Re:ZERO -Starting Life...-' =
    're:zero'; a subtitle after ':' goes unless the part before it is a short title like 'Re')."""
    a, prev = (anime or '').lower().strip(), None
    a = re.sub(r'\s+-\S.*$', '', a)                                   # "konosuba -god's blessing ...!"
    while a != prev:                                                  # "attack on titan season 3 part 2"
        prev = a
        a = re.sub(r'\s*(\(.*\)|season \d+|\d+(st|nd|rd|th) season|final season.*|part \d+|the movie.*)\s*$', '', a)
    if ':' in a and len(a.split(':')[0].strip()) >= 4:
        a = a.split(':')[0]
    return re.sub(r'\s+\d+$', '', a).strip()


CHARFIX_DAY = '2026-11-08'


def window_detail(w):
    """One line on why a candidate window failed, kept in the state so a review can say exactly why (owner 2026-11-10:
    'u need good reason on why it doesn't allow')."""
    r = w.get('reject')
    span = f"{w.get('s', 0):.1f}-{w.get('e', 0):.1f}s"
    if r == 'character':
        m = w.get('match') or {}
        return (f"{span} character: target won {m.get('wins')}/{m.get('votes')} voting frames (conf {w.get('conf')}, needs 0.6),"
                f" others {m.get('others')}")[:240]
    if r == 'name_sting':
        return f"{span} editor name on screen: {'; '.join(map(str, (w.get('sting') or [])[:2]))}"[:240]
    return f'{span} {r}'


STINGFIX_DAY = '2026-11-11'


def stingfix_retry(v):
    """A library edit rejected for an editor's mark before 2026-11-10 (owner: 'we prioritise cutting but if we can't we
    keep the tag'): a name flash in its windows (now cut around / kept), a burned-in handle / watermark / logo on the whole
    edit, tags filling the edit, a mark in the cut window (all kept now). Evaluated once more when a search finds it
    again."""
    return (v.get('status') == 'gate_reject' and str(v.get('at') or '') < STINGFIX_DAY   # per-entry era rejects too
            and ('name_sting' in (v.get('windows') or [])
                 or v.get('why') in ('handle', 'watermark_mean', 'watermark', 'logo', 'editor_tag', 'window_mark')))


def charfix_retry(v):
    """A library edit the character gate rejected before the tag fix (2a46cac, 2026-11-07: Yor / Zero Two / Rem / Sukuna ...
    had 1-picture banks): evaluated once more when a search finds it again; the new verdict carries a later date."""
    return (v.get('status') == 'gate_reject' and v.get('lib') and str(v.get('at') or '') < CHARFIX_DAY
            and 'character' in (v.get('windows') or []))


def shows(topics=None):
    """The library's mining unit (owner 2026-10-31: download whole edits of a show, then classify every good section):
    show key -> {'show': its genre entry (from a genre topic, else built from the cast), 'cast': its character entries}."""
    topics = topics or RT.load()
    out = {}
    for k, (e, tks) in all_entries(topics).items():
        g = out.setdefault(lib_show(e.get('anime')), {'show': None, 'cast': [], 'topics': set(), 'couples': []})
        g['topics'].update(tks)
        if e.get('kind') == 'anime':
            g['show'] = g['show'] or e
        elif e.get('kind') == 'couple':
            g['couples'].append(e)          # owner 2026-11-07: 'A x B' entries; both members are measured as cast below
        else:
            g['cast'].append(e)
    for sk, g in out.items():
        # a couple member no list names yet joins the show's cast (synthetic): the miner then measures its screen share
        for cp in g['couples']:
            for m in cp.get('members') or []:
                if not any(c['name'] == m['name'] for c in g['cast']):
                    me = dict(m, kind='character', anime=cp.get('anime'), wiki=cp.get('wiki'), pace=cp.get('pace', 'calm'),
                              rank=0, synthetic_member=True)
                    me.setdefault('search', m['name'].lower())
                    me.setdefault('q', [f"{me['search']} edit 4k", f"{me['search']} edit"])
                    me['alias'] = RT._alias(me)
                    g['cast'].append(me)
    for sk, g in out.items():
        if g['show'] is None:              # no genre list names this show yet: its sections still serve its characters
            c0 = g['cast'][0]
            g['show'] = {'name': sk.upper(), 'kind': 'anime', 'anime': c0.get('anime'), 'search': sk, 'wiki': c0.get('wiki'),
                         'q': [f'{sk} edit 4k'], 'alias': [re.escape(sk)], 'pace': 'action',
                         'chars': list(dict.fromkeys(c for e in g['cast'] for c in e.get('chars', []))), 'synthetic': True}
    return out


def item_themes(it):
    return it.get('themes') or ([it['theme']] if it.get('theme') else None)


def serve_keys(it, smap=None):
    """The entry keys an item can fill: library items carry 'serves' (the characters that OWN the section + the show's
    genre entry); an older per-entry item serves its entry and, being that show's footage, the show's genre entry.
    Couples (owner 2026-11-07): a section serves 'A x B' when BOTH members hold >= COUPLE_MEMBER_MIN of its frames and
    together >= COUPLE_SUM_MIN (measured 'cast' shares; an edit of both of them, not one with a cameo)."""
    g = (smap or {}).get(lib_show(it.get('anime')))
    if it.get('serves'):
        keys = list(it['serves'])
    else:
        keys = [it['entry_key']] if (it.get('char_conf') or 0) >= CHAR_MIN or it.get('title_trusted') else []
        if keys and g and not g['show'].get('synthetic') and entry_key(g['show']) not in keys:
            keys.append(entry_key(g['show']))
    cast = it.get('cast') or {}
    for cp in (g or {}).get('couples') or []:
        sh = [float(cast.get(m['name']) or 0.0) for m in cp.get('members') or []]
        if len(sh) == 2 and min(sh) >= COUPLE_MEMBER_MIN and sum(sh) >= COUPLE_SUM_MIN and entry_key(cp) not in keys:
            keys.append(entry_key(cp))
    return keys


def topic_theme(T):
    try:
        import ranking_profile as RP
        return RP.theme_of(T.get('key'), T)
    except Exception:  # noqa: BLE001  (no analysis deps: no theme filter)
        return None


def usable(items, key, led, exclude_sources=(), theme=None, smap=None):
    """Reviewed items that may fill an entry now: they serve its key, fit the topic's theme (a library section records
    every theme it is on par with), are not within the reuse gap, editor not blocklisted. Best first (rank score)."""
    recent = set((led.get('ranking_recent') or [])[-REUSE_GAP:]) | set(exclude_sources)
    bl = blocklist()
    out = [it for it in items if it.get('status') == 'reviewed' and key in serve_keys(it, smap)
           and (theme is None or item_themes(it) is None or theme in item_themes(it))
           and it['source_id'] not in recent and (it.get('editor_handle') or '').lower().lstrip('@') not in bl]
    # anime-footage edits first (owner 2026-10-25: a manga-panel edit is only a fallback), then the clip used longest ago
    # (never used first; owner 2026-11-15 "we can repeat clips" + varied clips: the best-scored clip alone filled every
    # list - a 26-week simulation used 20 of 90 clips, one 5 times), then the rank score
    hist = led.get('ranking_recent') or []
    last = {sid: i for i, sid in enumerate(hist)}
    return sorted(out, key=lambda it: (bool(it.get('manga')), last.get(it['source_id'], -1),
                                       -(it.get('rank_score') or it.get('quality') or 0)))


# ------------------------------------------------------------------ the list of one video (owner 2026-11-07)
# "don't put anything in hidden ... the number can change; we sometimes show #2 #1, sometimes only #2, hide both - but don't just
# show hidden; if we don't show #2 #1 the list is just a top 3 mapped differently" + "we may reuse the same list theme but the
# actual list doesn't have to be the same, it has to be generally arguable: this time Gojo #5, next time #3, and not the same
# clip each time". A topic's entries are a POOL in consensus order (strongest / best first); each video takes 3-5 of the
# entries that have usable footage (fresh ones first), keeps their consensus order and maps them onto the slots of a format.
# An open slot is blank - it never stands for a name.
LIST_FORMATS = {                 # name: (slots on the list, the slots filled, in play order)
    'full5': (5, [5, 4, 3, 2, 1]),
    'open1': (5, [5, 4, 3, 2]),    # #1 left open
    'open2': (5, [5, 4, 3]),       # #2 and #1 left open
    'top3': (3, [3, 2, 1]),
}
LIST_FORMAT_W = {'full5': 0.45, 'open1': 0.10, 'open2': 0.30, 'top3': 0.15}   # owner 12-02: a 5-slot list may show 5 or only 3 (viewers can't tell, watch to the end)
LIST_MIN = 3
# The whole video's length range in seconds (RANKING_TARGET_S='62,88' = the owner's 1 - 1:30 min, 2026-12-12). The default stays
# under a minute: YouTube blocks a Short OVER one minute worldwide while it has any Content ID claim (support answer 15424877).
LIST_TARGET_S = tuple(float(x) for x in (os.environ.get('RANKING_TARGET_S') or '50,57').split(','))
LIST_SEC_MAX_S = 18.0         # one entry never takes longer than this (30 until 2026-12-24: one show for 26 s is half the video)
LIST_SEC_MIN_S = 9.0
BEST_PARTS = os.path.join(HERE, 'refs', 'ranking-best-parts.json')
BEST_LEAD_S = 2.0             # a section may start this much before its good part when the list needs the seconds, never more
WEAK_Q = 3


FAMILY_PICKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'refs', 'ranking-family-picks.json')


def family_picks(family):
    """{clip id: [entry names it may stand for]} of a topic family (core/edit/refs/ranking-family-picks.json; [] = never), None = no list"""
    return (rj(FAMILY_PICKS, {}) or {}).get(family) if family else None


# hand-picked starts and ratings; both looks since 2026-12-27 (owner 12-25 "choose good parts ... right now it is random parts", 12-27 "higher
# quality ... engaging"); RANKING_GOOD_PARTS=off brings the random parts back
GOOD_PARTS = [os.environ.get('RANKING_GOOD_PARTS') != 'off']


def best_parts():
    """{clip id: {'b': start of its best part, 's': of the second best (or None), 'q': 1..10, 'avoid': [[from, to, why]]}}, clip seconds,
    picked by eye from ranking_moments.py sheets (owner 2026-12-25: "choose good parts of the edits, right now it is random parts")"""
    return ((rj(BEST_PARTS, {}) or {}).get('clips') or {}) if GOOD_PARTS[0] else {}


def best_window(it, led):
    """-> (start, floor, end): where the good part starts and the span it may use, or None (not looked at yet). The best part, or
    the second best when an earlier video showed the best one (owner 2026-12-12: not always the same section)."""
    p = best_parts().get(it['id'])
    ci, co = float(it['clip_in']), float(it['clip_out'])
    if not p or p.get('b') is None:
        return None
    past = past_windows(it, led)
    seen = lambda s: max([max(0.0, min(s + 11.0, b) - max(s, a)) / 11.0 for a, b in past] + [0.0])
    starts = [float(x) for x in (p['b'], p.get('s')) if x is not None]
    s = starts[0]
    if len(starts) > 1 and seen(s) > 0.4 and seen(starts[1]) < seen(s) - 0.2:
        s = starts[1]
    s = min(max(s, ci), max(ci, co - LIST_SEC_MIN_S))
    end = min([co] + [float(a) for a, *_ in p.get('avoid') or [] if float(a) >= s + LIST_SEC_MIN_S - 2.0])
    floor = max([ci] + [float(b) for _, b, *_ in p.get('avoid') or [] if float(b) <= s + 0.5])
    return max(s, floor), floor, end


def usable_len(it, led):
    """how long this clip can fill the screen: its good part (plus BEST_LEAD_S before it), or the whole clip"""
    w = best_window(it, led)
    if not w:
        return min(LIST_SEC_MAX_S, float(it['clip_out']) - float(it['clip_in']))
    return min(LIST_SEC_MAX_S, w[2] - max(w[1], w[0] - BEST_LEAD_S))


def entry_clips(T, e, items, led, th=None, smap=None):
    """the reviewed sections that may show this entry now (theme, reuse gap, blocklist; strongest lists: the main-character
    rule), least recently used first, then the best"""
    th = th or topic_theme(T)
    wrong = set(family_picks('_wrong') or ()) | {i for i, names in (family_picks('_not') or {}).items() if e['name'] in names}
    bp = best_parts()
    items = [it for it in items if it['id'] not in wrong and not (bp.get(it['id']) or {}).get('no')]
    # a hand-picked edit (refs/ranking-picks.json) stands for the entries it was picked for: no theme / cast measure on top
    items = [dict(it, serves=[entry_key(e)], themes=None, theme=th, cast={}, cast_runs={}, cast_gaps={})
             if e['name'] in (it.get('pick_names') or ()) else it for it in items]
    picks = family_picks(T.get('family'))
    if picks is not None:
        picks = {**{it['id']: it['pick_names'] for it in items if it.get('pick_names')}, **picks}
    if picks is not None:
        # reviewed by eye for this family: the clip shows exactly the entries written there (a couple needs both on screen);
        # a clip not looked at yet may stand for its show, never for a couple
        seen = [dict(it, serves=[entry_key(e)], themes=None, theme=th) for it in items if e['name'] in picks.get(it['id'], ())]
        new = [] if e.get('kind') == 'couple' else [it for it in items if it['id'] not in picks]
        cands = usable(seen, entry_key(e), led, (), None, None) + usable(new, entry_key(e), led, (), th, smap)
    else:
        cands = usable(items, entry_key(e), led, (), th, smap)
    if th == 'action' and e.get('kind') != 'anime':
        cands = [it for it in cands if ((it.get('cast') or {}).get(e['name']) is None
                 or float((it.get('cast') or {}).get(e['name']) or 0.0) >= CAST_MIN_STRONG)
                 and float((it.get('cast_runs') or {}).get(e['name']) or 0.0) <= RUN_MAX_STRONG
                 and float((it.get('cast_gaps') or {}).get(e['name']) or 0.0) <= GAP_MAX_STRONG]
    used = led.get('items') or {}
    q = lambda it: (bp.get(it['id']) or {}).get('q') or 5             # 1..10, picked by eye (5 = not looked at yet)
    # unused clips first, the best looking of them first; a weak clip (<= WEAK_Q: dark, blurry, unreadable) only when nothing else is left
    return sorted(cands, key=lambda it: (q(it) <= WEAK_Q, str((used.get(f'ranking/clip/{it["id"]}') or {}).get('used_at') or ''), -q(it)))


def plan_list(T, items, led, seed=None):
    """-> {'format', 'slots', 'rows': [{slot, entry, item}] in play order} or None (fewer than LIST_MIN entries with footage).
    seed None = deterministic (the first fit: the eligibility check)."""
    th, smap = topic_theme(T), shows()
    ld = live_dir()
    if os.path.isdir(os.path.join(ld, 'clips')) and any(f.endswith('.mp4') for f in os.listdir(os.path.join(ld, 'clips'))):
        # 2026-12-03: 10 manifest items (added 11-14) have no media on the release -> assemble stopped on 'missing clip';
        # with the pool's media present (the runner), an item whose file is missing is not offered
        items = [it for it in items if os.path.exists(os.path.join(ld, it['file']))]
    avail = [(i, e, entry_clips(T, e, items, led, th, smap)) for i, e in enumerate(T['entries'])]
    avail = [x for x in avail if x[2]]
    if len(avail) < LIST_MIN:
        return None
    rng = random.Random(seed) if seed is not None else None
    recent = [x for L in (led.get('ranking_lists') or [])[-3:] if L.get('topic') == T.get('key') for x in L.get('entries') or []]
    pin1 = {e['name'] for _, e, _ in avail if e.get('pin') == 1}

    def assign(chosen):
        """distinct sources and editors: each entry its first clip that does not clash -> {name: item} or None"""
        out, src, eds = {}, set(), set()
        for _, e, clips in chosen:
            it = next((c for c in clips if c['source_id'] not in src
                       and (c.get('editor_handle') or c.get('source_channel') or '').lower() not in eds), None)
            if it is None:
                return None
            out[e['name']] = it
            src.add(it['source_id'])
            eds.add((it.get('editor_handle') or it.get('source_channel') or '').lower())
        return out
    fmts = [f for f, (_, filled) in LIST_FORMATS.items() if len(filled) <= len(avail)]

    def tries():
        if rng:
            for _ in range(40):
                f = rng.choices(fmts, [LIST_FORMAT_W[x] for x in fmts])[0]
                n = len(LIST_FORMATS[f][1])
                # fresh entries first (not in this topic's last 3 lists), random within that
                w = [(1.0 if e['name'] not in recent else 0.35) * rng.uniform(0.5, 1.5) for _, e, _ in avail]
                yield f, [avail[j] for j in sorted(range(len(avail)), key=lambda j: -w[j])[:n]]
        else:
            import itertools
            for combo in itertools.islice(itertools.combinations(avail, LIST_MIN), 200):
                yield 'top3', list(combo)
    bp, good = best_parts(), []
    q = lambda it: (bp.get(it['id']) or {}).get('q') or 5
    for f, chosen in tries():
        chosen = sorted(chosen, key=lambda x: x[0])           # consensus order: strongest / best first
        if rng and RANK_JITTER > 0:
            # owner 2026-12-02: the rank is the consensus order shaken by +-1..2 places, so every list is a bit different
            # (debatable = comments) but still makes sense; a pinned #1 stays #1 (the check below)
            key = [j + rng.uniform(-RANK_JITTER, RANK_JITTER) for j in range(len(chosen))]
            order = sorted(range(len(chosen)), key=lambda j: key[j])
            if all(abs(p - j) <= 2 for p, j in enumerate(order)):
                chosen = [chosen[j] for j in order]
            pins = [x for x in chosen if x[1].get('pin') == 1]
            chosen = pins + [x for x in chosen if x not in pins]
        names = [e['name'] for _, e, _ in chosen]
        filled = sorted(LIST_FORMATS[f][1])                   # #1 (or the best filled slot) first
        if pin1 & set(names) and (names[0] not in pin1 or filled[0] != 1):
            continue                                          # a pinned #1 (Rimuru in a power list) shows only AS #1
        got = assign(chosen)
        if got is None:
            continue
        slot_of = dict(zip(names, filled))
        rows = [{'slot': slot_of[e['name']], 'entry': e, 'item': got[e['name']]} for _, e, _ in chosen]
        rows.sort(key=lambda r: -r['slot'])                   # play order: the highest number first
        plan = {'format': f, 'slots': LIST_FORMATS[f][0], 'rows': rows}
        if not rng:
            return plan
        # 2026-12-27 (owner: "higher quality ... good edits that are engaging"): of the first few random lists the best looking one: no
        # weak clip that only slipped in because its editor was free, and a strong clip opens
        qs = [q(r['item']) for r in rows]
        # owner 2026-12-28 ("make the very popular ones at the start"): the entry shown first is one of the two best known of the list
        pop = [((r['entry'].get('anilist') or {}).get('favourites') or (r['entry'].get('anilist') or {}).get('popularity') or 0) for r in rows]
        good.append((sum(x <= WEAK_Q + 1 for x in qs) + (qs[0] <= 6) + (pop[0] < sorted(pop)[-2]), -sum(qs) / len(qs) - 0.6 * len(qs), len(good), plan))      # a longer list wins a small difference
        if len(good) >= 8:
            break
    return min(good)[3] if good else None


def pick_items(T, items, led):
    """(compat) the deterministic list plan -> {slot: item} or None"""
    p = plan_list(T, items, led)
    return {r['slot']: r['item'] for r in p['rows']} if p else None


def eligible_topics(topics=None, items=None, led=None):
    topics = topics or RT.load()
    items = items if items is not None else manifest(live_dir())['items']
    led = led if led is not None else ledger()[1]
    return [k for k, T in topics.items() if pick_items(T, items, led)]


def choose_topic(topics=None):
    """The weekly rotation: an eligible topic not used in the last TOPIC_GAP ranking uploads, least recently used first."""
    topics = topics or RT.load()
    _, led = ledger()
    el = eligible_topics(topics, led=led)
    if not el:
        return None
    hist = led.get('ranking_topics_recent') or []
    # owner 2026-12-24 (the_snow0000: 34k subs from romance lists alone): the 'romance' family (topics' "family" field) takes
    # FAMILY_SHARE of the ranking videos, spread evenly; inside the family the topic used longest ago goes first
    fam = {k for k in el if topics[k].get('family') == FAMILY}
    if fam and FAMILY_SHARE > 0:
        since = next((n for n, k in enumerate(reversed(hist)) if (topics.get(k) or {}).get('family') == FAMILY), len(hist))
        due = (since + 1) * FAMILY_SHARE >= 1.0 or len(fam) == len(el)
        el = [k for k in el if (k in fam) == due]
    gap = min(TOPIC_GAP, len(el) - 1)
    fresh = [k for k in el if gap <= 0 or k not in hist[-TOPIC_GAP:]] or el
    last_used = {k: (len(hist) - 1 - hist[::-1].index(k)) if k in hist else -1 for k in fresh}
    return sorted(fresh, key=lambda k: (last_used[k], list(topics).index(k)))[0]


def entry_theme(topic_keys, topics=None):
    """The reference-profile theme of an entry: the strictest of its topics' themes (action > beauty > romance)."""
    import ranking_profile as RP
    topics = topics or RT.load()
    th = [RP.theme_of(k, topics.get(k)) for k in topic_keys] or ['action']
    return min(th, key=lambda t: ['action', 'beauty', 'romance'].index(t))


def plan(topics=None):
    """Mining order: entries that block topics. Each missing revealed entry of a topic scores 1 / (missing entries of
    that topic): an entry that alone blocks a topic (the Yuta case) comes first. Entries short of PER_ENTRY_TARGET
    reviewed + staged items keep a small score (variety)."""
    topics = topics or RT.load()
    live = manifest(live_dir())['items']
    st = manifest(staged_dir())['items']
    have, anime = {}, {}
    merged = {it['id']: it for it in st}
    merged.update({it['id']: it for it in live})          # the live record (rescreened: manga flag) wins
    smap = shows(topics)
    for it in merged.values():
        if it.get('status') in ('reviewed', 'staged'):
            for k in serve_keys(it, smap) or [it['entry_key']]:     # a library section counts for every entry it serves
                have[k] = have.get(k, 0) + 1
                if not it.get('manga'):
                    anime[k] = anime.get(k, 0) + 1
    score, info = {}, {}
    pool = [it for it in merged.values() if it.get('status') in ('reviewed', 'staged')]
    for tk, T in topics.items():
        # owner 2026-11-07: a topic is a pool - any LIST_MIN of its entries make a video; an entry is worth more the fewer
        # the topic still needs (one missing: every entry without footage scores 1), a topic that already has its 3 still
        # gains from more entries (fuller lists, variety). A section counts only where it may be used: the topic's theme and,
        # in a strongest list, the main-character rule (a Sukuna section that fails it does not cover Sukuna)
        th = topic_theme(T)
        keys = [entry_key(e) for e in T['entries']]

        def ok_for(it, e, k):
            if k not in (serve_keys(it, smap) or [it['entry_key']]):
                return False
            if th is not None and item_themes(it) is not None and th not in item_themes(it):
                return False
            if th == 'action' and e.get('kind') != 'anime':
                return (((it.get('cast') or {}).get(e['name']) is None
                         or float((it.get('cast') or {}).get(e['name']) or 0.0) >= CAST_MIN_STRONG)
                        and float((it.get('cast_runs') or {}).get(e['name']) or 0.0) <= RUN_MAX_STRONG
                        and float((it.get('cast_gaps') or {}).get(e['name']) or 0.0) <= GAP_MAX_STRONG)
            return True
        covered = {k for e, k in zip(T['entries'], keys) if any(ok_for(it, e, k) for it in pool)}
        need = max(0, LIST_MIN - len(covered))
        missing = [k for k in keys if k not in covered]
        for e, k in zip(T['entries'], keys):
            info.setdefault(k, {'entry': e, 'topics': []})['topics'].append(tk)
            if k in missing:
                score[k] = score.get(k, 0) + (1.0 / need if need else 0.15)
            elif not anime.get(k):
                # only a manga-panel edit so far (owner: a fallback): look for an anime-footage replacement
                score[k] = score.get(k, 0) + 0.3
            elif have.get(k, 0) < PER_ENTRY_TARGET:
                score[k] = score.get(k, 0) + 0.05
    order = sorted(score, key=lambda k: -score[k])
    return [{'key': k, 'name': info[k]['entry']['name'], 'score': round(score[k], 2), 'have': have.get(k, 0),
             'topics': info[k]['topics'], 'entry': info[k]['entry']} for k in order]


def plan_shows(topics=None):
    """Library mining order (owner 2026-10-31): a show scores the plan scores of its entries (its characters + its genre
    entry), so the show whose sections unblock the most topics is mined first; every other show follows (variety)."""
    topics = topics or RT.load()
    smap = shows(topics)
    sc = {k: 0.0 for k in smap}
    for p in plan(topics):
        k = lib_show(p['entry'].get('anime'))
        if k in sc:
            sc[k] += p['score']
    return [{'show': k, 'name': smap[k]['show']['name'], 'score': round(sc[k], 2), 'cast': [c['name'] for c in smap[k]['cast']],
             'topics': sorted(smap[k]['topics'])} for k in sorted(sc, key=lambda k: -sc[k])]


# ------------------------------------------------------------------ mining

def state_path(p=None):
    return p or os.path.join(staged_dir(), 'state.json')


def merge_state(a, b):
    """Union of two states; per source the 'strongest' status wins (reviewed > rejected > staged > gate_reject)."""
    out = {'candidates': dict(a.get('candidates') or {}), 'sources': dict(a.get('sources') or {})}
    for k, v in (b.get('candidates') or {}).items():
        if k not in out['candidates'] or (v.get('at') or '') > (out['candidates'][k].get('at') or ''):
            out['candidates'][k] = v
    for sid, v in (b.get('sources') or {}).items():
        o = out['sources'].get(sid)
        if not o or STATUS_RANK.get(v.get('status'), 0) >= STATUS_RANK.get(o.get('status'), 0):
            out['sources'][sid] = v
    return out


def candidates(e, RC, st, refresh_days=14):
    """Cheap candidate URL list of an entry (search metadata only, cached in the state for refresh_days)."""
    k = entry_key(e)
    c = st['candidates'].get(k)
    qs = RC.queries(e)
    if c and time.time() - c.get('ts', 0) < refresh_days * 86400 and c.get('q', qs) == qs:   # new queries: refresh
        return [x for x in c['items'] if RC.prefilter(x, e)[0]]   # cached lists pass today's prefilter too (2026-11-12)
    seen, out = set(), []
    for q in qs:
        for x in (RC.search(q) or []):
            if x.get('id') in seen:
                continue
            seen.add(x.get('id'))
            ok, why = RC.prefilter(x, e)
            if ok:
                out.append({k2: x.get(k2) for k2 in ('id', 'title', 'channel', 'uploader_id', 'view_count', 'duration')})
    out.sort(key=lambda x: -(x.get('view_count') or 0))
    st['candidates'][k] = {'name': e['name'], 'ts': time.time(), 'at': time.strftime('%Y-%m-%d'), 'items': out, 'q': qs}
    return out


def sheet(clip, out_png, label):
    """Review sheet: 20 random frames of the clip's window (seeded per item) + a label line."""
    import cv2
    import numpy as np
    cap = cv2.VideoCapture(clip)
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    rng = random.Random(label)
    idx = sorted(rng.sample(range(max(1, n)), min(20, max(1, n))))
    tiles = []
    tw, th = 384, 216
    for i in idx:
        cap.set(cv2.CAP_PROP_POS_FRAMES, i)
        ok, f = cap.read()
        if ok:
            if f.shape[0] > f.shape[1]:                  # a vertical Short (owner 2026-11-19): tall tiles, not squashed
                tw, th = 216, 384
            tiles.append(cv2.resize(f, (tw, th)))
    cap.release()
    tiles = [t if t.shape[:2] == (th, tw) else cv2.resize(t, (tw, th)) for t in tiles]
    while len(tiles) % 5:
        tiles.append(np.zeros((th, tw, 3), np.uint8))
    if not tiles:
        return None
    grid = np.vstack([np.hstack(tiles[r:r + 5]) for r in range(0, len(tiles), 5)])
    bar = np.zeros((44, grid.shape[1], 3), np.uint8)
    cv2.putText(bar, label[:150], (8, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    os.makedirs(os.path.dirname(out_png), exist_ok=True)
    cv2.imwrite(out_png, np.vstack([bar, grid]), [cv2.IMWRITE_JPEG_QUALITY, 80])
    return out_png


def mine(budget_min=60, work=None, state_file=None, max_entries=12, max_dl=3, offline=False, entries=None, prefer=(),
         first=(), retry=()):
    """Mining step (one job). Entries in plan() order (topic blockers first); per entry: candidate list, rights /
    info gates (old + idle editors first, vetoed / blocklisted skipped), download <= max_dl, every gate, the best
    phrase window -> staged clip (+ margin), review sheet, proof. Stops at the time budget. `retry`: source ids decided
    before (a bad window, not a bad edit) that are evaluated again (searched first, like --prefer)."""
    import ranking_compilation as RC
    t0 = time.time()
    work = work or os.path.join(ROOT, 'output', 'ranking-mine')
    RC.YT_CACHE[0] = os.path.join(work, 'cache', 'yt')
    RC.OFFLINE[0] = offline
    _KEEP[0] = offline
    RC.PREFER.update(prefer)
    RC.PREFER.update(retry)
    sd = staged_dir()
    RC.PROOF_DIR[0] = os.path.join(sd, 'proofs')
    RC.idle()
    sp = state_path(state_file)
    st = merge_state({'candidates': {}, 'sources': {}}, rj(sp, {}))
    man = manifest(sd)
    live = manifest(live_dir())['items']
    for it in live + man['items']:
        st['sources'].setdefault(it['source_id'], {'status': it.get('status', 'staged'), 'entry': it.get('entry_key')})
    jh = {}

    def judge():
        if 'j' not in jh:
            RC.wait_ram('the SigLIP / analysis models')
            jh['j'] = RC.Judge(os.path.join(work, 'cache'))
        return jh['j']
    todo = plan()
    if entries:
        # named entries always run (also one the plan no longer needs, e.g. a --retry of an already-stocked character)
        planned = [p for p in todo if p['key'] in entries or p['name'] in entries]
        keys = {p['key'] for p in planned}
        todo = planned + [{'key': k, 'name': v[0]['name'], 'entry': v[0], 'topics': v[1], 'score': 1, 'have': 0}
                          for k, v in all_entries().items() if (k in entries or v[0]['name'] in entries) and k not in keys]
    summary = {'entries': [], 'staged': 0}
    topics = RT.load()
    if first:                                  # --first: these entries lead (in that order), then the plan order
        fl = [x.lower() for x in first]
        pos = {p['key']: next((i for i, x in enumerate(fl) if x in (p['key'].lower(), p['name'].lower())), len(fl)) for p in todo}
        todo = sorted(todo, key=lambda p: pos[p['key']])
    tried = 0
    for p in todo:
        if tried >= max_entries:
            break
        if (time.time() - t0) / 60 > budget_min:
            log('time budget used up')
            break
        e, key = p['entry'], p['key']
        # the other entries of its first topic are the character-check distractors
        T = topics[p['topics'][0]]
        others = [o for o in T['entries'] if entry_key(o) != key]
        log(f'== {e["name"]} ({key}): blocks {p["topics"]} (score {p["score"]}, have {p["have"]})')
        try:
            cands = candidates(e, RC, st)
        except Exception as ex:  # noqa: BLE001
            log(f'search failed: {ex}')
            continue
        done = {sid for sid, v in st['sources'].items()
                if v.get('status') in ('staged', 'reviewed', 'rejected', 'gate_reject') and sid not in retry}
        report = {'searched': 0, 'downloaded': 0, 'watermark_free': 0, 'reject': {}, 'evaluated': [], '_dl': {}}
        # an entry that alone blocks a whole topic (Yuta for jjk_strongest) gets twice the downloads
        try:
            pre = RC.find_source(e, None, None, work, 0, done, report, max_dl=max_dl * (2 if p['score'] >= 1 else 1))
        except Exception as ex:  # noqa: BLE001  (one bad entry never kills the run)
            log(f'{e["name"]}: candidate search / download failed: {type(ex).__name__}: {ex}')
            summary['entries'].append({'entry': e['name'], 'key': key, 'error': f'{type(ex).__name__}: {ex}'[:300]})
            continue
        if report['downloaded'] or report['_dl']:
            tried += 1                         # an entry whose candidates are all checked costs no slot (search only)
        for r in report['evaluated']:          # text-gate rejects: their full downloads go right away
            if r.get('verdict') == 'reject':
                _rm(os.path.join(work, 'src', f"{r.get('id')}.mp4"))
        summary['downloaded'] = summary.get('downloaded', 0) + report['downloaded']
        row = {'entry': e['name'], 'key': key, 'candidates': len(cands), 'downloaded': report['downloaded'],
               'clean': len(pre), 'reject': report['reject'], 'staged': []}
        for r in report['evaluated']:
            if r.get('verdict') == 'reject':
                st['sources'][r['id']] = {'status': 'gate_reject', 'why': r.get('why'), 'entry': key, 'at': time.strftime('%Y-%m-%d')}
        for res, rrow in pre:
            if (time.time() - t0) / 60 > budget_min + 20:
                break
            try:
                res = RC.evaluate(res, e, others, judge(), SEG, e.get('pace', 'action'), max_pass=SECTIONS,
                                  all_infos=RC.cached_infos(), theme=entry_theme(p['topics'], topics), distinct=True)
            except Exception as ex:  # noqa: BLE001  (one bad candidate never kills the run)
                log(f'{res.get("id")}: evaluate failed: {type(ex).__name__}: {ex}')
                res.update(verdict='reject', why=f'eval_error_{type(ex).__name__}', windows=[])
            if res['verdict'] != 'ok':
                _rm(res.get('path'))
                st['sources'][res['id']] = {'status': 'gate_reject', 'why': res.get('why') or 'no_window', 'entry': key,
                                            'at': time.strftime('%Y-%m-%d'),
                                            'windows': [w.get('reject') for w in (res.get('windows') or [])[:4]]}
                continue
            # owner 2026-10-28: the whole edit is downloaded, then EVERY good section of it is staged (each its own
            # item, reviewed on its own, usable in different videos)
            staged, marks = [], []
            for w in sorted(res.get('passed') or [res['window']], key=lambda w: w['s']):
                try:
                    it = stage_item(res, e, key, sd, RC, w)
                except Exception as ex:  # noqa: BLE001
                    log(f'{res.get("id")}: staging {w["s"]:.1f}s failed: {type(ex).__name__}: {ex}')
                    continue
                if it.get('window_marks'):        # full-resolution tag / logo check of the cut window
                    marks += it['window_marks'][:3]
                    continue
                man['items'] = [x for x in man['items'] if x['id'] != it['id']] + [it]
                staged.append(it['id'])
            _rm(res.get('path'))                   # only the cut sections are kept, the full download goes now
            if not staged:
                st['sources'][res['id']] = {'status': 'gate_reject', 'why': 'window_mark' if marks else 'staging',
                                            'marks': marks[:3], 'entry': key, 'at': time.strftime('%Y-%m-%d')}
                continue
            st['sources'][res['id']] = {'status': 'staged', 'entry': key, 'item': staged[0], 'items': staged,
                                        'at': time.strftime('%Y-%m-%d')}
            row['staged'] += staged
            summary['staged'] += len(staged)
            save_manifest(sd, man)
            wj(sp, st)
        try:                                   # the source edits are never kept: only the staged window
            for res, _ in pre:
                if res.get('path') and os.path.exists(res['path']) and not os.environ.get('RANKING_KEEP_SRC'):
                    os.remove(res['path'])
        except OSError:
            pass
        summary['entries'].append(row)
        wj(sp, st)
        log(f'{e["name"]}: {row}')
    save_manifest(sd, man)
    wj(sp, st)
    summary['minutes'] = round((time.time() - t0) / 60, 1)
    return summary


# 2026-10-31 owner: "download a lot, then classify what character it is; it does not have to be the specific character, it
# can be mixed; if it is not fully Gojo but still good, add it to JJK and use it for best action; themes are not disjoint".
# The library mines per SHOW: broad searches (the show + its characters), whole edits downloaded, every good section staged
# with its tags (the characters that own it, the show, every theme it is on par with); ranking videos pick by tag (usable).
LIB_RETRY_WHY = ('no_window', 'character', 'eval_error', 'handle', 'editor_tag')   # per-entry rejects (the old whole-edit
# handle / tag rules included) a show-level look can still use; once the library judged a source ('lib') it stays decided


STYLE_REFS = os.path.join(HERE, 'refs', 'ranking-style-refs.json')
_STYLE = []


def channel_list(RC, cid, down=[0]):
    """2026-12-27: on 11-27 and 12-23 Kaggle got an EMPTY answer for every channel and the night ended green with nothing: try again (the last
    time without the login), say what yt-dlp said; after three dead channels one try each"""
    a = ['--flat-playlist', '-J', '--playlist-end', '150', f'https://www.youtube.com/channel/{cid}/videos']
    for k in range(3 if down[0] < 3 else 1):
        if k:
            time.sleep(45 * k)
        RC.pace()
        lst = json.loads(RC.ytdlp(a, no_cookies=k == 2) or '{}')
        if lst.get('entries'):
            down[0] = 0
            return lst
    down[0] += 1
    return {}


def style_uploads(RC):
    """Owner 2026-11-01 ('these are the type of edits I want'): the uploads of the editors of the owner's reference edits
    (refs/ranking-style-refs.json channels; flat channel lists, cached 7 days, one paced request per channel and week) are
    candidates for every show; the prefilter keeps the ones whose title names the show / its characters."""
    if _STYLE:
        return _STYLE[0]
    out = []
    for cid in (rj(STYLE_REFS, {}).get('channels') or {}):
        try:
            lst = RC._cached(f'chan_{cid}', lambda: channel_list(RC, cid))
        except Exception as ex:  # noqa: BLE001  (one channel never stops a run)
            log(f'style channel {cid}: {ex}')
            continue
        name = (rj(STYLE_REFS, {}).get('channels') or {}).get(cid)
        out += [dict({k: e.get(k) for k in ('id', 'title', 'channel', 'uploader_id', 'view_count', 'duration')},
                     channel_id=cid, channel=e.get('channel') or (lst or {}).get('channel') or name)
                for e in ((lst or {}).get('entries') or []) if isinstance(e, dict) and e.get('id')]
    _STYLE.append(out)
    log(f'style refs: {len(out)} uploads of {len(rj(STYLE_REFS, {}).get("channels") or {})} reference editors')
    return out


def show_cast_alias(sk):
    """Full names (either order) of every quiz-pool character of the show: a 'Todo Aoi edit' is a Jujutsu Kaisen edit too."""
    try:
        chars = rj(os.path.join(ROOT, 'core', 'quiz', 'assets', 'anime-characters.json'), {}).get('characters') or []
    except Exception:  # noqa: BLE001
        return []
    out = []
    for c in chars:
        ws = re.findall(r"[a-z]+", (c.get('name') or '').lower())
        if lib_show(c.get('anime')) == sk and len(ws) >= 2 and min(len(w) for w in ws[:2]) >= 3:
            # AniList romanizes long vowels ('Aoi Toudou', 'Satoru Gojou'); titles mostly do not ('Todo Aoi')
            ws = [w.replace('ou', 'o').replace('uu', 'u') for w in ws[:2]]
            out += [r'\b' + r'\s*'.join(ws) + r'\b', r'\b' + r'\s*'.join(ws[::-1]) + r'\b']
    return list(dict.fromkeys(out))


def decided_ids(st, ap_ids=()):
    """source ids the library miner never downloads again"""
    return {sid for sid, v in st['sources'].items()
            if v.get('status') in ('staged', 'reviewed', 'rejected')
            or (v.get('status') == 'gate_reject' and (v.get('lib') or not str(v.get('why') or '').startswith(LIB_RETRY_WHY))
                and not charfix_retry(v) and not stingfix_retry(v) and not v.get('retry')
                # an approved editor's edit rejected before the relaxed gates (2026-11-15) gets one more evaluation
                and not (sid in ap_ids and not v.get('relaxed_tried')))}


def library_entry(RC, smap, sk):
    """the library search entry of one show (searches, aliases, crossover patterns, the approved editors' uploads)"""
    G = smap[sk]
    show, cast = G['show'], G['cast']
    # one broad search entry: the show's searches + "<character> edit" per cast member; a title naming the show OR
    # any of its characters passes; vs / mixed edits are welcome (solo False)
    q = RC.no_amv(list(dict.fromkeys(list(show['q']) + [f'{show.get("search") or sk} edit']
                           + [f'{(c.get("search") or c["name"]).lower()} edit' for c in cast]
                           + [q_ for cp in G.get('couples') or [] for q_ in cp.get('q') or []])))
    se = dict(show, q=q, alias=list(dict.fromkeys(list(show.get('alias') or []) + [a for c in cast for a in c['alias']]
                                                  + [a for cp in G.get('couples') or [] for a in cp.get('alias') or []]
                                                  + show_cast_alias(sk))),
              solo=False, search=show.get('search') or sk, extra=style_uploads(RC))
    # a title naming another library show is a crossover ('Solo Leveling x Attack On Titan'): every one reviewed so far
    # had no clean section of this show (2026-11-07: a titans-only section passed as Sung Jinwoo) -> skipped before the
    # download. Strict title words only (anime_words, whole words); same-franchise shows ('dragon ball' / 'dragon ball
    # super') and words this show's own names contain never count.
    own = ' | '.join([sk, show['name'], show.get('anime') or ''] + [c['name'] for c in cast]).lower()
    se['cross'] = [rf'(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])' for o in smap if o != sk and o not in sk and sk not in o
                   for w in RC.anime_words(smap[o]['show']) if w not in own]
    return se


# ------------------------------------------------------------------ the owner's named editors (owner 2026-11-15)
# "just download from the youtubers I tell you, nothing else" / "they are the best sources I found, we should be keeping all" /
# "you should not be rejecting any of them except if the edits are not on anime" / "there is a marker for End and that is when
# they plug the tag". refs/ranking-style-refs.json 'trusted' = those channels (Mila, Purgify, Kimyo ...).
PICKS = os.path.join(os.path.dirname(STYLE_REFS), 'ranking-picks.json')
TRUSTED_NOT_ANIME = re.compile(
    r'the boys|homelander|stranger things|minecraft|herobrine|sonic the hedgehog|squid game|\bjoker\b|dark knight|'
    r'dexter morgan|backrooms|springtrap|\bfnaf\b|five nights|clash royale|sabrina carpenter|\barcane\b|k-?pop demon hunters|'
    r'devil may cry|miguel o.?hara|spider-?(man|verse)|editing challenge|editing pack|\bvs\.? \d+ hours?\b|\bmessi\b|ronaldo|'
    r'wuthering waves|weathering waves|genshin|honkai|breaking bad|walter white|heisenberg|better call saul|'
    # Minatox (added 2026-11-18): Avatar, Dune, GTA, Christmas / ski / vacation edits, a rapper edit, an AE tutorial
    r'\bzuko\b|azula|beauty of avatar|last airbender|\bdune\b|\bgta\b|\bgmv\b|christmas edit|alpine ski|vacation edit|'
    r"\bi'?m yeat\b|tutorial|miles morales|\bjinx\b|\bekko\b|"
    # Samu / Blubz / Fajium / Molten (2026-12-24)
    r'official music video|how to make|zenless|furina|carlotta|pierro|(?<!one punch man - )zack & cody|clip breakdown|results|ghostbusters|'
    # Flimzys / ridg / Jemartob / XenozEdit (2026-12-27): films, open collabs, tutorials
    r'invincible|pirates of the|\bted「|\bhttyd\b|peaky blinders|live action|cars movie|oppenheimer|grown ups|blade runner|\brio「|'
    r'kung fu panda|whiplash|interstellar|\batla\b|open collab|scraps so far|twixtor|bluestars', re.I)
# library shows the titles name in ways the show aliases miss (seen in the named editors' titles 2026-11-15)
TRUSTED_ALIASES = {r'love is war': 'kaguya-sama', r'blue ?lock': 'blue lock', r'infinity castle': 'demon slayer',
                   r'\bbankai\b': 'bleach', r'\b(shinobu|giyuu?|tengen|muichiro|tokito|tanjiro|nezuko|zenitsu|inosuke|'
                   r'rengoku|akaza|kokushibo|douma)\b': 'demon slayer', r'\b(obito|madara|itachi|kakashi|minato)\b': 'naruto',
                   r'\b(nagi|isagi|rin itoshi)\b': 'blue lock', r'\b(fern|frieren|himmel)\b': 'frieren',
                   r'\b(gojo|sukuna|toji|megumi|geto)\b': 'jujutsu kaisen',
                   r'sendai colony|culling game|higuruma|shibuya incident': 'jujutsu kaisen'}   # Minatox 2026-11-18
# anime outside the library that the character pool does not know (named editors' titles 2026-11-15)
TRUSTED_ANIME = {r'more than a married couple': 'More Than a Married Couple, But Not Lovers',
                 r'loving yamada': 'My Love Story with Yamada-kun at Lv999', r'hitori no shita': 'Hitori no Shita: The Outcast',
                 r'tunnel to summer': 'The Tunnel to Summer, the Exit of Goodbyes',
                 r'behind the supermarket': 'Smoking Behind the Supermarket with You',
                 r'\bkanna\b': "Miss Kobayashi's Dragon Maid", r'\byamato\b': 'One Piece',
                 r'qin shi huang|record of ragnarok': 'Record of Ragnarok'}
# read before everything else: names two shows share, or that a shorter alias steals (found 2026-12-27 in 325 real titles)
TRUSTED_FIRST = {r'\bmarin\s*(?:x|&|and|×)\s*(?:wakana\s*)?gojo|gojo\s*(?:x|&|and|×)\s*marin': 'My Dress-Up Darling',
                 r'one[ -]?punch|\bsaitama\b': 'One-Punch Man', r'\bgear ?(?:5|fifth)\b|joy ?boy': 'One Piece',
                 r'^nanami\b|kento nanami': 'Jujutsu Kaisen', r'firefly forest|fireflies.? light': 'Into the Forest of Fireflies\' Light',
                 r'full ?metal alchemi': 'Fullmetal Alchemist: Brotherhood', r'to be hero x|\bhero x\b': 'To Be Hero X',
                 r'\bjo ?jo.?s?\b': "JoJo's Bizarre Adventure", r'\bakari\b.*\bjiro': 'More Than a Married Couple, But Not Lovers'}
_ANIME_IDX = []


def trusted_channels():
    return rj(STYLE_REFS, {}).get('trusted') or {}


def trusted_uploads(RC):
    tc = trusted_channels()
    return [e for e in style_uploads(RC) if e.get('channel_id') in tc]


def anime_index():
    """[(regex, anime name)] from the quiz character pool (2465 characters): anime titles (also written without spaces,
    'DAN DA DAN' = 'Dandadan'), full character names (either order) and first / last names unique to one anime"""
    if _ANIME_IDX:
        return _ANIME_IDX[0]
    chars = rj(os.path.join(ROOT, 'core', 'quiz', 'assets', 'anime-characters.json'), {}).get('characters') or []
    out, seen = [], set()
    for an in sorted({c.get('anime') for c in chars if c.get('anime')}, key=len, reverse=True):
        base = re.sub(r':.*$', '', an).strip()
        words = re.findall(r'[a-z0-9]+', base.lower())
        if not words or len(''.join(words)) < 4:
            continue
        pat = r'(?<![a-z0-9])' + r'[\W_]*'.join(words) + r'(?![a-z0-9])'
        if pat not in seen:
            seen.add(pat)
            out.append((re.compile(pat, re.I), an))
        if len(words) > 1 and len(''.join(words)) >= 7:
            out.append((re.compile(r'(?<![a-z0-9])' + ''.join(words) + r'(?![a-z0-9])', re.I), an))
    _ANIME_IDX.append(list(out))                 # [1]: the anime TITLES only (the crossover check in classify_trusted)
    owner = {}
    for c in chars:
        ws = re.findall(r'[a-z]+', (c.get('name') or '').lower())
        if len(ws) >= 2 and min(len(w) for w in ws[:2]) >= 3:
            for o in (ws[:2], ws[:2][::-1]):
                out.append((re.compile(r'(?<![a-z])' + r'\s*'.join(o) + r'(?![a-z])', re.I), c['anime']))
        for w in ws:
            if len(w) >= 5:
                owner.setdefault(w, set()).add(re.sub(r':.*$', '', c['anime']).strip().lower())
    common = set(RC_COMMON_WORDS) | {'queen', 'prince', 'princess', 'master', 'angel', 'devil', 'demon', 'black', 'white',
                                     'shadow', 'death', 'night', 'heart', 'love', 'happy', 'super', 'little', 'young'}
    for w, ans in owner.items():
        if len(ans) == 1 and w not in common:
            an = next(c['anime'] for c in chars if w in re.findall(r'[a-z]+', (c.get('name') or '').lower()))
            out.append((re.compile(r'(?<![a-z])' + w + r'(?![a-z])', re.I), an))
    out.append((re.compile(r'(?<![a-z])okarun(?![a-z])', re.I), 'DAN DA DAN'))
    _ANIME_IDX.insert(0, out)
    return out


RC_COMMON_WORDS = ('another', 'world', 'flower', 'voice', 'silent', 'tokyo', 'grand', 'season', 'attack', 'piece', 'level')


SKIP_WHY = ('not_anime', 'crossover')     # classify_trusted reasons the miner skips


def classify_trusted(title, RC, smap, ents, _split=True):
    """-> (library show key or None, anime name or None, why): why 'not_anime' / 'crossover' = skipped, 'library' / 'anime' / 'mix' /
    'unknown' = kept ('unknown': the title names no anime we know - kept, the review checks it is anime)"""
    import unicodedata
    t = unicodedata.normalize('NFKC', title or '')
    if TRUSTED_NOT_ANIME.search(t):
        return None, None, 'not_anime'
    # several shows in one edit: not one show (owner 2026-11-19), skipped. Checked BEFORE the show lookup: 'Levitating -
    # Anime Mix Mep' was filed as Attack on Titan (the alias 'levi' at the start of 'Levitating')
    if re.search(r'anime ?mix', t, re.I):
        return None, None, 'crossover'
    def first(pats):
        for pat, an in pats:
            if re.search(pat, t, re.I):
                k = RC.show_key(an)
                return (k, None, 'library') if k in smap else (None, an, 'anime')
    hit = first(list(TRUSTED_FIRST.items())[:1])                 # Marin x (Wakana) Gojo is one show, no crossover
    if hit:
        return hit
    # 2026-11-19 (xParagon 'GOJO x RIMURU'; owner: "we can remove crossover", "from one show is fine like cutest couple"):
    # a crossover - both sides of ' x ' / ' vs ' name a DIFFERENT known show - is skipped ('Hiro x Zero Two', 'Gojo vs
    # Sukuna' stay their show; 'Hunter x Hunter' has no known show on one side)
    m = re.search(r'\s(?:x|vs\.?|×)\s', t, re.I) if _split else None
    # ... unless the title names a show itself ('Black Clover "Julius vs Licht"': both are Black Clover)
    if m and (any(re.search(r'(?<![a-z0-9])' + re.escape(w) + r'(?![a-z0-9])', t, re.I)
                  for se in ents.values() for w in RC.anime_words(se) if len(w) >= 5)
              or (anime_index() and any(rx.search(t) for rx, _ in _ANIME_IDX[1]))):
        m = None
    if m:
        a = classify_trusted(t[:m.start()], RC, smap, ents, False)
        b = classify_trusted(t[m.end():], RC, smap, ents, False)
        if a[2] in ('library', 'anime') and b[2] in ('library', 'anime') and (a[0] or a[1]) != (b[0] or b[1]):
            return None, None, 'crossover'
    hit = first(TRUSTED_FIRST.items())
    if hit:
        return hit
    # 'Sung Jin-Woo' must hit the aliases 'jinwoo' / 'jin woo' (as RC.title_names does)
    ts = [t, re.sub(r'(?<=\w)-(?=\w)', '', t), re.sub(r'(?<=\w)-(?=\w)', ' ', t)]
    # 2026-11-18 (Minatox titles): the curated aliases decide first ('Gojo & Geto' is Jujutsu Kaisen, not My Dress-Up
    # Darling's Wakana Gojo; 'Blue Lock' is not Grand Blue); otherwise the show with the LONGEST matched name wins
    cur = [sk for pat, sk in TRUSTED_ALIASES.items() if sk in smap and any(re.search(pat, x, re.I) for x in ts)]
    if cur:
        return sorted(set(cur), key=len, reverse=True)[0], None, 'library'
    best = {}
    for sk, se in ents.items():
        pats = [r'(?<![a-z0-9])(?:' + a + r')(?![0-9])' for a in se['alias']] + \
               [r'(?<![a-z0-9])' + re.escape(w) + r'(?![a-z0-9])' for w in RC.anime_words(se)]
        for p_ in pats:
            for x in ts:
                m = re.search(p_, x, re.I)
                if m:
                    best[sk] = max(best.get(sk, 0), len(m.group(0)))
    if best:
        return max(best, key=lambda k: (best[k], len(k))), None, 'library'
    for pat, an in TRUSTED_ANIME.items():
        if re.search(pat, t, re.I):
            k = RC.show_key(an)
            return (k, None, 'library') if k in smap else (None, an, 'anime')
    for rx, an in anime_index():
        if rx.search(t):
            k = RC.show_key(an)
            return (k, None, 'library') if k in smap else (None, an, 'anime')
    # a MEP (multi-editor project) that names no show is several shows ('Stateside | New Year 2026 MEP'): skipped
    if re.search(r'(?<![a-z])meps?(?![a-z])', t, re.I):
        return None, None, 'crossover'
    if re.search(r'amv', t, re.I):
        return None, 'Anime Mix', 'mix'
    return None, None, 'unknown'


def stage_sections(res, show, sk, skey, cast, sd, RC, man, flags, pick=None):
    """stage every passed window of an evaluated edit (library tags: serves / themes / cast) -> (staged ids, marks)"""
    staged, marks = [], []
    for w in sorted(res.get('passed') or [res['window']], key=lambda w: w['s']):
        mains = RC.title_names(res.get('title'), cast) or [c for n in (w.get('mains') or []) for c in cast if c['name'] == n]
        e = mains[0] if mains else show
        extra = {'show': sk, 'lib': True, 'themes': w.get('themes') or [], 'cast': w.get('cast') or {},
                 'cast_runs': w.get('cast_runs') or {}, 'cast_gaps': w.get('cast_gaps') or {},
                 'serves': [entry_key(c) for c in mains] + [skey], **flags}
        if pick:                                # looked at by hand: it stands for these entries, whatever the title or the cast says
            e = pick[0]
            extra.update(pick_names=[x['name'] for x in pick],
                         serves=list(dict.fromkeys([entry_key(x) for x in pick] + extra['serves'])))
        kept = [x for x in (res.get('kept_mark'), 'name' if (w.get('name_kept') or res.get('name_kept')) else None) if x]
        if kept:
            extra['kept_marks'] = kept
        if res.get('end_chapter') is not None:
            extra['end_chapter'] = res['end_chapter']
        try:
            it = stage_item(res, e, entry_key(e), sd, RC, w, extra, keep_marks=True)
        except Exception as ex:  # noqa: BLE001
            log(f'{res.get("id")}: staging {w["s"]:.1f}s failed: {type(ex).__name__}: {ex}')
            continue
        if 'id' not in it:
            marks += (it.get('window_marks') or [])[:3]
            continue
        if it.get('window_marks'):
            it['kept_marks'] = list(dict.fromkeys((it.get('kept_marks') or []) + ['window_mark']))
        man['items'] = [x for x in man['items'] if x['id'] != it['id']] + [it]
        staged.append(it['id'])
    return staged, marks


def pick_backlog(st, RC, smap, ents):
    """single good edits of editors we do not follow (refs/ranking-picks.json, each one looked at before it was listed;
    owner 2026-12-27: "just now find any good quality edit and add") -> the ones not decided yet, first in the queue"""
    ent = {e['name']: e for T in RT.load().values() for e in T['entries']}
    out = []
    for v, p in (rj(PICKS, {}).get('picks') or {}).items():
        es = [ent[n] for n in p.get('entries') or [] if n in ent]
        was = st['sources'].get(v) or {}         # an older search may have dropped it for a soft reason: it gets its turn as a pick
        if not es or was.get('status') in ('staged', 'reviewed', 'rejected') or (was.get('status') == 'gate_reject' and was.get('trusted')):
            continue
        an = es[0].get('anime')
        sk = RC.show_key(an)
        if sk not in smap:
            sk = classify_trusted(an, RC, smap, ents)[0]      # 'Re:ZERO -Starting Life ...-'
        out.append({'id': v, 'title': p.get('title'), 'channel_id': p.get('channel_id'), 'channel': p.get('channel'),
                    '_show': sk if sk in smap else None, '_anime': None if sk in smap else an, '_why': 'pick', '_pick': es, '_use': p.get('use')})
    return out


def trusted_backlog(RC, st, smap, ents):
    """the named editors' uploads not decided yet, with their classification (newest first per channel, channels
    interleaved so every editor progresses)"""
    done = {sid for sid, v in st['sources'].items()
            if v.get('status') in ('staged', 'reviewed', 'rejected') or (v.get('status') == 'gate_reject' and v.get('trusted')
                                                                     and v.get('why') not in SKIP_WHY)}   # title rules get better
    no = {v for t in trusted_channels().values() for v in t.get('skip') or []}   # looked at and left out (suggestive, collab)
    per = {}
    for e in trusted_uploads(RC):
        if e.get('id') in done or e.get('id') in no:
            continue
        sk, an, why = classify_trusted(e.get('title'), RC, smap, ents)
        per.setdefault(e.get('channel_id'), []).append(dict(e, _show=sk, _anime=an, _why=why))
    out = []
    for i in range(max([len(v) for v in per.values()] or [0])):
        out += [v[i] for v in per.values() if i < len(v)]
    return out


def mine_trusted(budget_min=60, work=None, state_file=None, max_dl=4, offline=False, from_end=False, ids=None):
    """Owner 2026-11-15: download ONLY the named editors' uploads (refs 'trusted'), every anime one is kept: no view / like /
    age / title / quality / character / theme gate - safety stays (judge.safe), and the sections end before the editor's
    'End' / 'Outro' chapter. Non-anime uploads (live action, games, editing challenges) are skipped and listed."""
    import ranking_compilation as RC
    t0 = time.time()
    work = work or os.path.join(ROOT, 'output', 'ranking-mine')
    RC.YT_CACHE[0] = os.path.join(work, 'cache', 'yt')
    RC.OFFLINE[0] = offline
    _KEEP[0] = offline
    sd = staged_dir()
    RC.PROOF_DIR[0] = os.path.join(sd, 'proofs')
    RC.idle()
    sp = state_path(state_file)
    st = merge_state({'candidates': {}, 'sources': {}}, rj(sp, {}))
    man = manifest(sd)
    for it in manifest(live_dir())['items'] + man['items']:
        st['sources'].setdefault(it['source_id'], {'status': it.get('status', 'staged'), 'entry': it.get('entry_key')})
    jh = {}

    def judge():
        if 'j' not in jh:
            RC.wait_ram('the SigLIP / analysis models')
            jh['j'] = RC.Judge(os.path.join(work, 'cache'))
        return jh['j']
    smap = shows(RT.load())
    ents = {sk: library_entry(RC, smap, sk) for sk in smap}
    RC.PREFER.update(e['id'] for e in trusted_uploads(RC))
    if not ids and not offline and not style_uploads(RC):
        log('YouTube listed no upload of any editor: nothing can be mined (this is a fault, not an empty backlog)')
        sys.exit(2)
    if ids:
        # owner 2026-11-19: videos the owner links directly (any channel, Shorts too) are kept like a named editor's
        RC.PREFER.update(ids)
        todo = []
        for v in ids:
            inf = RC.full_info(v, need=('chapters',)) or {}
            sk, an, why = classify_trusted(inf.get('title'), RC, smap, ents)
            todo.append({'id': v, 'title': inf.get('title'), 'channel_id': inf.get('channel_id'), 'channel': inf.get('channel'),
                         '_show': sk, '_anime': an, '_why': 'owner_link' if why in SKIP_WHY else why})
    else:
        todo = trusted_backlog(RC, st, smap, ents)
    if from_end:                                # the GitHub run works from the other end of the list than the PC loop
        todo = todo[::-1]
    if not ids:
        picks = pick_backlog(st, RC, smap, ents)
        RC.PREFER.update(e['id'] for e in picks)
        todo = picks + todo
    tc = trusted_channels()
    summary = {'mode': 'trusted', 'channels': [v.get('name') for v in tc.values()], 'downloaded': 0, 'staged': 0,
               'skipped_not_anime': [], 'kept_unknown': [], 'failed': [], 'items': []}
    summary['trusted_left'] = sum(1 for e in todo if e['_why'] not in SKIP_WHY)
    log(f'named editors {summary["channels"]}: {summary["trusted_left"]} anime uploads to do, '
        f'{sum(1 for e in todo if e["_why"] == "not_anime")} not anime, {sum(1 for e in todo if e["_why"] == "crossover")} crossovers')
    n_dl = 0
    for e in todo:
        if e['_why'] in SKIP_WHY:
            st['sources'][e['id']] = {'status': 'gate_reject', 'why': e['_why'], 'trusted': True, 'lib': True,
                                      'at': time.strftime('%Y-%m-%d'), 'title': (e.get('title') or '')[:120]}
            summary['skipped_not_anime'].append(e.get('title'))
            continue
        if n_dl >= max_dl or (time.time() - t0) / 60 > budget_min:
            break
        sk = e['_show']
        if sk:
            show, cast, skey = smap[sk]['show'], smap[sk]['cast'], entry_key(smap[sk]['show'])
        else:                                   # an anime outside the library (Dandadan ...) / an anime mix / unknown
            an = e['_anime'] or 'Anime (unknown)'
            sk = RC.show_key(an) or 'anime'
            show = {'name': an.upper(), 'anime': an, 'kind': 'anime', 'q': [], 'alias': [], 'chars': [], 'tags': []}
            cast, skey = [], entry_key(show)
        info = RC.full_info(e['id'], need=('chapters',))
        if not info:
            if not offline:
                summary['failed'].append([e['id'], 'no_info'])
            continue
        if (info.get('height') or 0) > (info.get('width') or 0) and not ids:
            # owner 2026-11-19: "no need for shorts just yet except for ones I directly link" (--ids); render_entry has the
            # vertical panel for those
            st['sources'][e['id']] = {'status': 'gate_reject', 'why': 'vertical', 'trusted': True, 'lib': True, 'entry': skey,
                                      'at': time.strftime('%Y-%m-%d'), 'title': (info.get('title') or '')[:120]}
            continue
        path = RC.download(info, os.path.join(work, 'src'))
        if not path:
            if not offline:
                summary['failed'].append([e['id'], 'download'])
            continue
        n_dl += 1
        summary['downloaded'] += 1
        res = RC.text_gate(path, info)          # cached OCR; a mark never drops a named editor's edit
        res['_info'] = info
        res['_use'] = e.get('_use')             # a hand-picked edit: only these seconds of it
        res['rights'] = ({'type': 'owner_link', 'age_days': None, 'reason': 'owner 2026-11-19: the owner linked this video'} if ids else
                         {'type': 'picked_edit', 'age_days': None, 'reason': 'owner 2026-12-27: any good quality edit, hand-picked'}
                         if e.get('_pick') else
                         {'type': 'owner_named_editor', 'age_days': None, 'reason': 'owner 2026-11-15: named editor, keep all'})
        if res.get('verdict') == 'reject' and res.get('why') not in ('no_frames',) and not str(res.get('why')).startswith('gate_error'):
            res = dict(res, verdict='clean', kept_mark=res.get('why'))
        why = res.get('why') if res.get('verdict') == 'reject' else None
        if not why:
            try:
                res = RC.evaluate(res, show, [], judge(), SEG, 'lib', max_pass=LIB_SECTIONS, all_infos=RC.cached_infos(),
                                  theme='any', distinct=True, cast=cast, named=True)
                why = None if res['verdict'] == 'ok' else (res.get('why') or 'no_window')
            except Exception as ex:  # noqa: BLE001
                log(f'{e["id"]}: evaluate failed: {type(ex).__name__}: {ex}')
                why = f'eval_error_{type(ex).__name__}'
        staged = []
        if not why:
            flags = {'trusted_editor': True, 'approved_editor': True}
            if e['_why'] == 'unknown':
                flags['check_anime'] = True     # the title names no anime we know: the review confirms it is anime
            staged, marks = stage_sections(res, show, sk, skey, cast, sd, RC, man, flags, e.get('_pick'))
            if not staged:
                why = 'window_mark' if marks else 'staging'
        _rm(res.get('path'))
        if why:
            st['sources'][e['id']] = {'status': 'gate_reject', 'why': why, 'trusted': True, 'lib': True, 'entry': skey,
                                      'at': time.strftime('%Y-%m-%d'), 'title': (info.get('title') or '')[:120],
                                      'windows': [w.get('reject') for w in (res.get('windows') or [])[:6]]}
            summary['failed'].append([e['id'], why])
            log(f'{e["id"]}: NOT kept ({why}): {info.get("title")}')
        else:
            st['sources'][e['id']] = {'status': 'staged', 'entry': skey, 'item': staged[0], 'items': staged, 'lib': True,
                                      'trusted': True, 'at': time.strftime('%Y-%m-%d')}
            summary['staged'] += len(staged)
            summary['items'].append({'source': e['id'], 'title': info.get('title'), 'show': skey, 'sections': staged,
                                     'end_chapter': res.get('end_chapter'), 'class': e['_why']})
            if e['_why'] == 'unknown':
                summary['kept_unknown'].append(info.get('title'))
            if os.environ.get('RANKING_STAGE_SOURCE', '1') != '0':
                try:
                    srec = stage_source(res, sd, [x for x in man['items'] if x['id'] in staged])
                    if srec:
                        man['sources'] = [x for x in man.get('sources') or [] if x['source_id'] != srec['source_id']] + [srec]
                except Exception as ex:  # noqa: BLE001
                    log(f'{e["id"]}: staging the whole edit failed: {type(ex).__name__}: {ex}')
            log(f'{e["id"]}: kept {len(staged)} section(s) [{skey}] end chapter {res.get("end_chapter")}: {info.get("title")}')
        save_manifest(sd, man)
        wj(sp, st)
    save_manifest(sd, man)
    wj(sp, st)
    summary['trusted_left'] = sum(1 for e in trusted_backlog(RC, st, smap, ents) if e['_why'] not in SKIP_WHY)
    summary['minutes'] = round((time.time() - t0) / 60, 1)
    return summary


def approved_backlog(RC, smap, done, entry_for):
    """{show key: [untried uploads of the approved editors that pass the show's prefilter]} (owner 2026-11-15)"""
    ups = style_uploads(RC)
    out = {}
    for sk in smap:
        se = entry_for(sk)
        out[sk] = [e for e in ups if e.get('id') not in done and RC.prefilter(e, se)[0]]
    return out


def mine_library(budget_min=60, work=None, state_file=None, max_shows=6, max_dl=4, offline=False, first=(), only=None,
                 approved_only=False):
    """approved_only (owner 2026-11-15: "I thought we were downloading from the channels I human checked and allowed, every
    download should give a section"): no YouTube searches, only the untried uploads of the approved editors
    (refs/ranking-style-refs.json channels), the shows with the most of them first; their edits pass the relaxed gates
    (ranking_compilation.evaluate approved=True) so a download is never wasted."""
    import ranking_compilation as RC
    t0 = time.time()
    work = work or os.path.join(ROOT, 'output', 'ranking-mine')
    RC.YT_CACHE[0] = os.path.join(work, 'cache', 'yt')
    RC.OFFLINE[0] = offline
    _KEEP[0] = offline
    sd = staged_dir()
    RC.PROOF_DIR[0] = os.path.join(sd, 'proofs')
    RC.idle()
    sp = state_path(state_file)
    st = merge_state({'candidates': {}, 'sources': {}}, rj(sp, {}))
    man = manifest(sd)
    for it in manifest(live_dir())['items'] + man['items']:
        st['sources'].setdefault(it['source_id'], {'status': it.get('status', 'staged'), 'entry': it.get('entry_key')})
    jh = {}

    def judge():
        if 'j' not in jh:
            RC.wait_ram('the SigLIP / analysis models')
            jh['j'] = RC.Judge(os.path.join(work, 'cache'))
        return jh['j']
    topics = RT.load()
    smap = shows(topics)
    order = [r['show'] for r in plan_shows(topics)]
    full_order = list(order)                   # distractor shows come from the whole plan, also with --shows
    ap_ids = {e['id'] for e in style_uploads(RC) if e.get('id')}
    RC.PREFER.update(ap_ids)                   # owner-approved editors: no view / like bar, downloaded first, rank bonus

    done_ids = lambda: decided_ids(st, ap_ids)
    entry_for = lambda sk: library_entry(RC, smap, sk)
    if only:
        ol = {x.lower() for x in only}
        order = [k for k in order if k in ol or smap[k]['show']['name'].lower() in ol
                 or any(c['name'].lower() in ol for c in smap[k]['cast'])]
        # the order given wins over the plan's score (2026-11-10: the higher-scoring ride-along show ran first and ate the budget)
        given = [x.lower() for x in only]
        order.sort(key=lambda k: min([i for i, x in enumerate(given) if x in [k, smap[k]['show']['name'].lower()]
                                      + [c['name'].lower() for c in smap[k]['cast']]] or [len(given)]))
    if first:                                  # --first: shows of these entries / shows lead (in that order)
        fl = [x.lower() for x in first]

        def pos(k):
            names = [k, smap[k]['show']['name'].lower()] + [c['name'].lower() for c in smap[k]['cast']]
            return min([i for i, x in enumerate(fl) if x in names] or [len(fl)])
        order = sorted(order, key=pos)
    summary = {'mode': 'library', 'entries': [], 'staged': 0, 'downloaded': 0}
    backlog = {}
    if approved_only:
        backlog = approved_backlog(RC, {k: smap[k] for k in order}, done_ids(), entry_for)
        # round-robin (fewest approved cycles first), the biggest backlog first within a round: every show with untried
        # approved uploads gets its turn (JJK's 243 would otherwise take every cycle)
        turns_p = os.path.join(work, 'approved-turns.json')
        turns = rj(turns_p, {})
        order = sorted([k for k in order if backlog.get(k)], key=lambda k: (turns.get(k, 0), -len(backlog[k])))
        summary['mode'] = 'approved'
        summary['approved_left'] = sum(len(v) for v in backlog.values())
        summary['approved_backlog'] = {k: len(backlog[k]) for k in order}
        log(f'approved editors: {summary["approved_left"]} untried uploads in {len(order)} shows '
            f'{dict(list(summary["approved_backlog"].items())[:8])}')
        if not order:
            log('approved editors: nothing untried left (add channels to refs/ranking-style-refs.json)')
    tried = 0
    for sk in order:
        if tried >= max_shows:
            break
        if (time.time() - t0) / 60 > budget_min:
            log('time budget used up')
            break
        G = smap[sk]
        show, cast = G['show'], G['cast']
        skey = entry_key(show)
        se = entry_for(sk)
        if approved_only:
            se['no_search'] = True                 # only the approved editors' uploads
            se['extra'] = backlog.get(sk) or []
        others = [smap[o]['show'] for o in full_order if o != sk][:4]      # distractor shows for the show-level check
        done = done_ids()
        report = {'searched': 0, 'downloaded': 0, 'watermark_free': 0, 'reject': {}, 'evaluated': [], '_dl': {}}
        log(f'== library {show["name"]} ({sk}): cast {[c["name"] for c in cast]}, '
            + (f'approved editors only ({len(se["extra"])} untried uploads)' if approved_only else f'{len(se["q"])} searches'))
        try:
            pre = RC.find_source(se, None, None, work, 0, done, report, max_dl=max_dl)
        except Exception as ex:  # noqa: BLE001  (one bad show never kills the run)
            log(f'{sk}: search / download failed: {type(ex).__name__}: {ex}')
            summary['entries'].append({'entry': show['name'], 'key': skey, 'error': f'{type(ex).__name__}: {ex}'[:300]})
            continue
        if report['downloaded'] or report['_dl']:
            tried += 1
            if approved_only:
                turns[sk] = turns.get(sk, 0) + 1
                wj(turns_p, turns)
        summary['downloaded'] += report['downloaded']
        row = {'entry': show['name'], 'key': skey, 'show': sk, 'downloaded': report['downloaded'], 'clean': len(pre),
               'reject': report['reject'], 'staged': [], 'serves': {}}
        for r in report['evaluated']:
            if r.get('verdict') == 'reject':
                _rm(os.path.join(work, 'src', f"{r.get('id')}.mp4"))
                st['sources'][r['id']] = {'status': 'gate_reject', 'why': r.get('why'), 'entry': skey, 'lib': True,
                                          'at': time.strftime('%Y-%m-%d'), 'relaxed_tried': r.get('id') in ap_ids}
        for res, _ in pre:
            if (time.time() - t0) / 60 > budget_min + 20:
                break
            try:
                # 'lib' pace: calm edits are fine (owner 2026-11-01), only near-static footage out; the theme gate decides action vs
                # beauty / romance per section
                # a crossover title ('Demon Slayer x Jujutsu Kaisen') names other shows: their whole popular cast are
                # distractors, so their frames never pass as this show's (2026-11-01: a Tengen / Daki section passed as JJK)
                xo = [dict(smap[o]['show'], distract_n=12) for o in smap if o != sk
                      and RC.title_names(res.get('title'), [dict(smap[o]['show'], alias=list(smap[o]['show'].get('alias') or [])
                                                                 + [re.escape(w) for w in RC.anime_words(smap[o]['show'])])])]
                res = RC.evaluate(res, show, xo + [o for o in others if o['name'] not in {x['name'] for x in xo}], judge(),
                                  SEG, 'lib', max_pass=LIB_SECTIONS,
                                  all_infos=RC.cached_infos(), theme='any', distinct=True, cast=cast,
                                  approved=res.get('id') in ap_ids)
            except Exception as ex:  # noqa: BLE001
                log(f'{res.get("id")}: evaluate failed: {type(ex).__name__}: {ex}')
                res.update(verdict='reject', why=f'eval_error_{type(ex).__name__}', windows=[])
            if res['verdict'] != 'ok':
                _rm(res.get('path'))
                st['sources'][res['id']] = {'status': 'gate_reject', 'why': res.get('why') or 'no_window', 'entry': skey,
                                            'lib': True, 'at': time.strftime('%Y-%m-%d'), 'title': (res.get('title') or '')[:120],
                                            'relaxed_tried': res.get('id') in ap_ids,
                                            'windows': [w.get('reject') for w in (res.get('windows') or [])[:6]],
                                            'detail': [window_detail(w) for w in (res.get('windows') or [])[:6]]}
                continue
            staged, marks = [], []
            for w in sorted(res.get('passed') or [res['window']], key=lambda w: w['s']):
                # owner 2026-11-01: a title that names a character is trusted (the others in the edit back that person up);
                # otherwise the characters that own the section (attribute)
                mains = RC.title_names(res.get('title'), cast) or [c for n in (w.get('mains') or []) for c in cast if c['name'] == n]
                e = mains[0] if mains else show
                extra = {'show': sk, 'lib': True, 'themes': w.get('themes') or [], 'cast': w.get('cast') or {}, 'cast_runs': w.get('cast_runs') or {},
                         'cast_gaps': w.get('cast_gaps') or {},
                         'serves': [entry_key(c) for c in mains] + [skey]}
                # owner 2026-11-10 "we prioritise cutting but if we can't we keep the tag": the review sees what was kept
                kept = [x for x in (res.get('kept_mark'), 'name' if (w.get('name_kept') or res.get('name_kept')) else None) if x]
                if kept:
                    extra['kept_marks'] = kept
                if res.get('id') in ap_ids:
                    extra['approved_editor'] = True
                if w.get('relaxed'):                 # approved editor: the soft gates this section failed (review it)
                    extra['relaxed'] = w['relaxed']
                try:
                    # 2026-11-12: stage_item used to delete the clip and return {'window_marks'} (no 'id') even when the mark
                    # was to be kept -> KeyError 'id' killed the GitHub ranking mine (11-12 01:36 run, l3xGSMayfgI)
                    it = stage_item(res, e, entry_key(e), sd, RC, w, extra,
                                    keep_marks=os.environ.get('RANKING_KEEP_MARKS', '1') != '0')
                except Exception as ex:  # noqa: BLE001
                    log(f'{res.get("id")}: staging {w["s"]:.1f}s failed: {type(ex).__name__}: {ex}')
                    continue
                if 'id' not in it:                   # dropped for a mark (RANKING_KEEP_MARKS=0): never stage an id-less item
                    marks += (it.get('window_marks') or [])[:3]
                    continue
                if it.get('window_marks'):
                    it['kept_marks'] = list(dict.fromkeys((it.get('kept_marks') or []) + ['window_mark']))
                man['items'] = [x for x in man['items'] if x['id'] != it['id']] + [it]
                staged.append(it['id'])
                for k in extra['serves']:
                    row['serves'][k] = row['serves'].get(k, 0) + 1
            _rm(res.get('path'))
            if not staged:
                st['sources'][res['id']] = {'status': 'gate_reject', 'why': 'window_mark' if marks else 'staging', 'lib': True,
                                            'marks': marks[:3], 'entry': skey, 'at': time.strftime('%Y-%m-%d'),
                                            'relaxed_tried': res.get('id') in ap_ids}
                continue
            st['sources'][res['id']] = {'status': 'staged', 'entry': skey, 'item': staged[0], 'items': staged, 'lib': True,
                                        'at': time.strftime('%Y-%m-%d')}
            row['staged'] += staged
            summary['staged'] += len(staged)
            if os.environ.get('RANKING_STAGE_SOURCE', '1') != '0':
                try:
                    srec = stage_source(res, sd, [x for x in man['items'] if x['id'] in staged])
                    if srec:
                        man['sources'] = [x for x in man.get('sources') or [] if x['source_id'] != srec['source_id']] + [srec]
                except Exception as ex:  # noqa: BLE001  (the sections stay staged without the whole edit)
                    log(f'{res.get("id")}: staging the whole edit failed: {type(ex).__name__}: {ex}')
            save_manifest(sd, man)
            wj(sp, st)
        for res, _ in pre:
            _rm(res.get('path'))
        summary['entries'].append(row)
        wj(sp, st)
        log(f'{sk}: {row}')
    save_manifest(sd, man)
    wj(sp, st)
    summary['minutes'] = round((time.time() - t0) / 60, 1)
    return summary


_KEEP = [False]        # an --offline run re-uses the cached downloads


def _rm(p):
    """delete a full source download (never kept: owner 2026-10-26 'no large pool on local')"""
    if p and os.path.exists(p) and not os.environ.get('RANKING_KEEP_SRC') and not _KEEP[0]:
        try:
            os.remove(p)
        except OSError:
            pass


def stage_item(res, e, key, sd, RC, w=None, extra=None, keep_marks=False):
    """keep_marks (library, owner 2026-11-10 "if we can't cut it we keep the tag"): a mark found in the cut window stays in
    the staged clip (it['window_marks'], for the review) instead of dropping it."""
    w = w or res['window']
    dur = res.get('dur') or w['e'] + MARGIN
    # a named editor's whole edit ends where the tag starts: no margin after it (the stored clip never holds the tag)
    s0, e0 = max(0.0, w['s'] - MARGIN), min(float(dur), w['e'] + (0.0 if w.get('whole_edit') else MARGIN))
    # owner 2026-12-03: the stored file never holds the editor's end credit / tag card, not even in the margin
    ec = res.get('end_card') or {}
    if ec.get('start') is not None:
        e0 = max(w['e'], min(e0, float(ec['start'])))
    iid = f'r_{res["id"]}_{int(w["s"] * 1000)}'
    clip = os.path.join(sd, 'clips', iid + '.mp4')
    RC.cut_clip(res['path'], s0, e0, clip)
    marks = RC.window_marks(clip, res, w['s'] - s0, w['e'] - s0)
    if marks and not keep_marks:
        os.remove(clip)
        log(f'{res["id"]}: watermark in the window {marks[:2]}')
        return {'window_marks': marks}
    if marks:
        log(f'{res["id"]}: watermark in the window {marks[:2]}: kept (no clean cut)')
    rt = res.get('rights') or {}
    info = res.get('_info') or {}
    proof = rj(os.path.join(RC.PROOF_DIR[0] or '', f'{res["id"]}.json'), {}) if RC.PROOF_DIR[0] else {}
    it = {'id': iid, 'entry_key': key, 'entry_name': e['name'], 'kind': e.get('kind', 'character'), 'anime': e.get('anime'),
          'chars': e.get('chars'), 'file': f'clips/{iid}.mp4', 'start': round(s0, 3), 'end': round(e0, 3),
          'clip_in': round(w['s'] - s0, 3), 'clip_out': round(w['e'] - s0, 3), 'win_len': round(w['e'] - w['s'], 2),
          'source_id': res['id'], 'source_title': res.get('title'), 'source_channel': res.get('channel'),
          'editor_handle': res.get('handle'), 'upload_date': info.get('upload_date'), 'age_days': rt.get('age_days'),
          'channel_idle_days': rt.get('channel_idle_days'), 'views': res.get('views'), 'source_dur': res.get('dur'),
          'char_conf': w.get('conf', res.get('conf')), 'char_method': (w.get('match') or res.get('match') or {}).get('method'),
          'char_votes': (w.get('match') or res.get('match') or {}).get('votes'),
          'char_others': (w.get('match') or res.get('match') or {}).get('others'),
          'eventful': w.get('eventful'), 'song': w.get('song'), 'song_name': w.get('song_name'), 'quality': w.get('quality'),
          'theme': w.get('theme'), 'ref_score': w.get('ref_score'), 'ref_groups': w.get('ref_groups'),
          'manga': bool(w.get('manga')), 'manga_share': w.get('manga_share'), 'title_trusted': bool(w.get('title_trusted')),
          # owner 2026-10-25 late: the free-to-use bonus is dropped; old (>= 1 y) + idle editors, the reference-profile
          # closeness, and anime footage over manga panels
          'rank_score': round((w.get('quality') or 0) + 1.0 * bool((rt.get('age_days') or 0) >= 365)
                              + 0.5 * bool((rt.get('channel_idle_days') or 0) >= 182)
                              + 0.5 * (w.get('ref_score') or 0) - 3.0 * bool(w.get('manga')), 2),
          'safety': 'pass', 'watermark': 'none', 'editor_tags': [t for t in (res.get('editor_tags') or [])][:12],
          'rights': rt, 'proof': {'reason': proof.get('reason'), 'type': proof.get('type'),
                                  'evidence': proof.get('evidence'), 'snapshot_file': f'proofs/{res["id"]}.json'},
          'status': 'staged', 'added': time.strftime('%Y-%m-%d')}
    if marks:
        it['window_marks'] = marks
    if w.get('whole_edit'):
        # owner 2026-11-17: the whole edit; assemble starts the entry at the best hint (clip time) and picks the length
        it['whole_edit'] = True
        it['hints'] = [{'in': round(h['s'] - s0, 2), 'out': round(h['e'] - s0, 2), 'q': h['q']} for h in w.get('hints') or []]
        it['tag'] = {k: (res.get('tag') or {}).get(k) for k in ('start', 'how', 'card', 'black', 'lead_in')}
    lab = (f'{e["name"]} | {it["editor_handle"]} | {res["id"]} {w["s"]:.1f}-{w["e"]:.1f}s'
           + (f' WHOLE (tag {it["tag"]["how"]} @ {it["tag"]["start"]})' if w.get('whole_edit') else '')
           + f' | char {it["char_conf"]} ({it["char_method"]}) | ev {it["eventful"]} song {it["song"]} | {it["age_days"]} d old')
    if extra:                                  # library: what the section serves + its themes, on the sheet too
        it.update(extra)
        lab += f' | serves {",".join(x.split("__")[0] for x in extra.get("serves") or [])} | {"/".join(extra.get("themes") or [])}'
        if extra.get('relaxed'):               # approved editor, kept although these soft gates failed (owner 2026-11-15)
            lab += f' | RELAXED {",".join(extra["relaxed"])}'
    it['sheet'] = os.path.relpath(sheet(clip, os.path.join(sd, 'sheets', iid + '.jpg'), lab) or '', sd).replace('\\', '/')
    return it


# ------------------------------------------------------------------ whole-edit review (owner 2026-11-07)
# "GitHub downloads, then you view the whole video and do the clipping / sectioning / tagging": every edit that gives a
# section is staged WHOLE (sources/<id>.mp4) with timeline sheets (a frame every TL_STEP s, its time, the proposed sections
# outlined). Review: recut (move a section's start / end, snapped to a scene cut; set serves / themes) and add-section
# (another stretch of the same edit). The full edits leave the PC once every section of theirs is decided.
TL_STEP = 0.5
TL_COLS, TL_ROWS = 10, 12
SRC_MAX_MB = 150             # a bigger download is re-encoded (CRF 19, <= 1080p) before it is staged


def _rel(p, base):
    return os.path.relpath(p, base).replace(os.sep, '/')


def stage_source(res, sd, items):
    """copy the whole edit into staging + its timeline sheets -> the source record (or None)"""
    src = res.get('path')
    if not src or not os.path.exists(src):
        return None
    sid = res['id']
    rel = f'sources/{sid}.mp4'
    dst = os.path.join(sd, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.getsize(src) > SRC_MAX_MB * 1048576:
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', src, '-vf', "scale='min(1920,iw)':-2", '-c:v', 'libx264', '-crf', '19',
                        '-preset', 'medium', '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart', dst], check=True)
    else:
        shutil.copy2(src, dst)
    props = [(float(it['start']) + float(it['clip_in']), float(it['start']) + float(it['clip_out']), it['id']) for it in items]
    lab = f"{sid} | {res.get('handle')} | {(res.get('title') or '')[:70]}"
    sheets = timeline_sheets(dst, os.path.join(sd, 'timelines', sid), props, lab)
    return {'source_id': sid, 'file': rel, 'timelines': [_rel(x, sd) for x in sheets],
            'dur': res.get('dur'), 'title': res.get('title'), 'handle': res.get('handle'), 'items': [it['id'] for it in items],
            'show': (items[0].get('show') if items else None), 'status': 'staged'}


def timeline_sheets(video, out_prefix, props=(), label=''):
    """frames every TL_STEP s of the whole edit, TL_COLS x TL_ROWS per sheet; each tile shows its time; a tile inside a
    proposed section gets a coloured frame + the section's number (S1 = the first proposal)"""
    import cv2
    import numpy as np
    cap = cv2.VideoCapture(video)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    dur = (cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0) / fps
    cols = [(0, 200, 255), (80, 255, 80), (255, 120, 60), (255, 80, 255), (60, 255, 255), (200, 200, 200)]
    tiles, t = [], 0.0
    while t < dur - 0.05:
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, f = cap.read()
        if ok:
            f = cv2.resize(f, (240, 135))
            for k, (a, b, _) in enumerate(props):
                if a <= t < b:
                    cv2.rectangle(f, (0, 0), (239, 134), cols[k % len(cols)], 4)
                    cv2.putText(f, f'S{k + 1}', (196, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, cols[k % len(cols)], 2)
            cv2.putText(f, f'{t:.1f}', (6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 4)
            cv2.putText(f, f'{t:.1f}', (6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
            tiles.append(f)
        t += TL_STEP
    cap.release()
    out, per = [], TL_COLS * TL_ROWS
    os.makedirs(os.path.dirname(out_prefix), exist_ok=True)
    for n, i in enumerate(range(0, len(tiles), per)):
        part = tiles[i:i + per]
        while len(part) % TL_COLS:
            part.append(np.zeros((135, 240, 3), np.uint8))
        grid = np.vstack([np.hstack(part[r:r + TL_COLS]) for r in range(0, len(part), TL_COLS)])
        bar = np.zeros((40, grid.shape[1], 3), np.uint8)
        txt = f'{label[:120]} | sheet {n + 1} | ' + ' '.join(f'S{k + 1} {a:.1f}-{b:.1f}' for k, (a, b, _) in enumerate(props))
        cv2.putText(bar, txt[:200], (8, 27), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
        p_ = f'{out_prefix}_{n:02d}.jpg'
        cv2.imwrite(p_, np.vstack([bar, grid]), [cv2.IMWRITE_JPEG_QUALITY, 78])
        out.append(p_)
    return out


_SCD_RE = re.compile(r'lavfi[.]scd[.]time: ([0-9.]+)')


def _snap(video, t, win=0.4):
    """the scene cut nearest t within +-win s (ffmpeg scdet), else t"""
    a = max(0.0, t - win)
    r = subprocess.run(['ffmpeg', '-hide_banner', '-ss', f'{a:.3f}', '-t', f'{2 * win:.3f}', '-i', video, '-vf', 'scdet=threshold=8',
                        '-f', 'null', '-'], capture_output=True, text=True)
    cuts = [a + float(x) for x in _SCD_RE.findall(r.stderr)]
    return round(min(cuts, key=lambda c: abs(c - t)), 3) if cuts else round(t, 3)


def _src_record(man, sid):
    return next((x for x in man.get('sources') or [] if x['source_id'] == sid), None)


def _apply_window(it, sd, src, s, e, label_extra=''):
    import ranking_compilation as RC
    dur = float(it.get('source_dur') or 0) or None
    s0, e0 = max(0.0, s - MARGIN), (min(dur, e + MARGIN) if dur else e + MARGIN)
    clip = os.path.join(sd, it['file'])
    RC.cut_clip(os.path.join(sd, src['file']), s0, e0, clip)
    it.update(start=round(s0, 3), end=round(e0, 3), clip_in=round(s - s0, 3), clip_out=round(e - s0, 3), win_len=round(e - s, 2),
              recut=time.strftime('%Y-%m-%d'))
    lab = (f"{it['entry_name']} | {it.get('editor_handle')} | {it['source_id']} {s:.1f}-{e:.1f}s | RECUT | serves "
           f"{','.join(x.split('__')[0] for x in it.get('serves') or [])} | {'/'.join(it.get('themes') or [])}{label_extra}")
    it['sheet'] = _rel(sheet(clip, os.path.join(sd, 'sheets', it['id'] + '.jpg'), lab) or '', sd)


def _trim_whole(it, sd, s, e):
    """Review: a whole edit (no separate source staged: the clip IS the edit) trimmed to [s, e] source seconds inside it,
    e.g. a 'THANKS FOR WATCHING' end card or a 'THANKS FOR 20K' intro the tag check missed (2026-11-17). Up to MARGIN of the
    edit stays before s, nothing after e (past it is the editor's card); the hints follow the new clip start."""
    import ranking_compilation as RC
    st, en = float(it.get('start') or 0.0), float(it.get('end') or 0.0)
    if not (st - 0.05 <= s < e <= en + 0.05):
        raise SystemExit(f'{it["id"]}: {s}-{e} is outside the stored whole edit {st}-{en}')
    pre = min(MARGIN, s - st)
    a, b = max(0.0, s - st - pre), e - st
    clip = os.path.join(sd, it['file'])
    tmp = clip[:-4] + '.pretrim.mp4'
    os.replace(clip, tmp)
    try:
        RC.cut_clip(tmp, a, b, clip)
    except Exception:
        os.replace(tmp, clip)
        raise
    os.remove(tmp)
    cin, cout = s - st - a, e - st - a
    hs = []
    for h in it.get('hints') or []:
        h0, h1 = max(float(h['in']) - a, cin), min(float(h['out']) - a, cout)
        if h1 - h0 >= 6.0:
            hs.append(dict(h, **{'in': round(h0, 2), 'out': round(h1, 2)}))
    it.update(start=round(st + a, 3), end=round(st + b, 3), clip_in=round(cin, 3), clip_out=round(cout, 3),
              win_len=round(e - s, 2), hints=hs, recut=time.strftime('%Y-%m-%d'))
    it['tag'] = dict(it.get('tag') or {}, start=round(e, 2), how=f'review ({(it.get("tag") or {}).get("how")})')
    lab = (f"{it['entry_name']} | {it.get('editor_handle')} | {it['source_id']} {s:.1f}-{e:.1f}s WHOLE | RECUT | serves "
           f"{','.join(x.split('__')[0] for x in it.get('serves') or [])} | {'/'.join(it.get('themes') or [])}")
    it['sheet'] = _rel(sheet(clip, os.path.join(sd, 'sheets', it['id'] + '.jpg'), lab) or '', sd)


def _set_tags(it, serves=None, themes=None, entry=None, show=None):
    if entry:
        e, _ = all_entries().get(entry) or (None, None)
        if not e:
            raise SystemExit(f'unknown entry key {entry}')
        it.update(entry_key=entry, entry_name=e['name'], kind=e.get('kind', 'character'), chars=e.get('chars'))
        if e.get('anime'):
            it['anime'] = e['anime']
    if show:                                   # the library show (wrong-show fix): the old show's cast shares are dropped
        it.update(show=show, cast={}, cast_runs={}, cast_gaps={})
    if serves is not None:
        it['serves'] = list(serves)
        it['serves_by'] = 'review'
    if themes is not None:
        it['themes'] = list(themes)
        it['theme'] = themes[0] if themes else it.get('theme')


def recut(iid, s=None, e=None, serves=None, themes=None, snap=True, entry=None, show=None):
    """Review: move a staged section to [s, e] of its source (source seconds, snapped to scene cuts), optionally set what it
    serves (entry keys) / its themes / the entry it is filed under / its library show. A named editor's whole edit (no
    source staged) is trimmed inside its own clip (never snapped: the times are read off the frames)."""
    sd = staged_dir()
    man = manifest(sd)
    it = next(x for x in man['items'] if x['id'] == iid)
    src = _src_record(man, it['source_id'])
    if s is not None and e is not None:
        if (not src or not os.path.exists(os.path.join(sd, src['file']))) and it.get('whole_edit'):
            _trim_whole(it, sd, float(s), float(e))
        elif not src or not os.path.exists(os.path.join(sd, src['file'])):
            raise SystemExit(f'{iid}: the whole edit is not staged (older batch): only serves / themes can change')
        else:
            vid = os.path.join(sd, src['file'])
            if snap:
                s, e = _snap(vid, s), _snap(vid, e)
            _apply_window(it, sd, src, float(s), float(e))
    _set_tags(it, serves, themes, entry, show)
    save_manifest(sd, man)
    return {k: it.get(k) for k in ('id', 'start', 'clip_in', 'clip_out', 'win_len', 'serves', 'themes', 'entry_key', 'show',
                                   'anime', 'hints', 'sheet')}


def add_section(sid, s, e, like, serves=None, themes=None, snap=True, entry=None):
    """Review: a new section [s, e] of a staged whole edit; metadata cloned from `like` (a section of the same edit)."""
    sd = staged_dir()
    man = manifest(sd)
    src = _src_record(man, sid)
    if not src:
        raise SystemExit(f'{sid}: no staged whole edit')
    base = next(x for x in man['items'] if x['id'] == like)
    vid = os.path.join(sd, src['file'])
    if snap:
        s, e = _snap(vid, s), _snap(vid, e)
    iid = f'r_{sid}_{int(float(s) * 1000)}'
    it = {k: v for k, v in base.items() if k not in ('published_in', 'sheet', 'recut')}
    it.update(id=iid, file=f'clips/{iid}.mp4', status='staged', added=time.strftime('%Y-%m-%d'), added_by='review')
    _apply_window(it, sd, src, float(s), float(e), ' | NEW')
    _set_tags(it, serves, themes, entry)
    man['items'] = [x for x in man['items'] if x['id'] != iid] + [it]
    src['items'] = list(dict.fromkeys((src.get('items') or []) + [iid]))
    save_manifest(sd, man)
    return {k: it.get(k) for k in ('id', 'start', 'clip_in', 'clip_out', 'win_len', 'serves', 'themes', 'entry_key', 'sheet')}


def clean_sources():
    """delete the staged whole edits whose sections are all decided (reviewed / rejected): no large files kept on the PC"""
    sd = staged_dir()
    man = manifest(sd)
    st = {x['id']: x.get('status') for x in man['items']}
    n = 0
    for src in man.get('sources') or []:
        if src.get('status') == 'done':
            continue
        if all(st.get(i) in ('reviewed', 'rejected') for i in src.get('items') or []):
            for rel in [src['file']] + list(src.get('timelines') or []):
                p_ = os.path.join(sd, rel)
                if os.path.exists(p_):
                    os.remove(p_)
            src['status'] = 'done'
            n += 1
    save_manifest(sd, man)
    return n


# ------------------------------------------------------------------ staging transport (CI / PC miner <-> owner PC)

def publish(dest, label='ci', merge_remote=False, release='edit-pools-staging'):
    """The staged items not yet published -> one tar (clips, sheets, proofs, a clips.json of just those items) + the
    state, in `dest`. Marks them published (published_in) in the local staged manifest. merge_remote: the release's
    CURRENT state is downloaded and merged in first (CI and the PC miner both write it: neither clobbers the other)."""
    sd = staged_dir()
    if merge_remote:
        tmp = os.path.join(dest, '.remote')
        os.makedirs(tmp, exist_ok=True)
        r = gh('release', 'download', release, '--pattern', 'ranking-state.json', '--dir', tmp, '--clobber', check=False)
        if r.returncode == 0:
            wj(state_path(), merge_state(rj(os.path.join(tmp, 'ranking-state.json'), {}), rj(state_path(), {})))
        shutil.rmtree(tmp, ignore_errors=True)
    man = manifest(sd)
    new = [it for it in man['items'] if it.get('status') == 'staged' and not it.get('published_in')]
    os.makedirs(dest, exist_ok=True)
    out = {'tar': None, 'tars': [], 'items': len(new)}
    if new:
        # owner 2026-11-07 whole-edit review: each edit's whole file + timelines travel with its sections; batches are split
        # by source so one tar stays under the release's per-file limit (PUB_MAX_MB)
        srcs = {x['source_id']: x for x in man.get('sources') or []}
        groups = {}
        for it in new:
            groups.setdefault(it['source_id'], []).append(it)

        def files_of(sid, its):
            fs = [rel for it in its for rel in (it['file'], it.get('sheet'), (it.get('proof') or {}).get('snapshot_file'))]
            if sid in srcs:
                fs += [srcs[sid]['file']] + list(srcs[sid].get('timelines') or [])
            return [rel for rel in dict.fromkeys(fs) if rel and os.path.exists(os.path.join(sd, rel))]
        batches, cur, size = [], [], 0
        for sid, its in groups.items():
            sz = sum(os.path.getsize(os.path.join(sd, r)) for r in files_of(sid, its))
            if cur and size + sz > PUB_MAX_MB * 1048576:
                batches.append(cur)
                cur, size = [], 0
            cur.append(sid)
            size += sz
        if cur:
            batches.append(cur)
        stamp = time.strftime("%Y%m%d-%H%M", time.gmtime())
        for bi, sids in enumerate(batches):
            its = [it for sid in sids for it in groups[sid]]
            name = f'ranking-cand-{stamp}-{label}{"" if len(batches) == 1 else chr(97 + bi)}-n{len(its)}.tar'
            tp = os.path.join(dest, name)
            with tarfile.open(tp, 'w') as t:
                for sid in sids:
                    for rel in files_of(sid, groups[sid]):
                        t.add(os.path.join(sd, rel), arcname=rel)
                tmp = os.path.join(dest, 'clips.batch.json')
                wj(tmp, {'version': 3, 'items': its, 'sources': [srcs[sid] for sid in sids if sid in srcs], 'batch': name})
                t.add(tmp, arcname='clips.json')
                os.remove(tmp)
            for it in its:
                it['published_in'] = name
            out['tars'].append(tp)
        save_manifest(sd, man)
        out['tar'] = out['tars'][0]
    if os.path.exists(state_path()):
        shutil.copy2(state_path(), os.path.join(dest, 'ranking-state.json'))
    return out


def gh(*a, check=True):
    env = dict(os.environ)
    return subprocess.run(['gh', *a], capture_output=True, text=True, check=check, env=env, cwd=ROOT)


def pull_staged(release='edit-pools-staging'):
    """PC: download the ranking-cand tars not pulled yet, merge their items into the local staging manifest, and merge the
    release's state into the local one."""
    sd = staged_dir()
    os.makedirs(sd, exist_ok=True)
    man = manifest(sd)
    have = {it.get('published_in') for it in man['items']}
    lst = json.loads(gh('release', 'view', release, '--json', 'assets').stdout)['assets']
    n = 0
    for a in lst:
        nm = a['name']
        if nm == 'ranking-state.json':
            tmp = os.path.join(sd, '.dl')
            os.makedirs(tmp, exist_ok=True)
            gh('release', 'download', release, '--pattern', nm, '--dir', tmp, '--clobber')
            wj(state_path(), merge_state(rj(state_path(), {}), rj(os.path.join(tmp, nm), {})))
            shutil.rmtree(tmp, ignore_errors=True)
        if not nm.startswith('ranking-cand-') or nm in have:
            continue
        tmp = os.path.join(sd, '.dl')
        os.makedirs(tmp, exist_ok=True)
        gh('release', 'download', release, '--pattern', nm, '--dir', tmp, '--clobber')
        with tarfile.open(os.path.join(tmp, nm)) as t:
            mem = [m for m in t.getmembers() if m.isfile() and '..' not in m.name and not m.name.startswith('/')]
            batch = json.load(t.extractfile('clips.json'))
            t.extractall(sd, members=[m for m in mem if m.name != 'clips.json'])
        ids = {x['id'] for x in man['items']}
        for it in batch['items']:
            it['published_in'] = nm
            if it['id'] not in ids:
                man['items'].append(it)
                n += 1
        have_src = {x['source_id'] for x in man.get('sources') or []}
        man['sources'] = (man.get('sources') or []) + [x for x in batch.get('sources') or [] if x['source_id'] not in have_src]
        shutil.rmtree(tmp, ignore_errors=True)
    save_manifest(sd, man)
    return n


def _clip_dur(path):
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', path],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


TAG_CUTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'refs', 'ranking-tag-cuts.json')


def card_bounds(it, clip, dur=None, known=True):
    """Where the clean edit of a stored clip lies -> RC.end_card() dict ('start' = first frame of the end credit / tag /
    logo card, 'lead_in' = end of a name card before the edit): the generic detector (OCR'd credit text, logos / flat
    cards on black, the still frames of the card) plus a named editor's own card templates (Purgify's spade TV outro,
    Xyuno's / xParagon's avatar cards carry no readable text). Used at import (tail_guard) and at render (assemble)."""
    import ranking_compilation as RC
    dur = dur if dur is not None else _clip_dur(clip)
    keys = RC._handle_keys({'channel': it.get('source_channel'), 'handle': it.get('editor_handle')})
    ec = RC.end_card(clip, dur, keys)
    h = (it.get('editor_handle') or '').lower()
    tr = (rj(RC.STYLE_REFS, {}) or {}).get('trusted') or {}
    cid = next((c for c, v in tr.items() if c == it.get('source_channel') or (v.get('handle') or '').lower() == h), None)
    if cid and (tr[cid].get('tag') or {}).get('kind') == 'card':
        tg = RC.trusted_tag(clip, dur, cid)
        if tg.get('card') is not None and tg['start'] < ec['start'] - 0.05:
            ec = dict(ec, start=tg['start'], how=f"template {tg.get('how')}", text=ec.get('text'))
    if cid:
        li = RC.intro_tag(clip, dur, cid)            # his intro card (template), when he has one
        if li > ec['lead_in'] + 0.05:
            ec = dict(ec, lead_in=li, intro=f"template {ec.get('intro') or ''}".strip())
    # cuts confirmed by eye (the 12-03 audit, refs/ranking-tag-cuts.json): used as they are while the stored file is the
    # one they were measured on (same duration; a re-trimmed upload makes them stale)
    k = (rj(TAG_CUTS, {}).get('clips') or {}).get(it.get('id')) if known else None
    if k and abs(float(k.get('dur') or 0) - dur) < 0.15:
        if k.get('end') is not None and float(k['end']) < ec['start'] - 0.05:
            ec = dict(ec, start=float(k['end']), how=f"known ({k.get('what') or ''})")
        if k.get('intro') and float(k['intro']) > ec['lead_in']:
            ec = dict(ec, lead_in=float(k['intro']))
    return ec


TAIL_MIN_S = 6.0             # a section shorter than this after the end-card cut is refused


SILENT_MAX = 0.25                 # a section may be silent for at most this share of its window


def silent_spans(clip, s=0.0, e=None):
    """(silent spans in clip seconds, window length) of clip[s..e]: < -45 dB for 0.5 s or more; no audio stream = all. Owner 2026-12-12
    (cP7y6radzg8: 19 s without sound): YouTube mutes some editors' uploads, the download is then a silent clip."""
    r = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'a', '-show_entries', 'stream=index', '-of', 'csv=p=0', clip],
                       capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f'ffprobe: {r.stderr[-120:]}')
    s = float(s)
    dur = (float(e) if e is not None else _clip_dur(clip)) - s
    if dur <= 0:
        raise RuntimeError('empty window')
    if not r.stdout.strip():
        return [(s, s + dur)], dur
    r = subprocess.run(['ffmpeg', '-hide_banner', '-nostats', '-ss', f'{s:.3f}', '-t', f'{dur:.3f}', '-i', clip, '-vn',
                        '-af', 'silencedetect=n=-45dB:d=0.5', '-f', 'null', '-'],
                       capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=180)
    if r.returncode != 0:
        raise RuntimeError(f'ffmpeg: {r.stderr[-120:]}')
    out, start = [], None
    for k, v in re.findall(r'silence_(start|end): (-?[\d.]+)', r.stderr):
        if k == 'start':
            start = max(0.0, float(v))
        elif start is not None:
            out.append((s + start, s + min(dur, float(v))))
            start = None
    if start is not None:
        out.append((s + start, s + dur))
    return out, dur


def silent_share(clip, s=0.0, e=None):
    sp, dur = silent_spans(clip, s, e)
    return min(1.0, sum(b - a for a, b in sp) / dur)


def audible_window(clip, s, e):
    """The part of clip[s..e] to use (owner 2026-12-12: a silent part is skipped, the part with sound is used): the window
    itself when it has sound, else its longest stretch between silences of 1.5 s or more; None = too little sound left."""
    s, e = float(s), float(e)
    sp, dur = silent_spans(clip, s, e)
    fine = sum(b - a for a, b in sp) / dur <= SILENT_MAX
    if fine and not any(b - a >= 1.5 and (a <= s + 0.3 or b >= e - 0.3) for a, b in sp):
        return s, e
    best, t = (s, s), s
    for a, b in [x for x in sp if x[1] - x[0] >= 1.5] + [(e, e)]:
        if a - t > best[1] - best[0]:
            best = (t, a)
        t = b
    w = (round(best[0], 2), round(best[1], 2))
    if w[1] - w[0] < LIST_SEC_MIN_S or silent_share(clip, *w) > SILENT_MAX:
        return (s, e) if fine else None
    return w


def section_lengths(caps, total):
    """The video's length shared evenly over its sections; what a short clip cannot fill goes to the longer ones."""
    caps = [min(float(c), LIST_SEC_MAX_S) for c in caps]
    out, left, todo = [0.0] * len(caps), float(total), list(range(len(caps)))
    while todo:
        share = left / len(todo)
        full = [i for i in todo if caps[i] <= share]
        if not full:
            for i in todo:
                out[i] = share
            break
        for i in full:
            out[i] = caps[i]
            left -= caps[i]
            todo.remove(i)
    return out


def loose_lengths(caps, total, rng):
    """section_lengths() varied by ~10 % each (owner 2026-12-12: "doesn't have to be even, but relatively close")"""
    caps = [min(float(c), LIST_SEC_MAX_S) for c in caps]
    out = [min(c, x * rng.uniform(0.9, 1.1)) for c, x in zip(caps, section_lengths(caps, total))]
    k = min(1.0, total / sum(out))
    return [x * k for x in out]


def past_windows(it, led):
    """the parts of this clip earlier videos showed (clip seconds); a use from before 2026-12-12 has no record: its best hint"""
    u = (led.get('items') or {}).get(f'ranking/clip/{it["id"]}')
    if not u:
        return []
    if u.get('windows'):
        return [tuple(w) for w in u['windows']]
    h = max(it.get('hints') or [], key=lambda h: h.get('q') or 0, default=None)
    s = float(h['in'] if h else it['clip_in'])
    return [(s, s + 19.0)]


BLANK_LUMA, BLANK_STD, BLANK_FPS = 24.0, 8.0, 10


def blank_spans(clip):
    """[(start, end)] in clip seconds where the picture is empty (black / white / one flat colour, at most a few words on it).
    2026-12-24: our romance list was black for 2.2 s right after its first frame (the editor's intro) and lost a third of its
    viewers there; the lists that did best had < 0.3 s of it."""
    import numpy as np
    r = subprocess.run(['ffmpeg', '-v', 'error', '-i', clip, '-an', '-vf', f'fps={BLANK_FPS},scale=64:36,format=gray', '-f', 'rawvideo', '-'],
                       capture_output=True, timeout=120)
    a = np.frombuffer(r.stdout, np.uint8)
    a = a[:len(a) // 2304 * 2304].reshape(-1, 2304).astype(np.float32)
    bad = (a.mean(1) < BLANK_LUMA) | (a.std(1) < BLANK_STD)
    out, i = [], 0
    while i < len(bad):
        if not bad[i]:
            i += 1
            continue
        j = i
        while j < len(bad) and bad[j]:
            j += 1
        out.append((i / BLANK_FPS, j / BLANK_FPS))
        i = j
    return out


def blank_share(spans, s, e):
    return sum(max(0.0, min(e, b) - max(s, a)) for a, b in spans) / max(0.1, e - s)


def lit_start(spans, s, limit):
    """the first moment from s on where a picture is on screen and stays for 1.2 s (never later than limit)"""
    t = float(s)
    for a, b in spans:
        if b <= t + 0.02:
            continue
        if a > t + 1.2:
            break
        if b - a >= 0.25 or a <= t + 0.15:                # a flash inside the edit is fine, an empty opening is not
            t = b + 0.05
    return t if t <= limit else float(s)


def around_blanks(spans, s, want, ci, co, face=None, reach=6.0):
    """-> (start, seconds): the section near s with the fewest empty pictures (each second moved or cut costs 0.15 s of black)"""
    best = None
    for k in range(int(-reach * 4), int(reach * 4) + 1):
        t = s + 0.25 * k
        for n in {want, max(LIST_SEC_MIN_S, want * 0.85), max(LIST_SEC_MIN_S, want * 0.7)}:
            if t < ci - 0.01 or t + n > co + 0.01 or n > want + 0.01:
                continue
            c = n * blank_share(spans, t, t + n) + 0.15 * abs(t - s) + 0.15 * (want - n) - (face(t) if face else 0.0)
            if best is None or c < best[0] - 1e-6:
                best = (c, t, n)
    return (best[1], best[2]) if best else (s, want)


def longest_blank(spans, s, e):
    return max([min(e, b) - max(s, a) for a, b in spans if b > s and a < e] + [0.0])


def face_opening(clip, ci, co):
    """-> f(t): 0..1, how much a face fills the picture in the 1.5 s from t on (the first half second counts double). The video's
    first section opens on a face (2026-12-24: a test list opened on 3 s of hair and a skirt); None = no detector here."""
    import cv2
    import numpy as np
    import reframe as RFR
    det = RFR._face_det()
    if det is None:
        return None
    w, h, step = 480, 270, 0.25
    r = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{ci:.3f}', '-t', f'{co - ci:.3f}', '-i', clip, '-an', '-vf', f'fps={1 / step:g},scale={w}:{h}', '-pix_fmt', 'bgr24',
                        '-f', 'rawvideo', '-'], capture_output=True, timeout=180)
    a = np.frombuffer(r.stdout, np.uint8)
    a = a[:len(a) // (w * h * 3) * (w * h * 3)].reshape(-1, h, w, 3)
    v = []
    for fr in a:
        fs = [f for f in det(np.ascontiguousarray(fr), conf=0.4)]
        v.append(min(1.0, max([f[2] * f[3] for f in fs] + [0.0]) / 0.07))

    def f(t):
        i = max(0, int(round((t - ci) / step)))
        x = v[i:i + 6]
        return float(np.average(x, weights=[2, 2, 1, 1, 1, 1][:len(x)])) if x else 0.0
    return f


def section_window(it, want, led, rng, spans=(), face=None):
    """Where this video's section starts (owner 2026-12-12 "don't always use the same section of the clip, we can start at
    different times"): the start that overlaps the parts already shown least, then the best phrase-aligned hint."""
    ci, co = float(it['clip_in']), float(it['clip_out'])
    last = co - want                                   # the latest start that still fits
    if last - ci <= 0.5:
        return ci, co
    past = past_windows(it, led)
    qmax = max([float(h.get('q') or 0) for h in it.get('hints') or []] + [0.01])
    cands = {round(ci, 2): 0.0, round(last, 2): 0.0}
    grid = 0.5 if face else 2.0
    for k in range(int((last - ci) // grid) + 1):
        cands.setdefault(round(ci + grid * k, 2), 0.0)
    for h in it.get('hints') or []:
        s = round(min(max(ci, float(h['in'])), last), 2)
        cands[s] = max(cands.get(s, 0.0), 0.3 * max(0.0, float(h.get('q') or 0)) / qmax)

    def score(s):
        ov = max([max(0.0, min(s + want, b) - max(s, a)) / want for a, b in past] + [0.0])
        same = 0.5 if any(abs(s - a) < 3.0 for a, _ in past) else 0.0
        # an empty picture right at the start costs the viewer, inside the part it still costs a little
        return cands[s] - ov - same - 1.5 * blank_share(spans, s, s + 1.5) - blank_share(spans, s, s + want) \
            - 0.5 * max(0.0, longest_blank(spans, s, s + want) - 0.6) + (1.3 * face(s) if face else 0.0) + rng.uniform(0, 0.1)
    s = max(sorted(cands), key=score)
    return s, s + want


def audible_plan(T, items, led, seed, ld):
    """plan_list() without silent sections: a planned clip keeps only its part with sound; one without enough sound leaves
    the list. The list is planned again after either."""
    items, ok, dropped = list(items), set(), []
    while True:
        pl = plan_list(T, items, led, seed)
        bad, cut = set(), {}
        for row in (pl or {}).get('rows') or []:
            it = row['item']
            clip = os.path.join(ld, it['file'])
            if it['id'] in ok or not os.path.exists(clip):
                continue
            try:
                w = audible_window(clip, it['clip_in'], it['clip_out'])
            except Exception as ex:  # noqa: BLE001  (a failed check never stops the video)
                log(f"{it['id']}: sound check failed: {type(ex).__name__}: {ex}")
                w = (it['clip_in'], it['clip_out'])
            if w is None:
                log(f"{it['id']}: too little sound in the section: not used")
                bad.add(it['id'])
                continue
            ok.add(it['id'])
            if (w[0], w[1]) != (float(it['clip_in']), float(it['clip_out'])):
                log(f"{it['id']}: silent part skipped: {it['clip_in']}-{it['clip_out']} -> {w[0]}-{w[1]}")
                cut[it['id']] = w
        if not bad and not cut:
            return pl, dropped
        dropped += sorted(bad)
        items = [dict(x, clip_in=cut[x['id']][0], clip_out=cut[x['id']][1]) if x['id'] in cut else x
                 for x in items if x['id'] not in bad]


def tail_guard(it, clip, fix=True):
    """Owner 2026-12-03: no ranking clip ever holds the editor's end credit / tag card (nor a name card before the edit).
    RC.end_card() on the stored clip; fix=True trims the FILE to the clean part (no margin past a card) and moves
    start / end / clip_in / clip_out / hints with it (it['tag_cut'] records it). -> (ok, note): ok False = refuse the clip
    (still a card in the window after the trim, or less than TAIL_MIN_S left); note = what was found / done."""
    import ranking_compilation as RC
    dur = _clip_dur(clip)
    if dur <= 0:
        return False, 'unreadable clip'
    w0 = (float(it.get('clip_in') or 0.0), float(it.get('clip_out') or dur))
    w = audible_window(clip, *w0)
    if w is None:
        return False, 'too little sound in the section (muted on YouTube?)'
    if w != w0 and fix:
        log(f"{it.get('id')}: silent part skipped: {w0[0]}-{w0[1]} -> {w[0]}-{w[1]}")
        it.update(clip_in=w[0], clip_out=w[1], win_len=round(w[1] - w[0], 2))
    keys = RC._handle_keys({'channel': it.get('source_channel'), 'handle': it.get('editor_handle')})
    ec = card_bounds(it, clip, dur)
    ci, co = float(it.get('clip_in') or 0.0), float(it.get('clip_out') or dur)
    a = ec['lead_in'] if ec['lead_in'] > 0.05 else 0.0
    b = ec['start'] if ec['start'] < dur - 0.05 else dur
    if a == 0.0 and b == dur:
        return True, None
    what = f"end {ec.get('how')} '{ec.get('text') or ''}' @ {b:.2f}/{dur:.2f}" + (f", intro '{ec.get('intro') or 'black'}' to {a:.2f}" if a else '')
    nci, nco = max(ci, a), min(co, b)
    if nco - nci < TAIL_MIN_S:
        return False, f'{what}: only {nco - nci:.1f} s left'
    if not fix:
        return not (b < co - 0.15 or a > ci + 0.15), what
    tmp = clip[:-4] + '.pretrim.mp4'
    os.replace(clip, tmp)
    try:
        RC.cut_clip(tmp, a, b, clip)
    except Exception:
        os.replace(tmp, clip)
        raise
    os.remove(tmp)
    st0 = float(it.get('start') or 0.0)
    hs = []
    for h in it.get('hints') or []:
        h0, h1 = max(float(h['in']), nci) - a, min(float(h['out']), nco) - a
        if h1 - h0 >= 6.0:
            hs.append(dict(h, **{'in': round(h0, 2), 'out': round(h1, 2)}))
    if it.get('hints') is not None:
        it['hints'] = hs
    it.update(start=round(st0 + a, 3), end=round(st0 + b, 3), clip_in=round(nci - a, 3), clip_out=round(nco - a, 3),
              win_len=round(nco - nci, 2))
    it['tag_cut'] = {'start': round(st0 + b, 2), 'how': f"endcard {ec.get('how')}", 'text': ec.get('text'),
                     'intro_end': round(st0 + a, 2) if a else None, 'at': time.strftime('%Y-%m-%d')}
    if it.get('whole_edit'):
        it['tag'] = dict(it.get('tag') or {}, start=round(st0 + b, 2), how=f"endcard ({(it.get('tag') or {}).get('how')})")
    # the trimmed file must be clean now
    d2 = _clip_dur(clip)
    ec2 = RC.end_card(clip, d2, keys)
    if ec2['start'] < float(it['clip_out']) - 0.15:
        return False, f"{what}: trimmed, but still a card at {ec2['start']:.2f} ({ec2.get('how')} '{ec2.get('text') or ''}')"
    return True, f'{what}: trimmed to {a:.2f}-{b:.2f}'


def import_items(ids, reject=(), by='owner'):
    """Reviewed staged items -> the live pool (status reviewed); rejected ones stay in staging as rejected."""
    sd, ld = staged_dir(), live_dir()
    sm, lm = manifest(sd), manifest(ld)
    st = rj(state_path(), {'candidates': {}, 'sources': {}})
    keep_src = {it['source_id'] for it in sm['items'] if it['id'] in ids}
    n = 0
    for it in sm['items']:
        if it['id'] in reject:
            it['status'] = 'rejected'
            it['reviewed_by'] = by
            # one rejected section never blocks the edit's other (approved) sections
            if not (keep_src & {it['source_id']}) and (st['sources'].get(it['source_id']) or {}).get('status') != 'reviewed':
                st['sources'][it['source_id']] = {'status': 'rejected', 'entry': it['entry_key'], 'by': by, 'at': time.strftime('%Y-%m-%d')}
        elif it['id'] in ids and it['status'] == 'staged':
            # owner 2026-12-03: the end credit / tag card is cut BEFORE a clip enters the pool (every editor)
            try:
                ok, note = tail_guard(it, os.path.join(sd, it['file']))
            except Exception as ex:  # noqa: BLE001
                ok, note = False, f'tail check failed: {type(ex).__name__}: {ex}'
            if note:
                log(f"{it['id']}: {note}")
            if not ok:
                it['tail_card'] = note           # stays staged: the review sees why (cut it by hand or reject)
                continue
            it.pop('tail_card', None)
            os.makedirs(os.path.join(ld, 'clips'), exist_ok=True)
            shutil.copy2(os.path.join(sd, it['file']), os.path.join(ld, it['file']))
            it['status'] = 'reviewed'
            it['reviewed_by'] = by
            it['reviewed_at'] = time.strftime('%Y-%m-%d')
            live = {k: v for k, v in it.items() if k not in ('sheet', 'published_in')}
            lm['items'] = [x for x in lm['items'] if x['id'] != it['id']] + [live]
            st['sources'][it['source_id']] = {'status': 'reviewed', 'entry': it['entry_key'], 'by': by, 'at': time.strftime('%Y-%m-%d')}
            n += 1
    save_manifest(sd, sm)
    save_manifest(ld, lm)
    wj(state_path(), st)
    return n


def remove_items(ids, by='owner', why='rejected'):
    """Live items -> out of the pool (manifest + clip), status rejected in staging and in the state (never mined again)."""
    sd, ld = staged_dir(), live_dir()
    sm, lm = manifest(sd), manifest(ld)
    st = rj(state_path(), {'candidates': {}, 'sources': {}})
    gone = []
    for it in lm['items']:
        if it['id'] in ids:
            gone.append(it)
            try:
                os.remove(os.path.join(ld, it['file']))
            except OSError:
                pass
    lm['items'] = [x for x in lm['items'] if x['id'] not in ids]
    staged_ids = {x['id'] for x in sm['items']}
    for it in gone:
        if it['id'] not in staged_ids:
            sm['items'].append({k: v for k, v in it.items()})
    for it in sm['items']:
        if it['id'] in ids:
            it.update(status='rejected', reviewed_by=by, rejected_why=why, reviewed_at=time.strftime('%Y-%m-%d'))
            st['sources'][it['source_id']] = {'status': 'rejected', 'entry': it['entry_key'], 'by': by, 'why': why,
                                              'at': time.strftime('%Y-%m-%d')}
    save_manifest(sd, sm)
    save_manifest(ld, lm)
    wj(state_path(), st)
    return [x['id'] for x in gone]


def recast(ids=None):
    """Backfill (owner 2026-11-07): every live item's per-character screen share ('cast') and the longest stretch other
    characters own ('cast_runs'), measured on its CURRENT window (clip_in..clip_out, 2 fps) with the show's ranking cast -
    what pick_items' strongest rule reads. Rewrites the live manifest; push the pool afterwards."""
    import cv2
    import ranking_compilation as RC
    topics = RT.load()
    smap = shows(topics)
    ld = live_dir()
    lm = manifest(ld)
    work = os.path.join(ROOT, 'output', 'ranking-mine')
    judge = RC.Judge(os.path.join(work, 'cache'))
    rows = []
    for it in lm['items']:
        if it.get('status') != 'reviewed' or (ids and it['id'] not in ids):
            continue
        g = smap.get(lib_show(it.get('anime')))
        if not g or not g['cast']:
            continue
        clip = os.path.join(ld, it['file'])
        cap, frames, ts = cv2.VideoCapture(clip), [], []
        t = float(it['clip_in'])
        while t < float(it['clip_out']):
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
            ok, fr = cap.read()
            if ok:
                frames.append(cv2.resize(fr, (448, int(fr.shape[0] * 448 / fr.shape[1]))))   # the miner's decode() size
                ts.append(round(t, 3))
            t += 0.5
        cap.release()
        if not frames:
            continue
        runs, gaps = {}, {}
        shares, mains = RC.attribute(judge, g['cast'], frames, ts, runs=runs, gaps=gaps)
        it.update(cast=shares, cast_runs=runs, cast_gaps=gaps, recast=time.strftime('%Y-%m-%d'))
        rows.append({'id': it['id'], 'entry': it['entry_name'], 'share': shares.get(it['entry_name']),
                     'others_run': runs.get(it['entry_name']), 'gap': gaps.get(it['entry_name']), 'mains': mains})
        log(f"recast {it['id']} {it['entry_name']}: share {shares.get(it['entry_name'])} others run {runs.get(it['entry_name'])} s"
            f" gap {gaps.get(it['entry_name'])} s")
    save_manifest(ld, lm)
    return rows


def rescreen(apply=False):
    """Re-run the reference-profile gate + the manga detector on every live item's window (owner 2026-10-25 late:
    on par with ALL our analysed references, anime footage over manga). Writes ref_score / manga into the live
    manifest; with apply=True a failing item leaves the pool (status rejected, by claude-refgate)."""
    import cv2
    import library as L
    import ranking_profile as RP
    topics = RT.load()
    ents = all_entries(topics)
    sig = L.Siglip(L.Cache(os.path.join(ROOT, 'output', 'ranking-mine', 'cache'), 2000))
    ld = live_dir()
    lm = manifest(ld)
    rows, fail = [], []
    for it in lm['items']:
        th = entry_theme(ents.get(it['entry_key'], (None, ['jjk_strongest']))[1], topics)
        clip = os.path.join(ld, it['file'])
        f = RP.measure(clip, it['clip_in'], it['clip_out'])
        cap, frames = cv2.VideoCapture(clip), []
        t = it['clip_in']
        while t < it['clip_out']:                                  # 2 fps frames for the SigLIP manga check
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
            ok, fr = cap.read()
            if ok:
                frames.append(cv2.resize(fr, (448, int(fr.shape[0] * 448 / fr.shape[1]))))
            t += 0.5
        cap.release()
        f['manga_siglip'] = RP.manga_siglip(sig, frames)
        g = RP.gate(f, th)
        if it.get('lib'):                      # a library section keeps every theme it is still on par with
            gs = {t_: RP.gate(f, t_) for t_ in ('action', 'beauty', 'romance')}
            ok_th = [t_ for t_ in gs if gs[t_]['ok']]
            th = max(ok_th or list(gs), key=lambda k: gs[k]['ref_score'] or 0)
            g = dict(gs[th], ok=bool(ok_th))
            it['themes'] = ok_th
        it.update(theme=th, ref_score=g['ref_score'], ref_groups=g['ref_groups'], manga=g['manga'],
                  manga_share=g.get('manga_share'), rescreened=time.strftime('%Y-%m-%d'))
        rows.append({'id': it['id'], 'entry': it['entry_name'], 'theme': th, 'ref_score': g['ref_score'],
                     'groups': g['ref_groups'], 'manga_share': g.get('manga_share'), 'manga': g['manga'], 'ok': g['ok'],
                     'why': g['why']})
        if not g['ok']:
            fail.append(it['id'])
    save_manifest(ld, lm)
    if apply and fail:
        remove_items(set(fail), by='claude-refgate', why='below_reference_profile')
    return rows


def push_state(release='edit-pools-staging'):
    """PC: merge the release's state with the local decisions and upload it (the miner's dedupe); delete cand tars whose
    items are all decided."""
    sd = staged_dir()
    tmp = os.path.join(sd, '.dl')
    os.makedirs(tmp, exist_ok=True)
    gh('release', 'download', release, '--pattern', 'ranking-state.json', '--dir', tmp, '--clobber', check=False)
    st = merge_state(rj(os.path.join(tmp, 'ranking-state.json'), {}), rj(state_path(), {}))
    wj(state_path(), st)
    shutil.copy2(state_path(), os.path.join(tmp, 'ranking-state.json'))
    gh('release', 'upload', release, os.path.join(tmp, 'ranking-state.json'), '--clobber')
    man = manifest(sd)
    by_tar = {}
    for it in man['items']:
        if it.get('published_in'):
            by_tar.setdefault(it['published_in'], []).append(it['status'])
    gone = [t for t, ss in by_tar.items() if all(s in ('reviewed', 'rejected') for s in ss)]
    for t in gone:
        gh('release', 'delete-asset', release, t, '-y', check=False)
    shutil.rmtree(tmp, ignore_errors=True)
    return {'sources': len(st['sources']), 'deleted_tars': gone}


# ------------------------------------------------------------------ assembly (the daily job, weekly slot)

def title_for(T):
    return f'{T.get("keyword") or " ".join(T["title"]).lower()} {T.get("emoji") or "🔥"} #{T.get("hashtag") or "anime"}'


def describe(T, entries):
    import ranking_compilation as RC
    head = ' '.join(w if (w.isupper() and len(w) <= 3) else w.capitalize() for w in ' '.join(T['title']).split())
    # the order is ours (pinned names, places shaken by up to two): never "ranked by fans" / "by score" (2026-12-27)
    basis = {'fans': 'our order, picked from AniList favourites', 'score': 'our order, based on AniList scores',
             'power': 'our power ranking'}.get(T.get('order'), 'our ranking')
    lines = [f'{head} ({basis})', 'Do you agree with the order? 👇', '']
    for e in sorted(entries, key=lambda x: -x['rank']):
        h = str(e.get('handle') or '')
        who = h if h.startswith('@') else (e.get('channel') or h or 'unknown editor')
        lines.append(f'#{e["rank"]} {e["name"].title()}: edit by {who}')
    lines += ['', 'All edits belong to their original editors; clips and songs to their rights holders.',
              'Editors: if you want your edit removed, comment and it is taken down the same day.',
              '', 'Subscribe for more anime rankings.', '',
              ' '.join(list(dict.fromkeys([f'#{T.get("hashtag") or "anime"}', '#anime', '#animeedit'] + [t for t in (
                  '#' + re.sub(r'[^a-z0-9]', '', e['name'].lower()) for e in entries) if 3 < len(t) < 25]))[:6])]
    text = '\n'.join(lines)
    if RC.LINK_RE.search(text):
        raise ValueError('description contains a link')
    return text


def assemble(topic, out, work=None, mark_used=False, seed=None, pick='', look='board'):
    """Assemble the ranking video from reviewed items only (no network). -> result dict (also written next to `out` as
    <out>.result.json) with the checks the pre-upload guard reads."""
    import ranking_compilation as RC
    if look == 'cards':
        GOOD_PARTS[0] = True
    topics = RT.load()
    if topic in (None, '', 'auto'):
        topic = choose_topic(topics)
        if not topic:
            return {'ok': False, 'reason': 'pool_low: no topic has reviewed segments for every revealed entry'}
    T = topics[topic]
    lp, led = ledger()
    ld = live_dir()
    items = manifest(ld)['items']
    # this video's list: 3-5 entries with footage in consensus order, a random format (owner 2026-11-07); the seed is the
    # topic + the day unless given, so a re-run of the same day's job builds the same list
    seed = seed if seed is not None else f'{topic}|{time.strftime("%Y-%m-%d")}'
    rng = random.Random(f'{seed}|sections')
    total = rng.uniform(*LIST_TARGET_S)
    cap = lambda pl: sum(usable_len(r['item'], led) for r in pl['rows'])
    if pick:
        # a chosen list (a replacement video): 'slot=item id,...' in any order
        by_id, want = {x['id']: x for x in items}, dict(x.split('=') for x in pick.split(','))
        rows = []
        for slot, iid in want.items():
            keys = serve_keys(by_id[iid], shows())
            rows.append({'slot': int(slot), 'item': by_id[iid], 'entry': next(e for e in T['entries'] if entry_key(e) in keys)})
        pl, silent = {'format': 'chosen', 'slots': 5, 'rows': sorted(rows, key=lambda r: -r['slot'])}, []
    else:
        pl, silent = audible_plan(T, items, led, seed, ld)
        for k in range(1, 12):                               # clips too short for the target length: another list of the topic
            if not pl or cap(pl) >= LIST_TARGET_S[0]:
                break
            p2, s2 = audible_plan(T, items, led, f'{seed}|{k}', ld)
            silent = sorted(set(silent) | set(s2))
            if p2 and cap(p2) > cap(pl):
                pl = p2
    if not pl:
        return {'ok': False, 'silent': silent, 'reason': f'pool_low: topic {topic} has fewer than {LIST_MIN} entries with usable footage'}
    work = work or os.path.join(os.path.dirname(os.path.abspath(out)), f'work-ranking-{int(time.time())}')
    os.makedirs(work, exist_ok=True)
    RC.idle()
    smap = shows()
    n = len(pl['rows'])
    lens = loose_lengths([usable_len(r['item'], led) for r in pl['rows']], total, rng)
    drift = 0.0                                              # scene-cut snaps so far: the next section makes up for them
    log(f"{n} sections for {total:.0f} s: " + ', '.join(f"{r['item']['id']} {x:.1f} s" for r, x in zip(pl['rows'], lens)))
    names = [''] * pl['slots']                               # an open slot stays blank: it never stands for a name
    for r in pl['rows']:
        names[r['slot'] - 1] = r['entry']['name']
    parts, shown, entries, checks, guards, blanks = [], set(), [], [], [], []
    for r, want in zip(pl['rows'], lens):
        it, e, rank = r['item'], r['entry'], r['slot']
        shown.add(rank - 1)
        clip = os.path.join(ld, it['file'])
        if not os.path.exists(clip):
            return {'ok': False, 'reason': f'missing clip {it["file"]}'}
        ci, co = float(it['clip_in']), float(it['clip_out'])
        goal, want = want, max(LIST_SEC_MIN_S, want - max(0.0, drift))
        try:
            spans = blank_spans(clip)
        except Exception as ex:  # noqa: BLE001  (a failed check never stops the video)
            log(f"{it['id']}: blank check failed: {type(ex).__name__}: {ex}")
            spans = []
        face = None
        if not parts:
            try:
                face = face_opening(clip, ci, co)
            except Exception as ex:  # noqa: BLE001
                log(f"{it['id']}: face check failed: {type(ex).__name__}: {ex}")
        good = best_window(it, led)
        if good:
            s_, ci, co = good                                # everything below stays inside the span around the good part
            if co - s_ < want:
                s_ = max(ci, s_ - BEST_LEAD_S, co - want)
            if face:                                         # the video's first picture: a face, close to the good part's start
                near = [s_ + 0.25 * k for k in range(-4, 7) if ci <= s_ + 0.25 * k <= co - LIST_SEC_MIN_S]
                s_ = max(near or [s_], key=lambda t: face(t) - 0.12 * abs(t - s_) - 1.5 * blank_share(spans, t, t + 1.5))
            want = min(want, co - s_)
            if blank_share(spans, s_, s_ + want) > 0.05:     # black / empty pictures inside: move or shorten the section a little
                s_, want = around_blanks(spans, s_, want, ci, co, face)
            log(f"{it['id']}: good part at {good[0]:.2f} -> starts {s_:.2f}, {want:.1f} s")
        else:
            s_, e_ = section_window(it, want, led, rng, spans, face)
        if s_ > ci + 0.05:
            s2 = max(ci, _snap(clip, s_, 0.6))               # start and end on a scene cut
            if face is None or face(s2) >= 0.8 * face(s_):
                s_ = s2
        if face:
            log(f"{it['id']}: opens at {s_:.2f}, face {face(s_):.2f} (from the start: {face(ci):.2f})")
        if co - s_ > want + 0.3:
            e_ = min(co, max(s_ + min(want, LIST_SEC_MIN_S), _snap(clip, s_ + want, 0.6)))
        else:
            e_ = co
        # render-time guard (owner 2026-12-03, 39E9PnqJai0 ended on Xyuno's name card): the part never runs into an end
        # credit / tag card, nor starts on a name card, whatever the stored clip holds
        try:
            t0 = time.time()
            ec = card_bounds(it, clip)
            if ec['start'] < e_ - 0.05 or ec['lead_in'] > s_ + 0.05:
                s0, e0 = s_, e_
                e_ = min(e_, ec['start'] - 0.05)
                s_ = max(s_, ec['lead_in'])
                if e_ - s_ < LIST_SEC_MIN_S:          # keep the length: start earlier (never before the intro card)
                    s_ = max(0.0, float(ec['lead_in']), e_ - LIST_SEC_MIN_S)
                if e_ - s_ < 3.0:                     # nothing sensible left: the old window (never fail the day)
                    s_, e_ = s0, e0
                    log(f"{it['id']}: render guard: card @ {ec['start']} leaves < 3 s: window kept {s_:.2f}-{e_:.2f}")
                else:
                    guards.append({'item': it['id'], 'how': ec.get('how'), 'text': ec.get('text'), 'card': ec['start'],
                                   'intro': ec['lead_in'], 'was': [round(s0, 2), round(e0, 2)], 'now': [round(s_, 2), round(e_, 2)]})
                    log(f"{it['id']}: render guard: {ec.get('how')} card '{ec.get('text') or ''}' @ {ec['start']}, intro to "
                        f"{ec['lead_in']}: part {s0:.2f}-{e0:.2f} -> {s_:.2f}-{e_:.2f} ({time.time() - t0:.1f} s)")
        except Exception as ex:  # noqa: BLE001  (a failed check never stops the video)
            log(f"{it['id']}: render guard failed: {type(ex).__name__}: {ex}")
        s1 = lit_start(spans, s_, e_ - LIST_SEC_MIN_S)
        if s1 > s_ + 0.02:
            log(f"{it['id']}: empty opening skipped: {s_:.2f} -> {s1:.2f}")
            e_, s_ = min(co, e_ + (s1 - s_)) if not (guards and guards[-1]['item'] == it['id']) else e_, s1
        tail = next((a for a, b in spans if a < e_ and b >= e_ - 0.05 and a - s_ >= LIST_SEC_MIN_S), None)
        if tail is not None:
            e_ = tail                                     # ... nor ends on an empty picture
        blanks.append({'item': it['id'], 'first_2s': round(2 * blank_share(spans, s_, s_ + 2.0), 2), 'share': round(blank_share(spans, s_, e_), 3)})
        win = {'s': s_, 'e': e_}
        drift += (e_ - s_) - goal
        RC.wait_ram('rendering', need=min(RC.MIN_FREE_GB, 1.0))
        if look == 'cards':
            parts.append({'rank': rank, 'entry': e, 'clip': clip, 's': s_, 'e': e_})
        else:
            png = os.path.join(work, f'ov_{rank}.png')
            RC.overlay_png(png, T['title'], names, shown, '')
            part = os.path.join(work, f'part_{rank}.mp4')
            RC.render_entry(clip, win, png, part, fade_in=0.12 if parts else 0)
            parts.append(part)
        entries.append({'rank': rank, 'name': e['name'], 'source': it['source_id'], 'handle': it.get('editor_handle'),
                        'channel': it.get('source_channel'), 'item': it['id'], 'len': round(win['e'] - win['s'], 2),
                        'window': [round(win['s'], 2), round(win['e'], 2)]})
        checks.append({'rank': rank, 'entry': e['name'], 'entry_key': entry_key(e), 'item_entry_key': it['entry_key'],
                       'serves': entry_key(e) in serve_keys(it, smap) or e['name'] in (family_picks(T.get('family')) or {}).get(it['id'], ()),
                       'status': it['status'], 'char_conf': it.get('char_conf'), 'char_method': it.get('char_method'),
                       'reviewed_by': it.get('reviewed_by')})
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    open_slots = [k for k in range(1, pl['slots'] + 1) if not names[k - 1]]
    if look == 'cards':
        import anime_list as AL
        AL.ranking_video(T, parts, open_slots, out, work)
    else:
        RC.concat(parts, out)
    desc = describe(T, entries)
    res = {'ok': True, 'topic': topic, 'look': look, 'short': out, 'title': title_for(T), 'description': desc, 'entries': entries,
           'checks': checks, 'revealed': [r['slot'] for r in pl['rows']], 'reveal': pl['format'], 'slots': pl['slots'],
           'open_slots': open_slots, 'keyword': T.get('keyword'), 'hashtag': T.get('hashtag'),
           'duration_expected': round(sum(x['len'] for x in entries), 2), 'card_guard': guards, 'silent': silent, 'blank': blanks}
    if mark_used:
        mark(res)
    wj(os.path.splitext(out)[0] + '.result.json', res)
    return res


def mark(res):
    lp, led = ledger()
    pool = manifest(live_dir())['items']
    for e in res['entries']:
        k = f'ranking/clip/{e["item"]}'
        old = past_windows(next((x for x in pool if x['id'] == e['item']), {'id': e['item'], 'clip_in': 0.0}), led)
        led.setdefault('items', {})[k] = {'used_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                                          'video': os.path.basename(res['short']),
                                          'windows': ([list(w) for w in old] + ([e['window']] if e.get('window') else []))[-4:]}
        led.setdefault('ranking_recent', []).append(e['source'])
    led.setdefault('ranking_topics_recent', []).append(res['topic'])
    # this topic's last lists: the next video of the topic prefers other entries (a different list each time)
    led.setdefault('ranking_lists', []).append({'topic': res['topic'], 'entries': [e['name'] for e in res['entries']],
                                                'format': res.get('reveal')})
    led['ranking_recent'] = led['ranking_recent'][-50:]
    led['ranking_topics_recent'] = led['ranking_topics_recent'][-50:]
    led['ranking_lists'] = led['ranking_lists'][-50:]
    wj(lp, led)


def library_report(md=False):
    """per topic: every entry with its usable sections now (main-character rule applied) / all reviewed sections serving
    it; ELIGIBLE = at least LIST_MIN entries can fill a list"""
    topics = RT.load()
    items = manifest(live_dir())['items']
    _, led = ledger()
    smap = shows()
    rows = []
    for k, T in topics.items():
        th = topic_theme(T)
        have = []
        n_ok = 0
        for e in T['entries']:
            u = len(entry_clips(T, e, items, led, th, smap))
            n_all = sum(1 for i in items if i.get('status') == 'reviewed' and entry_key(e) in serve_keys(i, smap))
            n_ok += bool(u)
            have.append(f'{e["name"]}:{u}' + (f'({n_all})' if n_all != u else ''))
        rows.append(f'{k}: {n_ok}/{len(T["entries"])} entries | ' + ', '.join(have)
                    + ('  ELIGIBLE' if plan_list(T, items, led) else ''))
    return '\n'.join(rows)


# Owner 2026-11-10: "focus on dragon ball, slime, overlord, etc, try to fill up the action / strong and then move to romance and
# couple; some of these may have good couples like the solo leveling"
FOCUS_SHOWS = ('dragon ball', 'dragon ball super', 'reincarnated as a slime', 'overlord', 'the eminence in shadow',
               'the misfit of demon king academy', 'the daily life of the immortal king', 'one-punch man')
ROMANCE_TOPICS = ('cutest_couples', 'romance_peak')


def mining_order(ps):
    """The slow loop's show order: the owner's focus shows twice, every other show of an action / strongest list, the shows
    of the couple / romance lists (Solo Leveling again: Jinwoo x Cha Hae-In), then the rest. A section is tagged with every
    theme it passes, so a show mined for action can already give romance sections."""
    name = lambda p: p['name'].lower()
    focus = [p for f in FOCUS_SHOWS for p in ps if name(p) == f]
    fset = {name(p) for p in focus}
    strong = [p for p in ps if name(p) not in fset and any(t.endswith('strongest') or t == 'action_peak' for t in p['topics'])]
    romance = [p for p in ps if set(p['topics']) & set(ROMANCE_TOPICS)]
    seen = fset | {name(p) for p in strong} | {name(p) for p in romance}
    return focus + focus + strong + romance + [p for p in ps if name(p) not in seen]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['approved-backlog', 'mine-trusted', 'trusted-backlog', 'tag-template', 'tag-test', 'plan', 'plan-shows', 'mine', 'publish', 'pull-staged', 'review', 'import', 'push-state', 'eligible',
                                    'assemble', 'status', 'mark', 'remove', 'rescreen', 'recast', 'recut', 'add-section',
                                    'timeline', 'clean-sources', 'tail-check', 'tag-selftest'])
    ap.add_argument('--result')
    ap.add_argument('--budget-min', type=float, default=60)
    ap.add_argument('--look', default='board', choices=('board', 'cards'), help='assemble: the ranking board, or the title first and then each edit with its name')
    ap.add_argument('--work')
    ap.add_argument('--state')
    ap.add_argument('--max-entries', type=int, default=12)
    ap.add_argument('--max-dl', type=int, default=3)
    ap.add_argument('--entries', default='', help='mine: only these entry keys / names (comma-separated)')
    ap.add_argument('--offline', action='store_true')
    ap.add_argument('--prefer', default='', help='mine: source ids searched first + rank bonus (owner-approved edits)')
    ap.add_argument('--first', default='', help='mine: these entry keys / names lead, in this order (then the plan)')
    ap.add_argument('--focus', type=int, default=0, help='plan-shows: interleave the top N shows with the rest (slow loop)')
    ap.add_argument('--avoid', default='', help='mine: SRC:a-b[;SRC:a-b] source seconds no window may touch (review flags)')
    ap.add_argument('--retry', default='', help='mine: source ids evaluated again although decided (a bad window, not a bad edit)')
    ap.add_argument('--per-entry', action='store_true', help='mine: the old per-entry miner (default: the library, per show;'
                    ' --entries / --retry also use the per-entry miner)')
    ap.add_argument('--shows', default='', help='mine (library): only these shows / their characters (comma-separated)')
    ap.add_argument('--from-end', action='store_true', help='mine-trusted: start from the end of the list (the GitHub run; '
                    'the PC loop starts at the front)')
    ap.add_argument('--approved-only', action='store_true', help='mine (library): only the approved editors\' untried uploads '
                    '(refs/ranking-style-refs.json), no YouTube searches (owner 2026-11-15)')
    ap.add_argument('--merge-remote', action='store_true', help='publish: merge the release state in first')
    ap.add_argument('--dest')
    ap.add_argument('--label', default='ci')
    ap.add_argument('--ids', default='')
    ap.add_argument('--media', default='', help='tag-selftest: folder with <clip id>.mp4 (default: the live pool clips/)')
    ap.add_argument('--reject', default='')
    ap.add_argument('--by', default='owner')
    ap.add_argument('--topic', default='auto')
    ap.add_argument('--pick', default='', help='assemble: a chosen list, slot=item id,... (a replacement video)')
    ap.add_argument('--out')
    ap.add_argument('--mark-used', action='store_true')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--why', default='rejected')
    # whole-edit review (owner 2026-11-07): recut / add-section / timeline
    ap.add_argument('--id', default='', help='recut: the staged item; add-section: the source id')
    ap.add_argument('--s', type=float, default=None, help='recut / add-section: section start (source seconds)')
    ap.add_argument('--e', type=float, default=None, help='recut / add-section: section end (source seconds)')
    ap.add_argument('--like', default='', help='add-section: copy the metadata of this staged item (same edit)')
    ap.add_argument('--serves', default=None, help='recut / add-section: entry keys this section serves (comma-separated)')
    ap.add_argument('--themes', default=None, help='recut / add-section: action,beauty,romance (comma-separated)')
    ap.add_argument('--entry', default=None, help='recut / add-section: file the section under this entry key')
    ap.add_argument('--no-snap', action='store_true', help='recut / add-section: keep the exact times (no scene-cut snap)')
    ap.add_argument('--show', default=None, help='recut: the library show key the section belongs to (a wrong-show fix)')
    ap.add_argument('--apply', action='store_true', help='rescreen: drop failing items from the live pool')
    ap.add_argument('--video', default='', help='tag-template / tag-test: a local edit of a named editor')
    ap.add_argument('--channel', default='', help='tag-template / tag-test: the editor\'s channel id (refs trusted)')
    a = ap.parse_args()
    if a.cmd == 'tail-check':
        # owner 2026-12-03 pre-push check (edit-pools-store.js push --preset ranking runs it): every live clip whose media is
        # here and not on the release yet (store-files.json) must have no end credit / tag card in its window -> exit 1
        ld = live_dir()
        known = set((rj(os.path.join(ld, 'store-files.json'), {}) or {}).get('files') or [])
        bad, n = [], 0
        force = {x for x in (a.ids or '').split(',') if x}   # --ids: re-uploads (store --replace) are checked too
        for it in manifest(ld)['items']:
            f = it['file'].replace('\\', '/')
            if (f in known and it['id'] not in force) or not os.path.exists(os.path.join(ld, f)):
                continue
            n += 1
            ok, note = tail_guard(it, os.path.join(ld, f), fix=False)
            if not ok:
                bad.append(f"{it['id']} ({it.get('editor_handle')}): {note}")
        print(f'tail-check: {n} new clip(s), {len(bad)} refused (end card in the window / no sound)')
        for x in bad:
            print('  REFUSE', x)
        sys.exit(1 if bad else 0)
    if a.cmd == 'tag-selftest':
        # owner 2026-12-03: the end / intro card detector against the cards confirmed by eye (refs/ranking-tag-cuts.json):
        # every confirmed card is cut at most 1.5 s early and never later than 0.3 s after it starts, every intro card is
        # skipped, every clean clip keeps its whole span (trailing black aside). Clips not local (--media DIR, default the
        # live pool's clips/) are skipped. The known cuts themselves are NOT used here (known=False).
        cases = rj(TAG_CUTS, {})
        md = a.media or os.path.join(live_dir(), 'clips')
        items = {it['id']: it for it in manifest(live_dir())['items']}
        fails, n = [], 0
        for cid, c in list((cases.get('clips') or {}).items()) + [(k, dict(v, clean=True)) for k, v in (cases.get('clean') or {}).items()]:
            p = os.path.join(md, cid + '.mp4')
            if not os.path.exists(p):
                continue
            it = items.get(cid) or {'id': cid, 'editor_handle': c.get('editor')}
            dur = _clip_dur(p)
            t0 = time.time()
            ec = card_bounds(it, p, dur, known=False)
            n += 1
            st, li = float(ec['start']), float(ec['lead_in'])
            why = []
            if c.get('clean'):
                if st < dur - 0.5 and ec.get('how') != 'black':
                    why.append(f"clean clip cut at {st} ({ec.get('how')} '{ec.get('text') or ''}')")
                if li > 0.3:
                    why.append(f'clean clip intro cut to {li}')
            else:
                if c.get('end') is not None and not (c['end'] - 1.5 <= st <= c['end'] + 0.3):
                    why.append(f"end card at {c['end']}: detector {st} ({ec.get('how')})")
                if c.get('intro') and not (c['intro'] - 0.3 <= li <= c['intro'] + 1.0):
                    why.append(f"intro card to {c['intro']}: detector {li}")
            ko = bool(why and c.get('known_only'))      # a card the detector cannot see: the known cut covers it
            print(f"{'KNOWN' if ko else 'FAIL' if why else 'ok  '} {cid} {c.get('editor')}: end {st} {ec.get('how')}, "
                  f"intro {li} ({time.time() - t0:.1f} s) {'; '.join(why)}", flush=True)
            if why and not ko:
                fails.append(cid)
        print(f'tag-selftest: {n} clip(s) checked, {len(fails)} failed')
        sys.exit(1 if fails else 0)
    if a.cmd in ('tag-template', 'tag-test'):   # owner 2026-11-17: the named editors' end tag (card templates, see RC.trusted_tag)
        import ranking_compilation as RC
        if a.cmd == 'tag-template':          # --video --channel --s <where the card starts, from a contact sheet>
            print(RC.add_tag_template(a.channel, a.video, a.s, a.e), 'card frames added')
        else:                                 # --video --channel: where the tag would be cut
            d = float(subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', a.video],
                                     capture_output=True, text=True).stdout.strip())
            print(json.dumps({'dur': round(d, 2), **RC.trusted_tag(a.video, d, a.channel)}))
        return
    if a.cmd == 'mine-trusted':             # owner 2026-11-15: only the editors the owner named, keep every anime edit
        print(json.dumps(mine_trusted(a.budget_min, a.work, a.state, a.max_dl, a.offline, a.from_end,
                                      [x for x in a.ids.split(',') if x] or None), ensure_ascii=False, indent=1,
                         default=str))
        return
    if a.cmd == 'trusted-backlog':          # read-only: the named editors' uploads still to do + how they are classified
        import ranking_compilation as RC
        RC.YT_CACHE[0] = os.path.join(a.work or os.path.join(ROOT, 'output', 'ranking-mine'), 'cache', 'yt')
        RC.OFFLINE[0] = a.offline
        st = merge_state({'candidates': {}, 'sources': {}}, rj(state_path(a.state), {}))
        for it in manifest(live_dir())['items'] + manifest(staged_dir())['items']:
            st['sources'].setdefault(it['source_id'], {'status': it.get('status', 'staged'), 'entry': it.get('entry_key')})
        smap = shows(RT.load())
        ents = {sk: library_entry(RC, smap, sk) for sk in smap}
        todo = trusted_backlog(RC, st, smap, ents)
        names = {k: v.get('name') for k, v in trusted_channels().items()}
        from collections import Counter
        print('to do:', dict(Counter((names.get(e['channel_id']), e['_why']) for e in todo)))
        for e in todo:
            print(f"{names.get(e['channel_id']):<8} {e['_why']:<9} {(e['_show'] or e['_anime'] or '-'):<28} "
                  f"{e.get('duration')} s  {(e.get('title') or '')[:70]}")
        return
    if a.cmd == 'approved-backlog':         # read-only: untried uploads of the approved editors per show
        import ranking_compilation as RC
        RC.YT_CACHE[0] = os.path.join(a.work or os.path.join(ROOT, 'output', 'ranking-mine'), 'cache', 'yt')
        RC.OFFLINE[0] = a.offline
        ups = style_uploads(RC)
        ap_ids = {e['id'] for e in ups if e.get('id')}
        RC.PREFER.update(ap_ids)
        st = merge_state({'candidates': {}, 'sources': {}}, rj(state_path(a.state), {}))
        for it in manifest(live_dir())['items'] + manifest(staged_dir())['items']:
            st['sources'].setdefault(it['source_id'], {'status': it.get('status', 'staged'), 'entry': it.get('entry_key')})
        smap = shows(RT.load())
        bl = approved_backlog(RC, smap, decided_ids(st, ap_ids), lambda sk: library_entry(RC, smap, sk))
        tried = {sid: v for sid, v in st['sources'].items() if sid in ap_ids}
        print(f'approved editors: {len(rj(STYLE_REFS, {}).get("channels") or {})} channels, {len(ups)} uploads listed, '
              f'{len(tried)} tried before ({sum(v.get("status") in ("staged", "reviewed") for v in tried.values())} gave sections)')
        tot = set()
        for sk, lst in sorted(bl.items(), key=lambda x: -len(x[1])):
            if lst:
                tot |= {e['id'] for e in lst}
                print(f'{len(lst):4d}  {sk}')
        print(f'{len(tot)} distinct untried uploads match a library show')
        return
    if a.cmd == 'plan-shows':
        ps = plan_shows()
        if a.focus > 0:                   # the slow loop's rotation (owner 2026-11-10: action / strong first, then romance + couples)
            ps = mining_order(ps)
        for p in ps:
            print(f'{p["score"]:5.2f}  {p["name"]:<28}  cast {",".join(p["cast"])}  topics {",".join(p["topics"])}')
    elif a.cmd == 'plan':
        for p in plan():
            print(f'{p["score"]:5.2f}  {p["name"]:<22} have {p["have"]}  blocks {",".join(p["topics"])}')
    elif a.cmd == 'mine':
        import ranking_compilation as RC
        for part in filter(None, a.avoid.split(';')):
            sid, rng = part.rsplit(':', 1)
            lo_, hi_ = map(float, rng.split('-'))
            RC.AVOID.setdefault(sid, []).append((lo_, hi_))
        if not (a.per_entry or a.entries.strip() or a.retry.strip()):
            print(json.dumps(mine_library(a.budget_min, a.work, a.state, a.max_entries, max(a.max_dl, 4), a.offline,
                                          [x.strip() for x in a.first.split(',') if x.strip()],
                                          [x.strip() for x in a.shows.split(',') if x.strip()] or None,
                                          approved_only=a.approved_only),
                             ensure_ascii=False, indent=1, default=str))
            return
        print(json.dumps(mine(a.budget_min, a.work, a.state, a.max_entries, a.max_dl, a.offline,
                              set(filter(None, a.entries.split(','))) or None, set(filter(None, a.prefer.split(','))),
                              [x.strip() for x in a.first.split(',') if x.strip()], set(filter(None, a.retry.split(','))) or ()),
                         ensure_ascii=False, indent=1, default=str))
    elif a.cmd == 'publish':
        print(json.dumps(publish(a.dest, a.label, a.merge_remote)))
    elif a.cmd == 'pull-staged':
        print(pull_staged(), 'new staged items')
    elif a.cmd == 'review':
        for it in manifest(staged_dir())['items']:
            if it['status'] == 'staged':
                print(f'{it["id"]}  {it["entry_name"]:<20} {it.get("editor_handle")}  char {it.get("char_conf")} '
                      f'ev {it.get("eventful")} song {it.get("song")}  {it.get("age_days")} d  '
                      + (f'serves {",".join(it.get("serves") or [])} themes {"/".join(it.get("themes") or [])}  '
                         if it.get('lib') else '')
                      + f'{os.path.join(staged_dir(), it.get("sheet") or "")}')
    elif a.cmd == 'import':
        print(import_items(set(filter(None, a.ids.split(','))), set(filter(None, a.reject.split(','))), a.by), 'imported')
        print(clean_sources(), 'whole edits deleted (all their sections decided)')
    elif a.cmd in ('recut', 'add-section'):
        lst = lambda x: None if x is None else [y.strip() for y in x.split(',') if y.strip()]
        if a.cmd == 'recut':
            r = recut(a.id, a.s, a.e, lst(a.serves), lst(a.themes), not a.no_snap, a.entry, a.show)
        else:
            r = add_section(a.id, a.s, a.e, a.like, lst(a.serves), lst(a.themes), not a.no_snap, a.entry)
        print(json.dumps(r, ensure_ascii=False, indent=1))
    elif a.cmd == 'timeline':
        man = manifest(staged_dir())
        for src in man.get('sources') or []:
            if src.get('status') != 'done':
                print(src['source_id'], src.get('handle'), (src.get('title') or '')[:60], 'items', src.get('items'),
                      [os.path.join(staged_dir(), x) for x in src.get('timelines') or []])
    elif a.cmd == 'clean-sources':
        print(clean_sources(), 'whole edits deleted')
    elif a.cmd == 'push-state':
        print(push_state())
    elif a.cmd == 'eligible':
        el = eligible_topics()
        print(json.dumps({'eligible': el, 'next': choose_topic()}) if a.json else '\n'.join(el))
    elif a.cmd == 'assemble':
        r = assemble(a.topic, a.out, a.work, a.mark_used, pick=a.pick, look=a.look)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        sys.exit(0 if r.get('ok') else 2)
    elif a.cmd == 'mark':
        mark(rj(a.result, {}))
        print('marked')
    elif a.cmd == 'status':
        print(library_report())
    elif a.cmd == 'remove':
        print(remove_items(set(filter(None, a.ids.split(','))), a.by, a.why), 'removed')
    elif a.cmd == 'rescreen':
        print(json.dumps(rescreen(a.apply), ensure_ascii=False, indent=1))
    elif a.cmd == 'recast':
        print(json.dumps(recast(set(filter(None, (a.ids or '').split(','))) or None), ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main()
