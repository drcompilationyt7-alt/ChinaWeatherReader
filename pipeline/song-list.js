/**
 * Song-list Shorts on the quiz channel (owner 2026-12-21: loves the format, "post them and add this type of video in the pool",
 * made on GitHub without supervision). Takes the first slot of the day on SONG_LIST_DAYS (UTC weekdays, every day since 2026-12-27), or on
 * any day while memory/quiz-channel/songlist-queue.json still holds a ready-made video. Returns null (= the channel makes a
 * normal quiz) when it is not the day, the pool is too small, or any check of core/quiz/song_list.py fails.
 */
const fs = require('fs');
const path = require('path');
const { execFile } = require('child_process');
const learn = require('../core/learning-models');

const ROOT = path.join(__dirname, '..');
const PY = path.join(ROOT, 'core', 'quiz', 'song_list.py');
const QUEUE = path.join(ROOT, process.env.MEMORY_DIR || 'memory', 'songlist-queue.json');
const HISTORY = path.join(ROOT, process.env.MEMORY_DIR || 'memory', 'quiz-history.json');
const REPO = process.env.GITHUB_REPOSITORY || 'drcompilationyt7-alt/ChinaWeatherReader';
const read = (p, d) => { try { return JSON.parse(fs.readFileSync(p, 'utf8')); } catch { return d; } };

/** 'queue' | 'pool' | null: what the song-list slot does now (pure, for tests) */
function slot({ now = new Date(), uploads = [], queue = [], days = process.env.SONG_LIST_DAYS || '0,1,2,3,4,5,6', force = false } = {}) {
  if (String(days).trim() === 'off') return null;
  const today = now.toISOString().slice(0, 10);
  if (!force && uploads.some(u => u.format === 'songlist' && String(u.postedAt || '').startsWith(today))) return null;   // one a day at most
  if (queue.some(q => !q.done)) return 'queue';
  return force || String(days).split(',').map(Number).includes(now.getUTCDay()) ? 'pool' : null;
}

function result({ file, title, songs, plan, kind, question, duration, queueId }) {
  const kpop = /kpop/.test(plan), jpop = /jpop/.test(plan);
  const m = require('./list-meta').listMeta({ plan, kind, title, question, songs });
  return {
    videoPath: file, title, country: 'Asia', category: 'quiz-songlist', editType: 'quiz', geminiScore: null, sourceChannel: null,
    description: m.description, comment: m.comment, tags: m.tags,
    categoryId: '24',
    quiz: { format: 'songlist', theme: plan, seed: null, titleTemplate: `songlist-${kind}`, length: 'list', why: queueId ? 'owner-approved sample' : 'song-list day',
      topic: kpop ? 'kpop' : jpop ? 'jpop' : 'anime', iso2s: songs.map(s => `song:${s.key}`), answers: songs.map(s => (s.artist ? `${s.title} (${s.artist})` : s.title)), duration, queueId },
  };
}

function run(cmd, args, timeout) {
  return new Promise((ok, no) => execFile(cmd, args, { timeout, maxBuffer: 32e6, env: { ...process.env, PYTHONIOENCODING: 'utf-8' } },
    (e, out, err) => (e ? no(new Error(String(err || e.message).trim().split('\n').slice(-2).join(' ').slice(-300))) : ok(String(out)))));
}

async function runSongList({ outputDir, now = new Date(), force = process.env.QUIZ_FORMAT === 'songlist' }) {
  // a format / edition asked for by hand wins over the list
  if ((process.env.QUIZ_FORMAT && process.env.QUIZ_FORMAT !== 'songlist') || process.env.POP_EDITION) return null;
  const items = read(QUEUE, { items: [] }).items || [];
  const what = slot({ now, uploads: read(HISTORY, { uploads: [] }).uploads, queue: items, force });
  if (!what) return null;
  if (what === 'queue') {
    const q = items.find(x => !x.done);
    const file = path.join(outputDir, q.asset);
    await run('curl', ['-fsSL', '--retry', '4', '-o', file, `https://github.com/${REPO}/releases/download/song-list-clips/${q.asset}`], 5 * 60000);
    if (fs.statSync(file).size !== q.size) throw new Error(`${q.asset}: wrong size`);
    return result({ ...q, file, queueId: q.asset });
  }
  const out = await run(learn.pythonCommand() || 'python3', [PY, 'render', '--plan', 'auto', '--scope', 'music', '--out', outputDir, '--history', HISTORY, '--seed', String(Math.floor(now.getTime() / 6e4) % 1e6)], 40 * 60000);
  const r = JSON.parse(out.trim().split('\n').pop());
  return result({ file: r.path, title: r.title, songs: r.songs, plan: r.plan, kind: r.kind, question: r.question, duration: r.duration });
}

/** "What song is this?" is due when none of the last SONG_GUESS_EVERY - 1 normal quizzes was one (pure, for tests) */
function guessDue(uploads, every = process.env.SONG_GUESS_EVERY || '3') {
  if (String(every).trim() === 'off') return false;
  const quizzes = uploads.filter(u => u.format !== 'songlist' && !u.excluded);
  return !quizzes.slice(-Math.max(1, Number(every) - 1)).some(u => u.format === 'song');
}

/**
 * The guess quiz from the reviewed song clips (owner 2026-12-27: "what about the quiz like what song is this ... don't do all ranking"):
 * core/quiz/song_guess.py, every third normal quiz; the other quizzes (idol, VTuber, character, emojis, map ...) keep their turns.
 * null = not its turn. Its format in the history is 'song', like the older song quiz that needed a YouTube download.
 */
async function runSongGuess({ outputDir, now = new Date(), force = process.env.QUIZ_FORMAT === 'song' }) {
  if ((process.env.QUIZ_FORMAT && process.env.QUIZ_FORMAT !== 'song') || process.env.POP_EDITION) return null;
  const ups = read(HISTORY, { uploads: [] }).uploads || [];
  if (!force && !guessDue(ups)) return null;
  const out = await run(learn.pythonCommand() || 'python3', [path.join(ROOT, 'core', 'quiz', 'song_guess.py'), '--kind', process.env.SONG_GUESS_KIND || 'auto', '--out', outputDir,
    '--history', HISTORY, '--seed', String(Math.floor(now.getTime() / 6e4) % 1e6)], 25 * 60000);
  const r = JSON.parse(out.trim().split('\n').pop());
  const k = ups.filter(u => u.format === 'song' && u.length === 'clips' && u.theme === r.kind).length;
  const m = require('./list-meta').guessMeta(r, k);
  return {
    videoPath: r.path, title: m.title, country: 'Asia', category: 'quiz-song', editType: 'quiz', geminiScore: null, sourceChannel: null,
    description: m.description, comment: m.comment, tags: m.tags, categoryId: '24',
    quiz: { format: 'song', theme: r.kind, seed: null, titleTemplate: `song-guess-${k % 3}`, length: 'clips', why: 'song guess turn', topic: r.kind === 'opening' ? 'anime' : r.kind,
      iso2s: r.songs.map(s => `song:${s.key}`), answers: r.songs.map(s => `${s.title} (${s.artist})`), duration: r.duration },
  };
}

/** after the upload: a queued sample is never posted twice */
function markDone(res, up) {
  if (!res.quiz.queueId) return;
  const q = read(QUEUE, { items: [] });
  for (const x of q.items) if (x.asset === res.quiz.queueId) Object.assign(x, { done: true, videoId: up.videoId });
  fs.writeFileSync(QUEUE, JSON.stringify(q, null, 1));
}

module.exports = { runSongList, runSongGuess, guessDue, markDone, slot };

if (require.main === module) {
  const assert = require('assert');
  const tue = new Date('2026-12-29T05:00:00Z'), wed = new Date('2026-12-30T05:00:00Z');
  assert.equal(slot({ now: tue, days: '2,6' }), 'pool');
  assert.equal(slot({ now: wed, days: '2,6' }), null);
  assert.equal(slot({ now: wed, days: '2,6', queue: [{ asset: 'a' }] }), 'queue');
  assert.equal(slot({ now: wed, days: '2,6', queue: [{ asset: 'a', done: true }] }), null);
  assert.equal(slot({ now: tue, days: '2,6', uploads: [{ format: 'songlist', postedAt: '2026-12-29T02:00:00Z' }] }), null);
  assert.equal(slot({ now: tue, days: 'off', queue: [{ asset: 'a' }] }), null);
  const q = (...f) => f.map(format => ({ format }));
  assert.equal(guessDue(q('idol', 'songlist', 'emoji', 'songlist'), '3'), true);
  assert.equal(guessDue(q('song', 'songlist', 'idol', 'songlist'), '3'), false);
  assert.equal(guessDue(q('song', 'idol', 'songlist', 'emoji', 'songlist'), '3'), true);
  assert.equal(guessDue(q('idol', 'emoji'), 'off'), false);
  for (const kind of ['kpop', 'opening', 'jpop']) for (const five of [true, false]) for (const t of require('./list-meta').GUESS_TITLES[kind](five)) assert.ok([...t].length <= 48, t);
  console.log('song-list slot ok');
}
