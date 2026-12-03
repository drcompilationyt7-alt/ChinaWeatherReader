// One-off upload of a finished file (owner-approved re-uploads, e.g. 2026-12-03 ranking video with the editor end tag cut).
// env: FILE, TITLE, DESCRIPTION, TAGS (comma list), PLAYLIST (optional), PUBLISH_AT (optional ISO, else public now)
const { YouTubeBridge } = require('../youtube-automation/youtube-bridge');
(async () => {
  const yt = new YouTubeBridge();
  await yt.initialize();
  if (!yt.isAuthenticated()) throw new Error('YouTube not authenticated');
  const p = { videoPath: process.env.FILE, title: process.env.TITLE, description: process.env.DESCRIPTION || '',
    tags: String(process.env.TAGS || '').split(',').map(s => s.trim()).filter(Boolean) };
  if (process.env.PUBLISH_AT) p.publishAt = process.env.PUBLISH_AT;
  const r = await yt.uploadVideo(p);
  console.log(`Uploaded: ${r.url}`);
  if (process.env.PLAYLIST && r.videoId) await yt.addToPlaylist(r.videoId, process.env.PLAYLIST);
})().catch(e => { console.error(e.message); process.exit(1); });
