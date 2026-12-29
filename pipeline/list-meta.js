/**
 * Description, hashtags and hidden tags of the list Shorts, the edit rankings and the song edits (owner 2026-12-27: "search what works and
 * copy the title and the tags"). The research read ~30 channels: our title wording ("... EVERYONE knows", "... NOBODY skips") is already
 * the strongest one, the hidden tags and hashtags were the gap (the same 3-4 for every video of a topic). Rules here: tags and hashtags
 * come only from what is IN the video, 4-6 hashtags in the description, one subscribe line, no links, nothing that is not true.
 */
const SHOW_SHORT = [[/^jujutsu kaisen/i, 'jujutsu kaisen'], [/^demon slayer/i, 'demon slayer'], [/^naruto/i, 'naruto'], [/^bleach/i, 'bleach'],
  [/^attack on titan/i, 'attack on titan'], [/^that time i got reincarnated/i, 'slime'], [/^jojo/i, 'jojo']];
const short = s => { const t = String(s || '').trim(); const f = SHOW_SHORT.find(([re]) => re.test(t)); return f ? f[1] : t.split(/: | - /)[0].replace(/\s+(?:\d+(?:st|nd|rd|th) season|season \d+|part \d+|final season).*$/i, '').trim(); };
const slug = s => String(s || '').normalize('NFKD').replace(/[^\p{L}\p{N}]+/gu, '').toLowerCase();
const okTag = s => /^[a-z0-9]{2,24}$/.test(s) && !/^\d+$/.test(s);
const uniq = l => { const seen = new Set(); return l.filter(x => { const k = String(x || '').toLowerCase(); return k && !seen.has(k) && seen.add(k); }); };
/** the names that appear most often in the list first */
const ranked = l => { const c = {}; l.filter(Boolean).forEach(x => { c[x] = (c[x] || 0) + 1; }); return Object.keys(c).sort((a, b) => c[b] - c[a]); };
const hashtags = (base, names, most = 6) => uniq([...base, ...names.map(slug).filter(okTag)]).slice(0, most).map(t => `#${t}`).join(' ');

/** search phrases first, then names; plain text, <= 460 characters in all (YouTube's limit is 500, a tag with a space counts its quotes) */
function hiddenTags(...lists) {
  const out = [];
  let n = 0;
  for (const t0 of uniq(lists.flat())) {
    const t = String(t0).replace(/\(\d{4} - \d{4}\)|[,#<>"]/g, '').replace(/\s+/g, ' ').trim().toLowerCase();
    if (!t || t.length > 60 || out.includes(t) || out.length >= 18 || n + t.length + 3 > 460) continue;
    out.push(t);
    n += t.length + 3;
  }
  return out;
}

const RIGHTS = ['All edits belong to their original editors; clips and songs to their rights holders.',
  'Editors: if you want your edit removed, comment and it is taken down the same day.'];

/** r: {plan, kind, title, question, songs: [{title, artist, show, when, year, editor}]} -> {description, tags, comment} */
function listMeta(r) {
  const plan = String(r.plan), kind = String(r.kind), songs = r.songs;
  const kpop = /kpop/.test(plan), jpop = /jpop/.test(plan), chars = kind === 'chars', season = /^season/.test(plan), show = /^show_/.test(plan);
  const shows = kind === 'anime' || kind === 'theme' || season;                      // the names on the cards are shows, not songs
  const theme = (/^(?:theme|season)_(romance|action|isekai|fantasy|overpowered)/.exec(plan) || [])[1];
  const down = /^most_viewed/.test(plan);
  const head = String(r.title).replace(/#[\p{L}\p{N}_]+/gu, '').replace(/\p{Extended_Pictographic}\uFE0F?/gu, '').replace(/\s+/g, ' ').trim();
  const lines = songs.map((s, i) => `${down ? songs.length - i : i + 1}. ${s.title}${s.show || s.artist ? ` - ${s.show || s.artist}` : ''}${s.when ? ` (${s.when})` : ''}${s.editor ? `: edit by ${s.editor}` : ''}`);
  const titles = songs.map(s => s.title), artists = ranked(songs.flatMap(s => String(s.artist || '').split(/ & | x (?=[A-Z])|, /))), from = ranked(songs.map(s => short(s.show))), names = titles.map(short);
  if (down) names.reverse();                                                         // a countdown: the biggest name is the last one
  const n = songs.length;
  let ask, sub, hash, tags, comment;
  if (season) {
    const w = (/_(winter|spring|summer|fall)_(\d{4})/.exec(plan) || []).slice(1).join(' ');
    const y = w.split(' ')[1];
    [ask, sub, comment] = ['Which one are you watching first? 👇', 'Subscribe for more anime lists.', 'Which one are you watching first? 👀'];
    hash = hashtags(['anime', /soon/.test(plan) || /anticipated/i.test(head) ? 'upcominganime' : 'newanime', `anime${y || ''}`], names);
    tags = hiddenTags([`most anticipated anime ${y}`, 'upcoming anime', `${w} anime`, `new anime ${y}`, 'anime release dates', 'anime to watch', theme && `new ${theme} anime`], names);
  } else if (chars) {
    const pick = kind === 'chars' && !/known/.test(plan);
    [ask, sub, comment] = [pick ? 'Who is your number one? 👇' : `How many of these ${n} do you know? 👇`, 'Subscribe for more anime lists.', pick ? 'Who is your number one? 👀' : 'Who did we miss? 👀'];
    hash = hashtags(['anime', 'animeedit', 'animecharacters'], titles);
    tags = hiddenTags([head.toLowerCase(), 'anime characters', 'popular anime characters', /aura/i.test(head) && 'anime aura', /girls/i.test(head) && 'anime girls', /villain/i.test(head) && 'anime villains', 'anime edit'],
      titles, from, titles.slice(0, 2).map(t => `${t} edit`));
  } else if (shows) {
    [ask, sub, comment] = [`How many of these ${n} have you seen? Comment your number 👇`, 'Subscribe for more anime lists.', `How many of the ${n} have you seen? 👀`];
    hash = hashtags(['anime', 'animetowatch', theme && `${theme}anime`].filter(Boolean), names);
    tags = hiddenTags([head.toLowerCase(), theme && `best ${theme} anime`, theme && `${theme} anime`, 'popular anime', 'best anime', 'anime to watch', 'anime recommendations', 'must watch anime'], names);
  } else if (kpop) {
    const unit = kind === 'artist' ? head.replace(/^The best /, '').split(/ (?:and solo )?songs\b/i)[0] : null, best = /^The best /.test(head);
    [ask, sub, comment] = [unit && best ? `Which one is your #1? Which ${unit} song is missing? 👇` : unit ? `How many of these ${n} do you know? Which ${unit} song is missing? 👇` : /NOBODY skips/.test(head) ? 'Which one do you never skip? 👇' : `How many of these ${n} do you know? Comment your score 👇`,
      'Subscribe for more K-pop lists.', unit ? `Which ${unit} song did we miss? 👀` : /EVERYONE knows/.test(head) ? 'Which one does NOT belong here, and which one did we miss? 👀' : 'Which song did we miss? 👀'];   // 2026-12-29: the disagreement is what people comment on
    hash = hashtags(unit ? [slug(unit), 'kpop', 'kpopsongs'] : ['kpop', 'kpopsongs'], artists);
    tags = hiddenTags(unit ? [`${unit} songs`, `${unit} popular songs`, `best ${unit} songs`, unit] : [], [unit ? null : head, 'kpop songs', 'popular kpop songs', 'kpop songs everyone knows', 'best kpop songs', 'kpop playlist', 'kpop'],
      unit ? artists : artists.map(a => `${a} songs`), titles);
  } else if (jpop) {
    const anime = songs.some(s => s.show);
    [ask, sub, comment] = [/NOBODY skips/.test(head) ? 'Which one do you never skip? 👇' : `How many of these ${n} do you know? Comment your score 👇`, 'Subscribe for more Japanese song lists.', 'Which song did we miss?'];
    hash = hashtags(['jpop', 'japanesesongs', ...(anime ? ['animesongs'] : [])], artists);
    tags = hiddenTags([head, 'japanese songs', 'popular japanese songs', 'japanese songs everyone knows', 'jpop songs', 'best jpop songs', 'jpop', anime && 'anime songs'], artists, titles);
  } else {
    const what = kind === 'endings' ? 'ending' : /opening|^show_|underrated/.test(plan) ? 'opening' : 'song';   // an "anime songs" list also holds film songs
    const s0 = show ? head.replace(/^The best /, '').replace(/ openings.*$/i, '') : null;
    [ask, sub, comment] = ['Which one do you never skip? 👇', 'Subscribe for more anime lists.', /EVERYONE knows|GREATEST/.test(head) ? 'Which one does NOT belong here, and which one did we miss? 👀' : 'Which one did we miss? 👀'];
    hash = hashtags([s0 && slug(s0), 'anime', what !== 'song' && `anime${what}`, 'animesongs'].filter(Boolean), s0 ? [] : from);
    tags = hiddenTags(s0 ? [`${s0} openings`, `best ${s0} openings`, `${s0} opening`, s0] : [head], [`anime ${what}s`, `best anime ${what}s`, `popular anime ${what}s`, 'anime songs', 'japanese songs'],
      s0 ? artists : from.map(f => `${f} ${what}`), titles);
  }
  return { description: [head, ask, '', ...lines, '', ...(chars ? [...RIGHTS, ''] : []), sub, '', hash].join('\n'), tags, comment };
}

/** "What song is this?" (core/quiz/song_guess.py). The answers are named in the description only below the question, never in title or hashtags. */
const GUESS_TITLES = {
  kpop: five => [five ? 'Guess the K-pop song in 5 seconds 🔥' : 'Guess the K-pop song before the reveal 🔥', 'What K-pop song is this? 👀', 'Can you name these 3 K-pop songs? 🎧'],
  opening: five => [five ? 'Guess the anime opening in 5 seconds 🔥' : 'Guess the anime opening before the reveal 🔥', 'What anime opening is this? 👀', 'Can you name these 3 anime openings? 🎧'],
  jpop: five => [five ? 'Guess the Japanese song in 5 seconds 🔥' : 'Guess the Japanese song before the reveal 🔥', 'What Japanese song is this? 👀', 'Can you name these 3 Japanese songs? 🎧'],
};
function guessMeta(r, k = 0) {
  const t = GUESS_TITLES[r.kind](r.five), n = r.songs.length, open = r.kind === 'opening';
  const names = r.songs.map((s, i) => `${i + 1}. ${s.title} - ${open ? `${s.show} (${s.artist})` : s.artist}`);
  const base = { kpop: ['kpop', 'kpopquiz', 'guessthesong'], opening: ['anime', 'animequiz', 'animeopening'], jpop: ['jpop', 'japanesesongs', 'guessthesong'] }[r.kind];
  const words = { kpop: ['guess the kpop song', 'kpop quiz', 'guess the song', 'kpop song quiz', 'kpop songs', 'kpop game', 'kpop'],
    opening: ['guess the anime opening', 'anime opening quiz', 'anime quiz', 'guess the anime', 'anime openings', 'anime songs', 'anime'],
    jpop: ['guess the japanese song', 'japanese song quiz', 'guess the song', 'japanese songs', 'jpop quiz', 'jpop'] }[r.kind];
  return { title: `${t[k % t.length]} ${r.tag}`, comment: `How many of the ${n} did you get? 👇`,
    description: [`How many of these ${n} ${r.what}s can you name? Comment your score 👇`, '', open ? 'Subscribe for more anime quizzes and lists.' : 'Subscribe for a new quiz or song list every day.', '', 'Answers (no peeking!):', ...names, '', hashtags(base, [])].join('\n'),
    tags: hiddenTags(words, r.songs.map(s => (open ? `${short(s.show)} opening` : s.artist)), r.songs.map(s => s.title)) };
}

const NAME = { jjk: 'JJK', mha: 'MHA' };
const cap = s => s.split(' ').map(w => NAME[w] || (/^(on|of|the|and)$/.test(w) ? w : w.charAt(0).toUpperCase() + w.slice(1))).join(' ');
/** the title candidates of a ranking, the one for this video first (k = how often the topic was posted: the wordings take turns).
 * "Top 5" only when every place is shown; no "ranked by fans": the order is ours. */
function rankingTitles(rep, k = 0) {
  const kw = String(rep.keyword || '').trim(), tag = `#${rep.hashtag || 'anime'}`, n = (rep.entries || []).length, full = !(rep.open_slots || []).length && n >= 3;
  const topic = String(rep.topic), m = /^strongest (.+) characters$/.exec(kw);
  let t;
  if (m) {
    const s = m[1] === 'anime' ? 'anime' : cap(m[1]);
    t = [`Strongest ${s} characters, ranked 🔥`, ...(full ? [`Top ${n} strongest ${s} characters 🔥`] : [])];
  } else if (/waifu/.test(topic)) t = ['Best anime waifus, ranked 🔥', 'Most loved anime waifus 🔥', 'Which anime waifu is your favorite? 🔥', ...(full ? [`Top ${n} anime waifus 🔥`] : [])];
  else if (topic === 'cutest_couples') t = ['Cutest anime couples 🩷', 'These anime couples are PEAK 🩷'];
  else if (topic === 'romance_peak') t = ['These romance anime are PEAK 🩷', 'Romance anime you need to watch 🩷'];
  else if (topic === 'romance_school') t = ['High school romance anime to watch 🩷', 'These high school romance anime are PEAK 🩷'];
  else if (topic === 'romance_new') t = ['Best romance anime since 2024 🩷'];
  else if (/^(action|isekai|sports)_peak$/.test(topic)) { const g = topic.split('_')[0]; t = [`These ${g} anime are PEAK 🔥`, `${cap(g)} anime you need to watch 🔥`]; }
  else t = [`${kw.charAt(0).toUpperCase()}${kw.slice(1)} ${/sad/.test(topic) ? '💔' : '🔥'}`];
  t = t.map(x => `${x} ${tag}`);
  k %= t.length;
  return [...t.slice(k), ...t.slice(0, k), rep.title, `${kw} 🔥 ${tag}`, `${kw} 🔥`, kw].filter(Boolean);
}

function rankingTags(rep) {
  const kw = String(rep.keyword || ''), names = (rep.entries || []).map(e => String(e.name || '').toLowerCase()), power = /^strongest (.+) characters$/.exec(kw), rom = /romance|couple/.test(String(rep.topic));
  const shows = ranked((rep.entries || []).map(e => short(e.anime))).map(s => s.toLowerCase());
  return hiddenTags([kw, power && `top strongest ${power[1]} characters`, power && `${power[1]} power ranking`, power && 'anime power ranking', /waifu/.test(rep.topic) && 'best anime girls', /waifu/.test(rep.topic) && 'anime waifu ranking',
    rom && 'romance anime', rom && 'best romance anime', rom && 'anime to watch', !power && !rom && !/waifu/.test(rep.topic) && 'anime recommendations', 'anime ranking', 'anime edit'], names, shows, names.slice(0, 2).map(x => `${x} edit`), 'anime');
}

/** hidden tags of a sound / slow-mo edit: what people search for this song and this kind of edit */
function songTags(type, song, artist, more = []) {
  const s = String(song || '').replace(/\s*[([].*?[)\]]/g, '').trim(), a = artist ? `${artist} ${s}` : null;
  return type === 'slowmo' ? hiddenTags([`${s} slowed`, `${s} anime edit`, `${s} edit`, a, `${s} lyrics`, 'slowed songs', 'anime edit', 'slow motion anime edit', 'lyrics edit', 'amv', s, artist], more)
    : hiddenTags([`${s} anime edit`, 'anime sound edit', `${s} edit`, `${s} amv`, a, 'anime sound effects edit', 'anime edit', 'amv', s, artist], more);
}

module.exports = { listMeta, guessMeta, GUESS_TITLES, rankingTitles, rankingTags, songTags, hiddenTags, RIGHTS };
