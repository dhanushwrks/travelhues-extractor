/**
 * TravelHues reel extractor contract v1  (mirrors reel-extractor.schema.json, JSON Schema 2020-12)
 * Use in travelhues-api (NestJS). Validate incoming worker payloads with ajv (Ajv2020) against the schema,
 * not just with these types.
 */
export const SCHEMA_VERSION = 'reel_extraction/1.1' as const;

export type Confidence = number; // 0..1
export type Category = 'stay' | 'food' | 'activity' | 'sightseeing' | 'shop'; // = spot_categories slugs
export type TimeOfDay = 'early_morning' | 'morning' | 'afternoon' | 'evening' | 'night' | 'any';
export type TravelMode =
  | 'walk' | 'bike' | 'auto_rickshaw' | 'taxi' | 'bus' | 'train' | 'metro'
  | 'ferry' | 'boat' | 'cable_car' | 'zipline' | 'flight' | 'self_drive' | 'other';
export type Platform = 'instagram' | 'tiktok' | 'youtube' | 'other';
export type ISODateTime = string;

export interface LatLng { lat: number; lng: number }
export interface Money {
  amount: number | null; currency: string | null;
  unit: 'per_person' | 'per_group' | 'per_night' | 'per_ride' | 'per_hour' | 'flat' | 'unspecified';
  qualifier: 'exact' | 'approx' | 'up_to' | 'from' | 'free';
  raw_text: string;
}
export interface Evidence {
  source: 'transcript' | 'caption' | 'ocr';
  segment_ids: number[];            // ids in inputs_used.transcript.segments / ocr.items; [] for caption
  start_s: number | null; end_s: number | null;
  quote: string;                    // verbatim, <= 25 words
  verified: boolean; match_score: Confidence;
}
export interface Warning { code: string; severity: 'info' | 'warn'; message: string; ref?: string | null }

export type ErrorCode =
  | 'unsupported_url' | 'private_or_deleted' | 'download_blocked' | 'video_too_long' | 'no_audio_track'
  | 'no_speech' | 'music_only' | 'unsupported_language' | 'stt_failed' | 'ocr_failed' | 'llm_failed'
  | 'schema_validation_failed' | 'no_places_found' | 'places_quota_exceeded' | 'places_unavailable'
  | 'rate_limited' | 'quota_exceeded' | 'timeout' | 'canceled' | 'internal';
export type UserAction =
  | 'none' | 'paste_caption' | 'paste_transcript' | 'upload_screen_recording' | 'upload_video' | 'change_url' | 'retry_later';
export interface ExtractorError {
  code: ErrorCode; message: string; user_message: string;
  stage: 'submit' | 'fetching' | 'transcribing' | 'extracting' | 'resolving' | 'persisting';
  retryable: boolean; retry_after_s?: number | null; needs_user_action: UserAction;
  details?: Record<string, unknown>; trace_id?: string | null;
}

/* ---------- request ---------- */
export interface ExtractionRequest {
  api_version: '1';
  client_ref?: string;
  source: { url: string; platform_hint?: Platform };
  input_overrides?: {
    caption?: string; transcript_text?: string;
    media?: { storage_bucket: string; storage_path: string; kind: 'video' | 'audio' | 'screen_recording' };
    screenshots?: { storage_bucket: string; storage_path: string }[];
  };
  context?: {
    trip_hint?: { destination_text: string; country_code?: string; center?: LatLng; days?: number } | null;
    user_locale?: string; home_country?: string;
  };
  options?: {
    languages?: ('en' | 'hi')[]; max_duration_s?: number;
    stt?: { engine?: 'auto' | 'local_whisper' | 'groq_whisper' | 'gemini_transcribe'; model?: string; escalate_on_low_confidence?: boolean };
    ocr?: 'auto' | 'off' | 'force';
    llm?: { provider?: 'gemini' | 'openai' | 'anthropic'; model?: string };
    resolve_places?: boolean; include_transcript_segments?: boolean; cache?: 'use' | 'refresh' | 'bypass';
  };
  callback?: { url: string; key_id: string };
}

/* ---------- status + events ---------- */
export type JobState = 'queued' | 'fetching' | 'transcribing' | 'extracting' | 'resolving' | 'ready' | 'needs_input' | 'failed' | 'canceled';
/** Blocking prompt when the job cannot finish without the user. Day-map confirmations are non-blocking and live in day_map.needs_input. */
export interface NeedsInput {
  reason: 'no_speech' | 'music_only' | 'low_confidence' | 'no_places_found' | 'unsupported_language' | 'caption_needed' | 'destination_unclear' | 'day_map_unclear';
  prompt: string;
  options: {
    type: 'paste_caption' | 'paste_transcript' | 'upload_screen_recording' | 'upload_video' | 'confirm_destination' | 'retry_with_larger_model' | 'confirm_day_map' | 'edit_day_map';
    label: string;
    day_map?: DayMapChoice[] | null;   // proposed mapping for confirm_day_map
  }[];
}
export interface DayMapChoice { reel_day: number | null; trip_day: number | null }
export type FoundIn = 'caption' | 'transcript' | 'ocr' | 'multiple';
export interface DayMapEntry {
  reel_day: number | null;   // day number as spoken in the reel; null = caption-only trip day (e.g. Busan)
  trip_day: number | null;   // day number in the overall trip as laid out in the caption
  location: string | null;   // e.g. 'Seoul', 'Busan'
  basis: 'same_numbering' | 'caption_stated' | 'transcript_stated' | 'inferred_from_places' | 'caption_only' | 'user_confirmed' | 'unknown';
  confidence: Confidence;
  note?: string | null;
  evidence?: Evidence[];
}
export interface DayMap {
  status: 'not_applicable' | 'consistent' | 'needs_confirmation' | 'confirmed';
  reel_days_count: number;
  trip_days_count: number | null;
  entries: DayMapEntry[];
  needs_input: NeedsInput | null;   // reason 'day_map_unclear'; non-blocking
}
export interface JobStatus {
  job_id: string; client_ref?: string | null; state: JobState; stage_label?: string; progress_percent: number;
  attempt?: number; created_at: ISODateTime; updated_at: ISODateTime; finished_at?: ISODateTime | null;
  cache_hit?: boolean; result_url?: string | null;
  partial_counts?: { places?: number; resolved?: number; days?: number };
  error?: ExtractorError | null; needs_input?: NeedsInput | null;
}
export interface PlaceLite { id: string; name: string; category: Category; day?: number | null; confidence?: Confidence }
export type JobEventBody =
  | { type: 'job.queued'; data: { position?: number | null } }
  | { type: 'job.progress'; data: { state: JobState; stage_label?: string; percent: number } }
  | { type: 'source.fetched'; data: { source: Source } }
  | { type: 'transcript.ready'; data: { engine: string; model: string; language: string; word_count: number; speech_ratio?: Confidence; duration_ms?: number } }
  | { type: 'ocr.ready'; data: { frames?: number; items?: number } }
  | { type: 'reel_type.detected'; data: { reel_type: ReelType; destination?: Destination | null } }
  | { type: 'places.extracted'; data: { places: PlaceLite[] } }
  | { type: 'place.resolved'; data: { place_ref: string; resolution: Resolution } }
  | { type: 'itinerary.ready'; data: { days?: number } }
  | { type: 'job.needs_input'; data: { needs_input: NeedsInput } }
  | { type: 'job.completed'; data: { result_url: string; summary?: { places?: number; days?: number; warnings?: number; cost_usd?: number } } }
  | { type: 'job.failed'; data: { error: ExtractorError } };
export interface JobEvent { event_id: string; job_id: string; seq: number; at: ISODateTime; body: JobEventBody }

/* ---------- final envelope ---------- */
export interface Source {
  platform: Platform; url: string; canonical_url: string; external_id?: string | null;
  author?: { handle?: string | null; display_name?: string | null; profile_url?: string | null };
  title?: string | null; caption: string | null; caption_chars?: number; caption_truncated: boolean;
  hashtags?: string[]; mentioned_accounts?: string[]; duration_s: number | null;
  languages: { spoken: string | null; spoken_probability?: number | null; caption: string | null; code_mixed?: boolean };
  posted_at?: ISODateTime | null; thumbnail_url?: string | null;
  thumbnail_expires_at?: ISODateTime | null;   // signed platform URL expiry (Instagram 'oe')
  thumbnail_storage_path?: string | null;      // our stored copy, e.g. 'reel-thumbnails/instagram/<id>.jpg'
  location_tag?: string | null;
}
export interface TranscriptSegment { id: number; start_s: number; end_s: number; text: string; no_speech_prob?: number | null; confidence?: number | null }
export interface InputsUsed {
  transcript: {
    used: boolean; engine: string | null; model: string | null; engine_version?: string | null; language: string | null;
    language_probability?: number | null; speech_ratio?: number | null; word_count?: number; mean_segment_confidence?: number | null;
    confidence: Confidence | null; confidence_basis?: string; escalated?: boolean; segments: TranscriptSegment[];
  };
  caption: { used: boolean; chars: number; confidence: Confidence | null; role: 'primary' | 'name_correction' | 'context' | 'unused' };
  ocr: { used: boolean; frames_analyzed: number; engine?: string | null; confidence: Confidence | null; items?: { id: number; at_s: number; text: string }[] };
}
export interface ReelType {
  value: 'day_itinerary' | 'listicle' | 'single_place' | 'food_crawl' | 'hotel_review' | 'tips_only' | 'vlog' | 'transport_guide' | 'other';
  confidence: Confidence;
}
export interface Resolution {
  status: 'pending' | 'resolved' | 'ambiguous' | 'unresolved' | 'skipped' | 'error';
  source: 'alias_cache' | 'creator_spots' | 'google_text_search' | 'user_confirmed' | null;
  place_id: string | null;                 // Google place id: the only Google field we may store indefinitely
  match_confidence: Confidence | null;
  formatted_address: string | null;        // display only, never persist
  location: LatLng | null;                 // persist <= 30 days (location_expires_at)
  location_expires_at?: ISODateTime | null;
  candidates: { place_id: string; formatted_address?: string | null; location?: LatLng | null; match_confidence: Confidence; rank: number }[];
  query?: { text_query: string; location_bias?: { center: LatLng; radius_m: number } | null; included_type?: string | null; language?: string | null } | null;
  resolved_at?: ISODateTime | null; note?: string | null;
}
export interface Destination {
  name: string; region?: string | null; country_code: string | null; confidence: Confidence; evidence: Evidence[]; resolution?: Resolution | null;
}
export interface Place {
  id: string;                               // p1, p2 ...
  name: { as_said: string; normalized: string; aliases: string[] };
  name_source: 'spoken' | 'caption' | 'caption_corrected' | 'llm_corrected' | 'knowledge_expanded' | 'ocr';
  //  llm_corrected = misheard name fixed by the model from general knowledge; knowledge_expanded = name broadened only
  found_in: FoundIn;   // which input(s) mention the place; 'multiple' = more than one
  category: Category; kind: string; area_hint: string | null; day: number | null; is_chain: boolean; mention_count: number;
  evidence: Evidence[];
  confidence: { extraction: Confidence; evidence: Confidence; resolution: Confidence | null; overall: Confidence; band: 'high' | 'medium' | 'low' };
  resolution: Resolution;
}
export interface Activity {
  id: string; place_id: string | null; text: string; kind: string; day: number | null; time_of_day: TimeOfDay | null;
  duration_minutes?: number | null; cost?: Money | null; confidence: Confidence; evidence: Evidence[];
  found_in: FoundIn;
  unresolved_mention_id?: string | null;   // when place_id is null because the place is unnamed/unclear -> unresolved_mentions[].id
}
export interface ItineraryBlock {
  id: string;          // b1, b2 ... unique within the extraction
  order: number; time_of_day: TimeOfDay | null; time_hint?: string | null; place_id: string | null;
  activity_ids: string[]; note?: string | null; basis: 'stated' | 'inferred'; evidence?: Evidence[];
  unresolved_mention_id?: string | null;
}
export interface ItineraryDay { day: number; title: string; area_label?: string | null; summary?: string | null; blocks: ItineraryBlock[] }
export interface Itinerary { structure: 'explicit_days' | 'implied_order' | 'none'; days_count: number; days: ItineraryDay[] }
export interface Commute {
  id: string; from: { place_id: string | null; text: string | null }; to: { place_id: string | null; text: string | null };
  kind: 'between_places' | 'within_area' | 'inter_city' | 'airport_transfer' | 'general'; mode: TravelMode;
  duration_minutes?: number | null; duration_text?: string | null; distance_m?: number | null; cost?: Money | null;
  day?: number | null; note?: string | null; source: 'reel' | 'routing_engine'; evidence: Evidence[];
}
export interface Tip {
  id: string; scope: 'trip' | 'day' | 'place'; place_id: string | null; day: number | null;
  category: 'timing' | 'crowd' | 'money' | 'safety' | 'booking' | 'transport' | 'food' | 'etiquette' | 'packing' | 'photo' | 'planning' | 'other';
  text: string; confidence: Confidence; evidence: Evidence[];
}
export interface Cost { id: string; scope: 'trip' | 'day' | 'place' | 'activity'; place_id?: string | null; activity_id?: string | null; item: string; money: Money; evidence: Evidence[] }
export interface BestTime { season: string | null; months: number[]; time_of_day?: TimeOfDay | null; note: string | null; evidence: Evidence[] }
export interface Groupings {
  by_day: { day: number; place_ids: string[] }[];
  by_area: { area_key: string; label: string; basis: 'reel_stated' | 'spatial_cluster'; place_ids: string[] }[];
  by_category: { category: Category; place_ids: string[] }[];
}
export interface UnresolvedMention {
  id: string; raw_text: string; reason: 'ambiguous' | 'garbled' | 'not_a_place' | 'too_generic' | 'unknown'; hint?: string | null; evidence: Evidence[];
  day: number | null; activity_ids: string[]; block_ids: string[];
}
export interface Usage {
  stages: { stage: 'fetching' | 'transcribing' | 'ocr' | 'extracting' | 'resolving'; provider: string; model?: string | null; version?: string | null;
    duration_ms: number; audio_seconds?: number | null; input_tokens?: number | null; output_tokens?: number | null; requests?: number | null;
    cost_usd: number; cost_basis: 'metered' | 'estimated' | 'self_hosted_unpriced' | 'manual' | 'not_run' }[];
  totals: { duration_ms: number; cost_usd: number; input_tokens?: number | null; output_tokens?: number | null };
  cache: { hit: boolean; key?: string | null; source_job_id?: string | null };
}
export interface Versions {
  schema: string; prompt: string; extractor: string; stt: { engine: string; model: string }; llm: { provider: string; model: string }; resolver?: string | null;
}
export interface ReelExtraction {
  schema_version: typeof SCHEMA_VERSION; job_id: string; generated_at: ISODateTime;
  outcome: 'ok' | 'partial' | 'needs_input'; completeness: 'extracted' | 'resolved';
  title: string; source: Source; inputs_used: InputsUsed; reel_type: ReelType; destination: Destination | null;
  day_map: DayMap;
  places: Place[]; activities: Activity[]; itinerary: Itinerary; commutes: Commute[]; tips: Tip[]; costs: Cost[];
  best_time: BestTime | null; groupings: Groupings; unresolved_mentions: UnresolvedMention[];
  warnings: Warning[]; needs_input: NeedsInput | null; usage: Usage; versions: Versions;
}
