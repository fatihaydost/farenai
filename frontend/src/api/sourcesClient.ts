import { isSafeHttpUrl } from "../lib/format";
import type { components } from "./generated";
import { parseHealthResponse, type HealthResponse } from "./sseClient";

export type SourceSummaryDTO = components["schemas"]["SourceSummaryDTO"];
export type SourceDetailDTO = components["schemas"]["SourceDetailDTO"];
export type RecordDTO = components["schemas"]["RecordDTO"];
export type RecordsListResponse = components["schemas"]["RecordsListResponse"];
export type ChangeEventDTO = components["schemas"]["ChangeEventDTO"];
export type ChangeEventsListResponse = components["schemas"]["ChangeEventsListResponse"];
export type RunTriggerResponse = components["schemas"]["RunTriggerResponse"];
export type RecordSchema = components["schemas"]["RecordSchema"];
export type FieldDef = components["schemas"]["FieldDef"];
export type LatestRunSummaryDTO = components["schemas"]["LatestRunSummaryDTO"];
export type CanaryDiffRowDTO = components["schemas"]["CanaryDiffRowDTO"];
export type ProbationVerificationDTO = components["schemas"]["ProbationVerificationDTO"];
export type ExploreCandidateSpecSummaryDTO =
  components["schemas"]["ExploreCandidateSpecSummaryDTO"];
export type ExploreSessionDTO = components["schemas"]["ExploreSessionDTO"];
export type ExploreStartRequest = components["schemas"]["ExploreStartRequest"];
export type ExploreStartResponse = components["schemas"]["ExploreStartResponse"];
export type ExploreApproveResponse = components["schemas"]["ExploreApproveResponse"];
export type ExploreRejectRequest = components["schemas"]["ExploreRejectRequest"];
export type ExploreRejectResponse = components["schemas"]["ExploreRejectResponse"];
export type ReExploreRequest = components["schemas"]["ReExploreRequest"];
export type ProbationStatusResponse = components["schemas"]["ProbationStatusResponse"];
export type Expectations = components["schemas"]["Expectations"];

export type RadarSummaryDTO = components["schemas"]["RadarSummaryDTO"];
export type RadarDetailDTO = components["schemas"]["RadarDetailDTO"];
export type RadarsListResponse = components["schemas"]["RadarsListResponse"];
export type RadarCreateRequest = components["schemas"]["RadarCreateRequest"];
export type RadarCreateInput = Pick<RadarCreateRequest, "name"> &
  Partial<Pick<RadarCreateRequest, "description" | "source_ids">>;
export type RadarUpdateRequest = components["schemas"]["RadarUpdateRequest"];
export type RadarBatchStartResponse =
  components["schemas"]["RadarBatchStartResponse"];
export type SourceScheduleUpdateRequest =
  components["schemas"]["SourceScheduleUpdateRequest"];
export type SourceRebaselineRequest =
  components["schemas"]["SourceRebaselineRequest"];
export type SourceRebaselineResponse =
  components["schemas"]["SourceRebaselineResponse"];
export type RepairAttemptSummaryDTO =
  components["schemas"]["RepairAttemptSummaryDTO"];
export type RepairTriggerReason = RepairAttemptSummaryDTO["trigger_reason"];
export type RepairAttemptStatus = RepairAttemptSummaryDTO["status"];
export type SourceRepairStartResponse =
  components["schemas"]["SourceRepairStartResponse"];
export type { HealthResponse };
export type BriefItemScoreDTO = components["schemas"]["BriefItemScoreDTO"];
export type BriefDTO = components["schemas"]["BriefDTO"];
export type BriefsListResponse = components["schemas"]["BriefsListResponse"];
export type AlertLinkDTO = components["schemas"]["AlertLinkDTO"];
export type AlertDTO = components["schemas"]["AlertDTO"];
export type AlertsListResponse = components["schemas"]["AlertsListResponse"];
export type AlertsReadAllResponse = components["schemas"]["AlertsReadAllResponse"];
export type FeedbackDTO = components["schemas"]["FeedbackDTO"];
export type FeedbackCreateRequest = components["schemas"]["FeedbackCreateRequest"];
export type FeedbackListResponse = components["schemas"]["FeedbackListResponse"];

export type RecordStatusFilter = "active" | "gone" | "all";
export type GraduationState = SourceSummaryDTO["graduation_state"];
export type HealthState = SourceSummaryDTO["health_state"];
export type RunRowStatus = NonNullable<SourceSummaryDTO["last_run_status"]>;
export type RunStatus = RunTriggerResponse["status"];
export type RecordStatus = RecordDTO["status"];
export type ChangeKind = ChangeEventDTO["kind"];
export type FieldType = FieldDef["type"];
export type ExtractorKind = NonNullable<SourceSummaryDTO["extractor_kind"]>;
export type FetchTier = NonNullable<SourceSummaryDTO["fetch_tier"]>;
export type ExploreSessionState = ExploreSessionDTO["state"];
export type ProbationOutcome = ProbationVerificationDTO["outcome"];
export type CanaryDiffStatus = CanaryDiffRowDTO["status"];
export type RadarStatus = RadarSummaryDTO["status"];
export type BriefStatus = BriefDTO["status"];
export type AlertSeverity = AlertDTO["severity"];
export type FeedbackVote = FeedbackDTO["vote"];

export const MIN_SCHEDULE_INTERVAL_S = 60;
export const MAX_SCHEDULE_INTERVAL_S = 86_400;
export const DEFAULT_SCHEDULE_INTERVAL_S = 1800;

export interface FetchSourceRecordsOptions {
  status?: RecordStatusFilter;
  limit?: number;
  cursor?: string | null;
  signal?: AbortSignal;
}

export interface FetchSourceChangeEventsOptions {
  limit?: number;
  cursor?: string | null;
  signal?: AbortSignal;
}

export interface FetchBriefsOptions {
  radarId?: string | null;
  sourceId?: string | null;
  limit?: number;
  cursor?: string | null;
  signal?: AbortSignal;
}

export interface FetchAlertsOptions {
  radarId?: string | null;
  unreadOnly?: boolean;
  limit?: number;
  cursor?: string | null;
  signal?: AbortSignal;
}

export interface FetchFeedbackOptions {
  sourceId?: string | null;
  radarId?: string | null;
  recordKey?: string | null;
  limit?: number;
  signal?: AbortSignal;
}

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;
  readonly isConflict: boolean;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.isConflict = status === 409;
  }
}

const GRADUATION_STATE_MAP: Record<GraduationState, true> = {
  exploring: true,
  probation: true,
  scripted: true,
};

const HEALTH_STATE_MAP: Record<HealthState, true> = {
  healthy: true,
  suspect: true,
  confirmed_drift: true,
  repairing: true,
  probation: true,
  needs_attention: true,
};

const RUN_ROW_STATUS_MAP: Record<RunRowStatus, true> = {
  running: true,
  ok: true,
  fetch_error: true,
  extract_error: true,
  quarantined: true,
  needs_attention: true,
  interrupted: true,
  sandbox_unavailable: true,
};

const RUN_STATUS_MAP: Record<RunStatus, true> = {
  ok: true,
  fetch_error: true,
  extract_error: true,
  quarantined: true,
  needs_attention: true,
  interrupted: true,
  sandbox_unavailable: true,
};

const EXTRACTOR_KIND_MAP: Record<ExtractorKind, true> = {
  builtin: true,
  code: true,
};

const FETCH_TIER_MAP: Record<FetchTier, true> = {
  static_http: true,
  feed: true,
  pdf: true,
  browser: true,
};

const EXPLORE_SESSION_STATE_MAP: Record<ExploreSessionState, true> = {
  running: true,
  awaiting_approval: true,
  approved: true,
  rejected: true,
  failed: true,
};

const PROBATION_OUTCOME_MAP: Record<ProbationOutcome, true> = {
  verified: true,
  unchanged_skipped: true,
  inconclusive: true,
  failed: true,
};

const CANARY_DIFF_STATUS_MAP: Record<CanaryDiffStatus, true> = {
  matched: true,
  mismatch: true,
  missing: true,
};

const RECORD_STATUS_MAP: Record<RecordStatus, true> = {
  active: true,
  gone: true,
};

const CHANGE_KIND_MAP: Record<ChangeKind, true> = {
  new: true,
  changed: true,
  gone: true,
  bulk_summary: true,
  incident: true,
};

const FIELD_TYPE_MAP: Record<FieldType, true> = {
  str: true,
  int: true,
  float: true,
  bool: true,
  date: true,
  url: true,
};

const RADAR_STATUS_MAP: Record<RadarStatus, true> = {
  active: true,
  paused: true,
};

const BRIEF_STATUS_MAP: Record<BriefStatus, true> = {
  pending: true,
  ok: true,
  fallback_host: true,
};

const ALERT_SEVERITY_MAP: Record<AlertSeverity, true> = {
  high: true,
  medium: true,
  low: true,
};

const FEEDBACK_VOTE_MAP: Record<FeedbackVote, true> = {
  up: true,
  down: true,
};

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isNonBlankString(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function isNullableNonBlankString(value: unknown): value is string | null {
  return value === null || isNonBlankString(value);
}

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === "string";
}

function isNonNegativeSafeInt(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isPositiveSafeInt(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 1;
}

function isNullablePositiveSafeInt(value: unknown): value is number | null {
  return value === null || isPositiveSafeInt(value);
}

function isFiniteNonNegativeNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0;
}

function isUnitIntervalNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 1;
}

function hasEnumKey<T extends string>(
  map: Readonly<Record<T, true>>,
  value: unknown,
): value is T {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(map, value)
  );
}

function isGraduationState(value: unknown): value is GraduationState {
  return hasEnumKey(GRADUATION_STATE_MAP, value);
}

function isHealthState(value: unknown): value is HealthState {
  return hasEnumKey(HEALTH_STATE_MAP, value);
}

function isRunRowStatus(value: unknown): value is RunRowStatus {
  return hasEnumKey(RUN_ROW_STATUS_MAP, value);
}

function isRunStatus(value: unknown): value is RunStatus {
  return hasEnumKey(RUN_STATUS_MAP, value);
}

function isRecordStatus(value: unknown): value is RecordStatus {
  return hasEnumKey(RECORD_STATUS_MAP, value);
}

function isChangeKind(value: unknown): value is ChangeKind {
  return hasEnumKey(CHANGE_KIND_MAP, value);
}

function isFieldType(value: unknown): value is FieldType {
  return hasEnumKey(FIELD_TYPE_MAP, value);
}

function isExtractorKind(value: unknown): value is ExtractorKind {
  return hasEnumKey(EXTRACTOR_KIND_MAP, value);
}

function isFetchTier(value: unknown): value is FetchTier {
  return hasEnumKey(FETCH_TIER_MAP, value);
}

function isExploreSessionState(value: unknown): value is ExploreSessionState {
  return hasEnumKey(EXPLORE_SESSION_STATE_MAP, value);
}

function isProbationOutcome(value: unknown): value is ProbationOutcome {
  return hasEnumKey(PROBATION_OUTCOME_MAP, value);
}

function isCanaryDiffStatus(value: unknown): value is CanaryDiffStatus {
  return hasEnumKey(CANARY_DIFF_STATUS_MAP, value);
}

function isRadarStatus(value: unknown): value is RadarStatus {
  return hasEnumKey(RADAR_STATUS_MAP, value);
}

function isBriefStatus(value: unknown): value is BriefStatus {
  return hasEnumKey(BRIEF_STATUS_MAP, value);
}

function isAlertSeverity(value: unknown): value is AlertSeverity {
  return hasEnumKey(ALERT_SEVERITY_MAP, value);
}

function isFeedbackVote(value: unknown): value is FeedbackVote {
  return hasEnumKey(FEEDBACK_VOTE_MAP, value);
}

function parseNonBlankStringArray(raw: unknown): string[] | null {
  if (!Array.isArray(raw)) {
    return null;
  }
  const result: string[] = [];
  for (const item of raw) {
    if (!isNonBlankString(item)) {
      return null;
    }
    result.push(item);
  }
  return result;
}

function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException || error instanceof Error) &&
    error.name === "AbortError"
  );
}

function parseFieldDef(raw: unknown): FieldDef | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const name = raw["name"];
  const type = raw["type"];
  const rawRequired = raw["required"];
  const rawTrackChanges = raw["track_changes"];
  const rawLabel = raw["label"];

  const required = rawRequired === undefined ? true : rawRequired;
  const trackChanges = rawTrackChanges === undefined ? true : rawTrackChanges;

  if (
    !isNonBlankString(name) ||
    !isFieldType(type) ||
    typeof required !== "boolean" ||
    typeof trackChanges !== "boolean"
  ) {
    return null;
  }

  if (rawLabel === undefined) {
    return {
      name,
      type,
      required,
      track_changes: trackChanges,
    };
  }

  if (rawLabel === null) {
    return {
      name,
      type,
      required,
      track_changes: trackChanges,
      label: null,
    };
  }

  if (!isNonBlankString(rawLabel)) {
    return null;
  }

  return {
    name,
    type,
    required,
    track_changes: trackChanges,
    label: rawLabel.trim(),
  };
}

function parseUniqueNonBlankStringArray(raw: unknown): string[] | null {
  if (!Array.isArray(raw)) {
    return null;
  }
  const result: string[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    if (!isNonBlankString(item) || seen.has(item)) {
      return null;
    }
    seen.add(item);
    result.push(item);
  }
  return result;
}

export function parseLatestRunSummary(raw: unknown): LatestRunSummaryDTO | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const newCount = raw["new_count"];
  const changedCount = raw["changed_count"];
  const goneCount = raw["gone_count"];
  const totalEvents = raw["total_events"];

  if (
    !isNonNegativeSafeInt(newCount) ||
    !isNonNegativeSafeInt(changedCount) ||
    !isNonNegativeSafeInt(goneCount) ||
    !isNonNegativeSafeInt(totalEvents)
  ) {
    return null;
  }

  if (totalEvents !== newCount + changedCount + goneCount) {
    return null;
  }

  return {
    new_count: newCount,
    changed_count: changedCount,
    gone_count: goneCount,
    total_events: totalEvents,
  };
}

export function parseCanaryDiffRow(raw: unknown): CanaryDiffRowDTO | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const key = raw["key"];
  const field = raw["field"];
  const status = raw["status"];

  if (
    typeof key !== "string" ||
    typeof field !== "string" ||
    !isCanaryDiffStatus(status)
  ) {
    return null;
  }

  return {
    key,
    field,
    canary_value: raw["canary_value"] === undefined ? null : raw["canary_value"],
    extractor_value:
      raw["extractor_value"] === undefined ? null : raw["extractor_value"],
    status,
  };
}

export function parseProbationVerification(
  raw: unknown,
): ProbationVerificationDTO | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const verificationId = raw["verification_id"];
  const sourceId = raw["source_id"];
  const specVersion = raw["spec_version"];
  const rawRunId = raw["run_id"];
  const rawBundleId = raw["bundle_id"];
  const fingerprint = raw["record_set_fingerprint"];
  const outcome = raw["outcome"];
  const rawOverlapScore = raw["overlap_score"];
  const rawGroundedCount = raw["grounded_canary_count"];
  const rawCanaryModel = raw["canary_model"];
  const rawUsedDistinct = raw["used_distinct_model"];
  const rawLlmCalls = raw["llm_calls"];
  const rawTotalTokens = raw["total_tokens"];
  const rawDiffTable = raw["diff_table"];
  const rawDetail = raw["detail"];
  const createdAt = raw["created_at"];

  const runId = rawRunId === undefined ? null : rawRunId;
  const bundleId = rawBundleId === undefined ? null : rawBundleId;
  const overlapScore = rawOverlapScore === undefined ? null : rawOverlapScore;
  const groundedCount = rawGroundedCount === undefined ? 0 : rawGroundedCount;
  const canaryModel = rawCanaryModel === undefined ? null : rawCanaryModel;
  const usedDistinct = rawUsedDistinct === undefined ? null : rawUsedDistinct;
  const llmCalls = rawLlmCalls === undefined ? 0 : rawLlmCalls;
  const totalTokens = rawTotalTokens === undefined ? 0 : rawTotalTokens;
  const detail = rawDetail === undefined ? "" : rawDetail;

  if (
    !isNonBlankString(verificationId) ||
    !isNonBlankString(sourceId) ||
    !isPositiveSafeInt(specVersion) ||
    !isNullableNonBlankString(runId) ||
    !isNullableNonBlankString(bundleId) ||
    !isNonBlankString(fingerprint) ||
    !isProbationOutcome(outcome) ||
    (overlapScore !== null && !isUnitIntervalNumber(overlapScore)) ||
    !isNonNegativeSafeInt(groundedCount) ||
    !isNullableNonBlankString(canaryModel) ||
    (usedDistinct !== null && typeof usedDistinct !== "boolean") ||
    !isNonNegativeSafeInt(llmCalls) ||
    !isNonNegativeSafeInt(totalTokens) ||
    typeof detail !== "string" ||
    !isNonBlankString(createdAt)
  ) {
    return null;
  }

  const diffTable: CanaryDiffRowDTO[] = [];
  if (rawDiffTable !== undefined && rawDiffTable !== null) {
    if (!Array.isArray(rawDiffTable)) {
      return null;
    }
    for (const row of rawDiffTable) {
      const parsedRow = parseCanaryDiffRow(row);
      if (parsedRow === null) {
        return null;
      }
      diffTable.push(parsedRow);
    }
  }

  return {
    verification_id: verificationId,
    source_id: sourceId,
    spec_version: specVersion,
    run_id: runId,
    bundle_id: bundleId,
    record_set_fingerprint: fingerprint,
    outcome,
    overlap_score: overlapScore,
    grounded_canary_count: groundedCount,
    canary_model: canaryModel,
    used_distinct_model: usedDistinct,
    llm_calls: llmCalls,
    total_tokens: totalTokens,
    diff_table: diffTable,
    detail,
    created_at: createdAt,
  };
}

export function parseExpectations(raw: unknown): Expectations | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const minRecords = raw["min_records"] === undefined ? 1 : raw["min_records"];
  const canBeEmpty =
    raw["can_be_empty"] === undefined ? false : raw["can_be_empty"];
  const maxDropRatio =
    raw["max_drop_ratio"] === undefined ? 0.7 : raw["max_drop_ratio"];
  const maxChurnRatio =
    raw["max_churn_ratio"] === undefined ? 0.7 : raw["max_churn_ratio"];
  const minKeyOverlap =
    raw["min_key_overlap"] === undefined ? 0.6 : raw["min_key_overlap"];
  const minFillRate =
    raw["min_fill_rate"] === undefined ? 0.8 : raw["min_fill_rate"];
  const rawSampleRecords = raw["sample_records"];

  if (
    !isNonNegativeSafeInt(minRecords) ||
    typeof canBeEmpty !== "boolean" ||
    !isUnitIntervalNumber(maxDropRatio) ||
    !isUnitIntervalNumber(maxChurnRatio) ||
    !isUnitIntervalNumber(minKeyOverlap) ||
    !isUnitIntervalNumber(minFillRate)
  ) {
    return null;
  }

  const parsed: Expectations = {
    min_records: minRecords,
    can_be_empty: canBeEmpty,
    max_drop_ratio: maxDropRatio,
    max_churn_ratio: maxChurnRatio,
    min_key_overlap: minKeyOverlap,
    min_fill_rate: minFillRate,
  };

  if (rawSampleRecords !== undefined) {
    if (!Array.isArray(rawSampleRecords)) {
      return null;
    }
    const sampleRecords: Record<string, unknown>[] = [];
    for (const item of rawSampleRecords) {
      if (!isPlainObject(item)) {
        return null;
      }
      sampleRecords.push({ ...item });
    }
    parsed.sample_records = sampleRecords;
  }

  return parsed;
}

export function parseExploreCandidateSpecSummary(
  raw: unknown,
): ExploreCandidateSpecSummaryDTO | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const version = raw["version"];
  const recordSchema = parseRecordSchema(raw["record_schema"]);
  const recordKey = parseUniqueNonBlankStringArray(raw["record_key"]);
  const expectations = parseExpectations(raw["expectations"]);
  const extractorKind = raw["extractor_kind"];
  const fetchTier =
    raw["fetch_tier"] === undefined ? "static_http" : raw["fetch_tier"];
  const domainChanged =
    raw["domain_changed"] === undefined ? false : raw["domain_changed"];
  const candidateSeedUrl =
    raw["candidate_seed_url"] === undefined ? null : raw["candidate_seed_url"];
  const summary = raw["summary"] === undefined ? "" : raw["summary"];

  if (
    !isPositiveSafeInt(version) ||
    recordSchema === null ||
    recordKey === null ||
    recordKey.length === 0 ||
    expectations === null ||
    !isExtractorKind(extractorKind) ||
    !isFetchTier(fetchTier) ||
    typeof domainChanged !== "boolean" ||
    !isNullableString(candidateSeedUrl) ||
    typeof summary !== "string"
  ) {
    return null;
  }

  return {
    version,
    record_schema: recordSchema,
    record_key: recordKey,
    expectations,
    extractor_kind: extractorKind,
    fetch_tier: fetchTier,
    domain_changed: domainChanged,
    candidate_seed_url: candidateSeedUrl,
    summary,
  };
}

export function parseExploreSession(raw: unknown): ExploreSessionDTO | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const sessionId = raw["session_id"];
  const sourceId = raw["source_id"];
  const state = raw["state"];
  const goal = raw["goal"] === undefined ? null : raw["goal"];
  const feedbackNote =
    raw["feedback_note"] === undefined ? null : raw["feedback_note"];
  const confirmSchemaReset =
    raw["confirm_schema_reset"] === undefined
      ? false
      : raw["confirm_schema_reset"];
  const snapshotBundleId =
    raw["snapshot_bundle_id"] === undefined ? null : raw["snapshot_bundle_id"];
  const rawCandidateSpec = raw["candidate_spec"];
  const rawPreviewRecords =
    raw["preview_records"] === undefined ? [] : raw["preview_records"];
  const previewRecordCount =
    raw["preview_record_count"] === undefined ? 0 : raw["preview_record_count"];
  const explorerModel =
    raw["explorer_model"] === undefined ? null : raw["explorer_model"];
  const turnsUsed = raw["turns_used"] === undefined ? 0 : raw["turns_used"];
  const totalTokens =
    raw["total_tokens"] === undefined ? 0 : raw["total_tokens"];
  const failureReason =
    raw["failure_reason"] === undefined ? null : raw["failure_reason"];
  const startedAt = raw["started_at"];
  const finishedAt =
    raw["finished_at"] === undefined ? null : raw["finished_at"];
  const updatedAt = raw["updated_at"];

  if (
    !isNonBlankString(sessionId) ||
    !isNonBlankString(sourceId) ||
    !isExploreSessionState(state) ||
    !isNullableString(goal) ||
    !isNullableString(feedbackNote) ||
    typeof confirmSchemaReset !== "boolean" ||
    !isNullableNonBlankString(snapshotBundleId) ||
    !Array.isArray(rawPreviewRecords) ||
    !isNonNegativeSafeInt(previewRecordCount) ||
    !isNullableNonBlankString(explorerModel) ||
    !isNonNegativeSafeInt(turnsUsed) ||
    !isNonNegativeSafeInt(totalTokens) ||
    !isNullableNonBlankString(failureReason) ||
    !isNonBlankString(startedAt) ||
    !isNullableNonBlankString(finishedAt) ||
    !isNonBlankString(updatedAt)
  ) {
    return null;
  }

  let candidateSpec: ExploreCandidateSpecSummaryDTO | null = null;
  if (rawCandidateSpec !== undefined && rawCandidateSpec !== null) {
    candidateSpec = parseExploreCandidateSpecSummary(rawCandidateSpec);
    if (candidateSpec === null) {
      return null;
    }
  }

  const previewRecords: Record<string, unknown>[] = [];
  for (const item of rawPreviewRecords) {
    if (!isPlainObject(item)) {
      return null;
    }
    previewRecords.push({ ...item });
  }

  return {
    session_id: sessionId,
    source_id: sourceId,
    state,
    goal,
    feedback_note: feedbackNote,
    confirm_schema_reset: confirmSchemaReset,
    snapshot_bundle_id: snapshotBundleId,
    candidate_spec: candidateSpec,
    preview_records: previewRecords,
    preview_record_count: previewRecordCount,
    explorer_model: explorerModel,
    turns_used: turnsUsed,
    total_tokens: totalTokens,
    failure_reason: failureReason,
    started_at: startedAt,
    finished_at: finishedAt,
    updated_at: updatedAt,
  };
}

function parseRecordSchema(raw: unknown): RecordSchema | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const rawFields = raw["fields"];
  if (!Array.isArray(rawFields) || rawFields.length === 0) {
    return null;
  }

  const fields: FieldDef[] = [];
  const seenNames = new Set<string>();
  for (const item of rawFields) {
    const parsed = parseFieldDef(item);
    if (parsed === null || seenNames.has(parsed.name)) {
      return null;
    }
    seenNames.add(parsed.name);
    fields.push(parsed);
  }

  return { fields };
}

export function parseSourceSummary(raw: unknown): SourceSummaryDTO | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const sourceId = raw["source_id"];
  const name = raw["name"];
  const seedUrl = raw["seed_url"];
  const rawActiveSpecVersion = raw["active_spec_version"];
  const rawExtractorKind = raw["extractor_kind"];
  const rawFetchTier = raw["fetch_tier"];
  const graduationState = raw["graduation_state"];
  const healthState = raw["health_state"];
  const isStale = raw["is_stale"];
  const baselineEstablished = raw["baseline_established"];
  const consecutiveSuspectRuns = raw["consecutive_suspect_runs"];
  const activeRecordCount = raw["active_record_count"];
  const rawProbationVerifiedRuns = raw["probation_verified_runs"];
  const rawProbationRequiredRuns = raw["probation_required_runs"];
  const rawLatestExploreState = raw["latest_explore_state"];
  const rawLastRunAt = raw["last_run_at"];
  const rawLastHealthyAt = raw["last_healthy_at"];
  const rawLastRunStatus = raw["last_run_status"];
  const rawRadarId = raw["radar_id"];
  const rawScheduleEnabled = raw["schedule_enabled"];
  const rawScheduleIntervalS = raw["schedule_interval_s"];
  const rawNotifyOnGone = raw["notify_on_gone"];
  const rawNextRunAt = raw["next_run_at"];
  const rawConsecutiveFetchErrors = raw["consecutive_fetch_errors"];

  const activeSpecVersion =
    rawActiveSpecVersion === undefined ? null : rawActiveSpecVersion;
  const extractorKind =
    rawExtractorKind === undefined ? null : rawExtractorKind;
  const fetchTier = rawFetchTier === undefined ? null : rawFetchTier;
  const probationVerifiedRuns =
    rawProbationVerifiedRuns === undefined ? 0 : rawProbationVerifiedRuns;
  const probationRequiredRuns =
    rawProbationRequiredRuns === undefined ? 2 : rawProbationRequiredRuns;
  const latestExploreState =
    rawLatestExploreState === undefined ? null : rawLatestExploreState;
  const lastRunAt = rawLastRunAt === undefined ? null : rawLastRunAt;
  const lastHealthyAt = rawLastHealthyAt === undefined ? null : rawLastHealthyAt;
  const lastRunStatus = rawLastRunStatus === undefined ? null : rawLastRunStatus;
  const radarId = rawRadarId === undefined ? null : rawRadarId;
  const scheduleEnabled =
    rawScheduleEnabled === undefined ? false : rawScheduleEnabled;
  const scheduleIntervalS =
    rawScheduleIntervalS === undefined
      ? DEFAULT_SCHEDULE_INTERVAL_S
      : rawScheduleIntervalS;
  const notifyOnGone = rawNotifyOnGone === undefined ? false : rawNotifyOnGone;
  const nextRunAt = rawNextRunAt === undefined ? null : rawNextRunAt;
  const consecutiveFetchErrors =
    rawConsecutiveFetchErrors === undefined ? 0 : rawConsecutiveFetchErrors;

  if (
    !isNonBlankString(sourceId) ||
    !isNonBlankString(name) ||
    !isNonBlankString(seedUrl) ||
    !isNullablePositiveSafeInt(activeSpecVersion) ||
    (extractorKind !== null && !isExtractorKind(extractorKind)) ||
    (fetchTier !== null && !isFetchTier(fetchTier)) ||
    !isGraduationState(graduationState) ||
    !isHealthState(healthState) ||
    typeof isStale !== "boolean" ||
    typeof baselineEstablished !== "boolean" ||
    !isNonNegativeSafeInt(consecutiveSuspectRuns) ||
    !isNonNegativeSafeInt(activeRecordCount) ||
    !isNonNegativeSafeInt(probationVerifiedRuns) ||
    !isPositiveSafeInt(probationRequiredRuns) ||
    (latestExploreState !== null &&
      !isExploreSessionState(latestExploreState)) ||
    !isNullableNonBlankString(lastRunAt) ||
    !isNullableNonBlankString(lastHealthyAt) ||
    !isNullableNonBlankString(radarId) ||
    typeof scheduleEnabled !== "boolean" ||
    !isPositiveSafeInt(scheduleIntervalS) ||
    scheduleIntervalS < MIN_SCHEDULE_INTERVAL_S ||
    scheduleIntervalS > MAX_SCHEDULE_INTERVAL_S ||
    typeof notifyOnGone !== "boolean" ||
    !isNullableNonBlankString(nextRunAt) ||
    !isNonNegativeSafeInt(consecutiveFetchErrors)
  ) {
    return null;
  }

  if (lastRunStatus !== null && !isRunRowStatus(lastRunStatus)) {
    return null;
  }

  return {
    source_id: sourceId,
    name,
    seed_url: seedUrl,
    active_spec_version: activeSpecVersion,
    extractor_kind: extractorKind,
    fetch_tier: fetchTier,
    graduation_state: graduationState,
    health_state: healthState,
    is_stale: isStale,
    baseline_established: baselineEstablished,
    consecutive_suspect_runs: consecutiveSuspectRuns,
    active_record_count: activeRecordCount,
    probation_verified_runs: probationVerifiedRuns,
    probation_required_runs: probationRequiredRuns,
    latest_explore_state: latestExploreState,
    last_run_at: lastRunAt,
    last_healthy_at: lastHealthyAt,
    last_run_status: lastRunStatus,
    radar_id: radarId,
    schedule_enabled: scheduleEnabled,
    schedule_interval_s: scheduleIntervalS,
    notify_on_gone: notifyOnGone,
    next_run_at: nextRunAt,
    consecutive_fetch_errors: consecutiveFetchErrors,
  };
}

function parseSourceSummaryList(raw: unknown): SourceSummaryDTO[] | null {
  if (!Array.isArray(raw)) {
    return null;
  }

  const summaries: SourceSummaryDTO[] = [];
  for (const item of raw) {
    const parsed = parseSourceSummary(item);
    if (parsed === null) {
      return null;
    }
    summaries.push(parsed);
  }
  return summaries;
}

const REPAIR_TRIGGER_REASON_MAP: Record<RepairTriggerReason, true> = {
  extract_error: true,
  empty_drift: true,
  key_drift: true,
  manual: true,
};

const REPAIR_ATTEMPT_STATUS_MAP: Record<RepairAttemptStatus, true> = {
  running: true,
  succeeded: true,
  failed: true,
  rejected_shadow: true,
  exhausted: true,
};

function isRepairTriggerReason(value: unknown): value is RepairTriggerReason {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(REPAIR_TRIGGER_REASON_MAP, value)
  );
}

function isRepairAttemptStatus(value: unknown): value is RepairAttemptStatus {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(REPAIR_ATTEMPT_STATUS_MAP, value)
  );
}

function parseRepairAttemptSummary(raw: unknown): RepairAttemptSummaryDTO | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const attemptId = raw["attempt_id"];
  const fromSpecVersion = raw["from_spec_version"];
  const rawToSpecVersion = raw["to_spec_version"];
  const toSpecVersion = rawToSpecVersion === undefined ? null : rawToSpecVersion;
  const triggerReason = raw["trigger_reason"];
  const attemptNumber = raw["attempt_number"];
  const status = raw["status"];
  const rawOverlap = raw["shadow_overlap_score"];
  const shadowOverlapScore = rawOverlap === undefined ? null : rawOverlap;
  const rawFillRate = raw["shadow_fill_rate"];
  const shadowFillRate = rawFillRate === undefined ? null : rawFillRate;
  const rawRecordCount = raw["shadow_record_count"];
  const shadowRecordCount = rawRecordCount === undefined ? null : rawRecordCount;
  const rawModel = raw["model"];
  const model = rawModel === undefined ? null : rawModel;
  const rawDetail = raw["detail"];
  const detail = rawDetail === undefined ? null : rawDetail;
  const rawLlmCalls = raw["llm_calls"];
  const llmCalls = rawLlmCalls === undefined ? 0 : rawLlmCalls;
  const rawTotalTokens = raw["total_tokens"];
  const totalTokens = rawTotalTokens === undefined ? 0 : rawTotalTokens;
  const rawDurationMs = raw["duration_ms"];
  const durationMs = rawDurationMs === undefined ? null : rawDurationMs;
  const startedAt = raw["started_at"];
  const rawFinishedAt = raw["finished_at"];
  const finishedAt = rawFinishedAt === undefined ? null : rawFinishedAt;

  if (
    !isNonBlankString(attemptId) ||
    !isPositiveSafeInt(fromSpecVersion) ||
    !(toSpecVersion === null || (isPositiveSafeInt(toSpecVersion) && toSpecVersion >= 2)) ||
    !isRepairTriggerReason(triggerReason) ||
    !(isPositiveSafeInt(attemptNumber) && attemptNumber <= 2) ||
    !isRepairAttemptStatus(status) ||
    !(
      shadowOverlapScore === null ||
      (typeof shadowOverlapScore === "number" &&
        Number.isFinite(shadowOverlapScore) &&
        shadowOverlapScore >= 0 &&
        shadowOverlapScore <= 1)
    ) ||
    !(
      shadowFillRate === null ||
      (typeof shadowFillRate === "number" &&
        Number.isFinite(shadowFillRate) &&
        shadowFillRate >= 0 &&
        shadowFillRate <= 1)
    ) ||
    !(shadowRecordCount === null || isNonNegativeSafeInt(shadowRecordCount)) ||
    !(model === null || typeof model === "string") ||
    !(detail === null || typeof detail === "string") ||
    !isNonNegativeSafeInt(llmCalls) ||
    !isNonNegativeSafeInt(totalTokens) ||
    !(
      durationMs === null ||
      (typeof durationMs === "number" && Number.isFinite(durationMs) && durationMs >= 0)
    ) ||
    !isNonBlankString(startedAt) ||
    !isNullableNonBlankString(finishedAt)
  ) {
    return null;
  }

  return {
    attempt_id: attemptId,
    from_spec_version: fromSpecVersion,
    to_spec_version: toSpecVersion,
    trigger_reason: triggerReason,
    attempt_number: attemptNumber,
    status,
    shadow_overlap_score: shadowOverlapScore,
    shadow_fill_rate: shadowFillRate,
    shadow_record_count: shadowRecordCount,
    model,
    detail,
    llm_calls: llmCalls,
    total_tokens: totalTokens,
    duration_ms: durationMs,
    started_at: startedAt,
    finished_at: finishedAt,
  };
}

export function parseSourceDetail(raw: unknown): SourceDetailDTO | null {
  const summary = parseSourceSummary(raw);
  if (summary === null || !isPlainObject(raw)) {
    return null;
  }

  const rawRecordSchema = raw["record_schema"];
  let recordSchema: RecordSchema | null = null;
  if (rawRecordSchema !== undefined && rawRecordSchema !== null) {
    recordSchema = parseRecordSchema(rawRecordSchema);
    if (recordSchema === null) {
      return null;
    }
  }

  const rawRecordKey =
    raw["record_key"] === undefined && recordSchema === null
      ? []
      : raw["record_key"];
  const recordKey = parseUniqueNonBlankStringArray(rawRecordKey);

  const rawSchemaLocked = raw["schema_locked"];
  const schemaLocked = rawSchemaLocked === undefined ? false : rawSchemaLocked;

  const rawLastErrorMessage = raw["last_error_message"];
  const lastErrorMessage =
    rawLastErrorMessage === undefined ? null : rawLastErrorMessage;

  const rawLatestRunSummary = raw["latest_run_summary"];
  let latestRunSummary: LatestRunSummaryDTO | null = null;
  if (rawLatestRunSummary !== undefined && rawLatestRunSummary !== null) {
    latestRunSummary = parseLatestRunSummary(rawLatestRunSummary);
    if (latestRunSummary === null) {
      return null;
    }
  }

  const rawLatestProbationFailure = raw["latest_probation_failure"];
  let latestProbationFailure: ProbationVerificationDTO | null = null;
  if (
    rawLatestProbationFailure !== undefined &&
    rawLatestProbationFailure !== null
  ) {
    latestProbationFailure = parseProbationVerification(
      rawLatestProbationFailure,
    );
    if (latestProbationFailure === null) {
      return null;
    }
  }

  const rawRepairAttemptsForIncident = raw["repair_attempts_for_incident"];
  const repairAttemptsForIncident =
    rawRepairAttemptsForIncident === undefined ? 0 : rawRepairAttemptsForIncident;

  const rawLatestRepairAttempt = raw["latest_repair_attempt"];
  let latestRepairAttempt: RepairAttemptSummaryDTO | null = null;
  if (rawLatestRepairAttempt !== undefined && rawLatestRepairAttempt !== null) {
    latestRepairAttempt = parseRepairAttemptSummary(rawLatestRepairAttempt);
    if (latestRepairAttempt === null) {
      return null;
    }
  }

  if (
    recordKey === null ||
    (recordSchema !== null && recordKey.length === 0) ||
    typeof schemaLocked !== "boolean" ||
    !isNullableNonBlankString(lastErrorMessage) ||
    !isNonNegativeSafeInt(repairAttemptsForIncident)
  ) {
    return null;
  }

  return {
    ...summary,
    record_schema: recordSchema,
    record_key: recordKey,
    schema_locked: schemaLocked,
    last_error_message: lastErrorMessage,
    latest_run_summary: latestRunSummary,
    latest_probation_failure: latestProbationFailure,
    repair_attempts_for_incident: repairAttemptsForIncident,
    latest_repair_attempt: latestRepairAttempt,
  };
}

export function parseExploreStartResponse(
  raw: unknown,
): ExploreStartResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const source = parseSourceSummary(raw["source"]);
  const session = parseExploreSession(raw["session"]);
  if (source === null || session === null) {
    return null;
  }

  return { source, session };
}

export function parseExploreApproveResponse(
  raw: unknown,
): ExploreApproveResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const source = parseSourceDetail(raw["source"]);
  const session = parseExploreSession(raw["session"]);
  if (source === null || session === null) {
    return null;
  }

  return { source, session };
}

export function parseExploreRejectResponse(
  raw: unknown,
): ExploreRejectResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const rejectedSession = parseExploreSession(raw["rejected_session"]);
  if (rejectedSession === null) {
    return null;
  }

  const rawNextSession = raw["next_session"];
  let nextSession: ExploreSessionDTO | null = null;
  if (rawNextSession !== undefined && rawNextSession !== null) {
    nextSession = parseExploreSession(rawNextSession);
    if (nextSession === null) {
      return null;
    }
  }

  return {
    rejected_session: rejectedSession,
    next_session: nextSession,
  };
}

export function parseProbationStatusResponse(
  raw: unknown,
): ProbationStatusResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const sourceId = raw["source_id"];
  const activeSpecVersion =
    raw["active_spec_version"] === undefined ? null : raw["active_spec_version"];
  const graduationState = raw["graduation_state"];
  const probationVerifiedRuns = raw["probation_verified_runs"];
  const probationRequiredRuns = raw["probation_required_runs"];
  const rawVerifications =
    raw["verifications"] === undefined ? [] : raw["verifications"];
  const rawLatestFailure = raw["latest_failure"];

  if (
    !isNonBlankString(sourceId) ||
    !isNullablePositiveSafeInt(activeSpecVersion) ||
    !isGraduationState(graduationState) ||
    !isNonNegativeSafeInt(probationVerifiedRuns) ||
    !isPositiveSafeInt(probationRequiredRuns) ||
    !Array.isArray(rawVerifications)
  ) {
    return null;
  }

  const verifications: ProbationVerificationDTO[] = [];
  for (const item of rawVerifications) {
    const parsed = parseProbationVerification(item);
    if (parsed === null) {
      return null;
    }
    verifications.push(parsed);
  }

  let latestFailure: ProbationVerificationDTO | null = null;
  if (rawLatestFailure !== undefined && rawLatestFailure !== null) {
    latestFailure = parseProbationVerification(rawLatestFailure);
    if (latestFailure === null) {
      return null;
    }
  }

  return {
    source_id: sourceId,
    active_spec_version: activeSpecVersion,
    graduation_state: graduationState,
    probation_verified_runs: probationVerifiedRuns,
    probation_required_runs: probationRequiredRuns,
    verifications,
    latest_failure: latestFailure,
  };
}

export function parseRecord(raw: unknown): RecordDTO | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const recordKey = raw["record_key"];
  const data = raw["data"];
  const status = raw["status"];
  const firstSeen = raw["first_seen"];
  const lastSeen = raw["last_seen"];

  if (
    !isNonBlankString(recordKey) ||
    !isPlainObject(data) ||
    !isRecordStatus(status) ||
    !isNonBlankString(firstSeen) ||
    !isNonBlankString(lastSeen)
  ) {
    return null;
  }

  return {
    record_key: recordKey,
    data: { ...data },
    status,
    first_seen: firstSeen,
    last_seen: lastSeen,
  };
}

export function parseRecordsListResponse(raw: unknown): RecordsListResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const sourceId = raw["source_id"];
  const isStale = raw["is_stale"];
  const rawRecords = raw["records"];
  const totalCount = raw["total_count"];
  const rawNextCursor = raw["next_cursor"];
  const nextCursor = rawNextCursor === undefined ? null : rawNextCursor;

  if (
    !isNonBlankString(sourceId) ||
    typeof isStale !== "boolean" ||
    !Array.isArray(rawRecords) ||
    !isNonNegativeSafeInt(totalCount) ||
    !isNullableNonBlankString(nextCursor)
  ) {
    return null;
  }

  const records: RecordDTO[] = [];
  for (const item of rawRecords) {
    const parsed = parseRecord(item);
    if (parsed === null) {
      return null;
    }
    records.push(parsed);
  }

  return {
    source_id: sourceId,
    is_stale: isStale,
    records,
    total_count: totalCount,
    next_cursor: nextCursor,
  };
}

export function parseChangeEvent(raw: unknown): ChangeEventDTO | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const eventId = raw["event_id"];
  const sourceId = raw["source_id"];
  const runId = raw["run_id"];
  const rawRecordKey = raw["record_key"];
  const kind = raw["kind"];
  const rawChangedFields = raw["changed_fields"];
  const rawBefore = raw["before"];
  const rawAfter = raw["after"];
  const rawQuarantined = raw["quarantined"];
  const createdAt = raw["created_at"];

  const recordKey = rawRecordKey === undefined ? null : rawRecordKey;
  const before = rawBefore === undefined ? null : rawBefore;
  const after = rawAfter === undefined ? null : rawAfter;
  const quarantined = rawQuarantined === undefined ? false : rawQuarantined;

  if (
    !isNonBlankString(eventId) ||
    !isNonBlankString(sourceId) ||
    !isNonBlankString(runId) ||
    !isNullableNonBlankString(recordKey) ||
    !isChangeKind(kind) ||
    !Array.isArray(rawChangedFields) ||
    typeof quarantined !== "boolean" ||
    !isNonBlankString(createdAt)
  ) {
    return null;
  }

  if (before !== null && !isPlainObject(before)) {
    return null;
  }
  if (after !== null && !isPlainObject(after)) {
    return null;
  }

  const changedFields: string[] = [];
  const seenFields = new Set<string>();
  for (const field of rawChangedFields) {
    if (!isNonBlankString(field) || seenFields.has(field)) {
      return null;
    }
    seenFields.add(field);
    changedFields.push(field);
  }

  return {
    event_id: eventId,
    source_id: sourceId,
    run_id: runId,
    record_key: recordKey,
    kind,
    changed_fields: changedFields,
    before: before === null ? null : { ...before },
    after: after === null ? null : { ...after },
    quarantined,
    created_at: createdAt,
  };
}

export function parseChangeEventsListResponse(
  raw: unknown,
): ChangeEventsListResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const sourceId = raw["source_id"];
  const rawEvents = raw["events"];
  const totalCount = raw["total_count"];
  const rawNextCursor = raw["next_cursor"];
  const nextCursor = rawNextCursor === undefined ? null : rawNextCursor;

  if (
    !isNonBlankString(sourceId) ||
    !Array.isArray(rawEvents) ||
    !isNonNegativeSafeInt(totalCount) ||
    !isNullableNonBlankString(nextCursor)
  ) {
    return null;
  }

  const events: ChangeEventDTO[] = [];
  for (const item of rawEvents) {
    const parsed = parseChangeEvent(item);
    if (parsed === null) {
      return null;
    }
    events.push(parsed);
  }

  return {
    source_id: sourceId,
    events,
    total_count: totalCount,
    next_cursor: nextCursor,
  };
}

export function parseRunTriggerResponse(raw: unknown): RunTriggerResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const runId = raw["run_id"];
  const sourceId = raw["source_id"];
  const status = raw["status"];
  const recordsExtracted = raw["records_extracted"];
  const changesDetected = raw["changes_detected"];
  const healthState = raw["health_state"];
  const isStale = raw["is_stale"];
  const durationMs = raw["duration_ms"];

  if (
    !isNonBlankString(runId) ||
    !isNonBlankString(sourceId) ||
    !isRunStatus(status) ||
    !isNonNegativeSafeInt(recordsExtracted) ||
    !isNonNegativeSafeInt(changesDetected) ||
    !isHealthState(healthState) ||
    typeof isStale !== "boolean" ||
    !isFiniteNonNegativeNumber(durationMs)
  ) {
    return null;
  }

  return {
    run_id: runId,
    source_id: sourceId,
    status,
    records_extracted: recordsExtracted,
    changes_detected: changesDetected,
    health_state: healthState,
    is_stale: isStale,
    duration_ms: durationMs,
  };
}

export function parseBriefItemScore(raw: unknown): BriefItemScoreDTO | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const sourceId = raw["source_id"];
  const recordKey = raw["record_key"];
  const eventId = raw["event_id"] === undefined ? null : raw["event_id"];
  const title = raw["title"];
  const priority = raw["priority"];
  const score = raw["score"];
  const reason = raw["reason"];
  const rawUrl = raw["url"];
  if (rawUrl !== undefined && rawUrl !== null && typeof rawUrl !== "string") {
    return null;
  }
  const url =
    typeof rawUrl === "string" && isSafeHttpUrl(rawUrl) ? rawUrl : null;

  if (
    !isNonBlankString(sourceId) ||
    !isNonBlankString(recordKey) ||
    !isNullableNonBlankString(eventId) ||
    !isNonBlankString(title) ||
    !isAlertSeverity(priority) ||
    !isUnitIntervalNumber(score) ||
    !isNonBlankString(reason)
  ) {
    return null;
  }

  return {
    source_id: sourceId,
    record_key: recordKey,
    event_id: eventId,
    title,
    priority,
    score,
    reason,
    url,
  };
}

export function parseBrief(raw: unknown): BriefDTO | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const briefId = raw["brief_id"];
  const radarId = raw["radar_id"] === undefined ? null : raw["radar_id"];
  const sourceId = raw["source_id"] === undefined ? null : raw["source_id"];
  const runId = raw["run_id"] === undefined ? null : raw["run_id"];
  const status = raw["status"];
  const headline = raw["headline"] === undefined ? "" : raw["headline"];
  const summary = raw["summary"] === undefined ? "" : raw["summary"];
  const rawItems = raw["items"] === undefined ? [] : raw["items"];
  const rawSourceIds = raw["source_ids"] === undefined ? [] : raw["source_ids"];
  const rawChangeEventIds =
    raw["change_event_ids"] === undefined ? [] : raw["change_event_ids"];
  const modelUsed = raw["model_used"] === undefined ? null : raw["model_used"];
  const llmCalls = raw["llm_calls"] === undefined ? 0 : raw["llm_calls"];
  const totalTokens =
    raw["total_tokens"] === undefined ? 0 : raw["total_tokens"];
  const probationBadge =
    raw["probation_badge"] === undefined ? null : raw["probation_badge"];
  const createdAt = raw["created_at"];

  const sourceIds = parseNonBlankStringArray(rawSourceIds);
  const changeEventIds = parseNonBlankStringArray(rawChangeEventIds);

  if (
    !isNonBlankString(briefId) ||
    !isNullableNonBlankString(radarId) ||
    !isNullableNonBlankString(sourceId) ||
    !isNullableNonBlankString(runId) ||
    !isBriefStatus(status) ||
    typeof headline !== "string" ||
    typeof summary !== "string" ||
    !Array.isArray(rawItems) ||
    sourceIds === null ||
    changeEventIds === null ||
    !isNullableNonBlankString(modelUsed) ||
    !isNonNegativeSafeInt(llmCalls) ||
    !isNonNegativeSafeInt(totalTokens) ||
    !isNullableNonBlankString(probationBadge) ||
    !isNonBlankString(createdAt)
  ) {
    return null;
  }

  const items: BriefItemScoreDTO[] = [];
  for (const entry of rawItems) {
    const parsed = parseBriefItemScore(entry);
    if (parsed === null) {
      return null;
    }
    items.push(parsed);
  }

  return {
    brief_id: briefId,
    radar_id: radarId,
    source_id: sourceId,
    run_id: runId,
    status,
    headline,
    summary,
    items,
    source_ids: sourceIds,
    change_event_ids: changeEventIds,
    model_used: modelUsed,
    llm_calls: llmCalls,
    total_tokens: totalTokens,
    probation_badge: probationBadge,
    created_at: createdAt,
  };
}

export function parseBriefsListResponse(
  raw: unknown,
): BriefsListResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const rawItems = raw["items"];
  const nextCursor =
    raw["next_cursor"] === undefined ? null : raw["next_cursor"];

  if (!Array.isArray(rawItems) || !isNullableNonBlankString(nextCursor)) {
    return null;
  }

  const items: BriefDTO[] = [];
  for (const entry of rawItems) {
    const parsed = parseBrief(entry);
    if (parsed === null) {
      return null;
    }
    items.push(parsed);
  }

  return {
    items,
    next_cursor: nextCursor,
  };
}

export function parseRadarSummary(raw: unknown): RadarSummaryDTO | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const radarId = raw["radar_id"];
  const name = raw["name"];
  const description =
    raw["description"] === undefined ? "" : raw["description"];
  const status = raw["status"] === undefined ? "active" : raw["status"];
  const rawEnabled = raw["enabled"];
  const memberCount =
    raw["member_count"] === undefined ? 0 : raw["member_count"];
  const unreadAlertCount =
    raw["unread_alert_count"] === undefined ? 0 : raw["unread_alert_count"];
  const latestBriefAt =
    raw["latest_brief_at"] === undefined ? null : raw["latest_brief_at"];
  const latestBriefHeadline =
    raw["latest_brief_headline"] === undefined
      ? null
      : raw["latest_brief_headline"];
  const batchRunning =
    raw["batch_running"] === undefined ? false : raw["batch_running"];
  const createdAt = raw["created_at"];
  const updatedAt = raw["updated_at"];

  if (!isRadarStatus(status)) {
    return null;
  }

  const enabled = rawEnabled === undefined ? status === "active" : rawEnabled;

  if (
    !isNonBlankString(radarId) ||
    !isNonBlankString(name) ||
    typeof description !== "string" ||
    typeof enabled !== "boolean" ||
    enabled !== (status === "active") ||
    !isNonNegativeSafeInt(memberCount) ||
    !isNonNegativeSafeInt(unreadAlertCount) ||
    !isNullableNonBlankString(latestBriefAt) ||
    !isNullableString(latestBriefHeadline) ||
    typeof batchRunning !== "boolean" ||
    !isNonBlankString(createdAt) ||
    !isNonBlankString(updatedAt)
  ) {
    return null;
  }

  return {
    radar_id: radarId,
    name,
    description,
    status,
    enabled,
    member_count: memberCount,
    unread_alert_count: unreadAlertCount,
    latest_brief_at: latestBriefAt,
    latest_brief_headline: latestBriefHeadline,
    batch_running: batchRunning,
    created_at: createdAt,
    updated_at: updatedAt,
  };
}

export function parseRadarDetail(raw: unknown): RadarDetailDTO | null {
  const summary = parseRadarSummary(raw);
  if (summary === null || !isPlainObject(raw)) {
    return null;
  }

  const rawSources = raw["sources"] === undefined ? [] : raw["sources"];
  const rawRecentBriefs =
    raw["recent_briefs"] === undefined ? [] : raw["recent_briefs"];

  const sources = parseSourceSummaryList(rawSources);
  if (sources === null || !Array.isArray(rawRecentBriefs)) {
    return null;
  }

  const recentBriefs: BriefDTO[] = [];
  for (const entry of rawRecentBriefs) {
    const parsed = parseBrief(entry);
    if (parsed === null) {
      return null;
    }
    recentBriefs.push(parsed);
  }

  return {
    ...summary,
    sources,
    recent_briefs: recentBriefs,
  };
}

export function parseRadarsListResponse(
  raw: unknown,
): RadarsListResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const rawRadars = raw["radars"];
  if (!Array.isArray(rawRadars)) {
    return null;
  }

  const radars: RadarSummaryDTO[] = [];
  for (const entry of rawRadars) {
    const parsed = parseRadarSummary(entry);
    if (parsed === null) {
      return null;
    }
    radars.push(parsed);
  }

  return { radars };
}

export function parseRadarBatchStartResponse(
  raw: unknown,
): RadarBatchStartResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const radarId = raw["radar_id"];
  const status = raw["status"] === undefined ? "accepted" : raw["status"];
  const acceptedSourceIds = parseUniqueNonBlankStringArray(
    raw["accepted_source_ids"] === undefined ? [] : raw["accepted_source_ids"],
  );
  const skippedSourceIds = parseUniqueNonBlankStringArray(
    raw["skipped_source_ids"] === undefined ? [] : raw["skipped_source_ids"],
  );
  const startedAt = raw["started_at"];

  if (
    !isNonBlankString(radarId) ||
    status !== "accepted" ||
    acceptedSourceIds === null ||
    skippedSourceIds === null ||
    !isNonBlankString(startedAt)
  ) {
    return null;
  }

  return {
    radar_id: radarId,
    status,
    accepted_source_ids: acceptedSourceIds,
    skipped_source_ids: skippedSourceIds,
    started_at: startedAt,
  };
}

export function parseAlertLink(raw: unknown): AlertLinkDTO | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const label = raw["label"];
  const url = raw["url"];
  const sourceId = raw["source_id"];
  const recordKey = raw["record_key"];

  if (
    !isNonBlankString(label) ||
    !isSafeHttpUrl(url) ||
    !isNonBlankString(sourceId) ||
    !isNonBlankString(recordKey)
  ) {
    return null;
  }

  return {
    label,
    url,
    source_id: sourceId,
    record_key: recordKey,
  };
}

function isAlertLinkWithUnsafeUrlString(raw: unknown): boolean {
  if (!isPlainObject(raw)) {
    return false;
  }
  return (
    isNonBlankString(raw["label"]) &&
    typeof raw["url"] === "string" &&
    !isSafeHttpUrl(raw["url"]) &&
    isNonBlankString(raw["source_id"]) &&
    isNonBlankString(raw["record_key"])
  );
}

export function parseAlert(raw: unknown): AlertDTO | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const alertId = raw["alert_id"];
  const briefId = raw["brief_id"] === undefined ? null : raw["brief_id"];
  const radarId = raw["radar_id"] === undefined ? null : raw["radar_id"];
  const sourceId = raw["source_id"] === undefined ? null : raw["source_id"];
  const runId = raw["run_id"] === undefined ? null : raw["run_id"];
  const severity = raw["severity"];
  const title = raw["title"];
  const body = raw["body"];
  const rawLinks = raw["links"] === undefined ? [] : raw["links"];
  const probationBadge =
    raw["probation_badge"] === undefined ? null : raw["probation_badge"];
  const readAt = raw["read_at"] === undefined ? null : raw["read_at"];
  const createdAt = raw["created_at"];

  if (
    !isNonBlankString(alertId) ||
    !isNullableNonBlankString(briefId) ||
    !isNullableNonBlankString(radarId) ||
    !isNullableNonBlankString(sourceId) ||
    !isNullableNonBlankString(runId) ||
    !isAlertSeverity(severity) ||
    !isNonBlankString(title) ||
    !isNonBlankString(body) ||
    !Array.isArray(rawLinks) ||
    !isNullableNonBlankString(probationBadge) ||
    !isNullableNonBlankString(readAt) ||
    !isNonBlankString(createdAt)
  ) {
    return null;
  }

  const links: AlertLinkDTO[] = [];
  for (const entry of rawLinks) {
    if (isAlertLinkWithUnsafeUrlString(entry)) {
      continue;
    }
    const parsed = parseAlertLink(entry);
    if (parsed === null) {
      return null;
    }
    links.push(parsed);
  }

  return {
    alert_id: alertId,
    brief_id: briefId,
    radar_id: radarId,
    source_id: sourceId,
    run_id: runId,
    severity,
    title,
    body,
    links,
    probation_badge: probationBadge,
    read_at: readAt,
    created_at: createdAt,
  };
}

export function parseAlertsListResponse(
  raw: unknown,
): AlertsListResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const rawItems = raw["items"];
  const unreadCount = raw["unread_count"];
  const nextCursor =
    raw["next_cursor"] === undefined ? null : raw["next_cursor"];

  if (
    !Array.isArray(rawItems) ||
    !isNonNegativeSafeInt(unreadCount) ||
    !isNullableNonBlankString(nextCursor)
  ) {
    return null;
  }

  const items: AlertDTO[] = [];
  for (const entry of rawItems) {
    const parsed = parseAlert(entry);
    if (parsed === null) {
      return null;
    }
    items.push(parsed);
  }

  return {
    items,
    unread_count: unreadCount,
    next_cursor: nextCursor,
  };
}

export function parseAlertsReadAllResponse(
  raw: unknown,
): AlertsReadAllResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const updatedCount = raw["updated_count"];
  const unreadCount = raw["unread_count"];

  if (
    !isNonNegativeSafeInt(updatedCount) ||
    !isNonNegativeSafeInt(unreadCount)
  ) {
    return null;
  }

  return {
    updated_count: updatedCount,
    unread_count: unreadCount,
  };
}

export function parseFeedback(raw: unknown): FeedbackDTO | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const feedbackId = raw["feedback_id"];
  const sourceId = raw["source_id"];
  const recordKey = raw["record_key"];
  const eventId = raw["event_id"] === undefined ? null : raw["event_id"];
  const briefId = raw["brief_id"] === undefined ? null : raw["brief_id"];
  const vote = raw["vote"];
  const note = raw["note"] === undefined ? null : raw["note"];
  const createdAt = raw["created_at"];
  const updatedAt = raw["updated_at"];

  if (
    !isNonBlankString(feedbackId) ||
    !isNonBlankString(sourceId) ||
    !isNonBlankString(recordKey) ||
    !isNullableNonBlankString(eventId) ||
    !isNullableNonBlankString(briefId) ||
    !isFeedbackVote(vote) ||
    !isNullableString(note) ||
    !isNonBlankString(createdAt) ||
    !isNonBlankString(updatedAt)
  ) {
    return null;
  }

  return {
    feedback_id: feedbackId,
    source_id: sourceId,
    record_key: recordKey,
    event_id: eventId,
    brief_id: briefId,
    vote,
    note,
    created_at: createdAt,
    updated_at: updatedAt,
  };
}

export function parseFeedbackListResponse(
  raw: unknown,
): FeedbackListResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const rawItems = raw["items"];
  if (!Array.isArray(rawItems)) {
    return null;
  }

  const items: FeedbackDTO[] = [];
  for (const entry of rawItems) {
    const parsed = parseFeedback(entry);
    if (parsed === null) {
      return null;
    }
    items.push(parsed);
  }

  return { items };
}

export function parseSourceRebaselineResponse(
  raw: unknown,
): SourceRebaselineResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const source = parseSourceDetail(raw["source"]);
  const runId = raw["run_id"];
  const archivedCount = raw["archived_count"];
  const newBaselineCount = raw["new_baseline_count"];

  if (
    source === null ||
    !isNonBlankString(runId) ||
    !isNonNegativeSafeInt(archivedCount) ||
    !isNonNegativeSafeInt(newBaselineCount)
  ) {
    return null;
  }

  return {
    source,
    run_id: runId,
    archived_count: archivedCount,
    new_baseline_count: newBaselineCount,
  };
}

export function parseSourceRepairStartResponse(
  raw: unknown,
): SourceRepairStartResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const sourceId = raw["source_id"];
  const healthState = raw["health_state"];
  const fromSpecVersion = raw["from_spec_version"];
  const brokenBundleId = raw["broken_bundle_id"];
  const repairAttemptsToday = raw["repair_attempts_today"];
  const maxDailyRepairAttempts = raw["max_daily_repair_attempts"];
  const queuedAt = raw["queued_at"];

  if (
    !isNonBlankString(sourceId) ||
    !isHealthState(healthState) ||
    !isPositiveSafeInt(fromSpecVersion) ||
    !isNonBlankString(brokenBundleId) ||
    !isNonNegativeSafeInt(repairAttemptsToday) ||
    !isPositiveSafeInt(maxDailyRepairAttempts) ||
    !isNonBlankString(queuedAt)
  ) {
    return null;
  }

  return {
    source_id: sourceId,
    health_state: healthState,
    from_spec_version: fromSpecVersion,
    broken_bundle_id: brokenBundleId,
    repair_attempts_today: repairAttemptsToday,
    max_daily_repair_attempts: maxDailyRepairAttempts,
    queued_at: queuedAt,
  };
}

function encodeSourceId(sourceId: string): string {
  if (!isNonBlankString(sourceId)) {
    throw new Error("sourceId must be a non-empty string");
  }
  return encodeURIComponent(sourceId);
}

function encodeSessionId(sessionId: string): string {
  if (!isNonBlankString(sessionId)) {
    throw new Error("sessionId must be a non-empty string");
  }
  return encodeURIComponent(sessionId);
}

function encodeRadarId(radarId: string): string {
  if (!isNonBlankString(radarId)) {
    throw new Error("radarId must be a non-empty string");
  }
  return encodeURIComponent(radarId);
}

function encodeAlertId(alertId: string): string {
  if (!isNonBlankString(alertId)) {
    throw new Error("alertId must be a non-empty string");
  }
  return encodeURIComponent(alertId);
}

function encodeFeedbackId(feedbackId: string): string {
  if (!isNonBlankString(feedbackId)) {
    throw new Error("feedbackId must be a non-empty string");
  }
  return encodeURIComponent(feedbackId);
}

function requireNonBlankQueryParam(value: string, paramName: string): string {
  if (!isNonBlankString(value)) {
    throw new Error(`${paramName} must be a non-empty string`);
  }
  return value;
}

function formatPositiveLimit(limit: number): string {
  if (!isPositiveSafeInt(limit)) {
    throw new RangeError("limit must be a positive safe integer");
  }
  return String(limit);
}

async function extractErrorDetail(response: Response): Promise<string> {
  const fallback =
    response.statusText.trim().length > 0
      ? response.statusText.trim()
      : `HTTP ${response.status}`;

  let text: string;
  try {
    text = await response.text();
  } catch (error: unknown) {
    if (isAbortError(error)) {
      throw error;
    }
    return fallback;
  }

  if (text.trim().length === 0) {
    return fallback;
  }

  let parsed: unknown;
  try {
    parsed = JSON.parse(text) as unknown;
  } catch {
    return fallback;
  }

  if (!isPlainObject(parsed)) {
    return fallback;
  }

  const detail = parsed["detail"];
  if (typeof detail === "string" && detail.trim().length > 0) {
    return detail.trim();
  }

  if (Array.isArray(detail)) {
    const messages = detail
      .filter(isPlainObject)
      .map((entry) => entry["msg"])
      .filter((msg): msg is string => typeof msg === "string" && msg.trim().length > 0)
      .map((msg) => msg.trim());
    if (messages.length > 0) {
      return messages.join("; ");
    }
  }

  return fallback;
}

async function readJsonPayload(
  response: Response,
  endpointLabel: string,
): Promise<unknown> {
  const text = await response.text();
  try {
    return JSON.parse(text) as unknown;
  } catch {
    throw new ApiError(
      response.status,
      `Malformed JSON response from ${endpointLabel}`,
    );
  }
}

async function requestJson<T>(
  url: string,
  init: RequestInit,
  parse: (raw: unknown) => T | null,
  endpointLabel: string,
): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) {
    const detail = await extractErrorDetail(response);
    throw new ApiError(response.status, detail);
  }

  const rawPayload = await readJsonPayload(response, endpointLabel);
  const parsed = parse(rawPayload);
  if (parsed === null) {
    throw new ApiError(response.status, `Invalid ${endpointLabel} response payload`);
  }
  return parsed;
}

function buildGetInit(signal?: AbortSignal): RequestInit {
  return signal === undefined
    ? {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
      }
    : {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal,
      };
}

export async function fetchSources(signal?: AbortSignal): Promise<SourceSummaryDTO[]> {
  return requestJson(
    "/api/sources",
    buildGetInit(signal),
    parseSourceSummaryList,
    "GET /api/sources",
  );
}

export async function fetchSourceDetail(
  sourceId: string,
  signal?: AbortSignal,
): Promise<SourceDetailDTO> {
  const encodedId = encodeSourceId(sourceId);
  return requestJson(
    `/api/sources/${encodedId}`,
    buildGetInit(signal),
    parseSourceDetail,
    "GET /api/sources/{source_id}",
  );
}

function buildPaginatedUrl(
  basePath: string,
  options?: {
    status?: RecordStatusFilter;
    limit?: number;
    cursor?: string | null;
  },
): string {
  const params = new URLSearchParams();
  if (options?.status !== undefined) {
    params.set("status", options.status);
  }
  if (options?.limit !== undefined) {
    params.set("limit", formatPositiveLimit(options.limit));
  }
  if (
    options?.cursor !== undefined &&
    options.cursor !== null &&
    options.cursor.length > 0
  ) {
    params.set("cursor", options.cursor);
  }

  const query = params.toString();
  return query.length > 0 ? `${basePath}?${query}` : basePath;
}

export async function fetchSourceRecords(
  sourceId: string,
  options?: FetchSourceRecordsOptions,
): Promise<RecordsListResponse> {
  const encodedId = encodeSourceId(sourceId);
  const url = buildPaginatedUrl(`/api/sources/${encodedId}/records`, options);

  return requestJson(
    url,
    buildGetInit(options?.signal),
    parseRecordsListResponse,
    "GET /api/sources/{source_id}/records",
  );
}

export async function fetchSourceChangeEvents(
  sourceId: string,
  options?: FetchSourceChangeEventsOptions,
): Promise<ChangeEventsListResponse> {
  const encodedId = encodeSourceId(sourceId);
  const url = buildPaginatedUrl(`/api/sources/${encodedId}/change-events`, options);

  return requestJson(
    url,
    buildGetInit(options?.signal),
    parseChangeEventsListResponse,
    "GET /api/sources/{source_id}/change-events",
  );
}

export function buildJsonMutationInit(
  method: "POST" | "PATCH" | "PUT" | "DELETE",
  body: string = "{}",
  signal?: AbortSignal,
): RequestInit {
  return signal === undefined
    ? {
        method,
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
        },
        body,
        cache: "no-store",
      }
    : {
        method,
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
        },
        body,
        cache: "no-store",
        signal,
      };
}

export async function triggerSourceRun(
  sourceId: string,
  signal?: AbortSignal,
): Promise<RunTriggerResponse> {
  const encodedId = encodeSourceId(sourceId);
  return requestJson(
    `/api/sources/${encodedId}/run`,
    buildJsonMutationInit("POST", "{}", signal),
    parseRunTriggerResponse,
    "POST /api/sources/{source_id}/run",
  );
}

export async function rebaselineSource(
  sourceId: string,
  signal?: AbortSignal,
): Promise<SourceRebaselineResponse> {
  const encodedId = encodeSourceId(sourceId);
  const payload: SourceRebaselineRequest = { confirm: true };
  return requestJson(
    `/api/sources/${encodedId}/rebaseline`,
    buildJsonMutationInit("POST", JSON.stringify(payload), signal),
    parseSourceRebaselineResponse,
    "POST /api/sources/{source_id}/rebaseline",
  );
}

export async function triggerSourceRepair(
  sourceId: string,
  signal?: AbortSignal,
): Promise<SourceRepairStartResponse> {
  const encodedId = encodeSourceId(sourceId);
  return requestJson(
    `/api/sources/${encodedId}/repair`,
    buildJsonMutationInit("POST", "{}", signal),
    parseSourceRepairStartResponse,
    "POST /api/sources/{source_id}/repair",
  );
}

export async function fetchHealth(
  signal?: AbortSignal,
): Promise<HealthResponse> {
  return requestJson(
    "/api/health",
    buildGetInit(signal),
    parseHealthResponse,
    "GET /api/health",
  );
}

export async function startSourceExplore(
  payload: ExploreStartRequest,
  signal?: AbortSignal,
): Promise<ExploreStartResponse> {
  return requestJson(
    "/api/sources/explore",
    buildJsonMutationInit("POST", JSON.stringify(payload), signal),
    parseExploreStartResponse,
    "POST /api/sources/explore",
  );
}

export async function fetchSourceExploreSession(
  sourceId: string,
  signal?: AbortSignal,
): Promise<ExploreSessionDTO | null> {
  const encodedId = encodeSourceId(sourceId);
  const response = await fetch(
    `/api/sources/${encodedId}/explore-session`,
    buildGetInit(signal),
  );
  if (response.status === 404) {
    return null;
  }
  if (!response.ok) {
    const detail = await extractErrorDetail(response);
    throw new ApiError(response.status, detail);
  }

  const rawPayload = await readJsonPayload(
    response,
    "GET /api/sources/{source_id}/explore-session",
  );
  const parsed = parseExploreSession(rawPayload);
  if (parsed === null) {
    throw new ApiError(
      response.status,
      "Invalid GET /api/sources/{source_id}/explore-session response payload",
    );
  }
  return parsed;
}

/** Choices made on the approval screen; anything left out keeps the server default. */
export interface ExploreApproveOptions {
  readonly untrackedFields?: readonly string[];
  readonly scheduleEnabled?: boolean;
  readonly scheduleIntervalS?: number;
}

export async function approveExploreSession(
  sessionId: string,
  signal?: AbortSignal,
  options: ExploreApproveOptions = {},
): Promise<ExploreApproveResponse> {
  const encodedId = encodeSessionId(sessionId);
  const { untrackedFields = [], scheduleEnabled, scheduleIntervalS } = options;
  const body = JSON.stringify({
    ...(untrackedFields.length > 0
      ? { untracked_fields: [...new Set(untrackedFields)] }
      : {}),
    ...(scheduleEnabled !== undefined ? { schedule_enabled: scheduleEnabled } : {}),
    ...(scheduleIntervalS !== undefined
      ? { schedule_interval_s: scheduleIntervalS }
      : {}),
  });
  return requestJson(
    `/api/explore-sessions/${encodedId}/approve`,
    buildJsonMutationInit("POST", body, signal),
    parseExploreApproveResponse,
    "POST /api/explore-sessions/{session_id}/approve",
  );
}

export async function rejectExploreSession(
  sessionId: string,
  payload: ExploreRejectRequest,
  signal?: AbortSignal,
): Promise<ExploreRejectResponse> {
  const encodedId = encodeSessionId(sessionId);
  return requestJson(
    `/api/explore-sessions/${encodedId}/reject`,
    buildJsonMutationInit("POST", JSON.stringify(payload), signal),
    parseExploreRejectResponse,
    "POST /api/explore-sessions/{session_id}/reject",
  );
}

export async function reExploreSource(
  sourceId: string,
  payload: ReExploreRequest,
  signal?: AbortSignal,
): Promise<ExploreSessionDTO> {
  const encodedId = encodeSourceId(sourceId);
  return requestJson(
    `/api/sources/${encodedId}/re-explore`,
    buildJsonMutationInit("POST", JSON.stringify(payload), signal),
    parseExploreSession,
    "POST /api/sources/{source_id}/re-explore",
  );
}

export async function fetchSourceProbation(
  sourceId: string,
  signal?: AbortSignal,
): Promise<ProbationStatusResponse> {
  const encodedId = encodeSourceId(sourceId);
  return requestJson(
    `/api/sources/${encodedId}/probation`,
    buildGetInit(signal),
    parseProbationStatusResponse,
    "GET /api/sources/{source_id}/probation",
  );
}

export async function deleteUnapprovedSource(
  sourceId: string,
  signal?: AbortSignal,
  options?: { readonly confirm?: boolean },
): Promise<void> {
  const encodedId = encodeSourceId(sourceId);
  const query = options?.confirm === true ? "?confirm=true" : "";
  const response = await fetch(
    `/api/sources/${encodedId}${query}`,
    buildJsonMutationInit("DELETE", "{}", signal),
  );
  if (!response.ok) {
    const detail = await extractErrorDetail(response);
    throw new ApiError(response.status, detail);
  }
}

export async function fetchRadars(
  signal?: AbortSignal,
): Promise<RadarsListResponse> {
  return requestJson(
    "/api/radars",
    buildGetInit(signal),
    parseRadarsListResponse,
    "GET /api/radars",
  );
}

export async function createRadar(
  body: RadarCreateInput,
  signal?: AbortSignal,
): Promise<RadarDetailDTO> {
  const payload: RadarCreateRequest = {
    name: body.name,
    description: body.description ?? "",
    source_ids: body.source_ids ?? [],
  };
  return requestJson(
    "/api/radars",
    buildJsonMutationInit("POST", JSON.stringify(payload), signal),
    parseRadarDetail,
    "POST /api/radars",
  );
}

export async function fetchRadarDetail(
  radarId: string,
  signal?: AbortSignal,
): Promise<RadarDetailDTO> {
  const encodedId = encodeRadarId(radarId);
  return requestJson(
    `/api/radars/${encodedId}`,
    buildGetInit(signal),
    parseRadarDetail,
    "GET /api/radars/{radar_id}",
  );
}

export async function updateRadar(
  radarId: string,
  body: RadarUpdateRequest,
  signal?: AbortSignal,
): Promise<RadarDetailDTO> {
  const encodedId = encodeRadarId(radarId);
  return requestJson(
    `/api/radars/${encodedId}`,
    buildJsonMutationInit("PATCH", JSON.stringify(body), signal),
    parseRadarDetail,
    "PATCH /api/radars/{radar_id}",
  );
}

export async function deleteRadar(
  radarId: string,
  signal?: AbortSignal,
): Promise<void> {
  const encodedId = encodeRadarId(radarId);
  const response = await fetch(
    `/api/radars/${encodedId}`,
    buildJsonMutationInit("DELETE", "{}", signal),
  );
  if (!response.ok) {
    const detail = await extractErrorDetail(response);
    throw new ApiError(response.status, detail);
  }
}

export async function triggerRadarRun(
  radarId: string,
  signal?: AbortSignal,
): Promise<RadarBatchStartResponse> {
  const encodedId = encodeRadarId(radarId);
  return requestJson(
    `/api/radars/${encodedId}/run`,
    buildJsonMutationInit("POST", "{}", signal),
    parseRadarBatchStartResponse,
    "POST /api/radars/{radar_id}/run",
  );
}

export async function updateSourceSchedule(
  sourceId: string,
  body: SourceScheduleUpdateRequest,
  signal?: AbortSignal,
): Promise<SourceDetailDTO> {
  const encodedId = encodeSourceId(sourceId);
  return requestJson(
    `/api/sources/${encodedId}/schedule`,
    buildJsonMutationInit("PATCH", JSON.stringify(body), signal),
    parseSourceDetail,
    "PATCH /api/sources/{source_id}/schedule",
  );
}

export async function fetchBriefs(
  params?: FetchBriefsOptions,
  signal?: AbortSignal,
): Promise<BriefsListResponse> {
  const query = new URLSearchParams();
  if (params?.radarId !== undefined && params.radarId !== null) {
    query.set("radar_id", requireNonBlankQueryParam(params.radarId, "radarId"));
  }
  if (params?.sourceId !== undefined && params.sourceId !== null) {
    query.set(
      "source_id",
      requireNonBlankQueryParam(params.sourceId, "sourceId"),
    );
  }
  if (params?.limit !== undefined) {
    query.set("limit", formatPositiveLimit(params.limit));
  }
  if (
    params?.cursor !== undefined &&
    params.cursor !== null &&
    params.cursor.length > 0
  ) {
    query.set("cursor", params.cursor);
  }

  const qs = query.toString();
  const url = qs.length > 0 ? `/api/briefs?${qs}` : "/api/briefs";
  return requestJson(
    url,
    buildGetInit(signal ?? params?.signal),
    parseBriefsListResponse,
    "GET /api/briefs",
  );
}

export async function fetchAlerts(
  params?: FetchAlertsOptions,
  signal?: AbortSignal,
): Promise<AlertsListResponse> {
  const query = new URLSearchParams();
  if (params?.radarId !== undefined && params.radarId !== null) {
    query.set("radar_id", requireNonBlankQueryParam(params.radarId, "radarId"));
  }
  if (params?.unreadOnly === true) {
    query.set("unread_only", "true");
  }
  if (params?.limit !== undefined) {
    query.set("limit", formatPositiveLimit(params.limit));
  }
  if (
    params?.cursor !== undefined &&
    params.cursor !== null &&
    params.cursor.length > 0
  ) {
    query.set("cursor", params.cursor);
  }

  const qs = query.toString();
  const url = qs.length > 0 ? `/api/alerts?${qs}` : "/api/alerts";
  return requestJson(
    url,
    buildGetInit(signal ?? params?.signal),
    parseAlertsListResponse,
    "GET /api/alerts",
  );
}

export async function markAlertRead(
  alertId: string,
  signal?: AbortSignal,
): Promise<AlertDTO> {
  const encodedId = encodeAlertId(alertId);
  return requestJson(
    `/api/alerts/${encodedId}/read`,
    buildJsonMutationInit("POST", "{}", signal),
    parseAlert,
    "POST /api/alerts/{alert_id}/read",
  );
}

export async function markAllAlertsRead(
  radarId?: string | null,
  signal?: AbortSignal,
): Promise<AlertsReadAllResponse> {
  let url = "/api/alerts/read-all";
  if (radarId !== undefined && radarId !== null) {
    url = `/api/alerts/read-all?radar_id=${encodeRadarId(radarId)}`;
  }
  return requestJson(
    url,
    buildJsonMutationInit("POST", "{}", signal),
    parseAlertsReadAllResponse,
    "POST /api/alerts/read-all",
  );
}

export async function fetchFeedback(
  params?: FetchFeedbackOptions,
  signal?: AbortSignal,
): Promise<FeedbackListResponse> {
  const query = new URLSearchParams();
  if (params?.sourceId !== undefined && params.sourceId !== null) {
    query.set(
      "source_id",
      requireNonBlankQueryParam(params.sourceId, "sourceId"),
    );
  }
  if (params?.radarId !== undefined && params.radarId !== null) {
    query.set("radar_id", requireNonBlankQueryParam(params.radarId, "radarId"));
  }
  if (params?.recordKey !== undefined && params.recordKey !== null) {
    query.set(
      "record_key",
      requireNonBlankQueryParam(params.recordKey, "recordKey"),
    );
  }
  if (params?.limit !== undefined) {
    query.set("limit", formatPositiveLimit(params.limit));
  }

  const qs = query.toString();
  const url = qs.length > 0 ? `/api/feedback?${qs}` : "/api/feedback";
  return requestJson(
    url,
    buildGetInit(signal ?? params?.signal),
    parseFeedbackListResponse,
    "GET /api/feedback",
  );
}

export async function submitFeedback(
  body: FeedbackCreateRequest,
  signal?: AbortSignal,
): Promise<FeedbackDTO> {
  return requestJson(
    "/api/feedback",
    buildJsonMutationInit("POST", JSON.stringify(body), signal),
    parseFeedback,
    "POST /api/feedback",
  );
}

export async function deleteFeedback(
  feedbackId: string,
  signal?: AbortSignal,
): Promise<void> {
  const encodedId = encodeFeedbackId(feedbackId);
  const response = await fetch(
    `/api/feedback/${encodedId}`,
    buildJsonMutationInit("DELETE", "{}", signal),
  );
  if (!response.ok) {
    const detail = await extractErrorDetail(response);
    throw new ApiError(response.status, detail);
  }
}
