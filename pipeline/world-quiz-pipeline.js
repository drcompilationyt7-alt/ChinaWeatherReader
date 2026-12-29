/**
 * World Quiz pipeline: original geography quiz shorts.
 *
 * Every short is rendered from open data (Wikidata CC0, Natural Earth, public
 * domain flags) by core/quiz/render_quiz.py, with a synthesised soundtrack,
 * so nothing is re-uploaded and there is nothing for Content ID to match.
 *
 *   1. pick a format (flag / shape / capital / bigger / crowd) by Thompson
 *      sampling, trained only on how our own quiz uploads performed
 *   2. pick a theme (world, or an Asia / Europe / Africa / Americas edition)
 *   3. render, avoiding answers used in recent quizzes
 *   4. metadata (core/metadata): the title style (keyword / speed / challenge / fans / casual /
 *      ramp / LLM-written, + styles the weekly step adds), hashtag set, emoji set and description
 *      hook are bandit arms learned across all formats; the template rotates inside the style
 *   5. description with the answers, hashtags, tags, translated titles
 *
 * Like the fastest-growing meme channels (one narrow format, repeated), a quiz
 * that clearly beats the channel gets a follow-up in the same format, theme
 * and title style ("double down on hits"), and a quick 3-round cut (~15 s)
 * is tested against the standard 5-round one (~25 s).
 *
 * memory/quiz-history.json keeps every quiz upload (never expires) so the
 * learners can join it with memory/performance-stats.json.
 */
const path = require('path');
const fs = require('fs');
const { execFile } = require('child_process');
const { Logger } = require('../core/logger');
const learn = require('../core/learning-models');
const { loadStats } = require('../core/performance-tracker');
const { seasonalDue, seasonalOptions, leastRecent, buildPopPlan, markUsed, key: popKey, pickEdition, freshCount, topUpEdition, llmJSON, topicFresh, loadBank } = require('./pop-quiz-content');
const balancer = require('./quiz-balancer');
const guard = require('./quiz-guard');
const { aiNarratorLines, recordAiLines } = require('./pop-narrator-ai');
const { decay, appendDecision } = require('../core/experiment-log');
const pop = require('./pop-quiz-meta');
const metadata = require('../core/metadata');
const titleStyle = require('../core/metadata/title-style');

const logger = new Logger('WorldQuiz');

const ROOT = path.join(__dirname, '..');
const RENDERER = path.join(ROOT, 'core', 'quiz', 'render_quiz.py');
const HISTORY_FILE = path.resolve(ROOT, process.env.MEMORY_DIR || 'memory', 'quiz-history.json');

const GEO_FORMATS = ['flag', 'shape', 'capital', 'bigger', 'crowd'];
const POP_FORMATS = ['emoji', 'trivia', 'wyr', 'city', 'character', 'idol', 'opening', 'cityphoto', 'vtuber', 'duel', 'scene', 'voice', 'song',
  'nightcity', 'cuisine',   // nightly-mined pools; off by themselves until the reviewed pool has NEW_POOL_MIN fresh items
  // silhouette / eyes / outfit stay out of the rotation until the owner has reviewed the samples: POP_NEW_FORMATS=1 turns them on
  ...(process.env.POP_NEW_FORMATS === '1' ? ['silhouette', 'eyes', 'outfit'] : [])];
// QUIZ_FORMATS picks the channel's formats (the quiz channel runs the pop set + Asia geography)
const FORMATS = (process.env.QUIZ_FORMATS || GEO_FORMATS.join(','))
  .split(',').map(f => f.trim()).filter(f => GEO_FORMATS.includes(f) || POP_FORMATS.includes(f));
const isPop = f => POP_FORMATS.includes(f);
// exploration weights; on the pop channel the geography formats are only a side dish. The new formats
// (song, voice, and emoji / wyr with their song and photo reveals) get a generous share while they have no data.
const FALLBACK_WEIGHTS = FORMATS.some(isPop)
  // re-weighted 2026-10-31 from the views of 10-01..10-30 (owner: views down): ~1000-1800 for idol / song / shape / outfit /
  // scene / kpop wyr, ~200-500 for opening / character / voice / duel / text trivia / city map.
  // 2026-11-11 from 10-28..11-11 (owner: "why so low views"): ~1-1.4K emoji (K-pop song) / idol / outfit / character /
  // shape / city photo / eyes / silhouette; duel ~500, food trivia 200-1000, song 42-1K, opening 9 / 129, China map 3 / 14
  // 2026-11-12 medians (2+ days old): scene 1200, character 1193, idol 1178, outfit 1164, shape 1082 (79 % watched, the best),
  // cuisine 1035, city photo 991, eyes 974, silhouette 859, emoji 706, vtuber 658, voice 507, duel 499, song 474 (42 / 15
  // lately), opening 354, trivia 298, would-you-rather 167
  // 2026-11-28 analytics (engaged views / views = viewers who did not swipe): idol 54 %, character 52 %, shape 50 %, scene 49 %,
  // outfit 49 %, emoji 48 %, vtuber 46 %, cuisine 44 %, trivia 41 %, silhouette 41 %, cityphoto 40 %, eyes 40 %, wyr 34 %; the
  // weights lean toward the winners (city / opening / duel / voice are paused in QUIZ_FORMATS, their weights kept)
  ? { emoji: 0.35, trivia: 0.08, wyr: 0.06, city: 0.02, character: 0.42, idol: 0.5, opening: 0.04, flag: 0.05, shape: 0.6,
    cityphoto: 0.2, nightcity: 0.2, cuisine: 0.28, vtuber: 0.18, duel: 0.08, scene: 0.38, voice: 0.05, song: 0.08, silhouette: 0.2, eyes: 0.2, outfit: 0.38 }
  : { flag: 0.3, shape: 0.2, capital: 0.15, bigger: 0.2, crowd: 0.15 };
const ROTATE_RECENT = 3;  // formats of the last 3 uploads are drawn less (and the last one never), so days rotate
// owner 2026-10-15: no format repeats within NO_REPEAT_DAYS uploads, geography at most 1 in GEO_EVERY uploads,
// and the view data only steers half of the picks (EXPLORE_SHARE)
const NO_REPEAT_DAYS = Number(process.env.QUIZ_NO_REPEAT || 3);
const GEO_EVERY = Number(process.env.QUIZ_GEO_EVERY || 4);   // owner 12-02 'the country things do good' (shape 1996 / 1425 views): 1 in 7 -> 1 in 4
const EXPLORE_SHARE = Number(process.env.QUIZ_EXPLORE_SHARE || 0.5);
const GEO_SET = new Set([...GEO_FORMATS, 'city']);
function blockedFormats(history) {
  const ups = history.uploads || [];
  // the pop channel: the balancer's rules (no format within NO_REPEAT_DAYS days, nor in the last 3 uploads; the geography cap)
  if (FORMATS.some(isPop)) return balancer.blockedFormats(ups.filter(u => !u.excluded), { noRepeatDays: NO_REPEAT_DAYS, geoEvery: GEO_EVERY });
  const out = new Set(ups.slice(-NO_REPEAT_DAYS).map(u => u.format));
  if (FORMATS.some(isPop) && ups.slice(-(GEO_EVERY - 1)).some(u => GEO_SET.has(u.format))) for (const f of GEO_SET) out.add(f);
  return out;
}
const THEMES = [['world', 0.62], ['asia', 0.16], ['europe', 0.08], ['africa', 0.07], ['americas', 0.07]];
const THEMED_FORMATS = new Set(['flag', 'shape', 'capital']);

const PLAYLISTS = {
  flag: 'World Quiz: Guess the Flag',
  shape: 'World Quiz: Guess the Country by Shape',
  capital: 'World Quiz: Capital Cities',
  bigger: 'World Quiz: Which Country Is Bigger?',
  crowd: 'World Quiz: Which Country Has More People?',
};

const HASHTAGS = {
  flag: '#flagquiz #geography #quiz',
  shape: '#geography #countryquiz #maps',
  capital: '#capitals #geography #quiz',
  bigger: '#geography #maps #truesize',
  crowd: '#population #geography #quiz',
};

// what people search for each geography format (the metadata optimizer's title keyword)
const GEO_KEYWORD = {
  flag: { keyword: 'flag quiz', Keyword: 'Flag Quiz', any: ['flag'], emoji: '🚩' },
  shape: { keyword: 'guess the country', Keyword: 'Guess the Country', any: ['country', 'countries', 'shape'], emoji: '🗺️' },
  capital: { keyword: 'capital quiz', Keyword: 'Capital Cities Quiz', any: ['capital'], emoji: '🏛️' },
  bigger: { keyword: 'which country is bigger', Keyword: 'Which Country Is Bigger', any: ['bigger', 'size'], emoji: '🌍' },
  crowd: { keyword: 'population quiz', Keyword: 'Population Quiz', any: ['people', 'population'], emoji: '👥' },
};

const TAGS = {
  base: ['geography quiz', 'world quiz', 'geography', 'quiz', 'trivia', 'country quiz', 'general knowledge', 'guess the country'],
  flag: ['flag quiz', 'guess the flag', 'flags of the world', 'world flags', 'vexillology'],
  shape: ['country shape quiz', 'guess the country by shape', 'map quiz', 'maps', 'country outlines'],
  capital: ['capital cities quiz', 'capitals quiz', 'guess the capital', 'world capitals'],
  bigger: ['which country is bigger', 'true size of countries', 'map projection', 'country size comparison', 'mercator'],
  crowd: ['population quiz', 'country population', 'which country has more people', 'population comparison'],
};

const THEME_WORD = { asia: 'Asian', europe: 'European', africa: 'African', americas: 'Americas' };

// Title templates. `when` limits a template to plans it makes sense for.
const TITLE_TEMPLATES = {
  flag: [
    { id: 'flag-3sec', style: 'speed', text: () => 'Guess the Flag in 3 Seconds 🌍', when: p => p.theme === 'world' },
    { id: 'flag-all5', style: 'challenge', text: p => `Can You Name All ${p.rounds.length} Flags? 🚩` },
    { id: 'flag-ramp', style: 'ramp', text: () => 'Flag Quiz: Easy to IMPOSSIBLE 🔥', when: p => p.theme === 'world' },
    { id: 'flag-expert', style: 'fans', text: p => `Flag Quiz: Only Experts Get ${p.rounds.length}/${p.rounds.length} 🌍` },
    { id: 'flag-casual', style: 'casual', text: () => 'this flag quiz gets hard fast 🔥' },
    { id: 'flag-casual-last', style: 'casual', text: () => 'this flag quiz has a trap at the end 👀', when: p => p.rounds.some(r => r.decoy) },
    { id: 'flag-timer', style: 'speed', text: () => 'Name These Flags Before Time Runs Out ⏱️' },
    { id: 'flag-theme', style: 'challenge', text: p => `${THEME_WORD[p.theme]} Flag Quiz: Can You Get ${p.rounds.length}/${p.rounds.length}? 🌏`, when: p => p.theme in THEME_WORD },
    { id: 'flag-theme-3sec', style: 'speed', text: p => p.theme === 'americas' ? 'Flags of the Americas in 3 Seconds 🌎' : `Guess the ${THEME_WORD[p.theme]} Flag in 3 Seconds 🌏`, when: p => p.theme in THEME_WORD },
    { id: 'flag-lookalike', style: 'fans', text: () => 'Flag Quiz: Watch Out for the Last One 😅', when: p => p.rounds.some(r => r.decoy) },
  ],
  shape: [
    { id: 'shape-guess', style: 'keyword', text: () => 'Guess the Country by Its Shape 🗺️' },
    { id: 'shape-all5', style: 'challenge', text: p => `Can You Recognize These ${p.rounds.length} Countries? 🗺️` },
    { id: 'shape-casual', style: 'casual', text: () => 'guess the country by its shape 👀' },
    { id: 'shape-ramp', style: 'ramp', text: () => 'Country Shape Quiz: Easy to IMPOSSIBLE 🔥' },
    { id: 'shape-outline', style: 'keyword', text: () => 'Name the Country From Its Outline 🌍' },
    { id: 'shape-theme', style: 'challenge', text: p => `${THEME_WORD[p.theme]} Country Shape Quiz: How Many? 🌏`, when: p => p.theme in THEME_WORD && p.theme !== 'americas' },
  ],
  capital: [
    { id: 'cap-3sec', style: 'speed', text: () => 'Name the Capital in 3 Seconds 🏛️' },
    { id: 'cap-trap', style: 'fans', text: p => `Capital Quiz: Watch Out for No. ${p.rounds.findIndex(r => r.decoy) + 1} 😅`, when: p => p.rounds.some(r => r.decoy) },
    { id: 'cap-ramp', style: 'ramp', text: () => 'Capital City Quiz: Easy to IMPOSSIBLE 🔥' },
    { id: 'cap-know', style: 'challenge', text: () => 'Do You Know These Capitals? 🌍' },
    { id: 'cap-casual', style: 'casual', text: () => 'this capital quiz gets hard fast 🔥' },
    { id: 'cap-theme', style: 'challenge', text: p => p.theme === 'americas' ? 'Capitals of the Americas Quiz 🌎' : `${THEME_WORD[p.theme]} Capital Quiz: Get ${p.rounds.length}/${p.rounds.length}? 🏛️`, when: p => p.theme in THEME_WORD },
  ],
  bigger: [
    { id: 'big-actually', style: 'keyword', text: () => 'Which Country Is Actually Bigger? 🤯' },
    { id: 'big-vs', style: 'keyword', text: p => `${p.rounds[0].left.name} vs ${p.rounds[0].right.name}: Which Is Bigger? 🌍`, when: p => (p.rounds[0].left.name + p.rounds[0].right.name).length <= 34 },
    { id: 'big-maplies', style: 'challenge', text: () => 'The Map Lies! Which Country Is Bigger? 🗺️' },
    { id: 'big-realsize', style: 'keyword', text: () => 'Real Size Quiz: Which Country Is Bigger? 📏' },
    { id: 'big-casual', style: 'casual', text: () => 'which country is bigger? the map lies 🤯' },
  ],
  crowd: [
    { id: 'crowd-more', style: 'keyword', text: () => 'Which Country Has More People? 👥' },
    { id: 'crowd-vs', style: 'keyword', text: p => `${p.rounds[0].left.name} or ${p.rounds[0].right.name}: Who Has More People? 🤔`, when: p => (p.rounds[0].left.name + p.rounds[0].right.name).length <= 30 },
    { id: 'crowd-harder', style: 'challenge', text: () => 'Population Quiz: Harder Than It Looks 🤯' },
    { id: 'crowd-guess', style: 'keyword', text: () => 'Guess Which Country Has More People 🌍' },
    { id: 'crowd-casual', style: 'casual', text: () => 'which country has more people? 👥' },
  ],
  ...pop.POP_TITLE_TEMPLATES,
};

const LOCALES = ['es', 'pt', 'fr', 'de', 'it', 'hi', 'id', 'ar', 'ru', 'ja', 'ko', 'tr', 'vi', 'pl'];

// ─── history ─────────────────────────────────────────────────────

function loadHistory() {
  try { return JSON.parse(fs.readFileSync(HISTORY_FILE, 'utf8')); } catch { return { uploads: [] }; }
}

function saveHistory(h) {
  fs.mkdirSync(path.dirname(HISTORY_FILE), { recursive: true });
  fs.writeFileSync(HISTORY_FILE, JSON.stringify(h, null, 1));
}

/** Store a finished upload so later runs can learn from it. */
function recordUpload(result, upload) {
  const h = loadHistory();
  h.uploads.push({
    videoId: upload.videoId, url: upload.url, postedAt: new Date().toISOString(), publishAt: upload.publishAt || null,
    format: result.quiz.format, theme: result.quiz.theme, seed: result.quiz.seed, length: result.quiz.length,
    edition: result.quiz.edition || undefined,
    hookV2: process.env.POP_HOOK_V2 === '1' ? true : process.env.POP_HOOK_V2_MODE === 'mix' ? false : undefined,   // retention cut (core/quiz/render_quiz.py V2_*): compare views with / without
    aiLines: result.quiz.aiLines || undefined,
    followUpOf: result.quiz.followUpOf || undefined,
    titleTemplate: result.quiz.titleTemplate, title: result.title, answers: result.quiz.iso2s,
    meta: result.quiz.meta || undefined,
  });
  saveHistory(h);
  if (result.quiz.keys) markUsed(result.quiz.keys);
  if (result.quiz.aiLines) recordAiLines(result.quiz.aiLines.filter(l => l.used !== 'pool').map(l => l.template || l.line));
  // the metadata arms (titleStyle, hashtagSet, emojiSet, descHook) go in the decision log for the learner
  appendDecision({ vid: upload.videoId, ch: 'quiz', title: result.title,
    arm: { format: result.quiz.format, topic: result.quiz.topic || result.quiz.theme, length: result.quiz.length, title: result.quiz.titleTemplate,
      ...(result.quiz.edition ? { edition: result.quiz.edition } : {}),
      ...(result.quiz.meta || {}) },
    mode: result.quiz.followUpOf ? 'followup' : (result.quiz.why || 'pick') });
  if (result.quiz.metaChoice) metadata.recordMetadataChoice(result.quiz.metaChoice, { videoId: upload.videoId });
}

function recentIso(history, format, days) {
  const cutoff = Date.now() - days * 86400000;
  const out = new Set();
  for (const u of history.uploads) {
    if (new Date(u.postedAt).getTime() < cutoff) continue;
    if (format && u.format !== format) continue;
    for (const iso of u.answers || []) out.add(iso);
  }
  return out;
}

// ─── learning ────────────────────────────────────────────────────

/** Quiz uploads joined with their latest stats (lscore = log views/day, engagement-weighted). */
function scoredQuizUploads(stats, history) {
  const byId = new Map(((stats && stats.videos) || []).map(v => [v.videoId, v]));
  const out = history.uploads
    .filter(u => !u.excluded)   // a broken upload (2026-10-19: empty short, privated) must not steer format / edition learning
    .map(u => ({ ...u, stat: byId.get(u.videoId) }))
    .filter(u => u.stat && typeof u.stat.lscore === 'number' && (u.stat.ageDays || 0) >= 1.5);
  // learn from the fixed-checkpoint reward (core/experiment-log.js) once every upload has one;
  // w: older results count less (10% per week), the channel keeps changing
  const useReward = out.length && out.every(u => typeof u.stat.reward === 'number');
  return out.map(u => ({ ...u, learn: useReward ? u.stat.reward : u.stat.lscore, w: decay(u.stat.ageDays) }));
}

/** Weighted Thompson draw: (sum w*x + prior) / (sum w + 1) plus noise shrinking with the evidence. */
function weightedDraw(obs, prior, noise) {
  const n = obs.reduce((a, u) => a + u.w, 0);
  const mean = (obs.reduce((a, u) => a + u.w * u.x, 0) + prior) / (n + 1);
  return { n, draw: mean + gaussian() * noise / Math.sqrt(n + 1) };
}

function percentileRewards(items) {
  const sorted = [...items].sort((a, b) => a.learn - b.learn);
  const rank = new Map(sorted.map((u, i) => [u.videoId, sorted.length > 1 ? i / (sorted.length - 1) : 0.5]));
  return items.map(u => ({ ...u, reward: rank.get(u.videoId) }));
}

function pickWeighted(pairs) {
  const tot = pairs.reduce((a, [, w]) => a + w, 0);
  let x = Math.random() * tot;
  for (const [k, w] of pairs) { x -= w; if (x <= 0) return k; }
  return pairs[pairs.length - 1][0];
}

/**
 * The balancer's never-post-empty gate (pipeline/quiz-balancer.js): a (format, topic) is a candidate only when its stored
 * pool has a full quiz of fresh real items (plus a spare for trivia, whose rounds can be dropped for a missing picture).
 * Open-data geography formats are always available; would-you-rather may still be written on demand while an LLM is up.
 */
const NEW_POOL_FORMATS = ['nightcity', 'cuisine'];
const NEW_POOL_MIN = Number(process.env.QUIZ_NEW_POOL_MIN || 15);   // a new format starts once its reviewed pool has 15 fresh items
function poolAvailability() {
  let bank = null;
  try { bank = loadBank(); } catch {}
  const memo = new Map();
  const llmUp = process.env.QUIZ_LLM !== 'off' && Object.keys(process.env).some(k => /^(GEMINI|OPENROUTER)_API_KEY(_\d+)?$/.test(k) && process.env[k]);
  return (f, topic) => {
    const k = `${f}|${topic}`;
    if (memo.has(k)) return memo.get(k);
    let ok;
    if (GEO_FORMATS.includes(f) || f === 'city') ok = true;
    else if (!bank) ok = false;
    else {
      const need = Math.max(guard.requiredRounds(f, 'standard', LENGTHS) + (f === 'trivia' ? 1 : 0), NEW_POOL_FORMATS.includes(f) ? NEW_POOL_MIN : 0);
      const n = topicFresh(f, topic, bank);
      ok = n >= need || (f === 'wyr' && llmUp);
    }
    memo.set(k, ok);
    return ok;
  };
}

/**
 * Gaussian Thompson sampling over formats on percentile rewards (how each quiz
 * ranked among our quizzes). 15% of picks explore. Consecutive days rotate: the
 * last upload's format is never picked again right away, and the formats of the
 * last ROTATE_RECENT uploads are drawn less (exploration weight x0.3, Thompson -0.15).
 */
function pickFormat(stats, history, forced, opts = {}) {
  if (forced && FORMATS.includes(forced)) return { format: forced, why: 'forced' };
  // the pop channel: type family -> topic -> format (owner 2026-10-20), see pipeline/quiz-balancer.js
  if (FORMATS.some(isPop) && process.env.QUIZ_BALANCER !== 'off') {
    const b = pickBalanced(stats, history, opts);
    if (b) return b;
  }
  const blocked = blockedFormats(history);
  let allowed = FORMATS.filter(f => !blocked.has(f));
  if (!allowed.length) allowed = FORMATS;
  const scored = percentileRewards(scoredQuizUploads(stats, history));
  // owner 2026-10-15: views steer the pick, but not much -> half of the picks ignore the view data
  if (Math.random() < EXPLORE_SHARE || scored.length < 6) {
    const f = pickWeighted(allowed.map(f => [f, FALLBACK_WEIGHTS[f] || 0.1]));
    return { format: f, why: scored.length < 6 ? `exploring (${scored.length} scored quizzes so far)` : 'exploration draw' };
  }
  let best = null;
  const draws = [];
  for (const f of allowed) {
    const { n, draw } = weightedDraw(scored.filter(u => u.format === f).map(u => ({ x: u.reward, w: u.w })), 0.5, 0.25);
    draws.push(`${f}=${draw.toFixed(2)}(${n.toFixed(1)})`);
    if (!best || draw > best.draw) best = { f, draw };
  }
  return { format: best.f, why: `thompson ${draws.join(' ')}` };
}

/** Balanced pick: the balancer chooses family + topic; inside it views steer at most half of the picks (Thompson), the rest
 * explore with FALLBACK_WEIGHTS x a staleness boost (a format with a strong past reward that has not aired lately). */
function pickBalanced(stats, history, { available = poolAvailability(), rng = Math.random, now = Date.now() } = {}) {
  const uploads = (history.uploads || []).filter(u => !u.excluded);
  // weak = formats the views put below 0.1 (text trivia, 3 s song, opening, voice, map): never a topic's only option if avoidable
  const weak = new Set(Object.keys(FALLBACK_WEIGHTS).filter(f => FALLBACK_WEIGHTS[f] < 0.1));
  const planB = () => balancer.plan({ formats: FORMATS, uploads, available, rng, now, noRepeatDays: NO_REPEAT_DAYS, geoEvery: GEO_EVERY, weak });
  let b = planB();
  if (!b.candidates.length) return null;
  // a seasonal edition is due (every other video in its month, anime themes only: owner 2026-10-31): only formats the
  // theme has material for; the balancer is re-drawn (up to 12 times) until its family / topic can carry the edition
  const recentEds = uploads.slice(-6).map(u => u.edition || null);
  const due = seasonalDue(recentEds, new Date(now));
  if (due.length) {
    // 2026-12-01 (owner: a K-pop Christmas edition next to the anime one): every due theme brings its own (format, topic)
    // options (winter: anime formats, kpop_xmas: K-pop emoji / wyr / trivia); the theme with fewer recent videos goes first, so
    // the two take turns (~half each), and the balancer is re-drawn (up to 12 times) until its candidates fit that theme
    const opts = seasonalOptions(due).filter(o => FORMATS.includes(o.format));
    const order = leastRecent([...new Set(opts.map(o => o.edition))], recentEds, rng);
    // jpop_xmas (2026-12-05): its 'jpop song' emoji takes the balancer's music emoji slot ('kpop song')
    const sameTopic = (a, b) => a === b || (a === 'kpop song' && b === 'jpop song');
    const fitOf = (c, ed) => opts.find(o => o.edition === ed && o.format === c.format && (!c.topic || sameTopic(c.topic, o.topic) || c.format === 'duel'));
    let found = false;
    // 2026-12-29 (owner: K-pop first here): only a K-pop edition is pushed through; an anime one runs when the balancer drew a format it fits
    const pushed = ed => opts.some(o => o.edition === ed && /kpop/.test(String(o.topic)));
    for (const ed of order) {
      for (let i = 0; i < (pushed(ed) ? 12 : 1) && !found; i++) {
        const seasonal = b.candidates.filter(c => fitOf(c, ed)).map(c => ({ ...c, topic: fitOf(c, ed).topic, edition: ed }));
        if (seasonal.length) { b.candidates = seasonal; b.why = `${b.why}; seasonal ${ed} due`; found = true; break; }
        const nb = planB();
        if (nb.candidates.length) b = nb;
      }
      if (found) break;
    }
    // 2026-12-01: the first Christmas day went out as a K-pop idol quiz (12 re-draws all landed on k-pop / geo): the
    // seasonal edition wins over the balancer, candidates built from the first theme's own formats and topic
    const first = order.find(pushed);
    const forced = first ? opts.filter(o => o.edition === first) : [];
    if (!found && forced.length) { b.candidates = forced.map(o => ({ ...o })); b.why = `${b.why}; seasonal ${first} due (forced)`; }
  }
  const scored = percentileRewards(scoredQuizUploads(stats, history));
  const meanReward = f => { const r = scored.filter(u => u.format === f); return r.length ? r.reduce((a, u) => a + u.reward, 0) / r.length : 0.5; };
  const lastAt = f => { const u = [...uploads].reverse().find(x => x.format === f); return u ? new Date(u.publishAt || u.postedAt).getTime() : 0; };
  // a strong format that has not aired lately is boosted; a weak one barely (2026-11-11: the 0.5 boost kept reviving the
  // China map quiz, 3 and 14 views)
  const stale = f => 1 + Math.min(1, (now - lastAt(f)) / (10 * 86400000)) * (meanReward(f) >= 0.6 ? 1.5 : meanReward(f) >= 0.35 ? 0.4 : 0.1);
  const cands = b.candidates;
  let pick, mode;
  if (cands.length === 1 || scored.length < 6 || rng() < EXPLORE_SHARE) {
    const pairs = cands.map(c => [c, (FALLBACK_WEIGHTS[c.format] || 0.1) * stale(c.format)]);
    let x = rng() * pairs.reduce((a, [, w]) => a + w, 0);
    pick = pairs.find(([, w]) => (x -= w) <= 0)?.[0] || pairs[pairs.length - 1][0];
    mode = 'explore';
  } else {
    let best = null;
    for (const c of cands) {
      const { draw } = weightedDraw(scored.filter(u => u.format === c.format).map(u => ({ x: u.reward, w: u.w })), 0.5, 0.25);
      if (!best || draw > best.draw) best = { c, draw };
    }
    pick = best.c;
    mode = 'thompson';
  }
  return { format: pick.format, topic: pick.topic, edition: pick.edition || null, bucket: b.bucket, family: b.family, why: `${b.why}; ${mode}` };
}

function pickTheme(format, forced) {
  if (forced) return forced;
  return THEMED_FORMATS.has(format) ? pickWeighted(THEMES) : 'world';
}

const LENGTHS = { quick: 3, standard: null };  // null = the format's default (5, or 4 for pairs)

/** Thompson sampling between the quick (3-round) and standard cut. */
function pickLength(stats, history) {
  const scored = scoredQuizUploads(stats, history);
  const prior = scored.length ? scored.reduce((a, u) => a + u.learn, 0) / scored.length : 0;
  let best = null;
  for (const len of Object.keys(LENGTHS)) {
    const { draw } = weightedDraw(scored.filter(u => (u.length || 'standard') === len).map(u => ({ x: u.learn, w: u.w })), prior, 0.6);
    if (!best || draw > best.draw) best = { len, draw };
  }
  return best.len;
}

/**
 * A recent quiz that clearly beat the channel (>= 3x the typical quiz's
 * views/day and at least 300 views): repeat its format, theme, length and
 * title style, the way meme channels keep remaking the one that popped.
 */
function findHit(stats, history) {
  const scored = scoredQuizUploads(stats, history);
  if (scored.length < 4) return null;
  const ls = scored.map(u => u.stat.lscore).sort((a, b) => a - b);
  const median = ls[Math.floor(ls.length / 2)];
  const cutoff = Date.now() - 12 * 86400000;
  const hits = scored.filter(u => new Date(u.postedAt).getTime() >= cutoff && u.stat.views >= 300
    && Math.expm1(u.stat.lscore) >= 3 * Math.max(0.5, Math.expm1(median)));
  if (!hits.length) return null;
  const hit = hits.sort((a, b) => b.stat.lscore - a.stat.lscore)[0];
  const followUps = history.uploads.filter(u => u.followUpOf === hit.videoId).length;
  return followUps < 3 ? hit : null;
}

// Gaussian Thompson sampling over title templates of one format.
function gaussian() {
  let u = 0, v = 0;
  while (!u) u = Math.random();
  while (!v) v = Math.random();
  return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v);
}

/** Does the video have a hard round? (no difficulty data: the geography formats, assume yes) */
function hasHardRound(plan) {
  const levels = (plan.rounds || []).map(r => Number(r.difficulty)).filter(Number.isFinite);
  return !(levels.length && Math.max(...levels) < 3);
}

/** The title templates that fit this plan: "Easy to IMPOSSIBLE" only when a hard round made it into the video. */
// owner 2026-12-01 ("our titles need fixing"): the 'Only X Get 3/3' / 'can you get 3/3' titles lost every time (15-354 views vs
// ~1-3K for the subject + how-you-play ones); they stay in the code but are not posted (QUIZ_TITLE_FANS=1 brings them back)
const DROPPED_TITLE = /only.*get|\d+\/\d+/i;
function titleOptions(plan) {
  const noHard = !hasHardRound(plan);
  const edId = plan.edition && (plan.edition.id || plan.edition);
  let all = TITLE_TEMPLATES[plan.format].filter(t => (!t.when || t.when(plan)) && !(noHard && (/-ramp$/.test(t.id) || (typeof t.text === 'function' && /gets hard/i.test(t.text(plan))))) && (!t.edition || t.edition === edId));
  // an edition with its own written titles (kpop_xmas, owner 2026-12-01) uses only those
  if (all.some(t => t.edition)) all = all.filter(t => t.edition);
  if (process.env.QUIZ_TITLE_FANS === '1') return all;
  const kept = all.filter(t => t.style !== 'fans' && !(typeof t.text === 'function' && DROPPED_TITLE.test(t.text(plan))));
  return kept.length ? kept : all;
}

/**
 * The final title in the channel's Shorts style (core/metadata/title-style.js: <= 50 characters, the format keyword in the
 * first 30, one emoji). A themed edition is named after the keyword ("Guess the Anime Character (Glasses Edition) 👓"),
 * no longer as an all-caps prefix; when nothing with the edition fits, the plan's own templates, then the bare keyword.
 */
function fitQuizTitle(title, plan) {
  const f = quizFacts(plan);
  const front = [].concat(f.any && f.any.length ? f.any : [f.keyword]).filter(a => a && !/^(otakus?|fans?)$/i.test(a));
  const bases = [title, ...titleOptions(plan).filter(t => !t.llm && typeof t.text === 'function').map(t => t.text(plan))];
  const ed = plan.edition;
  const cands = [];
  // a title that already names the edition (title_word: "Guess the K-Pop Christmas Song From Emojis") gets no suffix
  const named = ed && ed.title_word && new RegExp(`\\b${ed.title_word}\\b`, 'i').test(String(title));
  if (ed && !named && !String(title).toUpperCase().includes(String(ed.label || '').toUpperCase())) {
    const name = titleStyle.titleCase(ed.label || `${ed.name} edition`);
    const e = ed.emoji || '';
    // 2026-12-02: the "<Format> Quiz: <Edition>" label also comes from the templates titleOptions no longer posts (fans / ramp):
    // without them a themed video lost its edition in the title ("Name the Anime Character From Their Shadow" for Christmas)
    const allBases = [...bases, ...TITLE_TEMPLATES[plan.format].filter(t => !t.llm && typeof t.text === 'function' && (!t.when || t.when(plan))).map(t => t.text(plan))];
    const cores = allBases.map(b => titleStyle.coreOf(b)).filter(c => c && c !== c.toLowerCase());   // not the lowercase casual ones
    for (const c of cores) cands.push(`${c} (${name}) ${e}`);
    // the short format label of the plan's own templates ("Anime Eyes Quiz: Easy to IMPOSSIBLE" -> "Anime Eyes Quiz: Glasses Edition")
    for (const c of cores) { const m = c.match(/^(.{4,30}?\bQuiz)\b/); if (m) cands.push(`${m[1]}: ${name} ${e}`); }
    cands.push(`${f.Keyword}: ${name} ${e}`, `${f.Keyword} (${name}) ${e}`);
  }
  cands.push(...bases, `${f.Keyword} ${f.topicEmoji || ''}`);
  return titleStyle.firstFit(cands.map(c => String(c).replace(/\s+/g, ' ').trim()), 'quiz', { front }) || title;
}

/** What the metadata optimizer needs to know about a quiz (no answers in the title, keyword, hook, ...). */
function quizFacts(plan) {
  const format = plan.format;
  const k = isPop(format) ? pop.popKeyword(plan) : GEO_KEYWORD[format];
  const answers = plan.rounds.map(r => (typeof r.answer === 'string' ? r.answer.split(' (')[0] : '')).filter(a => a.length > 3);
  const topicLabel = plan.edition ? `${plan.edition.name} edition` : isPop(format) ? (pop.TOPIC_LABEL[plan.topic] || 'Asian Pop') : (THEME_WORD[plan.theme] || 'World');
  return {
    format, topic: plan.topic || plan.theme, topicLabel, keyword: k.keyword, Keyword: k.Keyword, any: k.any, topicEmoji: k.emoji,
    n: plan.rounds.length, hard: hasHardRound(plan),
    forbidden: plan.rounds[0] && plan.rounds[0].left ? [] : answers,  // "X vs Y" titles may name both sides
    hook: isPop(format) ? pop.popHook(plan) : hookLine(plan),
    cta: isPop(format) ? pop.popCta(plan) : 'Comment your score 👇',
    formatTags: isPop(format) ? pop.popHashtags(plan) : HASHTAGS[format],
    roundsText: plan.rounds.map(r => (r.left ? `${r.left.name} vs ${r.right.name}` : r.question || (r.a ? `${r.a.name || r.a} or ${r.b.name || r.b}` : 'hidden answer')))
      .join('; ').slice(0, 400),
  };
}

/**
 * The title template. The style (keyword / speed / challenge / fans / casual / ramp / llm, + styles
 * the weekly step adds) is a bandit arm learned across ALL formats by core/metadata (one upload a day
 * is too little to learn per format and template); inside the style the template rotates, never one
 * of the format's last two. Falls back to a random fresh template.
 */
function pickTitleTemplate(plan, stats, history, llmAvailable) {
  const options = titleOptions(plan);
  const recentIds = history.uploads.filter(u => u.format === plan.format).slice(-2).map(u => u.titleTemplate);
  try {
    const t = metadata.pickQuizTitle({ plan, options, llmAvailable, recentIds, facts: quizFacts(plan) });
    if (t) return t;
  } catch (e) {
    logger.warn(`Title style pick failed (${(e.message || '').slice(0, 80)}), using a random template`);
  }
  const fresh = options.filter(t => !recentIds.includes(t.id));
  const list = fresh.length ? fresh : options;
  const t = list[Math.floor(Math.random() * list.length)];
  return { ...t, style: t.style || metadata.quizStyleOf(t.id) };
}

/**
 * Title, hashtags, description head, tags and comment from core/metadata. tpl: the template
 * pickTitleTemplate chose (or a hit's); hitMeta: the hit's arms for a follow-up.
 */
async function quizMetadata(plan, tpl, { hitMeta = null, baseTags = [], comment = null } = {}) {
  const facts = quizFacts(plan);
  const options = titleOptions(plan);
  const templates = options.map(t => ({ id: t.id, style: t.style || metadata.quizStyleOf(t.id), text: t.text(plan) }));
  if (!tpl.llm && !templates.some(t => t.id === tpl.id) && typeof tpl.text === 'function') templates.push({ id: tpl.id, style: tpl.style, text: tpl.text(plan) });
  const meta = await metadata.optimizeMetadata({
    channel: 'quiz', contentType: plan.format,
    facts: { ...facts, templates, templateId: tpl.llm ? null : tpl.id, baseTags, comment,
      recentTemplateIds: loadHistory().uploads.filter(u => u.format === plan.format).slice(-2).map(u => u.titleTemplate) },
    style: { ...(hitMeta || {}), titleStyle: tpl.style || metadata.quizStyleOf(tpl.id),
      // an edition's own written titles keep their emoji (🎄, the 12-01 dry run got 🔥) and their own #tag (no second one)
      ...(options.some(t => t.edition) ? { emojiSet: 'template', ...(typeof tpl.text === 'function' && /#\w/.test(tpl.text(plan)) ? { hashtagSet: 'format3' } : {}) } : {}) },
    llm: process.env.QUIZ_LLM !== 'off',
  });
  if (tpl.mode && meta.modes) meta.modes.titleStyle = tpl.mode;  // how pickTitleTemplate chose the style (thompson / explore)
  return meta;
}

// Once a Gemini call fails or times out (quota, outage), skip it for the rest
// of the run: its own retry loop can otherwise sleep minutes per call.
let geminiDown = false;

async function withTimeout(promise, ms) {
  let timer;
  const r = await Promise.race([promise.catch(() => null), new Promise(res => { timer = setTimeout(() => res(null), ms); })])
    .finally(() => clearTimeout(timer));
  if (r == null) geminiDown = true;
  return r;
}

function getGemini() {
  if (geminiDown || process.env.QUIZ_LLM === 'off') return null;
  try {
    const { getGeminiService } = require('../core/gemini-service');
    const g = getGeminiService();
    return g && g.getStats().keysLoaded > 0 ? g : null;
  } catch { return null; }
}

// (LLM-written titles: core/metadata writes them with its Shorts-packaging brief, validated: no answers,
// the format's keyword, no invented statistics)

async function translateMeta(gemini, title, hook) {
  const sys = 'Translate YouTube Shorts metadata naturally for native speakers. Keep emojis, keep it short and punchy.';
  const msg = `Title: ${title}\nLine: ${hook}\nLanguages: ${LOCALES.join(', ')}\n`
    + 'Return JSON: {"<lang>": {"title": "...", "line": "..."}, ...} with every language code as a key.';
  const r = await withTimeout(gemini.chatJSON(sys, msg), 90000);
  if (!r || typeof r !== 'object') return null;
  const out = {};
  for (const lang of LOCALES) {
    const v = r[lang];
    if (v && typeof v.title === 'string' && v.title.trim() && v.title.length <= 100) out[lang] = { title: v.title.trim(), line: String(v.line || '').trim() };
  }
  return Object.keys(out).length ? out : null;
}

// ─── metadata ────────────────────────────────────────────────────

function hookLine(plan) {
  const n = plan.rounds.length;
  switch (plan.format) {
    case 'flag': return `How many of these ${n} flags can you name before the timer runs out?`;
    case 'shape': return `Can you name all ${n} countries just from their shape?`;
    case 'capital': return `Name all ${n} capitals in 3 seconds each.`;
    case 'bigger': return 'Flat maps make some countries look huge. Which one is really bigger?';
    default: return 'Some of these population match-ups are harder than they look.';
  }
}

function answersBlock(plan) {
  return plan.rounds.map((r, i) => {
    if (r.left) {
      const detail = plan.format === 'bigger' ? `${Math.round(r.ratio * 10) / 10}x bigger` : `${Math.round(r.ratio * 10) / 10}x more people`;
      return `${i + 1}. ${r.left.name} vs ${r.right.name}: ${r.answer} (${detail})`;
    }
    return `${i + 1}. ${plan.format === 'capital' ? `${r.name}: ${r.answer}` : r.answer}`;
  }).join('\n');
}

/** opts.head / opts.hashtags: the metadata optimizer's first line and hashtag set (else the defaults). */
function buildDescription(plan, hook, opts = {}) {
  return `${opts.head || `${hook} Comment your score 👇`}\n\n`
    + '🌍 A new world quiz every day: flags, country shapes, capitals and the real size of countries.\n\n'
    + `Answers (no peeking!):\n${answersBlock(plan)}\n\n`
    + 'Data: Wikidata (CC0), Natural Earth, Flagpedia\n'
    + `${opts.hashtags || HASHTAGS[plan.format]}`;
}

function buildTags(plan) {
  const names = plan.rounds.flatMap(r => (r.left ? [r.left.name, r.right.name] : [r.name]));
  const tags = [...TAGS[plan.format], ...TAGS.base, ...names];
  const out = [];
  let len = 0;
  for (const t of tags) {
    if (out.includes(t) || len + t.length + 3 > 480) continue;
    out.push(t);
    len += t.length + 3;
  }
  return out;
}

// ─── render ──────────────────────────────────────────────────────

function renderQuiz({ format, theme, seed, avoid, outPath, rounds, planFile }) {
  const py = learn.pythonCommand();
  if (!py) return Promise.reject(new Error('python not found'));
  const args = [RENDERER, '--format', format, '--theme', theme, '--seed', String(seed), '--out', outPath];
  if (planFile) args.push('--plan-file', planFile);
  if (avoid && avoid.length) args.push('--avoid', avoid.join(','));
  if (rounds) args.push('--rounds', String(rounds));
  return new Promise((resolve, reject) => {
    execFile(py, args, { timeout: 15 * 60000, maxBuffer: 16 * 1024 * 1024, env: { ...process.env, PYTHONIOENCODING: 'utf-8' } }, (err, stdout, stderr) => {
      const line = String(stdout || '').trim().split('\n').filter(Boolean).pop();
      let res = null;
      try { res = line ? JSON.parse(line) : null; } catch {}
      if (err || !res || !res.ok) return reject(new Error((res && res.reason) || (stderr || err?.message || 'render failed').toString().slice(-300)));
      // rounds whose clip or photo could not be fetched (a spare took their place)
      for (const l of String(stderr || '').split(/\r?\n/).filter(x => /skipped:|audio check:/.test(x)).slice(0, 12)) logger.warn(l.slice(0, 200));
      resolve(res);
    });
  });
}

/**
 * @param {{outputDir: string, format?: string, theme?: string}} opts
 * @returns {Promise<Object>} upload-ready result
 */
async function runWorldQuizPipeline(opts = {}) {
  const outputDir = opts.outputDir || path.join(ROOT, 'output', 'quiz');
  fs.mkdirSync(outputDir, { recursive: true });
  // POP_HOOK_V2=mix (owner 2026-10-31: "use the new hook and old hook randomly"): each short draws the retention cut or the
  // classic cut 50/50; the renderer, the guard and the history all read the drawn value (history hookV2 compares views)
  if (!process.env.POP_HOOK_V2_MODE) process.env.POP_HOOK_V2_MODE = process.env.POP_HOOK_V2 || '0';
  if (process.env.POP_HOOK_V2_MODE === 'mix') process.env.POP_HOOK_V2 = Math.random() < 0.5 ? '1' : '0';
  const stats = loadStats();
  const history = loadHistory();

  const forcedFormat = opts.format || process.env.QUIZ_FORMAT;
  const lastFormat = (history.uploads[history.uploads.length - 1] || {}).format;
  let hit = !forcedFormat && Math.random() < 0.2 ? findHit(stats, history) : null;
  // 2026-12-29: the quiz channel is K-pop first, a hit of the anime formats is not repeated here
  if (hit && FORMATS.some(isPop) && balancer.bucketOf(hit.format, hit.theme) === 'anime') hit = null;
  if (hit && (hit.format === lastFormat || blockedFormats(history).has(hit.format)) && FORMATS.length > 1) hit = null;  // follow-ups obey the no-repeat / geography caps
  let format, why, theme, length, balancedTopic = null, balancedEdition = null;
  if (hit && FORMATS.includes(hit.format)) {
    ({ format, theme } = hit);
    length = process.env.QUIZ_LENGTH || 'quick';   // owner 2026-12-06: every quiz is 3 rounds (was: the hit's length)
    why = `follow-up to hit "${hit.title}" (${hit.stat.views} views)`;
  } else {
    ({ format, why, topic: balancedTopic = null, edition: balancedEdition = null } = pickFormat(stats, history, forcedFormat));
    theme = pickTheme(format, opts.theme || process.env.QUIZ_THEME);
    length = opts.length || process.env.QUIZ_LENGTH || 'quick';   // owner 2026-12-06 'reduce to 3': always 3 rounds (pickLength sampled 3 vs 5)
  }
  logger.info(`Format: ${format} (${why}), theme: ${theme}, length: ${length}`);

  // owner 2026-10-21: anything may come back, but not within the last QUIZ_REUSE_GAP uploads (was: 30 days per format / 4 days)
  const REUSE_GAP = Number(process.env.QUIZ_REUSE_GAP || 8);
  const avoid = [...new Set(history.uploads.filter(u => !u.excluded).slice(-REUSE_GAP).flatMap(u => u.answers || []))];
  const seed = Math.floor(Math.random() * 1e9);
  const t0 = Date.now();
  let popKeys = null;
  let res = null;
  const failures = [];
  // candidates in order: the picked (format, edition), the plain edition, then other pop formats with fresh items.
  // Each one must pass the plan guard (rounds, answers, edition membership, pictures) and, after rendering, the
  // video guard (length, blank / static frames). Nothing passes: throw, the short is never uploaded.
  const candidates = [];
  if (isPop(format)) {
    // themed edition (POP_NEW_FORMATS=1 + POP_THEMES): seasonal first, else ~1 in 4, never the same theme twice in a row
    const recentEds = history.uploads.filter(u => !u.excluded).slice(-6).map(u => u.edition || null);
    // the balancer names the seasonal edition it built the (format, topic) for (anime winter or K-pop Christmas)
    let edition = hit ? null : (opts.edition || process.env.POP_EDITION || balancedEdition || pickEdition(format, recentEds, new Date(), balancedTopic));
    // a pool that ran out of fresh items: switch theme / format first, reuse (LRU) only when nothing else has fresh items
    const need = guard.requiredRounds(format, length, LENGTHS);
    // themed emoji / trivia / wyr: the edition's items are written on demand; only keep the edition if they exist
    if (edition && (await topUpEdition(format, edition, need)) < need) {
      logger.warn(`Edition ${edition} has < ${need} fresh ${format} items: plain edition instead`);
      edition = null;
    }
    if (!edition && !forcedFormat && !hit && freshCount(format) < need) {
      const alt = FORMATS.filter(f => isPop(f) && f !== format && freshCount(f) >= need);
      if (alt.length) {
        logger.warn(`${format} has < ${need} fresh items: switching to ${alt[0]}`);
        format = alt[Math.floor(Math.random() * alt.length)];
      }
    }
    candidates.push({ format, edition });
    if (edition) candidates.push({ format, edition: null });
    if (!forcedFormat) {
      const blocked = blockedFormats(history);
      // the fallbacks (the pick failed to render: a VTuber 403, an opening that would not download) are drawn by the
      // formats' view weights, without replacement, not uniformly (2026-11-11: a random fallback put up the 9-view opening)
      const pool = FORMATS.filter(f => isPop(f) && f !== format && !blocked.has(f) && freshCount(f) >= guard.requiredRounds(f, length, LENGTHS));
      const others = [];
      while (pool.length && others.length < 3) {
        const w = pool.map(f => (FALLBACK_WEIGHTS[f] || 0.1) * (balancer.SERVES[f] && balancer.SERVES[f].kpop ? 3 : balancer.bucketOf(f) === 'anime' ? 0.3 : 1));
        let x = Math.random() * w.reduce((a, b) => a + b, 0);
        const k = Math.max(0, w.findIndex(v => (x -= v) <= 0));
        others.push(pool.splice(k, 1)[0]);
      }
      for (const f of others) candidates.push({ format: f, edition: null });
    }
  } else {
    candidates.push({ format, edition: null });
  }
  let renders = 0;
  for (const cand of candidates) {
    if (renders >= 3) break;   // at most 3 renders per run
    const need = guard.requiredRounds(cand.format, length, LENGTHS);
    const cTheme = cand.format === format ? theme : 'anime';
    const cPath = path.join(outputDir, `quiz-${cand.format}-${Date.now()}.mp4`);
    let cKeys = null;
    let cPlanFile = null;
    let cTopic = cTheme;
    if (isPop(cand.format)) {
      if (cand.edition) logger.info(`Edition: ${cand.edition}`);
      const topicFor = hit && cand.format === format ? hit.theme : (opts.topic || (cand.format === format && !cand.edition ? balancedTopic : null));
      const built = await buildPopPlan(cand.format, { topic: topicFor, rounds: LENGTHS[length] || null, edition: cand.edition });
      cTopic = built.plan.topic;
      cKeys = built.keys;
      const bad = await guard.checkPlan(built.plan, need);
      if (bad.length) {
        failures.push(`${cand.format}${cand.edition ? `/${cand.edition}` : ''} plan: ${bad.slice(0, 4).join('; ')}`);
        logger.warn(`Plan guard failed (${cand.format}${cand.edition ? `, ${cand.edition} edition` : ''}): ${bad.slice(0, 4).join('; ')}`);
        continue;
      }
      // AI-written narrator lines (POP_AI_LINES=1): validated here, timed after the TTS in the renderer, fixed pools as fallback
      try {
        const ai = await aiNarratorLines(built.plan, built.plan.edition || null, llmJSON);
        if (ai) {
          built.plan.ai_lines = ai;
          logger.info(`AI narrator lines: intro ${ai.intro ? 'ok' : 'pool'}, outro ${ai.outro ? 'ok' : 'pool'}, reveals ${ai.reveal.filter(Boolean).length}/${ai.reveal.length}`
            + (ai.rejected.length ? `; rejected: ${ai.rejected.slice(0, 4).join('; ')}` : ''));
        }
      } catch (e) { logger.warn(`AI narrator lines failed (${(e.message || '').slice(0, 80)}): fixed pools`); }
      cPlanFile = path.join(outputDir, `plan-${Date.now()}.json`);
      fs.writeFileSync(cPlanFile, JSON.stringify({ ...built.plan, seed }, null, 1));
      logger.info(`Topic: ${cTopic}, ${built.plan.rounds.length} rounds`);
    }
    renders++;
    let r = null;
    try {
      r = await renderQuiz({ format: cand.format, theme: cTopic, seed, avoid, outPath: cPath, rounds: LENGTHS[length], planFile: cPlanFile });
    } catch (e) {
      failures.push(`${cand.format} render: ${(e.message || '').slice(0, 120)}`);
      logger.warn(`Render failed (${cand.format}): ${(e.message || '').slice(0, 200)}`);
    }
    if (cPlanFile) { try { fs.unlinkSync(cPlanFile); } catch {} }
    if (!r) continue;
    if (r.lineSwaps) logger.warn(`Line check swapped ${r.lineSwaps.length} line(s): ${r.lineSwaps.slice(0, 4).map(s => `${s.slot} "${String(s.line).slice(0, 50)}" (${s.why[0]})`).join('; ')}`);
    const bad = await guard.checkRender(r, need);
    if (bad.length) {
      failures.push(`${cand.format} video: ${bad.slice(0, 4).join('; ')}`);
      logger.warn(`Video guard failed (${cand.format}): ${bad.slice(0, 4).join('; ')}`);
      try { fs.unlinkSync(r.path); } catch {}
      continue;
    }
    if (cand.format !== format) logger.warn(`Fell back to ${cand.format}${cand.edition ? ` (${cand.edition})` : ''}`);
    format = cand.format;
    theme = cTopic;
    popKeys = cKeys;
    res = r;
    break;
  }
  if (!res) throw new Error(`Quiz guard: no publishable short (${failures.join(' | ').slice(0, 600) || 'no candidates'}). Upload aborted.`);
  const plan = { ...res.plan, theme };
  // the renderer may drop candidates (openings that fail to download): only mark what was shown
  if (isPop(format)) popKeys = plan.rounds.map(r => popKey(format, r));
  const label = r => (typeof r.answer === 'string' ? r.answer : r.question ? r.options[r.answer] : r.a ? `${r.a} / ${r.b}` : r.name || r.title || '');
  const loud = res.lufs != null ? `, ${res.lufs} LUFS / ${res.truePeak} dBTP` : '';
  logger.success(`Rendered ${res.duration}s in ${Math.round((Date.now() - t0) / 1000)}s (voice ${res.voice}/${res.voiceLines}${loud}): ${plan.rounds.map(label).join(', ')}`);
  if (res.voice === 0) logger.warn('No voice lines were generated (edge-tts unreachable) — the short uses music and SFX only');

  const gemini = getGemini();
  // a follow-up to a hit keeps the hit's title template (or its LLM-written style) and its other metadata arms
  const hitTpl = hit && (TITLE_TEMPLATES[format].find(t => t.id === hit.titleTemplate && (!t.when || t.when(plan)))
    || (hit.meta && hit.meta.titleStyle === 'llm' && process.env.QUIZ_LLM !== 'off' ? { id: `${format}-llm`, llm: true, style: 'llm' } : null));
  const tpl = hitTpl || pickTitleTemplate(plan, stats, history, process.env.QUIZ_LLM !== 'off');
  const comment = isPop(format) ? pop.popComment(plan) : format === 'bigger' || format === 'crowd'
    ? 'Which one surprised you the most? 🤯 Tell me your score 👇'
    : `What did you score out of ${plan.rounds.length}? 🏆 Which one got you? 👇`;
  const baseTags = isPop(format) ? pop.popTags(plan) : buildTags(plan);
  // title style, hashtag set, emoji set and description hook: core/metadata (learned across formats)
  let meta = null;
  try {
    meta = await quizMetadata(plan, tpl, { hitMeta: hit && hit.meta, baseTags, comment });
  } catch (e) {
    logger.warn(`Metadata optimizer failed (${(e.message || '').slice(0, 100)}), using the template as is`);
  }
  let title;
  let titleTemplate;
  if (meta) {
    title = meta.title;
    titleTemplate = meta.titleSource === 'llm' ? `${format}-llm` : (meta.templateId || tpl.id);
  } else {
    const t = tpl.llm || typeof tpl.text !== 'function' ? titleOptions(plan)[0] : tpl;
    title = t.text(plan);
    titleTemplate = t.id;
  }
  title = pop.clean(fitQuizTitle(title, plan)).substring(0, 100);  // YouTube rejects < and > in titles and descriptions
  logger.info(`Title [${titleTemplate}${meta ? `; ${Object.entries(meta.arms).filter(([k]) => k !== 'contentType')
    .map(([k, v]) => `${k} ${v}${meta.modes[k] ? `/${meta.modes[k]}` : ''}`).join(', ')}; llm ${meta.llm}` : ''}]: ${title}`);

  const hook = isPop(format) ? pop.popHook(plan) : hookLine(plan);
  const hashtags = (meta && meta.hashtagLine) || (isPop(format) ? pop.popHashtags(plan) : HASHTAGS[format]);
  const head = meta ? meta.descriptionHead : null;
  const description = pop.stripLinks(pop.clean(isPop(format) ? pop.popDescription(plan, { head, hashtags }) : buildDescription(plan, hook, { head, hashtags })));
  if (res.audioCheck) {
    logger.info(`Audio: narrator over clip ${res.audioCheck.overlapSec}s, all at ${res.audioCheck.clipGainUnderVoiceDb ?? '-'} dB; `
      + `unducked overlap ${res.audioCheck.overlapUnduckedSec}s; fetch ${JSON.stringify(res.fetch || {})}`);
  }
  const answersText = isPop(format) ? pop.popAnswers(plan) : answersBlock(plan);
  let localizations = null;
  if (gemini && !geminiDown && process.env.QUIZ_TRANSLATE !== 'off') {
    const tr = await translateMeta(gemini, title, hook).catch(() => null);
    if (tr) {
      localizations = {};
      for (const [lang, v] of Object.entries(tr)) {
        localizations[lang] = { title: v.title, description: `${v.line || hook} 👇\n\n${answersText}\n\n${hashtags}` };
      }
      logger.info(`Localized titles: ${Object.keys(localizations).join(', ')}`);
    }
  }

  return {
    success: true,
    videoPath: res.path,
    title,
    description,
    tags: (meta && meta.tags) || baseTags,
    categoryId: isPop(format) ? '24' : '27',
    localizations,
    playlistTitle: isPop(format) ? pop.popPlaylist(plan) : PLAYLISTS[format],
    comment: (meta && meta.comment) || comment,
    country: 'Global',
    // what the renderer measured: loudness, fetch results, and every narrator / clip placement with the overlap check
    renderInfo: { duration: res.duration, renderSec: res.renderSec, totalSec: Math.round((Date.now() - t0) / 1000), lufs: res.lufs,
      truePeak: res.truePeak, fetch: res.fetch, audioCheck: res.audioCheck, placements: res.placements },
    category: `quiz-${format}`,
    editType: 'quiz',
    geminiScore: null,
    sourceChannel: null,
    quiz: {
      format, theme, seed: plan.seed, titleTemplate, length, followUpOf: hit ? hit.videoId : null, why: String(why || '').slice(0, 80),
      edition: plan.edition ? plan.edition.id : null,
      aiLines: res.aiLines || undefined,   // which slots used AI / short / pool lines, with the text and its length
      topic: plan.topic || null,
      iso2s: popKeys || plan.rounds.flatMap(r => (r.left ? [r.left.iso2, r.right.iso2] : [r.iso2])),
      keys: popKeys,
      answers: plan.rounds.map(label),
      duration: res.duration,
      meta: meta ? meta.arms : undefined, metaChoice: meta ? meta.choice : undefined,
    },
  };
}

module.exports = { runWorldQuizPipeline, recordUpload, loadHistory, pickFormat, pickBalanced, poolAvailability, FORMATS, FALLBACK_WEIGHTS, pickLength, findHit, pickTitleTemplate, titleOptions, quizFacts, fitQuizTitle,
  quizMetadata, buildDescription, buildTags, TITLE_TEMPLATES, PLAYLISTS };
