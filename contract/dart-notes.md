# Dart / Flutter notes for the reel extractor contract v1.1

Source of truth: `reel-extractor.schema.json` (draft 2020-12). The app does NOT consume the full envelope directly in lists;
it reads Supabase rows (`saved_reels`, `reel_places`, ...) written by the API, plus `GET /reels/:id` for the full envelope.

## Packages
- `freezed` + `json_serializable` for models (Riverpod-friendly immutable classes). `json_serializable` with `fieldRename: FieldRename.snake`.
- Unknown enum values must not crash the app: `@JsonKey(unknownEnumValue: X.unknown)` on every enum.

## Model sketch
```dart
@freezed
class ReelExtraction with _$ReelExtraction {
  const factory ReelExtraction({
    required String schemaVersion,            // 'reel_extraction/1.1'; refuse to render if major != 1
    required String jobId,
    required Outcome outcome,                 // ok | partial | needs_input
    required Completeness completeness,
    required String title,
    required ReelSource source,
    required ReelType reelType,
    Destination? destination,
    required DayMap dayMap,                   // 1.1: reel day -> trip day mapping
    @Default([]) List<ReelPlace> places,
    @Default([]) List<ReelActivity> activities,
    required Itinerary itinerary,
    @Default([]) List<Commute> commutes,
    @Default([]) List<Tip> tips,
    @Default([]) List<CostItem> costs,
    BestTime? bestTime,
    required Groupings groupings,
    @Default([]) List<UnresolvedMention> unresolvedMentions,
    @Default([]) List<ReelWarning> warnings,
    NeedsInput? needsInput,
  }) = _ReelExtraction;
  factory ReelExtraction.fromJson(Map<String, dynamic> j) => _$ReelExtractionFromJson(j);
}
```
Omit from the Dart model: `usage`, `versions`, `inputs_used.transcript.segments` (large; fetch lazily for the "heard at 0:23" sheet via the evidence ids).

## Rules
- IDs (`p1`, `a1`, `c1`) are local to one extraction. Persisted rows get UUIDs; keep `local_ref` on the row so evidence and itinerary blocks can be re-linked.
- `confidence.band` drives UI: `high` pre-selected, `medium` shown with a "check" chip, `low` collapsed under "Not sure about these".
- `resolution.status == ambiguous` renders a candidate picker; never auto-pick in the UI.
- Never persist `formatted_address` or `location` client-side beyond the session (Places policy); keep `place_id`. Re-fetch coordinates through the API.
- Times: `start_s` / `end_s` are seconds; format "heard at 0:23". Evidence from the caption has null times and shows "from the caption".
- Events: subscribe to Supabase Realtime on `saved_reels` (state, progress) and `reel_places` (inserts as `places.extracted` lands); fall back to polling `GET /reels/:id` every 3 s if the channel drops. Dedup on `(job_id, seq)` if you read raw events.
- `needs_input` maps to a bottom sheet with the `options[].type` buttons (paste caption, upload screen recording...).

## 1.1 additions
- **`dayMap`** (`day_map`): `status` (`not_applicable | consistent | needs_confirmation | confirmed`), `reelDaysCount`, `tripDaysCount`, `entries[]` of `{reelDay, tripDay, location, basis, confidence, note, evidence}`, and `needsInput`.
  - `reelDay == null` means a trip day the caption lists but the reel never narrates (e.g. Busan days 5-6).
  - When `status == needs_confirmation`, show a non-blocking "Check the day mapping" card using `dayMap.needsInput.prompt` and its options (`confirm_day_map` carries the proposed mapping in `options[].dayMap`, `edit_day_map` opens an editor). The reel itself is still usable; top-level `outcome` stays `ok`/`partial`.
  - Itinerary `days[].day`, `places[].day` and `activities[].day` are **reel days**. Use `dayMap.entries` to translate to trip days when adding to a trip.
- **Unresolved mentions**: `UnresolvedMention` gains `day`, `activityIds`, `blockIds`. `ReelActivity` and itinerary blocks gain `unresolvedMentionId`. Blocks now have an `id` (`b1`, `b2` ...). Render an unnamed stop ("the market") as a grey chip that opens the mention's hint.
- **`foundIn`** on places and activities: `caption | transcript | ocr | multiple`. Use it for the "from the caption" / "heard in the video" label instead of scanning `evidence[].source`.
- **`nameSource`**: new `llm_corrected` (misheard name fixed by the model, no caption support). Show the same "check" chip as `knowledge_expanded`. `knowledge_expanded` now means only that the name was broadened.
- **Travel modes**: added `boat` and `zipline` (`ferry`, `cable_car`, `bike` already existed). Map unknown future modes to `TravelMode.unknown`.
- **Thumbnails**: `source.thumbnailExpiresAt` and `source.thumbnailStoragePath`. Prefer the stored copy; if it is null and `thumbnailExpiresAt` is past, fall back to a placeholder image rather than the expired CDN URL.
