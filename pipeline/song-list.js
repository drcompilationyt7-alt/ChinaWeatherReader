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
  const names = songs.map((s, i) => `${/^(season|most_viewed)/.test(plan) ? songs.length - i : i + 1}. ${s.title}${s.show || s.artist ? ` - ${s.show || s.artist}` : ''}${s.when ? ` (${s.when})` : ''}`);
  return {
    videoPath: file, title, country: 'Asia', category: 'quiz-songlist', editType: 'quiz', geminiScore: null, sourceChannel: null,
    description: `${question.charAt(0).toUpperCase()}${question.slice(1)}\n\n${names.join('\n')}\n\n${/^season/.test(plan) ? '#anime #newanime #upcominganime' : kpop ? '#kpop #kpopsongs' : jpop ? '#jpop #japanesesongs' : '#anime #animeopenings'} #shorts`,
    comment: /^season/.test(plan) ? 'Which one are you watching first?' : 'Which song did we miss?',
    tags: /^season/.test(plan) ? ['anime', 'upcoming anime', 'new anime', 'anime release dates'] : kpop ? ['kpop', 'kpop songs', 'kpop quiz', 'guess the kpop song'] : jpop ? ['jpop', 'japanese songs', 'jpop songs', 'anime songs'] : ['anime', 'anime openings', 'anime songs', 'anime quiz'],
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

/** after the upload: a queued sample is never posted twice */
function markDone(res, up) {
  if (!res.quiz.queueId) return;
  const q = read(QUEUE, { items: [] });
  for (const x of q.items) if (x.asset === res.quiz.queueId) Object.assign(x, { done: true, videoId: up.videoId });
  fs.writeFileSync(QUEUE, JSON.stringify(q, null, 1));
}

module.exports = { runSongList, markDone, slot };

if (require.main === module) {
  const assert = require('assert');
  const tue = new Date('2026-12-29T05:00:00Z'), wed = new Date('2026-12-30T05:00:00Z');
  assert.equal(slot({ now: tue, days: '2,6' }), 'pool');
  assert.equal(slot({ now: wed, days: '2,6' }), null);
  assert.equal(slot({ now: wed, days: '2,6', queue: [{ asset: 'a' }] }), 'queue');
  assert.equal(slot({ now: wed, days: '2,6', queue: [{ asset: 'a', done: true }] }), null);
  assert.equal(slot({ now: tue, days: '2,6', uploads: [{ format: 'songlist', postedAt: '2026-12-29T02:00:00Z' }] }), null);
  assert.equal(slot({ now: tue, days: 'off', queue: [{ asset: 'a' }] }), null);
  console.log('song-list slot ok');
}
