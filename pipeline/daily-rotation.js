/**
 * Zero Yen Otaku daily rotation: the ONE short a day is a stem edit, a sound edit or a slow-mo edit.
 *
 *   DAILY_TYPE_WEIGHTS  "stem:1,sound:0,slowmo:0" (default: stem only until the owner switches the new types on). 0 disables a type. A type with no weight is never picked.
 *   DAILY_ROTATION      must be "on" for anything but stem (default off = always stem, the old behaviour)
 *
 * Rules: weighted random; never the type of the last upload when another is possible; a new type whose pool is
 * empty (pipeline/newtype-pipeline.js poolSize < NEWTYPE_POOL_MIN) is not eligible; stem is the fallback of the
 * fallback order, so a day is never missed (the runner tries each type in order() until one renders).
 */
// 2026-11-19 owner ("we put it in rotation?"): RANKING is a rotation type like sound / slow-mo (was a weekly Saturday slot
// since 2026-10-25). It needs DAILY_TYPE_WEIGHTS ranking > 0 and an eligible topic (poolSizes.ranking = eligible topics).
// 2026-12-27 owner: LIST = the song-list look of the quiz channel with anime (openings, shows, characters, awaited anime)
const NEW_TYPES = ['sound', 'slowmo', 'ranking', 'list'];
const WEEKLY = [];
const ALL = ['stem', ...NEW_TYPES];

function parseWeights(str = process.env.DAILY_TYPE_WEIGHTS) {
  const w = { stem: 1, sound: 0, slowmo: 0, ranking: 0, list: 0 };
  if (str) {
    for (const part of String(str).split(',')) {
      const [k, v] = part.split(':').map(s => s.trim());
      if (ALL.includes(k) && Number.isFinite(Number(v))) w[k] = Math.max(0, Number(v));
    }
  }
  // RANKING_FROM "YYYY-MM-DD" (repo variable): no ranking before that UTC date (owner 2026-11-19: "push one tomorrow")
  const from = String(process.env.RANKING_FROM || '').trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(from) && new Date().toISOString().slice(0, 10) < from) w.ranking = 0;
  return w;
}

/** content type of an upload record (stem edits predate the field) */
const typeOf = u => String((u && u.contentType) || 'stem-edit').replace(/-edit$/, '').replace('stem-edit', 'stem');
/** (kept for callers) the old weekly slot: ranking is a rotation type since 2026-11-19, never a separate slot */
function rankingDue() { return false; }
const lastType = history => {
  const ups = ((history && history.uploads) || []).filter(u => !u.long);
  return ups.length ? typeOf(ups[ups.length - 1]).replace('stem-edit', 'stem') : null;
};

/**
 * @returns {string[]} the types to try, in order: a weighted random first pick, then the remaining eligible new
 * types, and 'stem' always last (the fallback).
 */
function dailyOrder({ history = { uploads: [] }, weights = parseWeights(), poolSizes = {}, poolMin = 1, rng = Math.random, enabled = process.env.DAILY_ROTATION === 'on' } = {}) {
  if (!enabled) return ['stem'];
  // owner 2026-12-28: rankings and anime lists both keep going out, the one that does better more often
  weights = require('./style-share').balanceTypes(weights, (history && history.uploads) || []);
  const last = lastType(history);
  const eligible = ['stem', ...NEW_TYPES].filter(t => weights[t] > 0 && (t === 'stem' || (poolSizes[t] || 0) >= poolMin));
  if (!eligible.length) return ['stem'];
  // owner 2026-12-24 (rankings do best, other types stop at the first test audience): the types in DAILY_REPEAT_OK may run
  // on two days in a row, their weight decides
  const repeatOk = String(process.env.DAILY_REPEAT_OK || '').split(',').map(s => s.trim());
  let cand = eligible.filter(t => t !== last || repeatOk.includes(t));
  if (!cand.length) cand = eligible;  // only one type left: a repeat is better than no short
  // owner 2026-11-05 "i need to diversify": the type that has gone the longest without a post goes first (a cycle
  // stem -> sound -> slow-mo), weighted random only between types tied on that (DAILY_ROTATION_BALANCE=0: plain weighted)
  if (process.env.DAILY_ROTATION_BALANCE !== '0' && cand.length > 1) {
    const ups = ((history && history.uploads) || []).filter(u => !u.long);
    const age = t => { for (let i = ups.length - 1; i >= 0; i--) if (typeOf(ups[i]) === t) return ups.length - 1 - i; return Infinity; };
    // owner 2026-12-02 "ranking has to be shown more ... the others still show a bit, not split the same": weighted
    // round robin, a type is due by (posts since it last ran + 1) x its weight, so the shares follow DAILY_TYPE_WEIGHTS
    // (never the same type twice in a row; never-posted types count as long-unposted)
    const due = t => (Math.min(age(t), 50) + 1) * weights[t];
    const oldest = Math.max(...cand.map(due));
    const first = cand.filter(t => Math.abs(due(t) - oldest) < 1e-9);
    cand = [...first, ...cand.filter(t => !first.includes(t)).sort((a, b) => due(b) - due(a))];
    if (first.length === 1) cand = [first[0], ...cand.slice(1)];
    else {
      // weighted draw among the tied ones, the rest keep their oldest-first order
      const rest = cand.slice(first.length);
      const left = [...first], drawn = [];
      while (left.length) {
        const total = left.reduce((a, t) => a + weights[t], 0);
        let r = rng() * total, i = 0;
        for (; i < left.length - 1; i++) { r -= weights[left[i]]; if (r < 0) break; }
        drawn.push(left.splice(i, 1)[0]);
      }
      cand = [...drawn, ...rest];
    }
    const pick = [...cand];
    for (const t of eligible) if (!pick.includes(t)) pick.push(t);
    const f = pick[0];
    return [f, ...pick.slice(1).filter(t => t !== 'stem'), ...(f === 'stem' ? [] : ['stem'])];
  }
  const pick = [];
  const left = [...cand];
  while (left.length) {
    const total = left.reduce((a, t) => a + weights[t], 0);
    let r = rng() * total, i = 0;
    for (; i < left.length - 1; i++) { r -= weights[left[i]]; if (r < 0) break; }
    pick.push(left.splice(i, 1)[0]);
  }
  // the type we avoided (if eligible) and stem come after as fallbacks
  for (const t of eligible) if (!pick.includes(t)) pick.push(t);
  if (!pick.includes('stem')) pick.push('stem');
  // stem is the final fallback unless it was the weighted first pick
  const first = pick[0];
  return [first, ...pick.slice(1).filter(t => t !== 'stem'), ...(first === 'stem' ? [] : ['stem'])];
}

module.exports = { dailyOrder, parseWeights, lastType, typeOf, rankingDue, NEW_TYPES, WEEKLY, ALL };
