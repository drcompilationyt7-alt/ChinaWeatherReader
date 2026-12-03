# Ranking clips: editor end / intro tag detection (owner 2026-12-03)

Owner rule: no ranking video may show an editor's END credit / tag / logo card. A non-edit card BEFORE the edit is cut too:
an "edited by X" name card, a channel logo or avatar card, a black title card, or a live-action promo.
These stay, because they are part of the edit:
- a watermark or credit drawn inside the edit, over the action;
- the edit's own stylised opening (song title or character name over moving anime);
- lyrics on black.

The cause was 39E9PnqJai0, which ended on Xyuno's blue round-avatar card from `r_lkQJ55asXtE_0`. His profile said
"black, no logo", so only the black after the card was cut.

## Where it runs

| Stage | Code | Effect |
|---|---|---|
| import | `ranking_pool.import_items` -> `tail_guard(fix=True)` | the stored FILE is trimmed to the clean span and `tag_cut` is recorded; a clip that cannot be fixed stays staged (`tail_card`) |
| miner | `ranking_compilation.evaluate` | windows end before `end_card()['start']` and start after `lead_in` |
| pre-push | `edit-pools-store.js push --add --preset ranking` -> `ranking_pool.py tail-check` | refuses new media that still hold a card |
| render | `ranking_pool.assemble` (daily-create on GitHub) | every chosen part ends before the card and starts after an intro card; logged; `result.json` `card_guard`; on error the old window is kept |

All four stages call `ranking_pool.card_bounds(it, clip)`, which runs three checks. Each check can only move the cut
earlier at the end, or later at the head.

1. **Generic detector** `RC.end_card()`, for every editor. It decodes the last 10 s and the first 4 s at 8 fps, 640 px.
   Each frame is classed as one of these:
   - `black`: true black.
   - `dark`: no text, and either a card frame (mostly dark with a small lit element) or a logo on black. Logo on black
     means at least 80 % of the picture is near-black, plus one centred lit element covering 0.2-25 % of it.
   - `card`: OCR text that reads as a credit. That is a `END_CARD_WORDS` match (thanks for watching, subscribe,
     edited by, made by, by @, tiktok, instagram, .com, @handle) or the editor's fuzzy name / handle. It also needs a
     card layout: a plain background (dark, or at least 50 % flat) with BIG text, or centred text on dark. The head
     needs a dark background. A copyright / "All Rights Reserved" line is a watermark and never a card.
   - `dim` / `lyric`: very dark, without text / with other text.
   - `still`: the same picture as the next card frame (mean grey difference < 3 on 64x36).

   The walk goes back from the end over black, dark, card, dim and still frames, allowing one miss. The run starts at
   its first black, logo or credit frame. When a credit was read, the run extends backwards over the same picture
   (difference < 12): the avatar shows before its text is readable.

   The run is cut when it holds a credit, or at least 0.4 s of logo/dark frames. Without either, only trailing
   black / dim frames are cut, and lyrics stop that walk.

   At the head, the walk goes forward over black, dark and credit frames, then the credit's fade-out (dim). It cuts
   only when a credit was read, so leading black alone is the edit's own.
2. **Editor templates** (`refs/trusted_tags/<channel>.npy`, 64x36 grey, NCC >= 0.8). `RC.trusted_tag()` runs them
   for named editors whose tag kind is `card`. These catch cards without readable text: Purgify's spade / helmet,
   Xyuno's avatar cards, xParagon's planet. Intro templates (`<channel>.intro.npy`, `RC.intro_tag()`) are supported;
   none exist yet, because Minatox's intro is too dark to template and OCR catches it.
3. **Known cuts** (`refs/ranking-tag-cuts.json` `clips`), confirmed by eye in the 12-03 audit. They apply while the
   stored file still has the recorded duration.

The render guard keeps at least LIST_SEC_MIN_S by starting earlier, and never starts before the intro card. If less
than 3 s would be left, it keeps the old window.

## Per-editor rules

See `ranking-style-refs.json` `trusted.<channel>.tag` (`kind`, `lead`, `what`, `audit_2026_12_03`).

## Adding a case

To add a template for a missed card:

```
python core/edit/ranking_pool.py tag-template --video clip.mp4 --channel <id> --s <card start> --e <end>
```

For an intro template, call `RC.add_tag_template(cid, path, s, e, intro=True)`.

Then add the clip to `ranking-tag-cuts.json`:
- `clips` with `end` / `intro` for a card;
- `clean` for a clip that must not be cut.

Run `python core/edit/ranking_pool.py tag-selftest [--media DIR]`. It uses the detector without the known cuts.
A card passes when it is cut no more than 1.5 s early and no more than 0.3 s late; an intro passes when it is skipped
to within -0.3 / +1.0 s; a clean clip passes when nothing is cut except trailing black.

Cases marked `"known_only": true` are cards the detector cannot see (a one-off greeting card, a live-action promo,
a logo forming over footage). They are reported, not failed; the known cut covers them.
