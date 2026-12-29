#!/usr/bin/env node

/**
 * Mr. WorldWideWebster — Gemini-First Runner (v2.0)
 * 
 * Modes:
 *   --mode daily     = Type 1 clip pipeline (6am)
 *   --mode explainer = Type 2 explainer pipeline (8am)  
 *   --mode nightly   = Trend bank updates
 *   --mode temp      = Temp Explainer - channel shorts reposter
 *   --mode quiz      = World Quiz: original geography quiz shorts
 *   --mode meme      = "<song> acapella" meme shorts (beat-cut Asian / anime clips)
 *   --mode edit      = edit shorts (pipeline/edit-pipeline.js): --type song|dance|character|kpop|sound
 *                      (omit = the bandit picks), --long = the weekly 16:9 edit (--flavor song|dance|character|kpop)
 *   --count N        = (quiz) shorts per run, scheduled QUIZ_SPACING_HOURS apart
 *   --country X      = Override country pick
 */

const path = require('path');
const fs = require('fs');
const config = require('./config');
const { Logger } = require('./logger');
const { getGeminiService } = require('./gemini-service');
const { getGeminiCLI } = require('./gemini-cli-runner');
const { syncPerformance, loadInsights } = require('./performance-tracker');
const learn = require('./learning-models');

const logger = new Logger('GHRunner');

const ALL_COUNTRIES = config.countries || [
  'China', 'Japan', 'South Korea', 'Thailand', 'Vietnam',
  'India', 'Indonesia', 'Brazil', 'Mexico', 'France',
  'Germany', 'Italy', 'Spain', 'UK', 'Egypt',
  'Nigeria', 'Australia', 'Global'
];

class DailyRunner {
  constructor() {
    this.memory = {};
    this.memoryPath = path.resolve(__dirname, '..', process.env.MEMORY_DIR || 'memory');
    this.youtubeBridge = null;
    this.gemini = null;
  }

  async initialize() {
    logger.header('ASIAN EDITS — Gemini-First Runner v2.0');
    this.gemini = getGeminiService();
    const stats = this.gemini.getStats();
    logger.info(`Gemini: ${stats.keysLoaded} API keys loaded`);

    const cli = getGeminiCLI();
    logger.info(`Gemini CLI: ${cli.isAvailable() ? '✅' : '❌'}`);

    this._loadMemory();

    try {
      const { YouTubeBridge } = require('../youtube-automation/youtube-bridge');
      this.youtubeBridge = new YouTubeBridge();
      await this.youtubeBridge.initialize();
      logger.info(`YouTube: ${this.youtubeBridge.isAuthenticated() ? '✅' : '❌'}`);
    } catch (e) {
      logger.warn(`YouTube Bridge: ${e.message}`);
    }

    logger.success('Initialized');
  }

  _loadMemory() {
    if (!fs.existsSync(this.memoryPath)) fs.mkdirSync(this.memoryPath, { recursive: true });
    const fp = path.join(this.memoryPath, 'channel-memory.json');
    try {
      if (fs.existsSync(fp)) {
        this.memory = JSON.parse(fs.readFileSync(fp, 'utf8'));
        logger.info(`Memory: ${this.memory.totalVideosPosted || 0} videos posted`);
        return;
      }
    } catch {}
    this.memory = { channelName: 'Asian Edits', totalVideosPosted: 0, countriesUsedThisWeek: [] };
    this._saveMemory();
  }

  _saveMemory() {
    fs.writeFileSync(path.join(this.memoryPath, 'channel-memory.json'), JSON.stringify(this.memory, null, 2));
  }

  _pickCountry(overrideCountry) {
    if (overrideCountry) return overrideCountry;
    const used = this.memory.countriesUsedThisWeek || [];
    const available = ALL_COUNTRIES.filter(c => !used.includes(c));
    const pool = available.length > 0 ? available : ALL_COUNTRIES;
    return [...pool].sort(() => Math.random() - 0.5)[0];
  }

  async _uploadToYouTube(videoData) {
    if (!this.youtubeBridge?.isAuthenticated()) {
      logger.warn('YouTube not authenticated — skipping upload');
      return null;
    }
    try {
      const uploadParams = {
        videoPath: videoData.videoPath,
        title: videoData.title,
        description: videoData.description,
        tags: videoData.tags || ['asian edits', 'shorts'],
        categoryId: videoData.categoryId,
        localizations: videoData.localizations,
      };
      // Pass publishAt (per video, else from env) if set
      if (videoData.publishAt || process.env.PUBLISH_AT) {
        uploadParams.publishAt = videoData.publishAt || process.env.PUBLISH_AT;
      }
      const r = await this.youtubeBridge.uploadVideo(uploadParams);
      logger.success(`Uploaded: ${r.url}`);

      if (videoData.playlistTitle && r.videoId) {
        await this.youtubeBridge.addToPlaylist(r.videoId, videoData.playlistTitle, videoData.playlistDescription || '');
      }

      // Post the full description as a comment (visible on Shorts where descriptions are often hidden)
      // Works for both Type 1 and Temp Type 2 pipelines; quiz shorts post a short question instead
      if ((videoData.comment || videoData.description) && r.videoId) {
        logger.info('Posting description as comment...');
        const channelHandle = process.env.YOUTUBE_HANDLE || '@Mr.WorldWideWebster';
        const commentText = videoData.comment || `${videoData.description}\n\n— ${channelHandle}`;
        const commentResult = await this.youtubeBridge.postComment(r.videoId, commentText);
        if (commentResult) {
          logger.success(`Comment posted: ${commentResult.commentId}`);
        } else {
          logger.warn('Failed to post description comment');
        }
      }

      return r;
    } catch (e) {
      logger.error(`Upload failed: ${e.message}`);
      return null;
    }
  }

  /**
   * Track a newly uploaded video in the posted-videos pool
   * so daily-boost can pick it up later.
   */
  _trackPostedVideo(url, title, country, extra = {}) {
    if (!url) return;
    try {
      const { BoostEngine } = require('../boost/boost-engine');
      const engine = new BoostEngine();
      engine.addPostedVideo(url, title, country, extra);
      logger.success(`Tracked posted video: ${url.substring(0, 50)}`);
    } catch (e) {
      logger.warn(`Track posted video error: ${e.message}`);
    }
  }

  async _sendDiscord(data) {
    try {
      const { DiscordBridge } = require('../discord/discord-bridge');
      const bridge = new DiscordBridge();
      await bridge.sendDailySummary(data);
      try { await bridge.destroy(); } catch {}
    } catch {}
  }

  async runDaily(overrideCountry, skipRanking = false, searchQuery = null) {
    logger.header('DAILY: Type 1 Clip Pipeline (Channel-Sourced)');

    // The new pipeline picks 10 random channels, classifies countries via Gemini,
    // and selects the video whose country has been posted the LEAST this week.
    const country = this._pickCountry(overrideCountry);
    logger.info(`Starting country hint: ${country}`);

    for (const dir of [config.paths.clips, config.paths.assets]) {
      if (!fs.existsSync(dir)) fs.mkdirSync(dir, { recursive: true });
    }

    // ─── Self-learning: refresh what works on our channel ────────
    // Pulls our uploads' stats, scores them and saves insights that the
    // pipeline uses for candidate selection and title picking.
    let insights = null;
    try {
      insights = await syncPerformance(this.youtubeBridge);
    } catch (e) {
      logger.warn(`Performance sync failed: ${(e.message || '').substring(0, 80)}`);
      insights = loadInsights();
    }
    if (insights) logger.info(`Learning: ${insights.summaryLine}`);
    const learningLine = insights ? insights.summaryLine : undefined;
    // stream the newly scored shorts into the online views predictor (River)
    try { learn.riverUpdate(); } catch (e) { logger.warn(`River update skipped: ${(e.message || '').substring(0, 60)}`); }

    const { runType1Pipeline } = require('../pipeline/type1-clip-pipeline');
    let result;
    try {
      result = await runType1Pipeline({
        outputDir: config.paths.clips,
        countriesUsedThisWeek: this.memory.countriesUsedThisWeek || [],
      });
    } catch (e) {
      logger.error(`Pipeline crash: ${e.message}`);
      result = { success: false, error: e.message };
    }

    if (!result.success) {
      logger.error(`Pipeline: ${result.error}`);
      await this._sendDiscord({ videos: [], countries: this.memory.countriesUsedThisWeek || [], totalVideos: this.memory.totalVideosPosted || 0, errors: [result.error], learning: learningLine });
      return { uploadedVideos: [], errors: [result.error] };
    }

    logger.info('Uploading...');
    const uploadResult = await this._uploadToYouTube(result);
    const uploaded = [];

    if (uploadResult) {
      uploaded.push({ title: result.title, url: uploadResult.url, country: result.country, geminiScore: result.geminiScore, editType: result.editType });
      this.memory.totalVideosPosted = (this.memory.totalVideosPosted || 0) + 1;
      if (!this.memory.countriesUsedThisWeek) this.memory.countriesUsedThisWeek = [];
      if (!this.memory.countriesUsedThisWeek.includes(result.country)) this.memory.countriesUsedThisWeek.push(result.country);
      if (this.memory.countriesUsedThisWeek.length > 7) this.memory.countriesUsedThisWeek = this.memory.countriesUsedThisWeek.slice(-7);
      this._saveMemory();
      this._trackPostedVideo(uploadResult.url, result.title, result.country, {
        videoId: uploadResult.videoId || null,
        sourceChannel: result.sourceChannel || null,
        sourceUrl: result.sourceUrl || null,
        sourceTitle: result.sourceTitle || null,
        summary: result.summary || null,
        category: result.category || null,
        eggs: result.eggs || [],
        titleSource: result.titleSource || null,
        watermark: result.watermarkMode || null,
      });
    }

    await this._sendDiscord({ videos: uploaded, countries: this.memory.countriesUsedThisWeek || [], totalVideos: this.memory.totalVideosPosted || 0, errors: [], learning: learningLine });

    // ─── Weekly: re-compile the DSPy title program against our stats ──
    // Runs after the upload so it never delays posting; the new program is
    // used from the next run on.
    try { learn.dspyOptimizeIfDue({ insights }); } catch (e) { logger.warn(`DSPy optimization skipped: ${(e.message || '').substring(0, 60)}`); }

    logger.header('SUMMARY');
    if (uploaded.length > 0) {
      logger.success(`✅ 1 short uploaded — "${result.title}"`);
      logger.success(`🌍 ${result.country} | ⭐ ${result.geminiScore}/10 | 🎬 ${result.editType} | 📺 @${result.sourceChannel || 'channel'}`);
    } else {
      logger.warn('⚠ Upload skipped');
    }

    return { uploadedVideos: uploaded, errors: [], exitCode: uploaded.length > 0 ? 0 : 1 };
  }

  /**
   * World Quiz: render and upload `count` original quiz shorts, scheduled
   * QUIZ_SPACING_HOURS apart starting at PUBLISH_AT (or immediately).
   */
  async runQuiz(count = 1) {
    logger.header(`WORLD QUIZ: ${count} short(s)`);
    const outDir = path.join(__dirname, '..', 'output', 'quiz');
    fs.mkdirSync(outDir, { recursive: true });

    // refresh our own stats first: the format / title learners read them
    let insights = null;
    try {
      insights = await syncPerformance(this.youtubeBridge);
    } catch (e) {
      logger.warn(`Performance sync failed: ${(e.message || '').substring(0, 80)}`);
      insights = loadInsights();
    }
    if (insights) logger.info(`Learning: ${insights.summaryLine}`);

    const { runWorldQuizPipeline, recordUpload } = require('../pipeline/world-quiz-pipeline');
    const songList = require('../pipeline/song-list');
    const spacing = parseFloat(process.env.QUIZ_SPACING_HOURS || '4');
    const base = process.env.PUBLISH_AT ? new Date(process.env.PUBLISH_AT) : null;
    const uploaded = [];
    const errors = [];

    for (let k = 0; k < count; k++) {
      let result = null;
      if (k === 0) {   // the song-list slot (Tue + Thu + Sat, or a queued sample); any problem -> a normal quiz
        try {
          result = await songList.runSongList({ outputDir: outDir });
        } catch (e) {
          logger.warn(`Song list skipped, a quiz instead: ${(e.message || '').substring(0, 200)}`);
        }
      }
      if (!result) {   // "What song is this?" from the reviewed clips, every third normal quiz (pipeline/song-list.js)
        try {
          result = await songList.runSongGuess({ outputDir: outDir });
        } catch (e) {
          logger.warn(`Song guess skipped, another quiz instead: ${(e.message || '').substring(0, 200)}`);
        }
      }
      for (let attempt = 1; attempt <= 2 && !result; attempt++) {
        try {
          result = await runWorldQuizPipeline({ outputDir: outDir });
        } catch (e) {
          logger.warn(`Quiz render attempt ${attempt} failed: ${(e.message || '').substring(0, 200)}`);
        }
      }
      if (!result) { errors.push('quiz render failed'); continue; }
      // last line of defence (2026-10-19: a 0-round short was published): never upload without real rounds and a video
      const answers = (result.quiz && result.quiz.answers) || [];
      if (answers.length < 3 || answers.some(a => !String(a || '').trim()) || !result.videoPath || !fs.existsSync(result.videoPath)
        || !fs.statSync(result.videoPath).size) {
        logger.error(`Quiz guard: ${answers.length} rounds / video ${result.videoPath || 'missing'}; upload aborted`);
        errors.push('quiz guard: empty or broken short, not uploaded');
        continue;
      }

      const publishAt = base ? new Date(base.getTime() + k * spacing * 3600000).toISOString() : null;
      if (process.env.DRY_RUN === 'true') {
        // render + metadata only; the workflow keeps output/quiz as a run artifact
        logger.success(`[dry run] ${result.quiz.format}: "${result.title}" -> ${result.videoPath}`);
        logger.info(`[dry run] description:\n${result.description}`);
        uploaded.push({ title: result.title, url: result.videoPath, country: result.country, editType: 'quiz', geminiScore: null });
        continue;
      }
      const up = await this._uploadToYouTube({ ...result, publishAt });
      if (!up) { errors.push('upload failed'); continue; }
      try { songList.markDone(result, up); } catch (e) { logger.warn(`Song-list queue save failed: ${e.message}`); }
      try { recordUpload(result, { ...up, publishAt }); } catch (e) { logger.warn(`Quiz history save failed: ${e.message}`); }
      this._trackPostedVideo(up.url, result.title, result.country, {
        videoId: up.videoId || null, category: result.category, titleSource: result.quiz.titleTemplate,
        quizFormat: result.quiz.format, quizTheme: result.quiz.theme,
      });
      this.memory.totalVideosPosted = (this.memory.totalVideosPosted || 0) + 1;
      this._saveMemory();
      uploaded.push({ title: result.title, url: up.url, country: result.country, editType: 'quiz', geminiScore: null });
      logger.success(`✅ ${result.quiz.format} quiz uploaded${publishAt ? ` (publishes ${publishAt})` : ''}: "${result.title}"`);
      try { fs.unlinkSync(result.videoPath); } catch {}
    }

    if (process.env.DRY_RUN !== 'true') {
      await this._sendDiscord({ videos: uploaded, countries: [], totalVideos: this.memory.totalVideosPosted || 0, errors, learning: insights ? insights.summaryLine : undefined });
    }
    logger.header('SUMMARY');
    logger.info(`${uploaded.length}/${count} quiz shorts ${process.env.DRY_RUN === 'true' ? 'rendered (dry run, nothing uploaded)' : 'uploaded'}`);
    return { uploadedVideos: uploaded, errors, exitCode: uploaded.length > 0 ? 0 : 1 };
  }

  /**
   * Meme acapella shorts ("<song> acapella" over beat-cut Asian / anime clips).
   */
  async runMeme(count = 1) {
    logger.header(`MEME ACAPELLA: ${count} short(s)`);
    const outDir = path.join(__dirname, '..', 'output', 'meme');
    fs.mkdirSync(outDir, { recursive: true });
    let insights = null;
    try {
      insights = await syncPerformance(this.youtubeBridge);
    } catch (e) {
      logger.warn(`Performance sync failed: ${(e.message || '').substring(0, 80)}`);
      insights = loadInsights();
    }
    const { runMemePipeline, recordUpload: recordStem } = require('../pipeline/meme-pipeline');
    const rotation = require('../pipeline/daily-rotation');
    const newTypes = require('../pipeline/newtype-pipeline');
    const longform = require('../pipeline/longform-queue');
    let recordUpload = recordStem;
    const spacing = parseFloat(process.env.QUIZ_SPACING_HOURS || '4');
    const base = process.env.PUBLISH_AT ? new Date(process.env.PUBLISH_AT) : null;
    const uploaded = [];
    const errors = [];
    for (let k = 0; k < count; k++) {
      // daily rotation: stem / sound / slowmo (weighted, not the same type twice, stem is the last fallback)
      let history = { uploads: [] };
      try { history = require('../pipeline/meme-pipeline').loadHistory(); } catch {}
      let sizes = {};
      if (process.env.DAILY_ROTATION === 'on') { try { sizes = newTypes.poolSizes(); } catch {} }   // off (default): stem only, no pool lookups
      let order = process.env.DAILY_ROTATION === 'on' ? rotation.dailyOrder({ history, poolSizes: sizes, poolMin: newTypes.poolMin(), enabled: true }) : ['stem'];
      // DAILY_FORCE_TYPE (workflow_dispatch input "type", for dry runs / a manual post): that type first, stem stays the fallback
      const forced = String(process.env.DAILY_FORCE_TYPE || '').trim();
      if (rotation.ALL.includes(forced)) order = forced === 'stem' ? ['stem'] : [forced, rotation.fallback()];
      // owner 2026-11-04: the day's type must post (no switch to another new type; stem only when that type rendered nothing
      // postable at all, pipeline/newtype-pipeline.js NEWTYPE_MUST_PUBLISH)
      if (process.env.NEWTYPE_MUST_PUBLISH !== '0' && order[0] !== 'stem') order = [order[0], ...(rotation.fallback() === 'stem' ? ['stem'] : ['list', 'ranking'].filter(t => t !== order[0] && order.includes(t)))];
      logger.info(`Daily type order: ${order.join(' > ')} (pools ${JSON.stringify(sizes)})`);
      let result = null;
      let kind = 'stem';
      for (const type of order) {
        if (result) break;
        if (type === 'stem') {
          for (let attempt = 1; attempt <= 2 && !result; attempt++) {
            try {
              result = await runMemePipeline({ outputDir: outDir, youtube: this.youtubeBridge && this.youtubeBridge.youtube });
            } catch (e) {
              logger.warn(`Meme attempt ${attempt} failed: ${(e.message || '').substring(0, 300)}`);
            }
          }
          if (result) { kind = 'stem'; recordUpload = recordStem; }
        } else {
          try {
            // the long version is rendered AFTER the short is up (newTypes.renderLong), never before it (2026-11-29)
            result = await newTypes.runNewType({ type, outputDir: outDir, wantLong: false });
            kind = type;
            recordUpload = newTypes.recordUpload;
          } catch (e) {
            logger.warn(`${type} edit failed, falling back: ${(e.message || '').substring(0, 300)}`);
          }
        }
      }
      const publishAt = base ? new Date(base.getTime() + k * spacing * 3600000).toISOString() : null;
      if (!result) {
        // 2026-11-18: every type failed and the upload ran anyway with no file ('"path" argument ... Received undefined')
        logger.error(`No video today: every type failed (${order.join(' > ')})`);
        errors.push('no video: every type failed');
        continue;
      }
      if (process.env.DRY_RUN === 'true') {
        logger.success(`[dry run] ${result.meme.song} [${kind}]: "${result.title}" -> ${result.videoPath}${result.longPath ? ' + long ' + result.longPath : ''}`);
        uploaded.push({ title: result.title, url: result.videoPath, country: result.country, editType: 'meme', geminiScore: null });
        continue;
      }
      const up = await this._uploadToYouTube({ ...result, publishAt });
      if (!up) { errors.push('upload failed'); continue; }
      try { recordUpload(result, { ...up, publishAt }); } catch (e) { logger.warn(`Meme history save failed: ${e.message}`); }
      if (kind !== 'stem' && kind !== 'ranking' && kind !== 'list' && longform.shouldRender()) {
        // owner 2026-11-29: the full-length version of every posted sound / slow-mo edit, with its own thumbnail, queued for
        // a week later (pipeline/longform-queue.js); the short is already uploaded, so a long failure never touches it
        // noted only: scripts/longform-render.js renders it after the memory is saved (daily-create.yml)
        try {
          longform.addTodo({ type: kind, songId: result.meme.songId || result.meme.musicPoolId, title: result.title,
            contentType: result.meme.contentType, categoryId: result.categoryId, facts: result.facts || {},
            shortVideoId: up.videoId || null, shortUrl: up.url || null, publishAt });
        } catch (e) { logger.warn(`Long version note failed: ${(e.message || '').substring(0, 200)}`); }
      }
      this._trackPostedVideo(up.url, result.title, result.country, { videoId: up.videoId || null, category: result.category, titleSource: result.meme.song });
      this.memory.totalVideosPosted = (this.memory.totalVideosPosted || 0) + 1;
      this._saveMemory();
      uploaded.push({ title: result.title, url: up.url, country: result.country, editType: 'meme', geminiScore: null });
      logger.success(`✅ meme uploaded${publishAt ? ` (publishes ${publishAt})` : ''}: "${result.title}"`);
      try { fs.rmSync(result.workDir, { recursive: true, force: true }); fs.unlinkSync(result.videoPath); if (result.longPath) fs.unlinkSync(result.longPath); } catch {}
    }
    if (process.env.DRY_RUN !== 'true') {
      await this._sendDiscord({ videos: uploaded, countries: [], totalVideos: this.memory.totalVideosPosted || 0, errors, learning: insights ? insights.summaryLine : undefined });
    }
    logger.header('SUMMARY');
    logger.info(`${uploaded.length}/${count} meme shorts ${process.env.DRY_RUN === 'true' ? 'rendered (dry run)' : 'uploaded'}`);
    return { uploadedVideos: uploaded, errors, exitCode: uploaded.length > 0 ? 0 : 1 };
  }

  /**
   * Long-form queue: upload the long version that is due (at most one per run; pipeline/longform-queue.js).
   */
  async runLongform() {
    logger.header('LONG-FORM QUEUE');
    const longform = require('../pipeline/longform-queue');
    let perf = null;
    try {
      const stats = require('./performance-tracker').loadStats();
      const byId = new Map(((stats && stats.videos) || []).map(v => [v.videoId, v]));
      perf = it => { const v = byId.get(it.shortVideoId); return v && typeof v.lscore === 'number' ? v.lscore : 0; };
    } catch {}
    const r = await longform.uploadDue({ youtubeBridge: this.youtubeBridge, perf });
    try { longform.saveQueue(longform.prune()); } catch {}
    return { uploadedVideos: r && r.up ? [{ title: r.item.title, url: r.up.url, editType: 'long' }] : [], errors: [], exitCode: 0 };
  }

  /**
   * Edit shorts (song / dance / character / K-pop / sound edits, pipeline/edit-pipeline.js) or, with
   * --long, the weekly 16:9 edit. type: one of those, or null to let the pipeline's bandit pick.
   */
  async runEdit(count = 1, { type = null, long = false, flavor = null } = {}) {
    logger.header(`EDIT STUDIO: ${long ? `long 16:9 edit${flavor ? ` (${flavor})` : ''}` : `${count} ${type || 'auto'} edit short(s)`}`);
    const outDir = path.join(__dirname, '..', 'output', 'edit');
    fs.mkdirSync(outDir, { recursive: true });
    let insights = null;
    try {
      insights = await syncPerformance(this.youtubeBridge);
    } catch (e) {
      logger.warn(`Performance sync failed: ${(e.message || '').substring(0, 80)}`);
      insights = loadInsights();
    }
    const { runEditPipeline, recordUpload } = require('../pipeline/edit-pipeline');
    const spacing = parseFloat(process.env.QUIZ_SPACING_HOURS || '4');
    const base = process.env.PUBLISH_AT ? new Date(process.env.PUBLISH_AT) : null;
    const uploaded = [];
    const errors = [];
    const n = long ? 1 : count;
    for (let k = 0; k < n; k++) {
      let result = null;
      for (let attempt = 1; attempt <= 2 && !result; attempt++) {
        try {
          // a failed attempt (too few good clips, a download blocked) re-picks the song / subject
          result = await runEditPipeline({ outputDir: outDir, youtube: this.youtubeBridge && this.youtubeBridge.youtube, type, long, flavor });
        } catch (e) {
          logger.warn(`Edit attempt ${attempt} failed: ${(e.message || '').substring(0, 300)}`);
        }
      }
      if (!result) { errors.push('edit render failed'); continue; }
      const label = long ? 'long edit' : result.meme.contentType;
      const publishAt = base ? new Date(base.getTime() + k * spacing * 3600000).toISOString() : null;
      if (process.env.DRY_RUN === 'true') {
        logger.success(`[dry run] ${label}: "${result.title}" -> ${result.videoPath}`);
        logger.info(`[dry run] description:\n${result.description}`);
        uploaded.push({ title: result.title, url: result.videoPath, country: result.country, editType: 'edit', geminiScore: null });
        continue;
      }
      const up = await this._uploadToYouTube({ ...result, publishAt });
      if (!up) { errors.push('upload failed'); continue; }
      try { recordUpload(result, { ...up, publishAt }); } catch (e) { logger.warn(`Edit history save failed: ${e.message}`); }
      this._trackPostedVideo(up.url, result.title, result.country, { videoId: up.videoId || null, category: result.category,
        titleSource: result.meme.song });
      this.memory.totalVideosPosted = (this.memory.totalVideosPosted || 0) + 1;
      this._saveMemory();
      uploaded.push({ title: result.title, url: up.url, country: result.country, editType: 'edit', geminiScore: null });
      logger.success(`✅ ${label} uploaded${publishAt ? ` (publishes ${publishAt})` : ''}: "${result.title}"`);
      try { fs.rmSync(result.workDir, { recursive: true, force: true }); fs.unlinkSync(result.videoPath); } catch {}
    }
    if (process.env.DRY_RUN !== 'true') {
      await this._sendDiscord({ videos: uploaded, countries: [], totalVideos: this.memory.totalVideosPosted || 0, errors, learning: insights ? insights.summaryLine : undefined });
    }
    logger.header('SUMMARY');
    logger.info(`${uploaded.length}/${n} ${long ? 'long edit' : 'edit shorts'} ${process.env.DRY_RUN === 'true' ? 'rendered (dry run)' : 'uploaded'}`);
    return { uploadedVideos: uploaded, errors, exitCode: uploaded.length > 0 ? 0 : 1 };
  }

  async runExplainer(overrideCountry) {
    logger.header('EXPLAINER: Type 2 Pipeline');

    const country = this._pickCountry(overrideCountry);
    logger.info(`Country: ${country}`);

    for (const dir of [config.paths.explainers, config.paths.assets]) {
      if (!fs.existsSync(dir)) fs.mkdirSync(dir, { recursive: true });
    }

    const { runType2Pipeline } = require('../pipeline/type2-explainer-pipeline');
    let result;
    try {
      result = await runType2Pipeline({ country, outputDir: config.paths.explainers, memory: this.memory });
    } catch (e) {
      logger.error(`Explainer crash: ${e.message}`);
      result = { success: false, error: e.message };
    }

    if (!result.success) {
      logger.error(`Explainer: ${result.error}`);
      return { uploadedVideos: [], errors: [result.error] };
    }

    const metadata = await this.gemini.generateTitle(result.country, '', result.title);
    const title = metadata?.title || result.title || `${result.country} Explainer`;
    const description = metadata?.description || `An explainer about ${result.country}. Follow Mr. WorldWideWebster! 🌍`;
    const tags = metadata?.tags || ['asian edits', 'explainer', result.country.toLowerCase(), 'shorts'];

    logger.info('Uploading explainer...');
    const uploadResult = await this._uploadToYouTube({
      videoPath: result.videoPath,
      title: title.substring(0, 100),
      description,
      tags,
    });

    const uploaded = [];
    if (uploadResult) {
      uploaded.push({ title, url: uploadResult.url, country: result.country, type: 'explainer' });
      this.memory.totalVideosPosted = (this.memory.totalVideosPosted || 0) + 1;
      this._saveMemory();
      this._trackPostedVideo(uploadResult.url, title, result.country);
    }

    logger.header('SUMMARY');
    if (uploaded.length > 0) {
      logger.success(`✅ Explainer uploaded — "${title}"`);
      logger.success(`🌍 ${result.country} | 📺 ${result.clipsApproved}/${result.totalClips} clips sourced`);
    }

    return { uploadedVideos: uploaded, errors: [], exitCode: uploaded.length > 0 ? 0 : 1 };
  }

  async runTempExplainer(overrideCountry) {
    logger.header('TEMP EXPLAINER: Channel Shorts Reposter');

    for (const dir of [path.join(__dirname, '..', 'output', 'temp-explainer'), config.paths.assets]) {
      if (!fs.existsSync(dir)) fs.mkdirSync(dir, { recursive: true });
    }

    const { runTempExplainerPipeline } = require('../pipeline/temp-explainer-pipeline');

    // Retry loop: try up to 3 full pipeline runs to ensure we post exactly 1 video
    const MAX_PIPELINE_RETRIES = 3;
    let lastError = '';

    for (let attempt = 1; attempt <= MAX_PIPELINE_RETRIES; attempt++) {
      logger.header(`TEMP PIPELINE ATTEMPT ${attempt}/${MAX_PIPELINE_RETRIES}`);

      let result;
      try {
        result = await runTempExplainerPipeline({ outputDir: path.join(__dirname, '..', 'output', 'temp-explainer') });
      } catch (e) {
        logger.error(`Temp pipeline crash: ${e.message}`);
        result = { success: false, error: e.message };
      }

      if (!result.success) {
        lastError = result.error || 'Pipeline failed';
        logger.warn(`Attempt ${attempt}: ${lastError}`);
        continue;
      }

      logger.info('Uploading temp explainer...');
      const uploadResult = await this._uploadToYouTube({
        videoPath: result.videoPath,
        title: result.title.substring(0, 100),
        description: result.description,
        tags: result.tags || ['asian edits', 'shorts', result.country.toLowerCase()],
      });

      if (uploadResult) {
        // Save video to memory AFTER successful upload
        try {
          const memory = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'memory', 'temp-explainer-memory.json'), 'utf8'));
          if (!memory.usedVideoIds) memory.usedVideoIds = [];
          if (!memory.usedChannels) memory.usedChannels = [];
          if (result.sourceId && !memory.usedVideoIds.includes(result.sourceId)) {
            memory.usedVideoIds.push(result.sourceId);
          }
          memory.lastRun = new Date().toISOString();
          fs.writeFileSync(path.join(__dirname, '..', 'memory', 'temp-explainer-memory.json'), JSON.stringify(memory, null, 2));
          logger.success(`Memory saved: ${memory.usedVideoIds.length} used video IDs`);
        } catch (e) {
          logger.warn(`Memory save failed: ${(e.message || '').substring(0, 60)}`);
        }

        // Save to channel-memory.json as well
        const uploaded = [{ title: result.title, url: uploadResult.url, country: result.country, type: 'temp' }];
        this.memory.totalVideosPosted = (this.memory.totalVideosPosted || 0) + 1;
        if (!this.memory.countriesUsedThisWeek) this.memory.countriesUsedThisWeek = [];
        if (!this.memory.countriesUsedThisWeek.includes(result.country)) this.memory.countriesUsedThisWeek.push(result.country);
        if (this.memory.countriesUsedThisWeek.length > 7) this.memory.countriesUsedThisWeek = this.memory.countriesUsedThisWeek.slice(-7);
        this._saveMemory();
        this._trackPostedVideo(uploadResult.url, result.title, result.country);

        logger.header('SUMMARY');
        logger.success(`✅ Temp video uploaded — "${result.title}"`);
        logger.success(`🌍 ${result.country} | 📺 Source: @${result.sourceChannel}`);

        return { uploadedVideos: uploaded, errors: [], exitCode: 0 };
      } else {
        lastError = 'Upload failed';
        logger.warn(`Attempt ${attempt}: Upload failed — retrying pipeline`);
      }
    }

    logger.error(`All ${MAX_PIPELINE_RETRIES} pipeline attempts failed. Last error: ${lastError}`);
    return { uploadedVideos: [], errors: [lastError], exitCode: 1 };
  }

  async runNightly() {
    logger.header('NIGHTLY: Trend Bank Update');
    const gemini = this.gemini;
    for (const country of ALL_COUNTRIES.slice(0, 5)) {
      try {
        const bankPath = path.join(config.paths.trendBanks, `${country.toLowerCase().replace(/ /g, '-')}.json`);
        if (!fs.existsSync(bankPath)) continue;
        const bank = JSON.parse(fs.readFileSync(bankPath, 'utf8'));
        const currentKeywords = bank.keywords.filter(k => k.status === 'active').map(k => k.term);
        const newKeywords = await gemini.generateQueries(country, currentKeywords, 5);
        if (Array.isArray(newKeywords)) {
          const today = new Date().toISOString().split('T')[0];
          for (const kw of newKeywords) {
            const clean = kw.replace(/#shorts|#tiktok|#reels|#douyin/gi, '').trim();
            if (clean.length > 3 && !currentKeywords.includes(clean)) {
              bank.keywords.push({ term: clean, added: today, status: 'active' });
              logger.info(`  + ${country}: ${clean}`);
            }
          }
          bank.lastUpdated = today;
          fs.writeFileSync(bankPath, JSON.stringify(bank, null, 2));
        }
        await new Promise(r => setTimeout(r, 2000));
      } catch (e) {
        logger.warn(`Nightly failed for ${country}: ${e.message.substring(0, 60)}`);
      }
    }
    logger.success('Nightly update complete');
  }

  async run() {
    await this.initialize();
    const args = process.argv.slice(2);
    const mode = args.includes('--mode') ? args[args.indexOf('--mode') + 1] : 'none';
    // Zero Yen Otaku (meme stem edits + the edit studio) and Asian Pop Quiz (quiz) are the only live
    // pipelines. The old Mr. WorldWideWebster re-upload / explainer / nightly / weekly modes are retired
    // for good: they re-posted other creators' clips.
    if (!['meme', 'quiz', 'edit', 'longform'].includes(mode)) {
      logger.warn(`Mode "${mode}" is retired (old re-upload pipelines). Nothing to do.`);
      return 0;
    }
    const countryArg = args.includes('--country') ? args[args.indexOf('--country') + 1] : null;
    const publishAt = args.includes('--publish-at') ? args[args.indexOf('--publish-at') + 1] : null;
    const isPrivate = args.includes('--private');
    let exitCode = 0;

    const skipRanking = args.includes('--skip-ranking');
    const count = args.includes('--count') ? Math.max(1, parseInt(args[args.indexOf('--count') + 1], 10) || 1) : 1;
    const searchQuery = args.includes('--search-query') ? args[args.indexOf('--search-query') + 1] : null;

    try {
      // Set privacy status env var if --private is passed
      if (isPrivate) {
        process.env.DEFAULT_PRIVACY_STATUS = 'private';
        logger.info('Privacy set to: private');
      }

      // Store publishAt for upload steps to consume
      if (publishAt) {
        // Check if publish time has already passed — if so, upload public immediately
        const now = new Date();
        const publishTime = new Date(publishAt);
        if (publishTime <= now) {
          // 2026-11-08 (owner: "both quiz videos published one after another"): the backup run started after the first slot,
          // and clearing PUBLISH_AT here made EVERY short of the run public at once. Keep it as the base: each short gets its
          // own slot (base + k x spacing) - a passed slot publishes now, a later one is scheduled (youtube-bridge decides per
          // video), so a run that fails half way leaves the finished shorts on their right times.
          logger.info(`Publish time (${publishAt}) already passed — that slot publishes now, later slots stay scheduled`);
          process.env.DEFAULT_PRIVACY_STATUS = 'public';
          process.env.PUBLISH_AT = publishAt;
        } else {
          process.env.PUBLISH_AT = publishAt;
          logger.info(`Publish scheduled at: ${publishAt}`);
        }
      }

      if (mode === 'daily') {
        const result = await this.runDaily(countryArg, skipRanking, searchQuery);
        exitCode = result.exitCode || 0;
      } else if (mode === 'explainer') {
        const result = await this.runExplainer(countryArg);
        exitCode = result.exitCode || 0;
      } else if (mode === 'quiz') {
        const result = await this.runQuiz(count);
        exitCode = result.exitCode || 0;
      } else if (mode === 'meme') {
        const result = await this.runMeme(count);
        exitCode = result.exitCode || 0;
      } else if (mode === 'longform') {
        const result = await this.runLongform();
        exitCode = result.exitCode || 0;
      } else if (mode === 'edit') {
        // --type song|dance|character|kpop|sound (omit: the pipeline's bandit picks), --long (the weekly 16:9
        // edit), --flavor song|dance|character|kpop (long only)
        const editType = args.includes('--type') ? args[args.indexOf('--type') + 1] : (process.env.EDIT_TYPE || null);
        const long = args.includes('--long') || process.env.EDIT_LONG === 'true';
        const flavor = args.includes('--flavor') ? args[args.indexOf('--flavor') + 1] : (process.env.EDIT_LONG_FLAVOR || null);
        const known = ['song', 'dance', 'character', 'kpop', 'sound'];
        if (editType && !known.includes(editType)) {
          logger.error(`Unknown edit type "${editType}" (use ${known.join(', ')})`);
          exitCode = 1;
        } else {
          const result = await this.runEdit(count, { type: editType, long, flavor });
          exitCode = result.exitCode || 0;
        }
      } else if (mode === 'nightly') {
        await this.runNightly();
      } else if (mode === 'temp') {
        const result = await this.runTempExplainer(countryArg);
        exitCode = result.exitCode || 0;
      } else {
        console.log(`Unknown: ${mode}. Use daily, quiz, meme, explainer, nightly, or temp`);
        exitCode = 1;
      }
    } catch (e) {
      logger.error(`Runner error: ${e.message}`);
      exitCode = 1;
    }

    logger.success('Done');
    setTimeout(() => process.exit(exitCode), 3000).unref();
    process.exit(exitCode);
  }
}

process.on('uncaughtException', e => console.error(e.message));
process.on('unhandledRejection', r => console.error(r?.message || r));
new DailyRunner().run().catch(e => { console.error(`Fatal: ${e.message}`); setTimeout(() => process.exit(1), 1000); });