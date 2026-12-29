/**
 * Pool-based edit types for the daily rotation: "sound" (sound edit) and "slowmo" (cinematic slow-mo).
 * Unlike the stem edit (a song picked live), these draw on vibe pools (good clips + good sounds per vibe, format in
 * core/edit/refs/pool-format.md, refreshed monthly by .github/workflows/edit-pool-refresh.yml). Rendering is the
 * edit-studio agent's CLI:
 *
 *   python core/edit/vibe_edit.py --type sound|slowmo --out <dir> [--landscape-long] [--pool $EDIT_POOL_DIR]
 *     -> <dir>/result.json {ok, short, long, preset, vibe, song, clips_used, sound_used, ...}; exit 2 = pool_low
 *   python core/edit/vibe_pool.py status --json     (which vibes are ready; a type is eligible when one is)
 *   python core/edit/vibe_pool.py mark-used --result <dir>/result.json    (the ledger memory/edit-pool-used.json)
 *
 * The pools are NOT in git: they live in the release "edit-pools" (scripts/edit-pools-store.js pull / push).
 *
 *   const r = await runNewType({ type, outputDir, wantLong });   // runMemePipeline-shaped result
 *   recordUpload(r, upload);   // memory/meme-history.json (contentType 'sound-edit' | 'slowmo-edit')
 */
const path = require('path');
const fs = require('fs');
const { execFile, execFileSync } = require('child_process');
const { Logger } = require('../core/logger');
const { appendDecision } = require('../core/experiment-log');
const LM = require('./list-meta');
const { optimizeMetadata, recordMetadataChoice, buildDescription } = require('../core/metadata');

const logger = new Logger('NewTypes');
const ROOT = path.join(__dirname, '..');
const MEM = () => path.resolve(ROOT, process.env.MEMORY_DIR || 'memory');
const HISTORY_FILE = () => path.join(MEM(), 'meme-history.json');
const CT = { sound: 'sound-edit', slowmo: 'slowmo-edit', ranking: 'ranking-edit', list: 'list-edit' };
const PLAYLIST = { sound: 'sound edits', slowmo: 'slow motion edits', ranking: 'anime rankings', list: 'anime lists' };
const VIBE_KEYWORD = { impact: 'anime sound design edit', crisp: 'anime sound design edit', summer_glow: 'anime summer slow motion edit',
  dreamy_bloom: 'anime sakura slow motion edit' };

const readJson = (f, d) => { try { return JSON.parse(fs.readFileSync(f, 'utf8')); } catch { return d; } };
const python = () => process.env.MEME_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
const poolRoot = () => path.resolve(ROOT, process.env.EDIT_POOL_DIR || 'output/edit-pools');
const CORE = f => path.join(ROOT, 'core', 'edit', f);

/** how many vibes of a type are ready (0 = not ready: the rotation skips the type). Never throws. */
function readyVibes(type) {
  try {
    if (!fs.existsSync(path.join(poolRoot(), 'index.json')) || !fs.existsSync(CORE('vibe_pool.py'))) return 0;
    const out = execFileSync(python(), [CORE('vibe_pool.py'), 'status', '--json'],
      { timeout: 90000, encoding: 'utf8', env: { ...process.env, PYTHONIOENCODING: 'utf-8', EDIT_POOL_DIR: poolRoot() } });
    const i = Math.min(...['{', '['].map(c => (out.indexOf(c) < 0 ? 1e9 : out.indexOf(c))));
    const j = JSON.parse(out.slice(i));
    let n = 0;
    const walk = (node, key) => {
      if (Array.isArray(node)) return node.forEach(x => walk(x, key));
      if (node && typeof node === 'object') {
        const name = String(node.pool || node.name || key || '');
        if (typeof node.ready === 'boolean') { if (node.ready && (node.preset === type || name.startsWith(type + '/') || name === type)) n++; return; }
        for (const [k, v] of Object.entries(node)) walk(v, k);
      }
    };
    walk(j, '');
    return n;
  } catch (e) { logger.warn(`pool status (${type}): ${(e.message || '').slice(0, 120)}`); return 0; }
}
/** ranking: how many topics the reviewed pool can build now (core/edit/ranking_pool.py eligible). Never throws. */
function rankingTopics() {
  try {
    if (!fs.existsSync(path.join(poolRoot(), 'ranking', 'pool', 'clips.json'))) return 0;
    const out = execFileSync(python(), [CORE('ranking_pool.py'), 'eligible', '--json'],
      { timeout: 120000, encoding: 'utf8', env: { ...process.env, PYTHONIOENCODING: 'utf-8', EDIT_POOL_DIR: poolRoot() } });
    return (JSON.parse(out.trim().split('\n').pop()).eligible || []).length;
  } catch (e) { logger.warn(`ranking eligible: ${(e.message || '').slice(0, 120)}`); return 0; }
}
/** list: ready when the reviewed song pool holds at least 7 anime openings (core/quiz/song_list.py render checks the rest) */
function listSongs() {
  const p = readJson(path.join(ROOT, 'core', 'quiz', 'assets', 'song-list-pool.json'), {});
  const all = Array.isArray(p) ? p : Object.values(p.songs || p.clips || p);
  return all.length >= 30 ? all.length : 0;
}
function poolSizes() {
  const w = require('./daily-rotation').parseWeights();
  const wantRanking = w.ranking > 0 || process.env.DAILY_FORCE_TYPE === 'ranking';
  return { sound: readyVibes('sound'), slowmo: readyVibes('slowmo'), ranking: wantRanking ? rankingTopics() : 0,
    list: w.list > 0 || process.env.DAILY_FORCE_TYPE === 'list' ? listSongs() : 0 };
}
const poolMin = () => Number(process.env.NEWTYPE_POOL_MIN || 1);

/**
 * The owner-approved SOUND EDIT = sound_11b (2026-10-17, output/newtypes/s48; core/edit/refs/new-types-progress.md):
 * beat remake (the clip sounds rebuild the song's drum onsets), eye-approved pinned hits only, the references' rotated
 * 9:16 layout (+ rotate-phone hint, burned by watermark.py), no shake (vibe_edit default), zero-freeze remake defaults
 * (SOUND_REMAKE_STILL_*, TAIL_MAX, SUB_ORDER are the sound_edit.py defaults), allow / hit-block / remake-exclude lists
 * in core/edit/assets. A variable already set in the environment (repo variable, test) wins.
 */
const SOUND_ENV = {
  SOUND_BEAT_REMAKE: '1', SOUND_SRC_CAP: '2', SOUND_PREROLL_MAX: '1.1', SOUND_EXTRA_VIBES: 'crisp', SOUND_ROT_CAS: '0.7',
  SOUND_RATE_MIN: '1.1', SOUND_GAP_MAX: '1.35', SOUND_RATE_SHORT: '1.3', SOUND_VERTICAL_NATIVE: 'rot90', SOUND_VIS_DROP: '1',
  SOUND_PICTURE_FILL: '0', SOUND_AUDIBLE_MIN: '1.0', SOUND_VIS_LEAD_MIN: '0.4', SOUND_ALLOW_ONLY: '1',
  SOUND_MUSIC_POOL: '1', YT_JS_RUNTIMES: 'node',   // song + section from core/edit/music_pool.py (falls back to the vibe songs)
  EDIT_NO_SHAKE: '1', EDIT_ROTATE_HINT: '1', EDIT_POOL_REVIEWED_ONLY: '1', SOUND_COOLDOWN_VIDEOS: '3', SOUND_COOLDOWN_RELAX: '1',
  EDIT_GPU: '0',
};
/**
 * The SLOW-MO edit (cinematic_slowmo; core/edit/cine_vibe.py + core/edit/judge_slowmo.py; new-types-progress.md "Slow-mo go-live"):
 * the references' rotated 9:16 layout (the full 16:9 master turned 90 deg, the planner's 'rot90' frame) + the upright rotate-phone
 * corner hint (watermark.py), no shake, the song's sung lyrics (fetched + aligned at render time, never stored), the song SLOWED
 * from the slow-mo music pool (core/edit/slowmo_music.py: emotional / chill famous songs, hook section, 30-day cooldown), eye-reviewed
 * clips only, clips reused across videos after SLOWMO_COOLDOWN_VIDEOS. CINE_SEGMENT_S renders the engine in ~12 s parts (one process
 * each: the whole-short engine peaks ~3.4 GB resident; parts stay ~2 GB) - the GitHub runner (16 GB) fits either way.
 */
const SLOWMO_ENV = {
  SLOWMO_MUSIC_POOL: '1', YT_JS_RUNTIMES: 'node', LYRICS_NO_STORE: '1', CINE_LYRICS: '1',
  EDIT_NO_SHAKE: '1', EDIT_ROTATE_HINT: '1', EDIT_POOL_REVIEWED_ONLY: '1', SLOWMO_COOLDOWN_VIDEOS: '1',
  CINE_SEGMENT_S: '12', EDIT_PREFETCH: '0', EDIT_GPU: '0',
  LYRICS_WHISPER: 'medium',   // 2026-10-23: the lyric check / head-line pins need the judge's model (base misheard blue's intro line)
};
const typeEnv = type => {
  const base = type === 'sound' ? SOUND_ENV : (type === 'slowmo' ? SLOWMO_ENV : { EDIT_NO_SHAKE: '1', EDIT_GPU: '0' });
  const out = {};
  for (const [k, v] of Object.entries(base)) out[k] = process.env[k] !== undefined && process.env[k] !== '' ? process.env[k] : v;
  // NEWTYPE_ENV="K=V K=V" (workflow input newtype_env): a test run's render settings (dry runs; wins over the defaults above)
  for (const kv of String(process.env.NEWTYPE_ENV || '').split(/\s+/).filter(Boolean)) {
    const i = kv.indexOf('=');
    if (i > 0 && /^(SOUND|SLOWMO|CINE|EDIT|LYRICS)_[A-Z0-9_]+$/.test(kv.slice(0, i))) out[kv.slice(0, i)] = kv.slice(i + 1);
  }
  return out;
};

function runCli(args, timeoutMin, extraEnv = {}) {
  return new Promise(resolve => {
    execFile(python(), args, { timeout: timeoutMin * 60000, maxBuffer: 128 * 1024 * 1024,
      env: { ...process.env, ...extraEnv, PYTHONIOENCODING: 'utf-8', EDIT_POOL_DIR: poolRoot() } }, (err, stdout, stderr) => {
      if (stderr) process.stderr.write(String(stderr).slice(process.env.DRY_RUN === 'true' ? -60000 : -3000));   // a dry run keeps the whole story
      resolve({ err, stdout: String(stdout || '') });
    });
  });
}

/**
 * Pre-upload guard (owner 2026-10-20 after the empty quiz short: never post an empty / broken video). Returns the problems
 * (empty = ok). Every new type: the file, its length, the shot count of the plan, sampled frames not blank / static
 * (core/quiz/qa_guard.py). The quality judges (judge_slowmo / judge_sound) run in judgeRender, inside the repair loop.
 */
// sound ~10 s Shorts (owner 2026-10-31: the references are 8.5-11.3 s), 12+ shots at the 1.2-1.6 cuts / s floor
const GUARD = { sound: { len: [8, 75], shots: 12 }, slowmo: { len: [25, 50], shots: 12 } };
function guardRender(type, rep, videoPath, work) {
  const g = GUARD[type] || { len: [10, 90], shots: 5 };
  const bad = [];
  let size = 0;
  try { size = fs.statSync(videoPath).size; } catch {}
  if (size < 200 * 1024) bad.push(`video file ${size} bytes`);
  const plan = rep.plan_short ? readJson(path.isAbsolute(rep.plan_short) ? rep.plan_short : path.resolve(work, rep.plan_short), null) : null;
  const nShots = plan && Array.isArray(plan.shots) ? plan.shots.length - (type === 'slowmo' ? 1 : 0) : 0;   // slow-mo: minus the words-on-black intro
  // 'soft:' = a pacing / variety bar, not a broken video: the attempt is still judged (scored) and may be the day's must-publish
  // best attempt (owner 2026-11-04); every other problem is hard (never posted)
  if (nShots < g.shots) bad.push(`soft: ${nShots} shots (< ${g.shots})`);
  if ((rep.clips_short || []).length < Math.ceil(g.shots / 2)) bad.push(`soft: ${(rep.clips_short || []).length} distinct clips`);
  if (rep.fresh_override) {
    // vibe_edit --fresh-override: a slow-mo TIMING TEST that may repeat the last videos' clips; a dry run shows it, nothing posts it
    if (process.env.DRY_RUN === 'true') logger.warn(`${type}: fresh-clip override (timing test, dry run only)`);
    else bad.push('fresh-clip override (timing test only, never posted)');
  }
  if (type === 'sound' && rep.clip_rotation && rep.clip_rotation.reuse_share != null && !(rep.fresh_override && process.env.DRY_RUN === 'true')) {
    // owner 2026-10-22 "no variety and good match need both": <= SOUND_REUSE_CAP (30 %) of the shots from the last 5 sound videos
    const cap = Number(process.env.SOUND_REUSE_CAP || 0.30);
    // owner 2026-12-02 "we can reuse tbh": a reuse-fill render (too few fresh clips, cap lifted in sound_edit) passes
    if (rep.clip_rotation.reuse_share > cap + 1e-6 && !rep.clip_rotation.reuse_fill) bad.push(`pool too small: reuse ${Math.round(rep.clip_rotation.reuse_share * 100)} % > ${Math.round(cap * 100)} %`);
  }
  try {
    const out = execFileSync(python(), [path.join(ROOT, 'core', 'quiz', 'qa_guard.py'), '--video', videoPath, '--samples', '16'],
      { timeout: 300000, encoding: 'utf8', env: { ...process.env, PYTHONIOENCODING: 'utf-8' } });
    const v = JSON.parse(out.trim().split('\n').pop()).video || {};
    if (!(v.duration >= g.len[0] && v.duration <= g.len[1])) bad.push(`length ${v.duration} s (expected ${g.len[0]}-${g.len[1]})`);
    if ((v.sampled || 0) < 12) bad.push(`only ${v.sampled || 0} frames decoded`);
    if ((v.blankShare || 0) > 0.2) bad.push(`blank frames ${v.blankShare}`);
    if ((v.staticShare || 0) > 0.4) bad.push(`static frames ${v.staticShare}`);
  } catch (e) { bad.push(`video check failed: ${(e.message || '').slice(0, 120)}`); }
  return bad;
}

/**
 * The quality judge of the rendered file + what to change (core/edit/judge_repair.py). Slow-mo: judge_slowmo (every criterion
 * >= 8, overall >= 8.5; lyrics per word, waves / sync / holds / groove). Sound: judge_sound against the FB15 reference
 * (cached measures core/edit/refs/sound-judge-ref-FB15TNFAHVU.json: the reference video is not on the runner), the owner's
 * build-up pre-roll (JUDGE_PRE_HI_MS 800), strict PASS (every criterion >= 8) AND mean >= SOUND_JUDGE_MIN (9.0).
 * NEWTYPE_JUDGE=off skips it (tests only). -> {pass, overall, failed, action, repairPath, jd, why}
 */
function judgeRender(type, rep, videoPath, work, tag) {
  if (process.env.NEWTYPE_JUDGE === 'off') return { pass: true, overall: null, action: 'none', skipped: true };
  const jd = path.join(work, 'judge');
  const planPath = rep.plan_short ? (path.isAbsolute(rep.plan_short) ? rep.plan_short : path.resolve(work, rep.plan_short)) : null;
  const env = { ...process.env, PYTHONIOENCODING: 'utf-8' };
  try {
    if (type === 'slowmo') {
      execFileSync(python(), [CORE('judge_slowmo.py'), videoPath, jd, '--label', path.basename(videoPath), ...(planPath ? ['--plan', planPath] : [])],
        { timeout: 45 * 60000, encoding: 'utf8', env, maxBuffer: 64 * 1024 * 1024 });
    } else {
      execFileSync(python(), [CORE('judge_sound.py'), videoPath, path.join(ROOT, 'edit-refs', 'sound', 'FB15TNFAHVU.mp4'), jd,
        ...(planPath ? ['--plan', planPath] : []), '--label', tag || 'sound',
        '--ref-cache', path.join(ROOT, 'core', 'edit', 'refs', 'sound-judge-ref-FB15TNFAHVU.json'), '--per-sec', '8'],
      { timeout: 45 * 60000, encoding: 'utf8', env: { ...env, JUDGE_PRE_HI_MS: process.env.JUDGE_PRE_HI_MS || '800' }, maxBuffer: 64 * 1024 * 1024 });
    }
  } catch (e) { logger.warn(`judge (${type}): ${(e.message || '').slice(0, 300)}`); }
  const report = path.join(jd, 'report.json');
  const repairPath = path.join(work, 'repair.json');
  try {
    execFileSync(python(), [CORE('judge_repair.py'), '--type', type, '--report', report, '--out', repairPath],
      { timeout: 120000, encoding: 'utf8', env });
  } catch (e) { logger.warn(`judge_repair: ${(e.message || '').slice(0, 200)}`); }
  const r = readJson(repairPath, null) || { pass: false, action: 'reseed', why: ['no repair verdict'] };
  r.repairPath = repairPath;
  r.jd = jd;
  logger.info(`judge ${type} ${tag || ''}: ${r.pass ? 'PASS' : 'NOT PASS'} overall ${r.overall} failed ${JSON.stringify(r.failed || {})} -> ${r.action}`);
  return r;
}

/** time left for another attempt: NEWTYPE_BUDGET_MIN from the start of the loop, and (scheduled runs) a UTC clock deadline that
 * leaves the stem fallback + the upload well before PUBLISH_HOUR_UTC */
function timeLeft(t0, lastMin) {
  const budget = Number(process.env.NEWTYPE_BUDGET_MIN || 210);
  const used = (Date.now() - t0) / 60000;
  if (used + lastMin * 1.15 > budget) return false;
  const dl = String(process.env.NEWTYPE_DEADLINE_UTC || '08:30');
  if (process.env.DRY_RUN !== 'true' && /^\d{1,2}:\d{2}$/.test(dl)) {
    const [h, m] = dl.split(':').map(Number);
    const now = new Date();
    const end = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), h, m);
    if (Date.now() + lastMin * 1.15 * 60000 > end) return false;
  }
  return true;
}

/** the attempts of a new-type day: job summary (always), memory/newtype-repairs.jsonl (always), and on the last-resort stem
 * fallback memory/newtype-fallback.json + a GitHub issue with the failing judge verdicts (the coordinator fixes the cause) */
async function reportAttempts(type, attempts, ok, reason, posted = false) {
  // posted = the must-publish rule posts the best attempt (no stem fallback): the summary + issue say so
  const lines = [`### ${type}: ${ok ? 'PASS' : posted ? 'NO JUDGE PASS -> best attempt posted' : 'FAILED -> stem fallback'} after ${attempts.length} attempt(s)${reason ? ` (${reason})` : ''}`, '',
    '| # | song | seed | input | minutes | result | overall | failed criteria | next |', '|---|---|---|---|---|---|---|---|---|'];
  for (const a of attempts) {
    const failed = Object.entries(a.failed || {}).map(([k, v]) => `${k} ${v}`).join(', ') || '-';
    lines.push(`| ${a.n} | ${a.song || '-'} | ${a.seed ?? '-'} | ${a.input || 'first'} | ${a.min ?? '-'} | ${a.result || '-'} | ${a.overall ?? '-'} | ${failed} | ${a.next || '-'} |`);
  }
  const md = lines.join('\n') + '\n';
  if (process.env.GITHUB_STEP_SUMMARY) { try { fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, md + '\n'); } catch {} }
  logger.info(md);
  const rec = { at: new Date().toISOString(), type, ok, posted, reason: reason || null, dryRun: process.env.DRY_RUN === 'true', attempts };
  try { fs.mkdirSync(MEM(), { recursive: true }); fs.appendFileSync(path.join(MEM(), 'newtype-repairs.jsonl'), JSON.stringify(rec) + '\n'); } catch {}
  if (ok) return;
  try { fs.writeFileSync(path.join(MEM(), 'newtype-fallback.json'), JSON.stringify(rec, null, 1)); } catch {}
  const repo = process.env.GITHUB_REPOSITORY;
  const token = process.env.GITHUB_TOKEN;
  if (!repo || !token || process.env.DRY_RUN === 'true' || typeof fetch !== 'function') return;
  const run = process.env.GITHUB_RUN_ID ? `https://github.com/${repo}/actions/runs/${process.env.GITHUB_RUN_ID}` : '';
  try {
    const r = await fetch(`https://api.github.com/repos/${repo}/issues`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}`, Accept: 'application/vnd.github+json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: posted ? `${type} edit posted without a judge pass on ${rec.at.slice(0, 10)}`
        : `${type} edit fell back to stem on ${rec.at.slice(0, 10)}`,
        body: `The daily ${type} edit failed the judge after ${attempts.length} attempt(s); `
          + (posted ? 'the best attempt was posted (must-publish rule).' : 'the day posted a stem edit.') + `\n\nRun: ${run}\n\n${md}\n`
          + 'Judge reports: the run artifact "renders" (output/meme/work-*/judge). Fix the root cause next session.' }),
    });
    logger.info(`fallback issue: HTTP ${r.status}`);
  } catch (e) { logger.warn(`fallback issue: ${(e.message || '').slice(0, 160)}`); }
}

const stripArgs = (args, names) => {
  const out = [];
  for (let i = 0; i < args.length; i++) {
    if (names.includes(args[i])) { i++; continue; }
    out.push(args[i]);
  }
  return out;
};
const nextSeed = (s, k) => (Number.isFinite(Number(s)) ? Number(s) : 7) + k;

/**
 * One new-type video, repaired until the judge passes (owner 2026-10-23: "if the github when creating the slow mo edit is not
 * good we have to fix it, we must publish a video every day"). Attempt 1 renders as before; a NOT PASS feeds the judge's
 * measured failures back (core/edit/judge_repair.py): 'retime' (lyric words re-timed) / 'recut' (switches moved / dropped /
 * added) keep the song + seed and re-render only the changed parts (CINE_PART_CACHE); 'reseed' = another clip order;
 * 'new_song' = another song (SLOWMO_EXCLUDE_SONGS). At most NEWTYPE_MAX_ATTEMPTS (5) within NEWTYPE_BUDGET_MIN (210 min) and
 * before NEWTYPE_DEADLINE_UTC (08:30, scheduled runs); a pool that is too small stops at once. Throws when nothing passed ->
 * the runner posts the stem edit (last resort) and reportAttempts files the issue. Every attempt renders with --no-mark: only
 * the posted video marks its clips / song (recordUpload).
 */
async function runNewType({ type, outputDir, wantLong = false } = {}) {
  if (!CT[type]) throw new Error(`unknown new type "${type}"`);
  if (type === 'ranking') return runRanking({ outputDir });
  if (type === 'list') return runList({ outputDir });
  if (type === 'sound') musicPoolFeedback();
  if (type === 'slowmo') musicPoolFeedback('slowmo');
  const cli = CORE('vibe_edit.py');
  if (!fs.existsSync(cli)) throw new Error(`render CLI missing: ${cli}`);
  const maxAttempts = Number(process.env.NEWTYPE_MAX_ATTEMPTS || 5);
  const userArgs = process.env.NEWTYPE_CLI_ARGS ? process.env.NEWTYPE_CLI_ARGS.split(' ').filter(Boolean) : [];
  const partCache = path.join(outputDir, `partcache-${type}`);
  const tenv = typeEnv(type);
  // 2026-11-28 A/B (owner: "post some with these edits and some without and see which is better"): analytics showed the
  // rotated (rot90 + rotate-phone hint) sound edits keep 26 % of viewers past the first seconds vs 57-62 % for the upright
  // stems / ranking. Sound uploads alternate: even count = rotated (as before), odd = upright (vertical_native, the 9:16
  // reframe). SOUND_AB=off or an explicit SOUND_VERTICAL_NATIVE keeps one layout. The variant is saved in settings.layout.
  let abLayout = null;
  if (type === 'sound' && process.env.SOUND_AB !== 'off' && !process.env.SOUND_VERTICAL_NATIVE) {
    let n = 0;
    try { n = (JSON.parse(fs.readFileSync(HISTORY_FILE(), 'utf8')).uploads || []).filter(u => u.contentType === CT.sound && !u.long).length; } catch (e) { /* no history */ }
    // 2026-12-24 result: upright kept 35-36 % of the viewers (32-59 likes), turned 22-28 % (12-14 likes) -> always upright;
    // SOUND_AB=on alternates again
    abLayout = process.env.SOUND_AB === 'on' && n % 2 === 0 ? 'rot90' : 'upright';
    tenv.SOUND_VERTICAL_NATIVE = abLayout === 'rot90' ? 'rot90' : '1';
    if (abLayout === 'upright') tenv.EDIT_ROTATE_HINT = '0';
    logger.info(`sound A/B: layout ${abLayout} (sound upload #${n + 1})`);
  }
  // slow-mo A/B (same owner request): 20 % of viewers stay on the ~42 s slow-mos; alternate uploads render 25-30 s
  // (SLOWMO_SHORT_LEN, inside the judge's 25-50 s). SLOWMO_AB=off keeps the old length. Saved as settings.layout 'short' / 'long'.
  if (type === 'slowmo' && process.env.SLOWMO_AB !== 'off' && !process.env.SLOWMO_SHORT_LEN) {
    let n = 0;
    try { n = (JSON.parse(fs.readFileSync(HISTORY_FILE(), 'utf8')).uploads || []).filter(u => u.contentType === CT.slowmo && !u.long).length; } catch (e) { /* no history */ }
    abLayout = n % 2 === 0 ? 'short' : 'long';
    if (abLayout === 'short') tenv.SLOWMO_SHORT_LEN = '25,30';
    logger.info(`slow-mo A/B: ${abLayout} (slow-mo upload #${n + 1})`);
  }
  logger.info(`${type} render env: ${Object.entries(tenv).map(([k, v]) => `${k}=${v}`).join(' ')}`);
  const tLoop = Date.now();
  const attempts = [];
  const excluded = [];
  let song = null;
  let seed = null;
  let repair = null;          // {moves, avoid, need, lyric_t0}: the next attempt on the same song + seed
  let input = 'first';
  let sameSong = 0;
  let lastMin = 30;
  let stopReason = null;
  // owner 2026-11-04 "if it is slow mo day must publish slow mo, if sound edit day must publish sound edit": no attempt passes
  // the judge -> the best judged attempt without a hard guard problem posts (NEWTYPE_MUST_PUBLISH=0: the old stem fallback)
  const mustPublish = process.env.NEWTYPE_MUST_PUBLISH !== '0';
  let best = null;
  for (let n = 1; n <= maxAttempts; n++) {
    if (n > 1 && !timeLeft(tLoop, lastMin)) { stopReason = 'time budget'; break; }
    const t0 = Date.now();
    const work = path.join(outputDir, `work-${type}-${Date.now()}`);
    fs.mkdirSync(work, { recursive: true });
    let extra = userArgs;
    if (song) extra = stripArgs(extra, ['--song']);
    if (seed != null) extra = stripArgs(extra, ['--seed']);
    const args = [cli, '--type', type, '--out', work, ...(wantLong ? ['--landscape-long'] : []), '--no-mark', ...extra,
      ...(song ? ['--song', String(song)] : []), ...(seed != null ? ['--seed', String(seed)] : [])];
    const env = { ...tenv, CINE_PART_CACHE: partCache, SLOWMO_EXCLUDE_SONGS: excluded.join(','), SOUND_EXCLUDE_SONGS: excluded.join(',') };
    if (repair && type === 'slowmo') {
      const rp = path.join(work, 'repair-in.json');
      fs.writeFileSync(rp, JSON.stringify(repair));
      env.SLOWMO_REPAIR = rp;
    }
    const att = { n, song, seed, input, work: path.basename(work) };
    attempts.push(att);
    logger.info(`${type} attempt ${n}/${maxAttempts}: ${input}${song ? ` song ${song}` : ''}${seed != null ? ` seed ${seed}` : ''}`);
    const { err } = await runCli(args, Number(process.env.NEWTYPE_TIMEOUT_MIN || (wantLong ? 90 : 45)), env);
    const rep = readJson(path.join(work, 'result.json'), null);
    att.min = Math.round((Date.now() - t0) / 6000) / 10;
    if (rep) { att.song = rep.song || song; att.seed = rep.seed ?? seed; }
    if (rep && rep.ok === false && /^pool_too_small/.test(String(rep.reason || ''))) {
      // the pool cannot give variety (reuse cap) AND good matches today: no repair can fix it -> stem now
      att.result = 'pool too small';
      stopReason = `pool too small: ${String(rep.reason).slice(0, 160)}`;
      break;
    }
    if (!rep || rep.ok === false || err) {
      const why = rep && rep.reason ? String(rep.reason) : ((err && err.message) || 'no result');
      att.result = `render failed: ${why.slice(0, 120)}`;
      lastMin = Math.max(lastMin, att.min);
      if (/^pool_low/.test(why) || (/^no_song/.test(why) && !att.song)) { stopReason = why.slice(0, 160); break; }
      // a song-level failure (no lyrics / no audio / no layout for its waves) -> another song; anything else -> another seed
      if (/no_lyrics|no audio|no_song|no wave|bad plan|pool_low|too_short|only \d+ usable/.test(why) && att.song) {
        excluded.push(String(att.song).split('@')[0]); song = null; sameSong = 0; seed = nextSeed(att.seed, 211); att.next = 'new_song';
      } else { song = att.song || song; seed = nextSeed(att.seed, 101); sameSong++; att.next = 'reseed'; }
      repair = null; input = att.next;
      continue;
    }
    const abs = f => (f ? (path.isAbsolute(f) ? f : path.resolve(work, f)) : null);
    const videoPath = abs(rep.short);
    if (!videoPath || !fs.existsSync(videoPath)) {
      att.result = 'no short written'; song = att.song; seed = nextSeed(att.seed, 101); repair = null; input = att.next = 'reseed'; continue;
    }
    const problems = guardRender(type, rep, videoPath, work);
    if (problems.some(p => /fresh-clip override/.test(p))) { att.result = problems.join('; '); stopReason = 'fresh-clip override outside a dry run'; break; }
    if (problems.some(p => /pool too small/.test(p))) { att.result = problems.join('; '); stopReason = 'pool too small (reuse)'; break; }
    const hard = problems.filter(p => !/^soft: /.test(p));
    if (hard.length || (problems.length && !mustPublish)) {
      att.result = `guard: ${problems.join('; ').slice(0, 160)}`;
      song = att.song; seed = nextSeed(att.seed, 101); repair = null; input = att.next = 'reseed'; sameSong++;
      lastMin = Math.max(lastMin, att.min);
      continue;
    }
    const J = judgeRender(type, rep, videoPath, work, `${type}-a${n}`);
    att.min = Math.round((Date.now() - t0) / 6000) / 10;
    att.overall = J.overall; att.failed = J.failed; att.result = J.pass && !problems.length ? 'PASS' : 'NOT PASS';
    if (problems.length) att.result += ` (guard ${problems.join('; ').slice(0, 100)})`;
    lastMin = input === 'retime' ? Math.max(10, att.min) : Math.max(15, att.min);
    const score = Number(J.overall) - (problems.length ? 1 : 0);   // a clean attempt beats a soft-guard one of the same score
    // a HARD judge verdict (2026-11-06: the words on screen are not the sung words) is a broken video: never the must-publish pick
    if (J.hard) att.result += ` (HARD: ${J.hard})`;
    else if (!best || score > best.score) best = { score, n, rep, work, videoPath, t0 };
    if (J.pass && !problems.length && !J.hard) {
      await reportAttempts(type, attempts, true);
      logger.success(`${type}: judge PASS on attempt ${n} (overall ${J.overall})`);
      return finishNewType(type, Object.assign(rep, { ab_layout: abLayout }), work, videoPath, abs, t0, attempts);
    }
    // what next: the judge's own repair first (same song + seed), then another clip order, then another song
    song = att.song; seed = att.seed;
    let action = J.action || 'reseed';
    sameSong++;
    // 2026-11-06 CI (those eyes 7.81 -> 8.81 -> 9.03, then a new song scored 7.89): a repair that keeps improving the same
    // song + seed gets up to 5 tries; a repair that stalls goes on to another clip order / song after 3
    const prevS = attempts.length > 1 ? attempts[attempts.length - 2] : null;
    const improving = prevS && prevS.song === att.song && prevS.overall != null && Number(J.overall) > Number(prevS.overall) + 0.05;
    if ((action === 'retime' || action === 'recut') && (sameSong >= (improving ? 5 : 3) || type !== 'slowmo')) action = 'reseed';
    if (action === 'reseed' && sameSong >= 3) action = 'new_song';
    // dry run 40019693642 (sound): two reseeds of one song gave the same scores to 0.03 - the sound planner takes the best
    // matches whatever the seed, so a sound 'reseed' is another song; any type: a repeat of the previous verdict = another song
    const prevA = attempts.length > 1 ? attempts[attempts.length - 2] : null;
    const same = prevA && prevA.song === att.song && prevA.overall != null && Math.abs(Number(prevA.overall) - Number(J.overall)) < 0.05
      && Object.keys(prevA.failed || {}).sort().join() === Object.keys(J.failed || {}).sort().join();
    if (action === 'reseed' && (type === 'sound' || same)) action = 'new_song';
    // a sound short the pool cannot fill to 30 s (8_length) on two songs: no song fixes it -> stem now, not after 5 renders
    const shortLen = attempts.filter(a => a.failed && a.failed['8_length_30_50s'] != null).length;
    if (type === 'sound' && shortLen >= 2) { att.next = 'stop'; stopReason = 'the sound pool cannot fill 30 s (8_length on 2 songs)'; break; }
    if (action === 'retime' || action === 'recut') {
      const prev = repair || {};
      const jr = readJson(J.repairPath, {}) || {};
      repair = { moves: [...(prev.moves || []), ...(jr.moves || [])], avoid: [...(prev.avoid || []), ...(jr.avoid || [])],
        need: [...(prev.need || []), ...(jr.need || [])], lyric_t0: { ...(prev.lyric_t0 || {}), ...(jr.lyric_t0 || {}) } };
    } else if (action === 'reseed') {
      seed = nextSeed(seed, 101); repair = null;
    } else {
      if (song) excluded.push(String(song).split('@')[0]);
      song = null; seed = nextSeed(seed, 211); repair = null; sameSong = 0;
    }
    att.next = action; input = action;
  }
  if (mustPublish && best) {
    await reportAttempts(type, attempts, false, `${stopReason || 'attempts used up'}; MUST PUBLISH: attempt ${best.n} (score ${best.score})`, true);
    logger.warn(`${type}: no attempt passed the judge; the day's type must post -> attempt ${best.n} (score ${best.score})`);
    return finishNewType(type, Object.assign(best.rep, { ab_layout: abLayout }), best.work, best.videoPath, f => (f ? (path.isAbsolute(f) ? f : path.resolve(best.work, f)) : null),
      best.t0, attempts);
  }
  await reportAttempts(type, attempts, false, stopReason || 'attempts used up');
  throw new Error(`${type}: no attempt passed the judge (${attempts.map(a => `${a.n}: ${a.result}`).join(' | ').slice(0, 400)})`);
}

/**
 * RANKING / LIST COMPILATION (weekly slot, 2026-10-25; core/edit/ranking_pool.py, study core/edit/refs/ranking-compilation-study.md):
 * assembles a topic (the weekly rotation: eligible, not one of the last 4) from REVIEWED pool segments only (no network), other
 * editors' edits credited as plain @handles in the description. Pre-upload guard (guardRanking): the file, the length, every
 * revealed entry present with a reviewed segment of THAT entry whose character check passed, distinct editors, no URL in the
 * description, a credit line per entry, frames not blank / static, the title style. Any failure throws -> the stem fallback.
 */
function guardRanking(rep, videoPath) {
  const bad = [];
  let size = 0;
  try { size = fs.statSync(videoPath).size; } catch {}
  if (size < 500 * 1024) bad.push(`video file ${size} bytes`);
  const revealed = rep.revealed || [];
  // owner 2026-11-07: a list shows 3-5 entries (all 5, #1 open, #2 and #1 open, or a top 3); open slots stay blank
  if (revealed.length < 3) bad.push(`only ${revealed.length} entries on the list`);
  if ((rep.entries || []).length !== revealed.length) bad.push(`${(rep.entries || []).length} entries for ${revealed.length} revealed slots`);
  for (const c of rep.checks || []) {
    if (c.status !== 'reviewed') bad.push(`#${c.rank} ${c.entry}: segment not reviewed (${c.status})`);
    // a library section serves every entry it was reviewed for (a Yuji section also fills "Jujutsu Kaisen")
    if (c.entry_key !== c.item_entry_key && c.serves !== true) bad.push(`#${c.rank} ${c.entry}: the segment belongs to ${c.item_entry_key}`);
    if (!(Number(c.char_conf) >= 0.6)) bad.push(`#${c.rank} ${c.entry}: character check ${c.char_conf}`);
  }
  if ((rep.checks || []).length !== revealed.length) bad.push('missing entry checks');
  const eds = (rep.entries || []).map(e => String(e.handle || e.channel || '').toLowerCase());
  if (new Set(eds).size !== eds.length) bad.push('two excerpts of one editor');
  const desc = String(rep.description || '');
  if (/https?:\/\/|www\.|\b[a-z0-9-]+\.(com|net|org|io|tv|gg|ly|me|co)\b/i.test(desc)) bad.push('a link in the description');
  for (const e of rep.entries || []) {
    if (!new RegExp(`#${e.rank} .*edit by \\S+`).test(desc)) { bad.push(`no credit line for #${e.rank}`); break; }
  }
  try {
    const out = execFileSync(python(), [path.join(ROOT, 'core', 'quiz', 'qa_guard.py'), '--video', videoPath, '--samples', '16'],
      { timeout: 300000, encoding: 'utf8', env: { ...process.env, PYTHONIOENCODING: 'utf-8' } });
    const v = JSON.parse(out.trim().split('\n').pop()).video || {};
    const exp = Number(rep.duration_expected || 0);
    if (!(v.duration >= 30 && v.duration < 60)) bad.push(`length ${v.duration} s (expected 30-60; a claimed Short over 1 min is blocked)`);
    if (exp && Math.abs(v.duration - exp) > 3) bad.push(`length ${v.duration} s vs the segments ${exp} s`);
    if ((v.sampled || 0) < 12) bad.push(`only ${v.sampled || 0} frames decoded`);
    if ((v.blankShare || 0) > 0.15) bad.push(`blank frames ${v.blankShare}`);
    if ((v.staticShare || 0) > 0.4) bad.push(`static frames ${v.staticShare}`);
  } catch (e) { bad.push(`video check failed: ${(e.message || '').slice(0, 120)}`); }
  return bad;
}

/** the title: "<keyword> 🔥 #<hashtag>" (keyword first, short; core/metadata/title-style.js meme style), else the keyword alone */
function rankingTitle(rep, k = 0) {
  const ts = require('../core/metadata/title-style');
  const kw = String(rep.keyword || '').trim();
  // the wordings of a topic take turns (pipeline/list-meta.js); any part of the keyword at the front will do ("romance anime", "anime waifu")
  const front = [kw, kw.split(' ').slice(-2).join(' '), 'strongest', 'anime'];
  for (const c of LM.rankingTitles(rep, k)) if (ts.check(c, 'meme', { front }).ok) return c;
  return kw.slice(0, 42);
}

async function runRanking({ outputDir } = {}) {
  const t0 = Date.now();
  const work = path.join(outputDir, `work-ranking-${Date.now()}`);
  fs.mkdirSync(work, { recursive: true });
  const out = path.join(work, 'ranking.mp4');
  const topic = process.env.RANKING_TOPIC || 'auto';
  const att = { n: 1, song: null, seed: null, input: `topic ${topic}`, work: path.basename(work) };
  // owner 2026-12-27: "try both": the ranking board and the list look (title first, then each edit with its name); 12-28:
  // both keep going out, the one that does better more often (pipeline/style-share.js)
  const next = require('./style-share').nextLook(readJson(HISTORY_FILE(), { uploads: [] }).uploads || []);
  const look = ['board', 'cards'].includes(process.env.RANKING_LOOK) ? process.env.RANKING_LOOK : next.look;
  logger.info(`ranking look: ${look} (share of the cards ${Math.round(next.share.cards * 100)} %, scored posts ${JSON.stringify(next.n)})`);
  const { err } = await runCli([CORE('ranking_pool.py'), 'assemble', '--topic', topic, '--look', look, '--out', out, '--work', path.join(work, 'parts')],
    Number(process.env.NEWTYPE_TIMEOUT_MIN || 45), { RANKING_MIN_FREE_GB: process.env.RANKING_MIN_FREE_GB || '1.0' });
  const rep = readJson(path.join(work, 'ranking.result.json'), null);
  att.min = Math.round((Date.now() - t0) / 6000) / 10;
  if (!rep || !rep.ok || err) {
    att.result = `assemble failed: ${String((rep && rep.reason) || (err && err.message) || 'no result').slice(0, 160)}`;
    await reportAttempts('ranking', [att], false, att.result);
    throw new Error(`ranking: ${att.result}`);
  }
  // a named final file, as the renders artifact keeps it: ranking_<topic>.mp4 (+ result / title / description)
  const videoPath = path.join(work, `ranking_${rep.topic}.mp4`);
  // owner 2026-11-20: "you didn't put my watermark": the channel handle, burned like every other edit type (watermark.py,
  // ranking-safe positions in the clip band; EDIT_WATERMARK '' = off). A failed burn keeps the clean render, never no video.
  const wm = look === 'cards' ? { err: null, own: true } : await runCli([CORE('watermark.py'), '--in', out, '--out', videoPath, '--layout', 'ranking'], 20);
  if (wm.own) fs.renameSync(out, videoPath);           // the list look draws the handle itself
  else if (wm.err || !fs.existsSync(videoPath)) {
    logger.warn(`ranking: watermark pass failed (${String((wm.err && wm.err.message) || 'no file').slice(0, 120)}), posting without it`);
    fs.renameSync(out, videoPath);
  } else {
    fs.unlinkSync(out);
  }
  fs.writeFileSync(path.join(work, 'result.json'), JSON.stringify({ ...rep, short: videoPath }, null, 1));
  const problems = guardRanking(rep, videoPath);
  const title = rankingTitle(rep, (readJson(HISTORY_FILE(), { uploads: [] }).uploads || []).filter(u => u.contentType === CT.ranking && (u.settings || {}).topic === rep.topic).length);
  if (!require('../core/metadata/title-style').check(title, 'meme', { front: [rep.keyword || '', 'strongest', 'anime'] }).ok) problems.push(`title style: "${title}"`);
  if (problems.length) {
    att.result = `guard: ${problems.join('; ').slice(0, 300)}`;
    await reportAttempts('ranking', [att], false, att.result);
    throw new Error(`ranking: ${att.result}`);
  }
  att.result = 'PASS (guard)';
  await reportAttempts('ranking', [att], true);
  fs.writeFileSync(path.join(work, `ranking_${rep.topic}.title.txt`), title + '\n');
  fs.writeFileSync(path.join(work, `ranking_${rep.topic}.description.txt`), rep.description + '\n');
  logger.success(`ranking: ${rep.topic} -> ${path.basename(videoPath)} "${title}" in ${Math.round((Date.now() - t0) / 1000)} s`);
  const open = rep.open_slots || [];
  const hook = open.length >= 2 ? 'who are #2 and #1? 👀' : open.length === 1 ? 'who is #1? 👀' : 'agree with the order? 👀';
  return {
    success: true, videoPath, longPath: null, resultJson: path.join(work, 'result.json'), title,
    description: rep.description, tags: LM.rankingTags(rep),
    categoryId: '1', playlistTitle: PLAYLIST.ranking, comment: hook, country: 'Global',
    category: 'edit-ranking', editType: 'edit', long: false, facts: { keyword: rep.keyword, topic: rep.topic },
    meme: { song: rep.topic, theme: 'anime', emoji: '🔥', clipIds: (rep.entries || []).map(e => e.source), clipChannels: (rep.entries || []).map(e => e.handle),
      settings: { topic: rep.topic, look, entries: (rep.entries || []).map(e => `#${e.rank} ${e.name}`), pool: 'ranking' },
      onVideoTitle: null, meta: null, metaChoice: null, contentType: CT.ranking, why: 'weekly ranking', long: false, vibe: null,
      musicPoolId: null, songSection: null, rankingResult: path.join(work, 'result.json') },
    workDir: work,
  };
}

/**
 * ANIME LIST (owner 2026-12-27: "do the same ranking as the quiz one but for anime ... anime openings everyone knows, no one skips,
 * anime characters everyone knows, anime everyone knows, also put the most anticipated anime here"): the full-screen list of seven,
 * core/quiz/song_list.py with the anime scope; the characters come from the reviewed edit pool (core/edit/anime_list.py), credited
 * by handle. ANIME_CHARS=on adds the character lists; ANIME_LIST_PLAN = one plan by name (a test).
 */
/** the guess quiz of core/quiz/song_guess.py with anime openings (three famous ones, the song plays on at the reveal) */
function runOpeningGuess({ work, hist, t0, k }) {
  const out = execFileSync(python(), [path.join(ROOT, 'core', 'quiz', 'song_guess.py'), '--kind', 'opening', '--wm', '@zeroyenotaku', '--out', work, '--history', hist,
    '--seed', String(Math.floor(t0 / 6e4) % 1e6)], { timeout: 25 * 60000, encoding: 'utf8', maxBuffer: 32e6, stdio: ['ignore', 'pipe', 'inherit'], env: { ...process.env, PYTHONIOENCODING: 'utf-8' } });
  const rep = JSON.parse(out.trim().split('\n').pop());
  if (!rep.ok || !rep.path || !fs.existsSync(rep.path)) throw new Error('opening guess: no video');
  const m = LM.guessMeta(rep, k);
  if (/https?:\/\/|www\./i.test(m.description)) throw new Error('opening guess: a link in the description');
  fs.writeFileSync(path.join(work, 'result.json'), JSON.stringify(rep, null, 1));
  logger.success(`list: guess_opening "${m.title}" in ${Math.round((Date.now() - t0) / 1000)} s`);
  return {
    success: true, videoPath: rep.path, longPath: null, resultJson: path.join(work, 'result.json'), title: m.title, description: m.description, tags: m.tags,
    categoryId: '24', playlistTitle: PLAYLIST.list, playlistDescription: 'Anime lists: openings, shows, characters and the most awaited anime.', comment: m.comment, country: 'Global',
    category: 'edit-list', editType: 'edit', long: false, facts: { keyword: 'guess_opening', topic: 'guess_opening' },
    meme: { song: 'guess_opening', theme: 'anime', emoji: '🔥', clipIds: rep.songs.map(s => s.key), clipChannels: [],
      settings: { topic: 'guess_opening', keys: rep.songs.map(s => `song:${s.key}`), entries: rep.songs.map(s => s.title), pool: 'list' },
      onVideoTitle: null, meta: null, metaChoice: null, contentType: CT.list, why: 'rotation list', long: false, vibe: null, musicPoolId: null, songSection: null, listResult: null },
    workDir: work,
  };
}

async function runList({ outputDir } = {}) {
  const t0 = Date.now();
  const work = path.join(outputDir, `work-list-${t0}`);
  fs.mkdirSync(work, { recursive: true });
  const ups = (readJson(HISTORY_FILE(), { uploads: [] }).uploads || []).filter(u => u.contentType === CT.list);
  const hist = path.join(work, 'history.json');
  fs.writeFileSync(hist, JSON.stringify({ uploads: ups.map(u => ({ format: 'songlist', theme: (u.settings || {}).topic, answers: (u.settings || {}).keys || [] })) }));
  const plan = process.env.ANIME_LIST_PLAN || 'auto';
  // 2026-12-29 (owner: the anime things move from the quiz channel to this one): every third list is "What anime is this opening from?"
  if (plan === 'guess' || (plan === 'auto' && process.env.ANIME_GUESS !== 'off' && !ups.slice(-2).some(u => (u.settings || {}).topic === 'guess_opening'))) {
    try { return runOpeningGuess({ work, hist, t0, k: ups.filter(u => (u.settings || {}).topic === 'guess_opening').length }); }
    catch (e) { if (plan === 'guess') throw e; logger.warn(`opening guess failed, a normal list instead: ${(e.message || '').slice(-200)}`); }
  }
  const args = [path.join(ROOT, 'core', 'quiz', 'song_list.py'), 'render', '--plan', plan, '--scope', 'anime', '--wm', '@zeroyenotaku', '--out', work,
    '--history', hist, '--seed', String(Math.floor(t0 / 6e4) % 1e6)];
  if (process.env.ANIME_CHARS === 'on' || /^chars/.test(plan)) args.push('--chars');
  let rep;
  try {
    const out = execFileSync(python(), args, { timeout: 40 * 60000, encoding: 'utf8', maxBuffer: 32e6, stdio: ['ignore', 'pipe', 'inherit'],
      env: { ...process.env, PYTHONIOENCODING: 'utf-8', EDIT_POOL_DIR: poolRoot() } });
    rep = JSON.parse(out.trim().split('\n').pop());
  } catch (e) { throw new Error(`list: ${(e.message || '').slice(-200)}`); }
  const chars = rep.kind === 'chars', season = /^season/.test(rep.plan);
  const lm = LM.listMeta(rep), description = lm.description;
  if (/https?:\/\/|www\./i.test(description)) throw new Error('list: a link in the description');
  fs.writeFileSync(path.join(work, 'result.json'), JSON.stringify(rep, null, 1));
  logger.success(`list: ${rep.plan} "${rep.title}" in ${Math.round((Date.now() - t0) / 1000)} s`);
  return {
    success: true, videoPath: rep.path, longPath: null, resultJson: path.join(work, 'result.json'), title: rep.title, description,
    tags: lm.tags,
    categoryId: season || chars ? '1' : '24', playlistTitle: PLAYLIST.list, playlistDescription: 'Anime lists: openings, shows, characters and the most awaited anime.',
    comment: lm.comment, country: 'Global',
    category: 'edit-list', editType: 'edit', long: false, facts: { keyword: rep.plan, topic: rep.plan },
    meme: { song: rep.plan, theme: 'anime', emoji: '🔥', clipIds: rep.songs.map(s => s.source || s.key), clipChannels: rep.songs.map(s => s.editor).filter(Boolean),
      settings: { topic: rep.plan, keys: rep.songs.map(s => `song:${s.key}`), entries: rep.songs.map(s => s.title), pool: 'list' },
      onVideoTitle: null, meta: null, metaChoice: null, contentType: CT.list, why: 'rotation list', long: false, vibe: null,
      musicPoolId: null, songSection: null, listResult: chars ? path.join(work, 'result.json') : null },
    workDir: work,
  };
}

/** "Dua Lipa - Don't Start Now (Anime Remix)"; the song's own casing, a version tag ("- Remastered", "(Official Audio)") dropped,
 * a lowercase pool name title-cased; artist missing -> "Song (Anime Remix)"; <= 100 characters (YouTube's limit) */
function soundTitle(artist, song) {
  const tidy = s => String(s || '').replace(/\s*[([](?:official|lyrics?|audio|video|mv|remaster|hd|4k)[^)\]]*[)\]]/gi, '')
    .replace(/\s+-\s+(?:remaster\w*|\d{4} remaster\w*|radio edit|single version).*$/i, '').replace(/\s+/g, ' ').trim();
  const cap = s => (s === s.toLowerCase() ? s.replace(/(^|[\s(-])(\p{L})/gu, (m, a, b) => a + b.toUpperCase()) : s);
  const name = cap(tidy(song));
  const by = artist ? cap(tidy(artist)) : '';
  const tail = ' (Anime Remix)';
  let t = by && !name.toLowerCase().includes(by.toLowerCase()) ? `${by} - ${name}${tail}` : `${name}${tail}`;
  if (t.length > 100) t = `${name.slice(0, 100 - tail.length).trim()}${tail}`;
  return t;
}

async function finishNewType(type, rep, work, videoPath, abs, t0, attempts) {
  let longPath = abs(rep.long);
  if (longPath && !fs.existsSync(longPath)) longPath = null;
  // 2026-12-24: the posted slow-mo starts on its first picture (never ~5 s of words on black) and is upright
  // (core/edit/slowmo_finish.py, from the judged render's clean master; SLOWMO_FINISH=off: the old turned delivery). Any failure keeps the judged file.
  if (type === 'slowmo' && process.env.SLOWMO_FINISH !== 'off') {
    try {
      const raw = path.join(work, `work-slowmo-${rep.vibe}`, 'short_raw.mp4');
      const out = path.join(work, 'slowmo-post.mp4');
      const r = JSON.parse(execFileSync(python(), [CORE('slowmo_finish.py'), '--raw', raw, '--out', out], { timeout: 1200000, encoding: 'utf8' }).trim().split('\n').pop());
      if (!r.ok) throw new Error(r.reason || 'check failed');
      logger.success(`slow-mo: starts on the picture (${r.cut} s of black cut), upright, ${r.duration} s`);
      videoPath = out; rep.short = out; rep.duration_short = r.duration; rep.ab_layout = `${rep.ab_layout || 'any'}-upright`;
    } catch (e) { logger.warn(`slow-mo finish failed, posting the judged file: ${(e.message || '').slice(0, 200)}`); }
  }
  logger.success(`${type}: rendered ${path.basename(videoPath)}${longPath ? ' + long' : ''} in ${Math.round((Date.now() - t0) / 1000)} s (vibe ${rep.vibe})`);
  const song = rep.song_title ? String(rep.song_title) : (rep.song && !/^s_/.test(String(rep.song)) ? String(rep.song) : null);
  const artist = rep.song_artist ? String(rep.song_artist).trim() : null;
  const facts = { keyword: VIBE_KEYWORD[rep.vibe] || null, vibe: rep.vibe || null, song, artist, source: null, theme: 'anime' };
  const meta = await optimizeMetadata({ channel: 'meme', contentType: CT[type], facts });
  // sound edits (owner 2026-11-15: "make the title the artist and name of song (anime remix), this will get attention"):
  // a fixed "Artist - Song (Anime Remix)" title instead of the learned meme-voice one; the learner records it as its own arm
  if (type === 'sound' && song) {
    meta.title = soundTitle(artist, song);
    if (meta.choice) meta.choice = { ...meta.choice, title: meta.title, titleSource: 'fixed', arms: { ...(meta.choice.arms || {}), titleStyle: 'artist-remix' } };
    if (meta.arms) meta.arms = { ...meta.arms, titleStyle: 'artist-remix' };
  }
  logger.info(`Metadata: "${meta.title}"`);
  return {
    success: true, videoPath, longPath, resultJson: path.join(work, 'result.json'), title: meta.title,
    description: buildDescription(meta, 'Subscribe for more anime edits.'), tags: song ? LM.songTags(type, song, artist) : meta.tags,
    categoryId: '1', playlistTitle: PLAYLIST[type], comment: meta.comment, country: 'Global',
    category: `edit-${type}`, editType: 'edit', long: false, facts,
    meme: { song: song || rep.vibe || type, theme: 'anime', emoji: meta.emoji, clipIds: rep.clips_used || [], clipChannels: [],
      settings: { vibe: rep.vibe, duration: rep.duration_short, pool: type, render_s: rep.render_s, attempts: attempts.length, layout: rep.ab_layout || null },
      onVideoTitle: meta.onVideoTitle, meta: meta.arms, metaChoice: meta.choice, contentType: CT[type], why: `rotation ${type}`,
      long: false, vibe: rep.vibe, musicPoolId: rep.music_pool ? rep.song : null, songSection: rep.song_section || null, songId: rep.song || null },
    workDir: work,
  };
}

/** a small python call into core/edit/music_pool.py (sound) or core/edit/slowmo_music.py (slow-mo), as MP (never throws; the pool
 * file is committed by the workflow) */
function musicPy(code, what, type = 'sound') {
  const mod = type === 'slowmo' ? 'slowmo_music' : 'music_pool';
  try {
    execFileSync(python(), ['-c', `import sys; sys.path.insert(0, ${JSON.stringify(path.join(ROOT, 'core', 'edit'))}); import ${mod} as MP; ${code}`],
      { timeout: 60000, env: { ...process.env, PYTHONIOENCODING: 'utf-8' } });
    return true;
  } catch (e) { logger.warn(`${what}: ${(e.message || '').slice(0, 160)}`); return false; }
}

/**
 * Music-pool learning: every sound upload whose stats are >= 7 days old feeds its lscore to music_pool.record_performance once
 * (2 scores end a song's probation); then retire_underperformers(pool, channel mean) retires auto-added songs that stay below.
 */
function musicPoolFeedback(type = 'sound') {
  try {
    const h = readJson(HISTORY_FILE(), { uploads: [] });
    const stats = readJson(path.join(MEM(), 'performance-stats.json'), { videos: [] });
    const byId = new Map((stats.videos || []).map(v => [v.videoId, v]));
    const scored = (h.uploads || []).map(u => ({ u, s: byId.get(u.videoId) })).filter(x => x.s && typeof x.s.lscore === 'number' && (x.s.ageDays || 0) >= 7);
    const todo = scored.filter(x => x.u.musicPoolId && x.u.musicPerf === undefined && x.u.contentType === CT[type]);
    if (!todo.length) return;
    const mean = scored.reduce((a, x) => a + x.s.lscore, 0) / scored.length;
    const calls = todo.map(x => `MP.record_performance(${JSON.stringify(x.u.musicPoolId)}, ${Number(x.s.lscore)})`).join('; ');
    if (musicPy(`${calls}; p = MP.load_pool(); n = MP.retire_underperformers(p, ${mean}); MP.save_pool(p); print(n)`, 'music pool feedback', type)) {
      for (const x of todo) x.u.musicPerf = x.s.lscore;
      fs.writeFileSync(HISTORY_FILE(), JSON.stringify(h, null, 1));
      logger.info(`music pool: ${todo.length} upload score(s) recorded`);
    }
  } catch (e) { logger.warn(`music pool feedback: ${(e.message || '').slice(0, 160)}`); }
}

/** idempotent: the render already marks its items; this repeats it from result.json (memory/edit-pool-used.json) */
function markUsed(result) {
  try {
    if (result.meme && result.meme.rankingResult) {          // ranking: the reuse-gap ledger (memory/edit-pool-used.json)
      execFileSync(python(), [CORE('ranking_pool.py'), 'mark', '--result', result.meme.rankingResult],
        { timeout: 60000, env: { ...process.env, EDIT_POOL_DIR: poolRoot() } });
      return;
    }
    if (result.meme && result.meme.contentType === CT.list) {
      if (result.meme.listResult) {
        execFileSync(python(), [CORE('anime_list.py'), 'mark', result.meme.listResult, path.basename(result.videoPath)],
          { timeout: 60000, env: { ...process.env, EDIT_POOL_DIR: poolRoot() } });
      }
      return;
    }
    if (!result.resultJson || !fs.existsSync(CORE('vibe_pool.py'))) return;
    execFileSync(python(), [CORE('vibe_pool.py'), 'mark-used', '--result', result.resultJson],
      { timeout: 60000, env: { ...process.env, EDIT_POOL_DIR: poolRoot() } });
  } catch (e) { logger.warn(`mark-used: ${(e.message || '').slice(0, 120)}`); }
}

/** history (the daily guard + the rotation read it), pool ledger, decision log for the learners */
function recordUpload(result, upload) {
  const m = result.meme;
  const h = readJson(HISTORY_FILE(), { uploads: [] });
  h.uploads.push({
    videoId: upload.videoId, url: upload.url, postedAt: new Date().toISOString(), publishAt: upload.publishAt || null,
    contentType: m.contentType, song: m.song, theme: m.theme, emoji: m.emoji, title: result.title, clipIds: m.clipIds,
    clipChannels: m.clipChannels, settings: m.settings, onVideoTitle: m.onVideoTitle, meta: m.meta,
    vibe: m.vibe, longQueued: !!result.longPath || undefined,
    musicPoolId: m.musicPoolId || undefined, songSection: m.songSection || undefined,
  });
  fs.mkdirSync(MEM(), { recursive: true });
  fs.writeFileSync(HISTORY_FILE(), JSON.stringify(h, null, 1));
  markUsed(result);
  if (m.musicPoolId) musicPy(`MP.mark_used(${JSON.stringify(m.musicPoolId)})`, 'music pool mark_used', m.contentType === CT.slowmo ? 'slowmo' : 'sound');
  appendDecision({ vid: upload.videoId, ch: 'meme', title: result.title,
    arm: { contentType: m.contentType, song: m.song, source: null, theme: m.theme, vibe: m.vibe || null, ...(m.settings || {}), ...(m.meta || {}) },
    mode: m.why });
  if (m.metaChoice) recordMetadataChoice(m.metaChoice, { videoId: upload.videoId });
}

/**
 * The long (16:9, full song) version of a posted sound / slow-mo short, rendered AFTER the short is uploaded (owner 2026-11-29:
 * "long form from the shorts we post, with good thumbnails, posted a week later"), with the same song, plus its thumbnail
 * (core/edit/long_thumb.py). Rendering it before the upload (the old wantLong) could push the short past its publish slot.
 * -> { longPath, thumbPath } or null.
 */
async function renderLong({ type, songId, title, outputDir }) {
  if (!['sound', 'slowmo'].includes(type) || !songId) return null;
  const work = path.join(outputDir, `long-${type}-${Date.now()}`);
  fs.mkdirSync(work, { recursive: true });
  const tenv = typeEnv(type);
  const args = [CORE('vibe_edit.py'), '--type', type, '--out', work, '--long-only', '--no-mark', '--song', String(songId)];
  logger.info(`long version: ${type} song ${songId}`);
  const { err } = await runCli(args, Number(process.env.LONG_RENDER_TIMEOUT_MIN || 90), tenv);
  const rep = readJson(path.join(work, 'result.json'), null);
  const longPath = rep && rep.long ? (path.isAbsolute(rep.long) ? rep.long : path.resolve(work, rep.long)) : null;
  if (!longPath || !fs.existsSync(longPath)) {
    logger.warn(`long version failed: ${(rep && (rep.long_error || rep.reason)) || (err && err.message) || 'no file'}`.slice(0, 200));
    return null;
  }
  // the thumbnail text: the song name only (<= 5 words), tagged
  const song = String(title || songId).replace(/\s*\((Anime Remix|slowed[^)]*)\)\s*$/i, '').replace(/\s+but it'?s anime.*$/i, '').split(' - ').slice(-1)[0];
  const thumbPath = path.join(work, 'thumb.jpg');
  const t = await runCli([CORE('long_thumb.py'), longPath, thumbPath, '--title', song, '--tag', type === 'slowmo' ? 'EXTENDED SLOWED' : 'EXTENDED'], 10, {});
  return { longPath, thumbPath: fs.existsSync(thumbPath) ? thumbPath : null, workDir: work, durationS: rep.duration_long || null };
}

module.exports = { renderLong, guardRender, guardRanking, rankingTitle, soundTitle, runRanking, runList, rankingTopics, runNewType, recordUpload, readyVibes, poolSizes, poolMin, poolRoot, markUsed, musicPoolFeedback, typeEnv, SOUND_ENV, SLOWMO_ENV, CT };
