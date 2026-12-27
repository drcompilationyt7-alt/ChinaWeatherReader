/**
 * Durable store of the sound / slowmo vibe pools (core/edit/refs/pool-format.md): a GitHub RELEASE, not git (the media
 * is GBs) and not an Actions cache (evictable). One tar per vibe (<preset>/<vibe>/: the manifests, every json, and only
 * the media files the manifests reference; "sheets" left out) + index.json. A vibe tar above PART_MB (1500 MB) is
 * uploaded as parts pool-<preset>-<vibe>.tar.part00, .part01 ... (each well under the 2 GiB per-file release limit);
 * pull concatenates them again.
 *
 *   node scripts/edit-pools-store.js pull [--dir DIR] [--manifests-only] [--preset P]
 *                                  download what changed since the last pull into DIR
 *                                  (--manifests-only: extract only clips/sounds/vibe .json, no media; for CI shards)
 *   node scripts/edit-pools-store.js push [--dir DIR] [--preset P]   upload every vibe dir of DIR (or only preset P), remove
 *                                  release assets of vibes (of that preset) that are gone and stale parts
 *   node scripts/edit-pools-store.js push ... --prune-local   after the upload, VERIFY every uploaded file on the release
 *                                  (size + sha256: the API digest, else a download-back) and only then delete the local
 *                                  media of that vibe that went into the tar (except a 3-clip sample; every .json stays),
 *                                  plus DIR/_src and _lib; manifests / index.json / the blocklist stay (owner storage rule 2026-10-13)
 *   node scripts/edit-pools-store.js push --add [--preset P] [--prune-local]   (owner rule 2026-11-11) upload ONLY the media
 *                                  the release does not have yet (vibe/store-files.json lists what it has) as an add-on tar
 *                                  pool-<preset>-<vibe>.add-<stamp>.tar with every json; nothing is deleted on the release;
 *                                  --prune-local then deletes ALL local media of the vibe (no sample). A plain (full) push
 *                                  refuses when media the release has are missing locally, and consolidates the add-ons.
 *   node scripts/edit-pools-store.js push --add --preset ranking --replace clips/a.mp4,clips/b.mp4 [--prune-local]
 *                                  (2026-12-03) also re-upload these media although the release has them (a trimmed clip:
 *                                  the end credit cut away); pull extracts the add-ons after the base tar, oldest first, so
 *                                  the newer copy wins. Nothing is deleted on the release; the old bytes stay in the old tar.
 *   Ranking (2026-12-03, owner: "cut those out already when you upload the clips"): before any ranking --add push,
 *   core/edit/ranking_pool.py tail-check refuses the push when a new clip still ends on the editor's end credit / tag card.
 *   node scripts/edit-pools-store.js list
 *
 * DIR = $EDIT_POOL_DIR (default output/edit-pools). Release tag = $EDIT_POOLS_TAG (default "edit-pools").
 * Auth: gh with GH_TOKEN (the workflows pass GH_PAT / the job token; nothing is written to disk). Locally:
 * GH_TOKEN=$(gh auth token -u <owner account>) node scripts/edit-pools-store.js push --preset sound --prune-local
 */
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { execFileSync } = require('child_process');

const ROOT = path.join(__dirname, '..');
const TAG = process.env.EDIT_POOLS_TAG || 'edit-pools';
const args = process.argv.slice(2);
const cmd = args[0];
const opt = k => (args.includes(k) ? args[args.indexOf(k) + 1] : null);
const dir = path.resolve(ROOT, opt('--dir') || process.env.EDIT_POOL_DIR || 'output/edit-pools');
const onlyPreset = opt('--preset');
const PART = Number(process.env.EDIT_POOLS_PART_MB || 1500) * 1048576;
const repoSlug = process.env.GITHUB_REPOSITORY || (() => {
  try {
    const u = execFileSync('git', ['remote', 'get-url', 'origin'], { cwd: ROOT, encoding: 'utf8' }).trim();
    const m = /github\.com[/:]([^/]+\/[^/.]+)/.exec(u);
    return m ? m[1] : null;
  } catch { return null; }
})();
const repo = repoSlug ? ['--repo', repoSlug] : [];
const env = { ...process.env, GH_TOKEN: process.env.GH_PAT || process.env.GH_TOKEN || process.env.GITHUB_TOKEN || '' };
if (!env.GH_TOKEN) delete env.GH_TOKEN;   // local: the gh login
const gh = (a, o = {}) => execFileSync('gh', a, { cwd: ROOT, env, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024, stdio: ['ignore', 'pipe', 'pipe'], ...o });
// upload with retries. 2026-11-04: --clobber deleted the live asset BEFORE the upload, and a 408 timeout left
// pool-ranking-pool.tar missing from the live release. Now the file goes up as '<name>.new' first; only after that
// upload succeeded is the old asset deleted and the new one renamed (REST PATCH) - a failed upload leaves the live pool intact.
function uploadRaw(file) {
  for (let k = 1; ; k++) {
    try { return gh(['release', 'upload', TAG, file, ...repo, '--clobber']); } catch (e) {
      if (k >= 4) throw e;
      console.warn(`upload ${path.basename(file)} failed (try ${k}/4): ${String(e.stderr || e.message).trim().split('\n').pop()}; retry in ${20 * k} s`);
      execFileSync(process.execPath, ['-e', `setTimeout(() => {}, ${20000 * k})`]);
    }
  }
}
function upload(file) {
  const base = path.basename(file);
  if (!repoSlug) return uploadRaw(file);        // no slug for the REST rename: the old clobber upload
  const staged = path.join(path.dirname(file), `${base}.new`);
  fs.renameSync(file, staged);
  try { uploadRaw(staged); } finally { fs.renameSync(staged, file); }
  const list = assets() || [];
  const neu = list.find(a => a.name === `${base}.new`);
  if (!neu) throw new Error(`upload ${base}: '${base}.new' not on the release after the upload`);
  if (list.some(a => a.name === base)) gh(['release', 'delete-asset', TAG, base, ...repo, '--yes']);
  const id = neu.apiUrl ? String(neu.apiUrl).split('/').pop() : neu.id;
  gh(['api', '-X', 'PATCH', `repos/${repoSlug}/releases/assets/${id}`, '-f', `name=${base}`]);
  console.log(`uploaded ${base} (as ${base}.new, then swapped)`);
}
const STAMP = path.join(dir, '.store-stamp.json');
const manifestsOnly = args.includes('--manifests-only');
const pruneLocal = args.includes('--prune-local');
const PRESETS = ['sound', 'slowmo', 'ranking'];   // ranking: one 'vibe' dir ranking/pool (clips.json + clips/), 2026-10-25
// Windows: the system bsdtar (Git's GNU tar reads "C:" in a path as a remote host)
const WIN_TAR = path.join(process.env.SystemRoot || 'C:/Windows', 'System32', 'tar.exe');
const TAR = process.platform === 'win32' && fs.existsSync(WIN_TAR) ? WIN_TAR : 'tar';
const ASSET_RE = /^pool-([a-z0-9]+)-(.+?)\.tar(?:\.part(\d+))?$/;
// Add-ons (owner 2026-11-11: "only push new stuff and then delete every time u upload"): push --add uploads only the media
// the release does not have yet, as pool-<preset>-<vibe>.add-<YYYYMMDD-HHMMSS>.tar (+ every json of the vibe); pull
// extracts the base tar, then every add-on in name order (newer manifests win). A full push consolidates: the base tar
// then holds everything and the add-ons are deleted.
const ADD_RE = /^pool-([a-z0-9]+)-(.+?)\.add-(\d{8}-\d{6})\.tar$/;
function parseAsset(name) {
  const a = ADD_RE.exec(name);
  if (a) return { preset: a[1], vibe: a[2], add: a[3] };
  const m = ASSET_RE.exec(name);
  return m ? { preset: m[1], vibe: m[2], part: m[3] } : null;
}
// in each vibe dir: the vibe-relative media paths that are on the release (base tar + add-ons), written by every push
const STORE_FILES = 'store-files.json';
const addMode = args.includes('--add');
const replaceList = (opt('--replace') || '').split(',').map(x => x.trim().replace(/\\/g, '/')).filter(Boolean);
// ranking pre-push check (owner 2026-12-03): no new clip may still end on the editor's end credit / tag card
function rankingTailCheck() {
  const venv = 'C:/Users/Home/AppData/Local/Temp/acapvenv/Scripts/python.exe';
  const py = process.env.RANKING_PY || (process.platform === 'win32' ? (fs.existsSync(venv) ? venv : 'python') : 'python3');
  const ids = replaceList.map(f => path.basename(f).replace(/\.[^.]+$/, '')).join(',');
  try {
    const out = execFileSync(py, [path.join(ROOT, 'core', 'edit', 'ranking_pool.py'), 'tail-check', ...(ids ? ['--ids', ids] : [])],
      { cwd: ROOT, env: { ...process.env, EDIT_POOL_DIR: dir, PYTHONIOENCODING: 'utf-8' }, encoding: 'utf8', maxBuffer: 16 * 1048576,
        stdio: ['ignore', 'pipe', 'pipe'], timeout: 3600 * 1000 });
    console.log(out.trim());
  } catch (e) {
    const o = String(e.stdout || '');
    if (e.status === 1 && /REFUSE/.test(o)) {
      throw new Error(`ranking tail-check: a new clip still ends on the editor's tag card; nothing pushed\n${o.trim()}`);
    }
    console.warn(`::warning::ranking tail-check could not run (${String(e.stderr || e.message).trim().split('\n').pop()}): pushing without it`);
  }
}
const readJson = (p, d) => { try { return JSON.parse(fs.readFileSync(p, 'utf8')); } catch { return d; } };

const sleepS = s => execFileSync(process.execPath, ['-e', `setTimeout(() => {}, ${s * 1000})`]);
// 2026-11-18: GitHub answered one asset download with HTTP 502 (morning) and 'release not found' (afternoon); one failed
// request aborted the whole pull, so BOTH daily runs saw sound 0 / slow-mo 0 and could only make a stem edit. Every
// release read is retried now (20 / 40 / 60 s apart).
function ghRetry(a, what) {
  for (let k = 1; ; k++) {
    try { return gh(a); } catch (e) {
      if (k >= 4) throw e;
      console.warn(`${what} failed (try ${k}/4): ${String(e.stderr || e.message).trim().split('\n').pop()}; retry in ${20 * k} s`);
      sleepS(20 * k);
    }
  }
}
function download(name, dest) {
  return ghRetry(['release', 'download', TAG, ...repo, '--pattern', name, '--dir', dest, '--clobber'], `download ${name}`);
}
function assets() {
  try { return JSON.parse(ghRetry(['release', 'view', TAG, ...repo, '--json', 'assets'], 'release view')).assets || []; } catch { return null; }
}
/** release assets from the REST API (has the sha256 "digest" GitHub computes for every upload) */
function apiAssets() {
  try {
    const r = JSON.parse(gh(['api', `repos/${repoSlug}/releases/tags/${TAG}`]));
    return r.assets || [];
  } catch { return []; }
}
function vibes() {
  const out = [];
  for (const preset of PRESETS) {
    if (onlyPreset && preset !== onlyPreset) continue;
    const p = path.join(dir, preset);
    if (!fs.existsSync(p)) continue;
    for (const v of fs.readdirSync(p)) if (fs.statSync(path.join(p, v)).isDirectory()) out.push({ preset, vibe: v });
  }
  return out;
}
function sha256File(f) {
  const h = crypto.createHash('sha256');
  const fd = fs.openSync(f, 'r');
  const buf = Buffer.alloc(16 * 1048576);
  try { let n; while ((n = fs.readSync(fd, buf, 0, buf.length, null)) > 0) h.update(buf.subarray(0, n)); } finally { fs.closeSync(fd); }
  return h.digest('hex');
}
function concat(parts, out) {
  const fd = fs.openSync(out, 'w');
  const buf = Buffer.alloc(16 * 1048576);
  try {
    for (const p of parts) {
      const fi = fs.openSync(p, 'r');
      try { let n; while ((n = fs.readSync(fi, buf, 0, buf.length, null)) > 0) fs.writeSync(fd, buf, 0, n); } finally { fs.closeSync(fi); }
      fs.rmSync(p, { force: true });
    }
  } finally { fs.closeSync(fd); }
}
function split(file, size) {
  const total = fs.statSync(file).size;
  if (total <= size) return [file];
  const parts = [];
  const fi = fs.openSync(file, 'r');
  const buf = Buffer.alloc(16 * 1048576);
  try {
    for (let k = 0, off = 0; off < total; k++) {
      const pf = `${file}.part${String(k).padStart(2, '0')}`;
      const fo = fs.openSync(pf, 'w');
      let left = Math.min(size, total - off);
      try {
        while (left > 0) {
          const n = fs.readSync(fi, buf, 0, Math.min(buf.length, left), off);
          fs.writeSync(fo, buf, 0, n);
          off += n; left -= n;
        }
      } finally { fs.closeSync(fo); }
      parts.push(pf);
    }
  } finally { fs.closeSync(fi); }
  fs.rmSync(file, { force: true });
  return parts;
}
/** files of one vibe that go into its tar: every json + the media its manifests reference (no orphans, no sheets) */
function vibeFiles(preset, vibe, known = new Set()) {
  const vd = path.join(dir, preset, vibe);
  const rel = f => `${preset}/${vibe}/${f}`.replace(/\\/g, '/');
  const out = new Set();
  const walk = (d, r) => {
    for (const f of fs.readdirSync(d)) {
      if (r === '' && f === 'sheets') continue;
      const p = path.join(d, f);
      if (fs.statSync(p).isDirectory()) walk(p, r + f + '/');
      else if (f.endsWith('.json')) out.add(rel(r + f));
    }
  };
  walk(vd, '');
  const missing = [];
  for (const kind of ['clips', 'sounds']) {
    let m = null;
    try { m = JSON.parse(fs.readFileSync(path.join(vd, `${kind}.json`), 'utf8')); } catch { continue; }
    for (const it of m.items || []) {
      let f = it.file ? String(it.file).replace(/\\/g, '/') : null;
      if (kind === 'sounds') {   // songs: the vibe's own sounds/<id>.* copy (the manifest 'file' is an owner-PC path)
        const sd = path.join(vd, 'sounds');
        const h = fs.existsSync(sd) ? fs.readdirSync(sd).find(x => x.startsWith(it.id + '.') && !x.endsWith('.json')) : null;
        f = h ? `sounds/${h}` : null;
      }
      if (!f || path.isAbsolute(f) || /^[A-Za-z]:/.test(f)) continue;
      if (it.status === 'cine_reject') continue;   // slow-mo: the planner's hard gates reject it (never shown): manifest row only
      if (fs.existsSync(path.join(vd, f))) out.add(rel(f)); else if (it.status !== 'rejected') missing.push(f);
    }
  }
  const gone = missing.filter(f => !known.has(f));   // media already on the release (pruned locally) are expected to be missing
  if (gone.length) console.warn(`${preset}/${vibe}: ${gone.length} referenced media file(s) missing locally (e.g. ${gone.slice(0, 3).join(', ')})`);
  const res = [...out].sort();
  res.missing = missing;
  return res;
}

function pull() {
  const list = assets();
  if (!list) { console.log(`no release "${TAG}" yet: no pools (the daily job falls back to the stem edit)`); return; }
  fs.mkdirSync(dir, { recursive: true });
  let stamp = {};
  try { stamp = JSON.parse(fs.readFileSync(STAMP, 'utf8')); } catch {}
  const next = {};
  const groups = {};
  // EDIT_POOLS_SKIP=ranking: the daily run does not fetch a pool it cannot post (ranking posting off: ~2 GB, 55 assets)
  const skip = new Set(String(process.env.EDIT_POOLS_SKIP || '').split(',').map(s => s.trim()).filter(Boolean));
  for (const a of list) {
    const m = parseAsset(a.name);
    if (m && onlyPreset && m.preset !== onlyPreset) continue;
    if (m && skip.has(m.preset)) continue;
    const g = m ? `pool-${m.preset}-${m.vibe}.tar` : a.name;
    const grp = (groups[g] = groups[g] || { preset: m && m.preset, vibe: m && m.vibe, items: [], adds: [] });
    (m && m.add ? grp.adds : grp.items).push(a);
  }
  const tmp = path.join(dir, '.dl');
  let listed = [];   // every entry of the tars of the current vibe (store-files.json bootstrap below)
  const extract = tar => {
    const all = execFileSync(TAR, ['-tf', tar], { encoding: 'utf8', maxBuffer: 64 * 1048576 }).split(/\r?\n/).filter(Boolean);
    listed.push(...all);
    if (manifestsOnly) {
      const names = all.filter(n => /^[^/]+\/[^/]+\/(clips|sounds|vibe)\.json$/.test(n) || n.endsWith(`/${STORE_FILES}`));
      if (names.length) execFileSync(TAR, ['-xf', tar, '-C', dir, ...names]);
    } else execFileSync(TAR, ['-xf', tar, '-C', dir]);
  };
  const failed = [];
  // sound + slow-mo first (the daily pools), the big ranking pool last
  const order = Object.entries(groups).sort((x, y) => (x[1].preset === 'ranking') - (y[1].preset === 'ranking'));
  for (const [g, { preset, vibe, items, adds }] of order) {
    items.sort((x, y) => x.name.localeCompare(y.name));
    adds.sort((x, y) => x.name.localeCompare(y.name));
    const key = [...items, ...adds].map(a => `${a.name}:${a.size}:${a.updatedAt}`).join('|');
    const have = preset ? fs.existsSync(path.join(dir, preset, vibe, STORE_FILES)) : fs.existsSync(path.join(dir, g));   // no store-files.json yet: pull again (bootstrap)
    if (stamp[g] === key && have) { next[g] = key; continue; }
    const mb = [...items, ...adds].reduce((s, a) => s + a.size, 0) / 1048576;
    console.log(`pull ${g} (${mb.toFixed(0)} MB, ${items.length} file${items.length > 1 ? 's' : ''}${adds.length ? ` + ${adds.length} add-on(s)` : ''})`);
    try {
      pullGroup(g, preset, vibe, items, adds);
      next[g] = key;
    } catch (e) {
      // one pool that cannot be fetched never takes the others down; its stamp is not renewed, so the next pull redoes it
      failed.push(g);
      next[g] = 'failed';
      console.warn(`::warning::pull ${g} FAILED after retries: ${String(e.stderr || e.message).trim().split('\n').pop()} (the other pools go on)`);
    }
  }
  fs.rmSync(tmp, { recursive: true, force: true });
  if (!manifestsOnly) fs.writeFileSync(STAMP, JSON.stringify({ ...stamp, ...next }));
  console.log(`pools in ${dir}: ${vibes().map(v => `${v.preset}/${v.vibe}`).join(', ') || 'none'}${failed.length ? ` | FAILED: ${failed.join(', ')}` : ''}`);
  if (failed.length) process.exitCode = 1;

  function pullGroup(g, preset, vibe, items, adds) {
    fs.rmSync(tmp, { recursive: true, force: true });
    fs.mkdirSync(tmp, { recursive: true });
    for (const a of items) download(a.name, tmp);
    if (!preset) { fs.copyFileSync(path.join(tmp, g), path.join(dir, g)); return; }
    fs.rmSync(path.join(dir, preset, vibe), { recursive: true, force: true });   // the tars replace the vibe dir
    listed = [];
    if (items.length) {
      const tar = path.join(tmp, g);
      if (!(items.length === 1 && items[0].name === g)) concat(items.map(a => path.join(tmp, a.name)), tar);
      extract(tar);
      fs.rmSync(tar, { force: true });
    }
    for (const a of adds) {   // the add-ons, oldest first: new media + the newer manifests
      download(a.name, tmp);
      extract(path.join(tmp, a.name));
      fs.rmSync(path.join(tmp, a.name), { force: true });
    }
    // 2026-11-15: a vibe pushed before the add-on scheme (sound / slow-mo) has no store-files.json, so `push --add` refused and
    // every import re-uploaded the whole pool (slow-mo ~495 MB = ~18 min). The pulled tars list exactly the media the release
    // has: write it, so the next push can be an add-on (owner rule 2026-11-11: push only the new clips).
    const sf = path.join(dir, preset, vibe, STORE_FILES);
    const pre = `${preset}/${vibe}/`;
    if (!fs.existsSync(sf) && fs.existsSync(path.join(dir, preset, vibe))) {
      const media = [...new Set(listed.filter(n => n.startsWith(pre) && !n.endsWith('/') && !n.endsWith('.json')).map(n => n.slice(pre.length)))].sort();
      fs.writeFileSync(sf, JSON.stringify({ updated: new Date().toISOString(), bootstrap: 'pull', files: media }, null, 1));
      console.log(`${pre}${STORE_FILES}: bootstrapped from the release tars (${media.length} media file(s))`);
    }
  }
}

/** size + sha256 of every uploaded file against the release (API digest; without one, a download-back) */
function verifyUploaded(files) {
  const api = apiAssets();
  for (const f of files) {
    const name = path.basename(f);
    const a = api.find(x => x.name === name);
    const size = fs.statSync(f).size;
    const sha = sha256File(f);
    if (!a || Number(a.size) !== size) { console.error(`verify: ${name} size ${a && a.size} != ${size}`); return false; }
    if (a.digest) {
      if (String(a.digest).replace(/^sha256:/, '') !== sha) { console.error(`verify: ${name} digest mismatch`); return false; }
    } else {
      const back = path.join(dir, '.verify');
      fs.rmSync(back, { recursive: true, force: true });
      fs.mkdirSync(back, { recursive: true });
      gh(['release', 'download', TAG, ...repo, '--pattern', name, '--dir', back, '--clobber']);
      const ok = sha256File(path.join(back, name)) === sha;
      fs.rmSync(back, { recursive: true, force: true });
      if (!ok) { console.error(`verify: ${name} downloaded copy differs`); return false; }
    }
    console.log(`verified ${name} (${(size / 1048576).toFixed(0)} MB, sha256 ${sha.slice(0, 12)}${a.digest ? ', API digest' : ', download-back'})`);
  }
  return true;
}

function push() {
  const vs = vibes();
  if (addMode && vs.some(v => v.preset === 'ranking')) rankingTailCheck();
  if (!vs.length) throw new Error(`no pools in ${dir}${onlyPreset ? ` for preset ${onlyPreset}` : ''}`);
  try { gh(['release', 'view', TAG, ...repo]); } catch {
    gh(['release', 'create', TAG, ...repo, '--prerelease', '--title', 'Sound / slow-mo vibe pools (media, not in git)',
      '--notes', 'Pool media for the daily rotation (core/edit/refs/pool-format.md). Managed by scripts/edit-pools-store.js. Do not delete.']);
  }
  const keep = new Set(['index.json']);
  const verified = [];
  const tmp = path.join(dir, '.up');
  fs.rmSync(tmp, { recursive: true, force: true });
  fs.mkdirSync(tmp, { recursive: true });
  let total = 0;
  const onRel = assets() || [];
  const now = new Date();
  const ts = now.toISOString().replace(/[-:]/g, '').replace('T', '-').slice(0, 15);   // 20261112-213045
  for (const { preset, vibe } of vs) {
    const vd = path.join(dir, preset, vibe);
    const prefix = `${preset}/${vibe}/`;
    const sfPath = path.join(vd, STORE_FILES);
    const sfOld = fs.existsSync(sfPath) ? fs.readFileSync(sfPath, 'utf8') : null;
    const known = new Set((readJson(sfPath, {}).files) || []);
    const files = vibeFiles(preset, vibe, known);
    const media = files.filter(f => !f.endsWith('.json')).map(f => f.slice(prefix.length));
    let name = `pool-${preset}-${vibe}.tar`;
    let up = files;
    if (addMode) {
      if (!onRel.some(a => { const p = parseAsset(a.name); return p && !p.add && p.preset === preset && p.vibe === vibe; })) {
        throw new Error(`--add: no base tar of ${preset}/${vibe} on the release: push it once without --add`);
      }
      if (!sfOld) throw new Error(`--add: ${prefix}${STORE_FILES} missing (which media the release already has): pull the vibe, then push once without --add`);
      // 2026-12-27: GitHub adds ranking clips by itself at night. A push from a copy older than the newest add-on would put the old
      // manifest back and lose those clips: every add-on's name is the 'updated' time of the store-files.json it carries.
      const mine = String((readJson(sfPath, {}).updated) || '').replace(/[-:]/g, '').replace('T', '-').slice(0, 15);
      const newer = onRel.filter(a => { const p = parseAsset(a.name); return p && p.add && p.preset === preset && p.vibe === vibe; })
        .map(a => (/\.add-(\d{8}-\d{6})\.tar$/.exec(a.name) || [])[1]).filter(t => t && t > mine).sort();
      if (newer.length) throw new Error(`--add: the release has a newer add-on (${newer.pop()}) than this copy of ${preset}/${vibe} (${mine || 'unknown'}): `
        + `pull --manifests-only --preset ${preset} first, then import again and push`);
      const missingRep = replaceList.filter(f => !media.includes(f));
      if (missingRep.length) throw new Error(`--replace: not in the manifests / not local: ${missingRep.slice(0, 4).join(', ')}`);
      const neu = media.filter(f => !known.has(f) || replaceList.includes(f));
      name = `pool-${preset}-${vibe}.add-${ts}.tar`;
      fs.writeFileSync(sfPath, JSON.stringify({ updated: now.toISOString(), files: [...new Set([...known, ...neu])].sort() }, null, 1));
      up = [...new Set([...files.filter(f => f.endsWith('.json')), prefix + STORE_FILES, ...neu.map(f => prefix + f)])].sort();
      console.log(`add-on ${preset}/${vibe}: ${neu.length} new media file(s)${neu.length ? ` (${neu.slice(0, 4).join(', ')}${neu.length > 4 ? ' ...' : ''})` : ''}`);
    } else {
      // a full push REPLACES everything on the release: refuse when media the release has are missing here (pruned locally)
      const lost = files.missing.filter(f => known.has(f));
      if (lost.length) throw new Error(`full push of ${preset}/${vibe} would drop ${lost.length} media file(s) that are only on the release `
        + `(e.g. ${lost.slice(0, 3).join(', ')}): use --add, or pull the vibe first`);
      fs.writeFileSync(sfPath, JSON.stringify({ updated: now.toISOString(), files: media.sort() }, null, 1));
      up = [...new Set([...files, prefix + STORE_FILES])].sort();
    }
    const listFile = path.join(tmp, `${name}.list`);
    fs.writeFileSync(listFile, up.join('\n') + '\n');
    const tar = path.join(tmp, name);
    execFileSync(TAR, ['-cf', tar, '-C', dir, '-T', listFile]);
    fs.rmSync(listFile);
    // 2026-11-29: the new store-files.json goes INTO the tar, but on disk the old record stays until the upload has finished.
    // A push killed mid-upload (11-28) left the new record behind; the next --add then saw no new media, uploaded only the
    // manifests and --prune-local deleted 48 clips that were never on the release.
    const sfNew = fs.readFileSync(sfPath, 'utf8');
    if (sfOld === null) fs.rmSync(sfPath, { force: true }); else fs.writeFileSync(sfPath, sfOld);
    const bytes = fs.statSync(tar).size;
    total += bytes;
    const parts = addMode ? [tar] : split(tar, PART);
    for (const p of parts) keep.add(path.basename(p));
    console.log(`push ${name}: ${up.length} files, ${(bytes / 1048576).toFixed(0)} MB in ${parts.length} asset(s)`);
    for (const p of parts) (addMode ? uploadRaw : upload)(p);
    fs.writeFileSync(sfPath, sfNew);   // on the release now: record it
    if (pruneLocal) {
      // add-on: only media INSIDE this upload or already on the release before it may be deleted locally (2026-11-29)
      const upSet = new Set(up);
      const safe = addMode ? files.filter(f => upSet.has(f) || known.has(f.slice(prefix.length))) : files;
      if (verifyUploaded(parts)) verified.push({ preset, vibe, files: safe });
      else console.error(`prune: ${name} NOT verified on the release: local copy kept`);
    }
    for (const p of parts) fs.rmSync(p, { force: true });
  }
  // index.json is the sound / slow-mo vibe index: a ranking-only push never replaces it (2026-10-25)
  if (onlyPreset !== 'ranking' && fs.existsSync(path.join(dir, 'index.json'))) upload(path.join(dir, 'index.json'));
  const pushedVibes = new Set(vs.map(v => `${v.preset}/${v.vibe}`));
  // an add-on push only ADDS: nothing on the release is stale then
  for (const a of addMode ? [] : assets() || []) {
    if (keep.has(a.name)) continue;
    const m = parseAsset(a.name);
    // stale = an old part / single tar / add-on of a vibe pushed now (the full tar holds everything), or a vibe of the
    // pushed preset(s) that no longer exists locally
    const stale = m && (pushedVibes.has(`${m.preset}/${m.vibe}`) || (!onlyPreset || m.preset === onlyPreset) && !fs.existsSync(path.join(dir, m.preset, m.vibe)));
    if (stale) { console.log(`delete stale ${a.name}`); gh(['release', 'delete-asset', TAG, a.name, ...repo, '--yes']); }
  }
  fs.rmSync(tmp, { recursive: true, force: true });
  fs.rmSync(STAMP, { force: true });   // next pull re-checks sizes / dates
  console.log(`pushed ${(total / 1048576).toFixed(0)} MB for ${vs.length} vibe(s)`);
  if (pruneLocal) prune(verified);
}

function prune(verified) {
  let freed = 0;
  const sizeOf = f => { try { return fs.statSync(f).size; } catch { return 0; } };
  for (const { files } of verified) {
    const media = files.filter(f => !f.endsWith('.json'));
    // add-on pushes keep nothing (owner 2026-11-11: delete every time we upload); a full push keeps a 3-clip sample
    const sample = new Set(addMode ? [] : media.filter(f => /\/clips\//.test(f)).slice(0, 3));
    for (const f of media) {
      if (sample.has(f)) continue;
      const p = path.join(dir, f);
      freed += sizeOf(p);
      fs.rmSync(p, { force: true });
    }
  }
  if (verified.length) {
    for (const x of ['_src', '_lib']) {
      const d = path.join(dir, x);
      if (!fs.existsSync(d)) continue;
      let n = 0;
      const walk = q => { for (const f of fs.readdirSync(q)) { const p = path.join(q, f); if (fs.statSync(p).isDirectory()) walk(p); else n += sizeOf(p); } };
      try { walk(d); } catch {}
      fs.rmSync(d, { recursive: true, force: true });
      freed += n;
      console.log(`prune: removed ${x} (${(n / 1048576).toFixed(0)} MB)`);
    }
  }
  console.log(`prune-local: ${verified.length} vibe(s) verified on the release, ${(freed / 1048576).toFixed(0)} MB freed (manifests kept; node scripts/edit-pools-store.js pull restores)`);
}

try {
  if (cmd === 'pull') pull();
  else if (cmd === 'push') push();
  else if (cmd === 'list') for (const a of assets() || []) console.log(a.name, a.size);
  else { console.error('usage: edit-pools-store.js pull|push|list [--dir DIR] [--preset sound|slowmo|ranking] [--manifests-only] [--prune-local]'); process.exit(2); }
} catch (e) {
  console.error(`edit-pools-store ${cmd}: ${(e.stderr || e.message || '').toString().slice(0, 400)}`);
  process.exit(cmd === 'pull' ? 0 : 1);   // a failed pull must never stop the daily short (the rotation falls back to stem)
}
