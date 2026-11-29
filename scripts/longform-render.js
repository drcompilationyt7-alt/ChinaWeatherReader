/**
 * Renders the noted long versions (memory/longform-todo.json, written by the daily run after a sound / slow-mo short went up):
 * the 16:9 full-song edit with the same song + its thumbnail (pipeline/newtype-pipeline.js renderLong), then queues it for
 * its upload a week after the short (pipeline/longform-queue.js enqueue). Owner 2026-11-29. Run by daily-create.yml after
 * "Save memory"; a failed render is dropped from the to-do list (the short is not affected).
 */
const path = require('path');
const fs = require('fs');
const longform = require('../pipeline/longform-queue');
const newTypes = require('../pipeline/newtype-pipeline');

(async () => {
  const todo = longform.loadTodo();
  const out = path.resolve(process.env.LONG_WORK || 'output/longform');
  fs.mkdirSync(out, { recursive: true });
  while (todo.items.length) {
    const e = todo.items.shift();
    longform.saveTodo(todo);   // taken off first: a crash never retries the same render forever
    try {
      const lr = await newTypes.renderLong({ type: e.type, songId: e.songId, title: e.title, outputDir: out });
      if (!lr) { console.log(`long version of ${e.songId}: render failed, dropped`); continue; }
      const result = { title: e.title, facts: e.facts || {}, categoryId: e.categoryId, longPath: lr.longPath, thumbPath: lr.thumbPath,
        meme: { contentType: e.contentType } };
      await longform.enqueue(result, { videoId: e.shortVideoId, url: e.shortUrl, publishAt: e.publishAt });
      try { fs.rmSync(lr.workDir, { recursive: true, force: true }); } catch {}
    } catch (err) {
      console.log(`long version of ${e.songId}: ${(err.message || '').slice(0, 200)}`);
    }
  }
})();
