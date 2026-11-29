"""Delete staged ranking clips that are now in the live pool manifest (after a verified push --add; 2026-11-29 batch push).
Only ids present in output/edit-pools/ranking/pool/clips.json are deleted; anything else stays."""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S = os.path.join(ROOT, 'output', 'edit-pools', '_staged', 'ranking', 'clips')
d = json.load(open(os.path.join(ROOT, 'output', 'edit-pools', 'ranking', 'pool', 'clips.json'), encoding='utf-8'))
items = d.get('items', d) if isinstance(d, dict) else d
ids = {i.get('id') for i in (items if isinstance(items, list) else items.values())}
gone, kept = 0, []
for f in os.listdir(S) if os.path.isdir(S) else []:
    if f.rsplit('.', 1)[0] in ids:
        os.remove(os.path.join(S, f))
        gone += 1
    else:
        kept.append(f)
print(json.dumps({'deleted': gone, 'kept': kept}))
