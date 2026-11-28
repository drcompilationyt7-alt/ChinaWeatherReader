/**
 * The daily short's publish hour (UTC) for a date. Owner 2026-11-28 ("my views are not very good, maybe the post time is off"):
 * every daily short went out at 12:00 UTC (7 AM New York), so the time was never tested. Owner then: "consistent time helps the
 * algo": so ONE slot per WEEK (same hour all week, the daily cadence unchanged), PUBLISH_TEST_HOURS in turn from PUBLISH_TEST_FROM;
 * after that (or PUBLISH_TEST=off) it is PUBLISH_HOUR_UTC. The chosen hour is in meme-history.json (publishAt) for the comparison.
 *   node scripts/publish-hour.js [YYYY-MM-DD]   -> prints the hour, e.g. 19
 */
function publishHour(day = new Date().toISOString().slice(0, 10), env = process.env) {
  const base = Number(env.PUBLISH_HOUR_UTC || 12);
  if (env.PUBLISH_TEST === 'off' || day > (env.PUBLISH_TEST_UNTIL || '2026-12-19') || day < (env.PUBLISH_TEST_FROM || '2026-11-29')) return base;
  const hours = String(env.PUBLISH_TEST_HOURS || '12,19,23').split(',').map(Number).filter((h) => h >= 0 && h < 24);
  if (!hours.length) return base;
  const from = env.PUBLISH_TEST_FROM || '2026-11-29';
  const week = Math.floor((Date.parse(`${day}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / (7 * 86400e3));
  return hours[week % hours.length];
}
module.exports = { publishHour };
if (require.main === module) console.log(publishHour(process.argv[2]));
