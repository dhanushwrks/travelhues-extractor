# Reel extractor contract changelog

## reel_extraction/1.1 — 2026-12-11

Approved by Dhanush. Additive minor bump; the `schema_version` const is now `reel_extraction/1.1`. 1.0 payloads do **not** validate against 1.1, because `day_map`, `found_in` and block `id` are required.

1. **Day map.** New top-level required `day_map` (`DayMap`):
   - `status`: `not_applicable | consistent | needs_confirmation | confirmed`
   - `reel_days_count`, `trip_days_count`
   - `entries[]` (`DayMapEntry`): `reel_day`, `trip_day`, `location`, `basis` (`same_numbering | caption_stated | transcript_stated | inferred_from_places | caption_only | user_confirmed | unknown`), `confidence`, optional `note`, `evidence`
   - `needs_input`: non-blocking confirmation hook.
   - `NeedsInput.reason` gains `day_map_unclear`. Option `type` gains `confirm_day_map | edit_day_map`. Options gain an optional `day_map` (`DayMapChoice[]`) holding the proposed mapping.
   - `reel_day: null` marks a trip day the caption lists but the reel doesn't narrate.
2. **Unresolved mentions.**
   - `unresolved_mentions[]` gains `day`, `activity_ids`, `block_ids` (all required).
   - Activities and itinerary blocks gain an optional `unresolved_mention_id` back-link.
   - Itinerary blocks gain a required `id` (`^b[0-9]+$`).
3. **Commute modes.** Added `boat` and `zipline`. `ferry`, `cable_car` and `bike` were already present.
4. **Name source.** Added `llm_corrected`, for misheard names the model fixed from general knowledge. `knowledge_expanded` now means only that the name was broadened or qualified. The confidence-band cap now also applies to `llm_corrected`.
5. **Found in.** New required `found_in` (`FoundIn`: `caption | transcript | ocr | multiple`) on places and activities.
6. **Thumbnail storage.** `source` gains optional `thumbnail_expires_at` and `thumbnail_storage_path`.
7. **Cost basis.** `usage.stages[].cost_basis` gains `manual` and `not_run`.

**Examples**
- `DXi265iTnDH.response.json`:
  - `day_map` proposes reel Days 5–6 → trip Days 7–8, with trip Days 5–6 (Busan) caption-only. `status: needs_confirmation`, with a `needs_input` confirmation.
  - The 3 unnamed stops are linked both ways to m1–m3.
  - Commute c1 is now `zipline`.
  - 11 misheard names are now `llm_corrected`.
  - `thumbnail_expires_at` is decoded from the CDN `oe` parameter.
  - The manual extraction stage has `cost_basis: manual`.
- `seoul-example.response.json`: `day_map` is `consistent` (3 = 3). p10 and p12 are now `llm_corrected`. Blocks are b1–b12. The "log bridge" mention has `day: 3`.

**Files updated:** `reel-extractor.schema.json` (built by `_build_schema.py`), `extractor.types.ts`, `dart-notes.md`, `seoul-example.response.json`, `DXi265iTnDH.response.json`. The `sample.*.json` request/status/event/error files have no versioned fields and still validate. Not updated: the Page sources in `_page/` still embed copies of the 1.0 schema and Seoul example. The 1.0 copies are in `_backup_1.0/`. Validation is in `_validate_1_1.py`.

## reel_extraction/1.0 — 2026-12-10
Initial contract.
