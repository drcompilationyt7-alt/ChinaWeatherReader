#!/usr/bin/env python3
"""
Artist clip packs for stem edits (owner 2026-12-06: a stem edit shows the actual band / group / singer; anime only for anime
openings, VTubers and animated music videos). GitHub runners cannot download from YouTube, so the PC builds the packs:

    python scripts/stem_artist_pack.py --source PSY [--aliases "psy,싸이"] [--song-name "gangnam style"] [--dry]
    python scripts/stem_artist_pack.py --all      # every real-artist stem song in pipeline/meme-pipeline.js without a pack

Per artist: core/meme/clip_finder.py in source mode (the artist's own videos only: dance / cool / fight / cute tiles +
edit shots, safety-gated) -> a contact sheet to review -> <slug>.tar on the release stem-artist-clips -> the entry in
config/stem-artist-packs.json (commit it) -> the local copy is deleted (no large local pools).
Low priority, 2 workers (owner PC budget).
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = os.path.join(ROOT, 'config', 'stem-artist-packs.json')
TAG = 'stem-artist-clips'
REPO = 'drcompilationyt7-alt/ChinaWeatherReader'
COOKIES = os.environ.get('YT_COOKIES', os.path.expanduser('~/yt-cookies.txt'))


# clips that do not show the artist: dance classes / covers / practice of other dancers, fan edits, flash mobs, parodies
NOT_ARTIST = re.compile(r'practice|choreograph|안무|cover|mirror|거울|flash ?mob|multifandom|fmv|fan ?edit|humor|parody|'
                        r'transformers|class|tutorial|reaction|시안|lesson|kids|challenge|tiktok|edit audio|lyrics|workout|fitness|diet|zumba', re.I)


def artist_clip(c, names):
    t = (c.get('source_title') or '')
    ch = (c.get('source_channel') or '').lower()
    bare = t.lower()
    for n in names:   # 'Stray Kids' is not a kids video
        bare = bare.replace(n, ' ')
    if NOT_ARTIST.search(bare):
        return False
    hay = f'{t.lower()} | {ch}'
    return any(re.search(r'(?<![a-z0-9])' + re.escape(n) + r'(?![a-z0-9])', hay) for n in names)


def slug(s):
    return re.sub(r'[^a-z0-9]+', '-', s.lower()).strip('-') or 'artist'


def load_cfg():
    try:
        with open(CFG, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {'about': 'Artist clip packs for stem edits (scripts/stem_artist_pack.py; release stem-artist-clips). '
                         'Keyed by the song source in lower case.', 'packs': {}}


def save_cfg(cfg):
    with open(CFG, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
        f.write('\n')


def artist_songs():
    """real-artist stem songs (kind group, not YOASOBI / Ado) from the meme pipeline's list"""
    out = subprocess.run(['node', '-e', "const m=require('./pipeline/meme-pipeline.js');console.log(JSON.stringify(m.SONGS))"],
                         cwd=ROOT, capture_output=True, text=True, encoding='utf-8', check=True).stdout
    songs = json.loads(out.strip().splitlines()[-1])
    by = {}
    for s in songs:
        if s.get('kind') == 'anime' or not s.get('source') or s.get('visual') in ('animated', 'vtuber'):
            continue
        if s['source'].lower() in ('yoasobi', 'ado'):
            continue
        by.setdefault(s['source'], {'aliases': set(), 'songs': []})
        by[s['source']]['aliases'].update(a for a in (s.get('aliases') or []))
        by[s['source']]['songs'].append(s['name'])
    for src, info in by.items():   # a song title is not the artist's name (it lets covers / fan edits through)
        info['aliases'] = {x for x in info['aliases'] if x.lower() not in {n.lower() for n in info['songs']}}
    return by


def gh(*args):
    env = dict(os.environ)
    if not env.get('GH_TOKEN'):
        env['GH_TOKEN'] = subprocess.run(['gh', 'auth', 'token', '--user', 'drcompilationyt7-alt'], capture_output=True, text=True).stdout.strip()
    return subprocess.run(['gh', *args], capture_output=True, text=True, env=env)


def build(source, aliases, song_name, dry=False):
    sl = slug(source)
    out = os.path.join(ROOT, 'output', 'stem-artist', sl)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out, exist_ok=True)
    py = sys.executable
    cmd = [py, os.path.join(ROOT, 'core', 'meme', 'clip_finder.py'), '--out-dir', out, '--source', source, '--source-kind', 'group',
           '--aliases', ','.join(aliases), '--vibes', 'dance:5,cool:5,fight:5,cute:5', '--edit', '12', '--workers', '2',
           '--sheet', os.path.join(out, 'sheet.png'), '--budget', '1500']
    if os.path.exists(COOKIES):
        cmd += ['--cookies', COOKIES]
    if song_name:
        cmd += ['--song-name', song_name]
    print(f'[{source}] clip_finder ...', flush=True)
    r = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    line = (r.stdout.strip().splitlines() or ['{}'])[-1]
    try:
        res = json.loads(line)
    except Exception:
        res = {}
    mf = os.path.join(out, 'clips.json')
    if not os.path.exists(mf):
        print(f'[{source}] FAILED: {(r.stderr or line)[-300:]}')
        return None
    with open(mf, encoding='utf-8') as f:
        m = json.load(f)
    names = [n.lower() for n in [source] + list(aliases) if len(n) >= 3]
    c0, e0 = m.get('clips') or [], m.get('edit') or []
    clips = [c for c in c0 if artist_clip(c, names)]
    edit = [c for c in e0 if artist_clip(c, names)]
    for c in c0 + e0:
        if c not in clips and c not in edit:
            print(f'[{source}] dropped (not the artist): {c.get("source_channel")} | {(c.get("source_title") or "")[:70]}')
    m['clips'], m['edit'] = clips, edit
    if len(clips) < 4:
        print(f'[{source}] only {len(clips)} tiles, no pack (clip_finder: {(r.stderr or "").strip()[-400:]})')
        return None
    for c in clips + edit:
        c['path'] = os.path.basename(c['path'])
    m['song'] = None
    with open(mf, 'w', encoding='utf-8') as f:
        json.dump(m, f, ensure_ascii=False, indent=1)
    print(f'[{source}] {len(clips)} tiles, {len(edit)} edit shots; sheet {os.path.join(out, "sheet.png")}')
    if dry:
        return {'dir': out}
    return publish(source, out)


def publish(source, out, drop=()):
    """tar a reviewed pack dir (minus the dropped clip files) -> release + config, delete the local copy"""
    sl = os.path.basename(os.path.normpath(out))
    mf = os.path.join(out, 'clips.json')
    with open(mf, encoding='utf-8') as f:
        m = json.load(f)
    drop = set(drop)
    m['clips'] = [c for c in m.get('clips') or [] if c['path'] not in drop]
    m['edit'] = [c for c in m.get('edit') or [] if c['path'] not in drop]
    clips, edit = m['clips'], m['edit']
    if len(clips) < 4:
        print(f'[{source}] only {len(clips)} tiles after review, not published')
        return None
    with open(mf, 'w', encoding='utf-8') as f:
        json.dump(m, f, ensure_ascii=False, indent=1)
    tar = os.path.join(ROOT, 'output', 'stem-artist', f'{sl}.tar')
    with tarfile.open(tar, 'w') as t:
        t.add(mf, arcname='clips.json')
        for c in clips + edit:
            t.add(os.path.join(out, c['path']), arcname=c['path'])
    if gh('release', 'view', TAG, '--repo', REPO).returncode != 0:
        gh('release', 'create', TAG, '--repo', REPO, '--title', 'Stem artist clip packs', '--notes',
           'Artist footage for stem edits (scripts/stem_artist_pack.py).', '--prerelease')
    u = gh('release', 'upload', TAG, tar, '--repo', REPO, '--clobber')
    if u.returncode != 0:
        print(f'[{source}] upload failed: {u.stderr[-200:]}')
        return None
    cfg = load_cfg()
    cfg['packs'][source.lower()] = {'asset': f'{sl}.tar', 'source': source, 'tiles': len(clips), 'edit': len(edit)}
    save_cfg(cfg)
    shutil.rmtree(out, ignore_errors=True)
    os.remove(tar)
    print(f'[{source}] uploaded {sl}.tar, config updated, local copy deleted')
    return cfg['packs'][source.lower()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--source')
    ap.add_argument('--aliases', default='')
    ap.add_argument('--song-name', default='')
    ap.add_argument('--all', action='store_true')
    ap.add_argument('--dry', action='store_true', help='build + contact sheet only, no upload')
    ap.add_argument('--pause', type=int, default=0, help='with --all: minutes to wait between artists')
    ap.add_argument('--only', default='', help='with --all: comma list of sources to build')
    ap.add_argument('--publish', help='upload a reviewed --dry pack dir (output/stem-artist/<slug>) for --source')
    ap.add_argument('--drop', default='', help='with --publish: clip files to leave out, e.g. clip_003.mp4,edit_004.mp4')
    a = ap.parse_args()
    if a.publish:
        publish(a.source, a.publish, [x.strip() for x in a.drop.split(',') if x.strip()])
    elif a.all:
        have = load_cfg()['packs']
        for src, info in artist_songs().items():
            if src.lower() in have or (a.only and src.lower() not in [x.strip().lower() for x in a.only.split(',')]):
                continue
            build(src, sorted(info['aliases']), info['songs'][0], a.dry)
            if a.pause:   # YouTube rate-limits the PC after ~3 artists in a row
                print(f'pausing {a.pause} min', flush=True)
                time.sleep(a.pause * 60)
    elif a.source:
        build(a.source, [x.strip() for x in a.aliases.split(',') if x.strip()], a.song_name, a.dry)
    else:
        ap.error('--source or --all')


if __name__ == '__main__':
    main()
