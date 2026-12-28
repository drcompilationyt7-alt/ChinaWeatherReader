/**
 * Two styles of the same thing both keep going out; the one that does better goes out more often (owner 2026-12-28: "i would like
 * to have both styles uploading, just change the frequency depending on which is doing better").
 *
 *   looks   the ranking board / the card look (title first, then each edit with its name)
 *   types   rankings / anime lists: they share their DAILY_TYPE_WEIGHTS total
 *
 * Measure: `reward` of core/experiment-log.js (views at 48 h -> 7 days on the channel's own scale, so old and new posts compare
 * fairly). Half and half until each style has MIN_N scored posts; a small sample moves the share only a little; no style ever
 * falls under FLOOR, so the test never ends and a change of taste is noticed.
 */
const { loadStats } = require('../core/performance-tracker');

const SINCE = '2026-12-27';      // both styles exist since then: older posts would compare different months
const MIN_N = 3, PRIOR = 4, KEEP = 20, MIN_AGE = 2, GAIN = 1.6, FLOOR = 0.25;

/** {arm: share} for two arms. uploads: history records; armOf(upload) -> arm or null */
function shares(uploads, armOf, arms, { stats, floor = FLOOR } = {}) {
  let st = stats;
  if (st === undefined) { try { st = loadStats(); } catch { st = null; } }
  const by = new Map(((st && st.videos) || []).map(v => [v.videoId, v]));
  const info = {};
  for (const a of arms) {
    const r = uploads.filter(u => !u.long && String(u.postedAt || '') >= SINCE && armOf(u) === a).map(u => by.get(u.videoId))
      .filter(v => v && v.ageDays >= MIN_AGE && Number.isFinite(v.reward)).slice(-KEEP).map(v => v.reward);
    info[a] = { n: r.length, sum: r.reduce((x, y) => x + y, 0) };
  }
  const [a, b] = arms;
  let p = 0.5;
  if (Math.min(info[a].n, info[b].n) >= MIN_N) {
    const all = (info[a].sum + info[b].sum) / (info[a].n + info[b].n);
    const m = x => (info[x].sum + PRIOR * all) / (info[x].n + PRIOR);
    p = 1 / (1 + Math.exp(-GAIN * (m(a) - m(b))));
    p = Math.min(1 - floor, Math.max(floor, p));
  }
  return { share: { [a]: p, [b]: 1 - p }, n: { [a]: info[a].n, [b]: info[b].n } };
}

/** the arm that is furthest behind its share over the last posts (ties: not the one shown last) */
function nextArm(uploads, armOf, arms, share, window = 12) {
  const past = uploads.filter(u => !u.long && String(u.postedAt || '') >= SINCE).map(armOf).filter(x => arms.includes(x)).slice(-window);
  const behind = x => share[x] * (past.length + 1) - past.filter(y => y === x).length - (past[past.length - 1] === x ? 1e-6 : 0);
  return [...arms].sort((x, y) => behind(y) - behind(x))[0];
}

const LOOKS = ['board', 'cards'];
const lookOf = u => (u.contentType === 'ranking-edit' ? (u.settings || {}).look || 'board' : null);

function nextLook(uploads, opt = {}) {
  const s = shares(uploads, lookOf, LOOKS, opt);
  return { look: nextArm(uploads, lookOf, LOOKS, s.share), ...s };
}

/** DAILY_TYPE_WEIGHTS with the ranking + list total split by how the two do */
function balanceTypes(weights, uploads, opt = {}) {
  if (!(weights.ranking > 0 && weights.list > 0)) return weights;
  const total = weights.ranking + weights.list;
  const s = shares(uploads, u => ({ 'ranking-edit': 'ranking', 'list-edit': 'list' })[u.contentType] || null, ['ranking', 'list'], { floor: 0.3, ...opt });
  if (Math.min(s.n.ranking, s.n.list) < MIN_N) return weights;
  return { ...weights, ranking: total * s.share.ranking, list: total * s.share.list };
}

module.exports = { shares, nextArm, nextLook, balanceTypes, lookOf, LOOKS };

// self-test: node pipeline/style-share.js
if (require.main === module) {
  const assert = require('assert');
  const run = (good, days = 200) => {                  // a channel where one look does `good` better
    const ups = [], stats = { videos: [] }, cnt = { board: 0, cards: 0 };
    let seed = 7;
    const rnd = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647 - 0.5; };
    for (let i = 0; i < days; i++) {
      const visible = { videos: stats.videos.slice(0, Math.max(0, i - 2)) };        // the newest posts have no score yet
      const { look } = nextLook(ups, { stats: visible });
      if (i >= 40) cnt[look]++;
      ups.push({ contentType: 'ranking-edit', videoId: `v${i}`, postedAt: '2027-01-01', settings: { look } });
      stats.videos.push({ videoId: `v${i}`, ageDays: 5, reward: rnd() * 2.4 + (look === 'cards' ? good : 0) });
    }
    return cnt.cards / (cnt.cards + cnt.board);
  };
  const [bad, same, better, far] = [run(-1.5), run(0), run(0.6), run(3)];
  console.log('share of the card look when it does much worse / the same / better / far better:', [bad, same, better, far].map(x => x.toFixed(2)).join(' '));
  assert(bad >= 0.2 && bad < 0.35 && same > 0.35 && same < 0.65 && better > 0.55 && far > 0.7 && far <= 0.8);
  let ups = [];
  const first = [];
  for (let i = 0; i < 6; i++) { const l = nextLook(ups, { stats: null }).look; first.push(l); ups = [...ups, { contentType: 'ranking-edit', postedAt: '2027', settings: { look: l } }]; }
  assert(first.every((l, i) => !i || l !== first[i - 1]));         // no scores yet: in turn
  const w = { stem: 1.5, ranking: 4, list: 4 };
  assert.deepStrictEqual(balanceTypes(w, [], { stats: null }), w);
  const mk = (t, r) => [0, 1, 2, 3].map(i => ({ contentType: t, videoId: t + i, postedAt: '2027', r }));
  const U = [...mk('ranking-edit', 0), ...mk('list-edit', 1)];
  const b = balanceTypes(w, U, { stats: { videos: U.map(u => ({ videoId: u.videoId, ageDays: 4, reward: u.r })) } });
  assert(b.list > b.ranking && Math.abs(b.list + b.ranking - 8) < 1e-9 && b.stem === 1.5);
  console.log('style-share self-test ok', b);
}
