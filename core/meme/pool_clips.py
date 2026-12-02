#!/usr/bin/env python3
"""
Stem-meme clips from the edit pools (no YouTube download).

2026-12-02: GitHub runners cannot download from YouTube (since ~11-25), so clip_finder.py found nothing and the stem
fallback failed with the song already in hand ("No video today: every type failed"). The daily job pulls the sound /
slow-mo pools (release edit-pools, scripts/edit-pools-store.js) into $EDIT_POOL_DIR before the render: their clips are
anime, safety-gated and reviewed. This builds a clip_finder-style manifest from them: tiles (dance / cool / fight / cute,
one source video each) and drop-edit shots, clips of the song's own anime first (source title names the source or
an alias), the clips of recent stem videos last.

    python core/meme/pool_clips.py --out-dir work/clips [--pool-dir output/edit-pools] [--source "Jujutsu Kaisen"]
        [--aliases "jjk,gojo"] [--used used.json] [--tiles 12] [--edit 8] [--seed N]

Prints one line: {"ok": true, "count": N, "manifest": "...", "source": name|null, "matched": M, "edit_count": E, "pool": true}
(source only when >= 4 tiles match the song's anime). The clip files stay in the pool dir (read only).
"""
import argparse
import json
import os
import random
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VIBES = ('dance', 'cool', 'fight', 'cute')
BAD_STATUS = {'rejected', 'cine_reject'}


def vibe_of(item, preset):
    tags = set(item.get('tags') or [])
    if tags & {'fight', 'action'}:
        return 'fight'
    if tags & {'dance', 'performance'}:
        return 'dance'
    if 'cute' in tags:
        return 'cute'
    if 'aura' in tags:
        return 'cool'
    return 'cute' if preset == 'slowmo' else 'cool'   # slow-mo close-ups are the soft / pretty shots


def safe(item):
    s = item.get('safety')
    if isinstance(s, dict):
        return s.get('gate', 'pass') == 'pass'
    return s in (None, 'pass')


def load_pool(pool_dir):
    out = []
    for preset in ('sound', 'slowmo'):
        pdir = os.path.join(pool_dir, preset)
        if not os.path.isdir(pdir):
            continue
        for vibe in sorted(os.listdir(pdir)):
            vd = os.path.join(pdir, vibe)
            try:
                with open(os.path.join(vd, 'clips.json'), encoding='utf-8') as f:
                    items = json.load(f).get('items') or []
            except (OSError, ValueError):
                continue
            for it in items:
                if it.get('status') in BAD_STATUS or not it.get('reviewed') or not safe(it) or not it.get('file'):
                    continue
                if str(it.get('source_kind') or 'anime') != 'anime' or float(it.get('anime') or 1.0) < 0.5:
                    continue
                p = os.path.join(vd, str(it['file']).replace('\\', '/'))
                if not os.path.isfile(p) or os.path.getsize(p) < 10000:
                    continue
                out.append((preset, it, os.path.abspath(p)))
    return out


def matcher(source, aliases):
    names = [n.strip().lower() for n in [source or ''] + list(aliases or []) if n and len(n.strip()) >= 4]
    if not names:
        return lambda title: False
    rx = re.compile('|'.join(r'(?<![a-z0-9])' + re.escape(n) + r'(?![a-z0-9])' for n in names))
    return lambda title: bool(rx.search(str(title or '').lower()))


def entry(preset, it, path, vibe):
    dur = float(it.get('duration') or 0)
    return {
        'path': path, 'source_id': it.get('source_id') or it.get('id'), 'source_title': it.get('source_title') or '',
        'source_channel': it.get('source_channel') or '', 'source_channel_id': it.get('source_channel_id') or '',
        'theme': 'anime', 'vibe': vibe, 'views': it.get('views') or 0, 'start': 0.0, 'end': round(dur, 2),
        'duration': round(dur, 2), 'peak': it.get('peak') if it.get('peak') is not None else round(dur / 2, 2),
        'hits': it.get('hits') or [], 'score': float(it.get('score') or 0.5), 'has_face': bool(it.get('faces')),
        'has_caption': False, 'motion': it.get('motion') or 0, 'width': it.get('width'), 'height': it.get('height'),
        'content_box': it.get('content_box') or [0, 0, 1, 1], 'has_audio': bool(it.get('has_audio')),
        'sfx_hits': it.get('sfx_hits') or [], 'sfx_score': float(it.get('sfx_score') or 0),
        'pool_clip': f"{preset}/{it.get('id')}",
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out-dir', required=True)
    ap.add_argument('--pool-dir', default=os.environ.get('EDIT_POOL_DIR') or 'output/edit-pools')
    ap.add_argument('--source', default='')
    ap.add_argument('--aliases', default='')
    ap.add_argument('--used', default='')
    ap.add_argument('--tiles', type=int, default=12)
    ap.add_argument('--edit', type=int, default=8)
    ap.add_argument('--seed', type=int, default=None)
    a = ap.parse_args()
    pool_dir = a.pool_dir if os.path.isabs(a.pool_dir) else os.path.join(ROOT, a.pool_dir)
    rng = random.Random(a.seed)
    os.makedirs(a.out_dir, exist_ok=True)
    manifest = os.path.join(a.out_dir, 'clips.json')
    used = set()
    if a.used and os.path.exists(a.used):
        try:
            u = json.load(open(a.used, encoding='utf-8'))
            used = set(u if isinstance(u, list) else u.keys() if isinstance(u, dict) else [])
        except (OSError, ValueError):
            pass
    pool = load_pool(pool_dir)
    is_match = matcher(a.source, [x for x in a.aliases.split(',') if x])
    rows = []
    for preset, it, p in pool:
        m = is_match(it.get('source_title'))
        sid = it.get('source_id') or it.get('id')
        # rank: the song's anime first, then not in a recent stem video, then the pool score with a random jitter
        key = (not m, sid in used, -(float(it.get('score') or 0.5) + rng.random() * 0.4))
        rows.append((key, preset, it, p, m))
    rows.sort(key=lambda r: r[0])
    tiles, edit, tile_src, edit_src = [], [], set(), {}
    per_vibe = max(1, a.tiles // len(VIBES))
    def free(r, want=None):
        sid = r[2].get('source_id') or r[2].get('id')
        return sid not in tile_src and float(r[2].get('duration') or 0) >= 1.8 and (want is None or vibe_of(r[2], r[1]) == want)

    for want in VIBES:   # tiles: clips long enough to loop over a section, one per source video
        for _ in range(per_vibe):
            r = next((r for r in rows if free(r, want)), None)
            if r is None or not r[4]:
                # the song's anime cannot fill this vibe: a spare clip of the anime before another show (as clip_finder)
                r2 = next((r for r in rows if r[4] and free(r)), None)
                if r2 is not None:
                    tiles.append(dict(entry(r2[1], r2[2], r2[3], want), matched=True, vibe_fallback=True))
                    tile_src.add(r2[2].get('source_id') or r2[2].get('id'))
                    continue
            if r is None:
                break
            tiles.append(dict(entry(r[1], r[2], r[3], want), matched=r[4]))
            tile_src.add(r[2].get('source_id') or r[2].get('id'))
    if len(tiles) < 4:   # a vibe the pool cannot fill: any long-enough clip of another video
        for key, preset, it, p, m in rows:
            sid = it.get('source_id') or it.get('id')
            if len(tiles) >= 4:
                break
            if sid not in tile_src and float(it.get('duration') or 0) >= 1.2:
                tiles.append(dict(entry(preset, it, p, vibe_of(it, preset)), matched=m, vibe_fallback=True))
                tile_src.add(sid)
    tile_paths = {t['path'] for t in tiles}
    # drop edit: the song's anime first, then high-motion sound-pool shots; <= 2 per source video
    for key, preset, it, p, m in sorted(rows, key=lambda r: (r[0][0], r[1] != 'sound') + r[0][1:]):
        if len(edit) >= a.edit:
            break
        sid = it.get('source_id') or it.get('id')
        if p in tile_paths or edit_src.get(sid, 0) >= 2:
            continue
        edit.append(dict(entry(preset, it, p, vibe_of(it, preset)), matched=m))
        edit_src[sid] = edit_src.get(sid, 0) + 1
    matched = sum(1 for t in tiles if t['matched'])
    src = a.source if a.source and matched >= 4 else None
    with open(manifest, 'w', encoding='utf-8') as f:
        json.dump({'source': {'name': src, 'kind': 'anime', 'pool': True} if src else None, 'song': None,
                   'clips': tiles, 'edit': edit}, f, ensure_ascii=False, indent=1)
    per = {v: sum(1 for t in tiles if t['vibe'] == v) for v in VIBES}
    ok = len(tiles) >= 4
    line = {'ok': ok, 'count': len(tiles), 'manifest': manifest, 'vibes': per, 'source': src, 'matched': matched,
            'edit_count': len(edit), 'aligned_count': 0, 'pool': True, 'pool_clips': len(pool)}
    if not ok:
        line['reason'] = f'pool clips: {len(tiles)} tiles from {len(pool)} usable pool clips in {pool_dir}'
    print(json.dumps(line))
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
