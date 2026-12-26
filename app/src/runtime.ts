const RUNTIME_STATES = [
  "loading",
  "playing",
  "paused",
  "holding",
  "idle",
  "setup_required",
  "stopped",
] as const;

export type RuntimeState = (typeof RUNTIME_STATES)[number];
export type PlaybackRuntimeState = "holding" | "idle" | "paused" | "playing";

export const ENGINE_STATUS_VERSION = 23 as const;
export const AGENT_MESSAGE_TEXT_MAX = 4_000;

const SPEECHICLE_ID = /^sp_[0-9a-f]{32}$/;
const MUTATION_REQUEST_ID = /^[0-9a-f]{24}$/;
const VOICE_ID = /^(?:(?:chotu_)?[ab][fm]_[a-z0-9_]+|piper_alba|phonon_default|win_default)$/;
const SOURCE_LABEL_MAX = 80;
const INBOX_PATH_MAX = 4_096;

export function isSpeechicleId(value: unknown): value is string {
  return typeof value === "string" && SPEECHICLE_ID.test(value);
}

// Kokoro, Alba, Chotu, and Phonon come from the SHA-pinned bundles staged by prepare_resources;
// Windows uses the voice built into the operating system
export const VOICE_OPTIONS = [
  ["af_alloy", "Alloy", "US female"],
  ["af_aoede", "Aoede", "US female"],
  ["af_bella", "Bella", "US female"],
  ["af_heart", "Heart", "US female"],
  ["af_jessica", "Jessica", "US female"],
  ["af_kore", "Kore", "US female"],
  ["af_nicole", "Nicole", "US female"],
  ["af_nova", "Nova", "US female"],
  ["af_river", "River", "US female"],
  ["af_sarah", "Sarah", "US female"],
  ["af_sky", "Sky", "US female"],
  ["am_adam", "Adam", "US male"],
  ["am_echo", "Echo", "US male"],
  ["am_eric", "Eric", "US male"],
  ["am_fenrir", "Fenrir", "US male"],
  ["am_liam", "Liam", "US male"],
  ["am_michael", "Michael", "US male"],
  ["am_onyx", "Onyx", "US male"],
  ["am_puck", "Puck", "US male"],
  ["am_santa", "Santa", "US male"],
  ["bf_alice", "Alice", "UK female"],
  ["bf_emma", "Emma", "UK female"],
  ["bf_isabella", "Isabella", "UK female"],
  ["bf_lily", "Lily", "UK female"],
  ["bm_daniel", "Daniel", "UK male"],
  ["bm_fable", "Fable", "UK male"],
  ["bm_george", "George", "UK male"],
  ["bm_lewis", "Lewis", "UK male"],
  ["chotu_af_bella", "Chotu Bella", "US female"],
  ["chotu_af_heart", "Chotu Heart", "US female"],
  ["chotu_af_nicole", "Chotu Nicole", "US female"],
  ["chotu_am_adam", "Chotu Adam", "US male"],
  ["chotu_am_fenrir", "Chotu Fenrir", "US male"],
  ["chotu_am_michael", "Chotu Michael", "US male"],
  ["chotu_bf_emma", "Chotu Emma", "UK female"],
  ["chotu_bm_lewis", "Chotu Lewis", "UK male"],
  ["piper_alba", "Alba", "Piper - Scottish female"],
  ["phonon_default", "Phonon", "Phonon - female"],
  ["win_default", "Windows", "Windows built-in voice"],
] as const;

export const ARCHIVED_VOICE_IDS: ReadonlySet<string> = new Set([
  "af_nicole",
  "am_adam",
  "am_eric",
  "am_fenrir",
  "am_puck",
  "chotu_af_nicole",
  "chotu_am_adam",
  "chotu_am_fenrir",
]);

export function selectableVoiceOptions(
  allowExtraVoices: boolean,
  selectedVoice?: string,
) {
  return VOICE_OPTIONS.filter(([id]) =>
    allowExtraVoices || !ARCHIVED_VOICE_IDS.has(id) || id === selectedVoice
  );
}

export function defaultComposerVoice(saved: string | null, allowExtraVoices: boolean): string {
  return selectableVoiceOptions(allowExtraVoices).find(([id]) => id === saved)?.[0] ?? "af_heart";
}

export const PLAYBACK_COLLAPSED_STORAGE_KEY = "super-speech-playback-collapsed";

export type PlaybackSecondaryAction = "expand" | "compose" | null;

export function parsePlaybackCollapsed(saved: string | null): boolean {
  return saved === "true";
}

export function playbackSecondaryAction(
  canExpand: boolean,
  canCompose: boolean,
): PlaybackSecondaryAction {
  if (canExpand) {
    return "expand";
  }
  if (canCompose) {
    return "compose";
  }
  return null;
}

export function playbackCollapsedMeta(
  item: Pick<SpeechicleItem, "voice" | "source"> | null,
  formatVoice: (voice: string) => string,
): string {
  if (!item) {
    return "";
  }
  const voice = formatVoice(item.voice);
  return item.source ? `${voice} · ${item.source}` : voice;
}

export function replyTargets(items: SpeechicleItem[]): SpeechicleItem[] {
  const seen = new Set<string>();
  return items.filter((item) => {
    if (!item.inbox) {
      return false;
    }
    // Windows paths are case-insensitive; POSIX paths are not
    const key = /^(?:[a-z]:|\\\\)/i.test(item.inbox)
      ? item.inbox.replaceAll("\\", "/").toLowerCase() : item.inbox;
    if (seen.has(key)) {
      return false;
    }
    seen.add(key);
    return true;
  });
}

export interface SpeechicleItem {
  id: string;
  text: string;
  voice: string;
  source?: string;
  inbox?: string;
}

export interface CurrentItem extends SpeechicleItem {
  piece: number;
  piece_count: number;
  piece_start: number | null;
  piece_end: number | null;
  elapsed_seconds: number;
}

export function currentPieceSegments(item: CurrentItem) {
  if (item.piece_start === null || item.piece_end === null) {
    return null;
  }
  const characters = Array.from(item.text);
  return {
    before: characters.slice(0, item.piece_start).join(""),
    current: characters.slice(item.piece_start, item.piece_end).join(""),
    after: characters.slice(item.piece_end).join(""),
  };
}

export interface EngineStatus {
  version: typeof ENGINE_STATUS_VERSION;
  timeline_revision: number;
  state: RuntimeState;
  updated_at: number;
  engine_pid: number | null;
  current: CurrentItem | null;
  queue_count: number;
  queue: SpeechicleItem[];
  history_count: number;
  history: SpeechicleItem[];
  /** Present while Current waits for other apps to go quiet */
  waiting_for_quiet?: true;
}

export interface EngineProcessStatus {
  updated_at: number;
  engine_pid: number | null;
}

export interface OwnedEngineHealth {
  startedAtMs: number;
  ready: boolean;
  statusUpdatedAtSeconds: number | null;
}

export function ownedEngineRestartReason(
  health: OwnedEngineHealth,
  nowMs: number,
  startupTimeoutMs: number,
  unresponsiveTimeoutMs: number,
): "did not finish starting" | "became unresponsive" | null {
  if (!health.ready) {
    return nowMs - health.startedAtMs >= startupTimeoutMs
      ? "did not finish starting"
      : null;
  }
  const statusFresh = health.statusUpdatedAtSeconds !== null &&
    nowMs - health.statusUpdatedAtSeconds * 1_000 < unresponsiveTimeoutMs;
  return statusFresh ? null : "became unresponsive";
}

export function engineProcessIsLive(
  status: EngineProcessStatus | null,
  heartbeatFresh: boolean,
  processIsLive: (processId: number) => boolean,
  nowSeconds = Date.now() / 1000,
): boolean {
  return Boolean(
    status?.engine_pid &&
    processIsLive(status.engine_pid) &&
    (heartbeatFresh || nowSeconds - status.updated_at < 300),
  );
}

export interface RuntimeStatus extends EngineStatus {
  engine_running: boolean;
  installed: boolean;
}

/**
 * Combine the engine's own status with what the app knows about its process.
 *
 * Every engine field passes through, so a field added to the engine status
 * reaches the window without being listed here.
 */
export function runtimeStatusFromEngine(
  engine: EngineStatus | null,
  process: Pick<
    RuntimeStatus,
    "state" | "updated_at" | "engine_pid" | "engine_running" | "installed"
  >,
): RuntimeStatus {
  return {
    version: ENGINE_STATUS_VERSION,
    timeline_revision: 0,
    current: null,
    queue_count: 0,
    queue: [],
    history_count: 0,
    history: [],
    ...engine,
    ...process,
  };
}

export function compatibleEngineIsRunning(
  status: EngineStatus | null,
  storedProcessRunning: boolean,
): boolean {
  return Boolean(status && storedProcessRunning);
}

export function runtimeStateForSnapshot(
  installed: boolean,
  engineRunning: boolean,
  engineState: RuntimeState | undefined,
): RuntimeState {
  if (!installed || engineState === "setup_required") {
    return "setup_required";
  }
  // Loading also covers the short gap before the supervisor has a replacement PID
  if (engineState === "loading") {
    return "loading";
  }
  if (!engineRunning) {
    return "stopped";
  }
  return engineState ?? "loading";
}

export type TimelineItemKind = "current" | "waiting" | "history";

export interface TimelineItem extends SpeechicleItem {
  kind: TimelineItemKind;
  position: number | null;
}

export type PlaybackPresentation =
  | { state: "playing" | "paused"; item: SpeechicleItem }
  | { state: "loading"; item: SpeechicleItem | null }
  | { state: "holding" | "idle" | "setup_required" | "stopped"; item: null };

export type PendingPlayback = {
  item: SpeechicleItem;
  state: "playing" | "paused";
};

export function playbackStateForBoundary(
  hasCurrent: boolean,
  paused: boolean,
): PlaybackRuntimeState {
  if (hasCurrent) {
    return paused ? "paused" : "playing";
  }
  return paused ? "holding" : "idle";
}

/** Current holds silently until other apps have been quiet for a moment */
export function isWaitingForQuiet(status: EngineStatus): boolean {
  return status.state === "playing" && status.waiting_for_quiet === true;
}

/** Why Current is silent although the user has not paused it, if it is */
export function silentCurrentLabel(status: EngineStatus): string | null {
  if (isWaitingForQuiet(status)) {
    return "Waiting for quiet";
  }
  return status.state === "playing" && status.current?.piece === 0 ? "Preparing" : null;
}

export function timelineRowActions(kind: TimelineItemKind, status: EngineStatus) {
  const held = kind === "current" && isWaitingForQuiet(status);
  return {
    play: kind !== "current" || status.state === "stopped" || held,
    restart: held,
    archive: kind === "waiting" || held,
  };
}

export function playbackPresentation(
  status: EngineStatus,
  pendingPlayback: PendingPlayback | null,
): PlaybackPresentation {
  if (status.state === "setup_required") {
    return { state: "setup_required", item: null };
  }
  if (pendingPlayback) {
    return pendingPlayback;
  }
  if (status.state === "stopped") {
    return { state: "stopped", item: null };
  }

  if (!status.current) {
    if (status.state === "loading" || status.state === "holding") {
      return { state: status.state, item: null };
    }
    return { state: "idle", item: null };
  }
  if (status.state === "paused" || status.state === "loading") {
    return { state: status.state, item: status.current };
  }
  return { state: "playing", item: status.current };
}

function isSpeechicleItem(value: unknown): value is SpeechicleItem {
  if (!value || typeof value !== "object") {
    return false;
  }
  const item = value as Partial<SpeechicleItem> & Record<string, unknown>;
  return (
    isSpeechicleId(item.id) &&
    !("filename" in item) &&
    typeof item.text === "string" &&
    typeof item.voice === "string" &&
    (item.source === undefined || isSourceLabel(item.source)) &&
    (item.inbox === undefined || isInboxPath(item.inbox))
  );
}

function isCurrentItem(value: unknown): value is CurrentItem {
  if (!isSpeechicleItem(value)) {
    return false;
  }
  const item = value as CurrentItem;
  if (
    !Number.isInteger(item.piece) ||
    !Number.isInteger(item.piece_count) ||
    item.piece_count < 1 ||
    item.piece < 0 ||
    item.piece > item.piece_count ||
    typeof item.elapsed_seconds !== "number"
  ) {
    return false;
  }
  if (item.piece === 0) {
    return item.piece_start === null && item.piece_end === null;
  }
  const start = item.piece_start;
  const end = item.piece_end;
  const length = Array.from(item.text).length;
  return start !== null &&
    end !== null &&
    Number.isInteger(start) &&
    Number.isInteger(end) &&
    start >= 0 &&
    end > start &&
    end <= length;
}

function playbackBoundaryMatchesState(value: Record<string, unknown>): boolean {
  const hasCurrent = value.current !== null;
  if (value.state === "playing" || value.state === "paused") {
    return hasCurrent;
  }
  if (value.state === "idle" || value.state === "holding") {
    return !hasCurrent;
  }
  return true;
}

function hasStatusCore(value: Record<string, unknown>): boolean {
  const queue = Array.isArray(value.queue) && value.queue.every(isSpeechicleItem)
    ? value.queue
    : null;
  const current = value.current === null || isCurrentItem(value.current)
    ? value.current
    : undefined;
  return (
    typeof value.state === "string" &&
    RUNTIME_STATES.includes(value.state as RuntimeState) &&
    typeof value.updated_at === "number" &&
    Number.isInteger(value.timeline_revision) &&
    (value.timeline_revision as number) >= 0 &&
    (value.engine_pid === null || typeof value.engine_pid === "number") &&
    current !== undefined &&
    Number.isInteger(value.queue_count) &&
    queue !== null &&
    (current !== null || queue.length === 0) &&
    (current === null || !queue.some(({ id }) => id === current.id)) &&
    new Set(queue.map(({ id }) => id)).size === queue.length &&
    value.queue_count === queue.length &&
    playbackBoundaryMatchesState(value) &&
    (value.waiting_for_quiet === undefined ||
      (value.waiting_for_quiet === true && current !== null))
  );
}

function isEngineStatusCurrent(
  value: Record<string, unknown>,
): value is Record<string, unknown> & EngineStatus {
  if (!(
    value.version === ENGINE_STATUS_VERSION &&
    hasStatusCore(value) &&
    Array.isArray(value.history) &&
    value.history.every(isSpeechicleItem) &&
    new Set(value.history.map(({ id }) => id)).size === value.history.length &&
    Number.isInteger(value.history_count) &&
    (value.history_count as number) >= value.history.length
  )) {
    return false;
  }
  const current = value.current as CurrentItem | null;
  const queue = value.queue as SpeechicleItem[];
  const activeIds = new Set([
    ...(current ? [current.id] : []),
    ...queue.map(({ id }) => id),
  ]);
  return (value.history as SpeechicleItem[]).every(({ id }) => !activeIds.has(id));
}

export function parseEngineStatus(value: unknown): EngineStatus | null {
  if (!value || typeof value !== "object") {
    return null;
  }
  const status = value as Record<string, unknown>;
  if (isEngineStatusCurrent(status)) {
    return status;
  }
  return null;
}

export function statusAfterTransientRead(
  value: unknown,
  previous: EngineStatus | null,
): EngineStatus | null {
  return parseEngineStatus(value) ?? (value === null ? previous : null);
}

export function parseEngineProcessStatus(value: unknown): EngineProcessStatus | null {
  if (!value || typeof value !== "object") {
    return null;
  }
  const status = value as Record<string, unknown>;
  if (
    typeof status.updated_at !== "number" ||
    (status.engine_pid !== null && typeof status.engine_pid !== "number")
  ) {
    return null;
  }
  return { updated_at: status.updated_at, engine_pid: status.engine_pid };
}

function timelineItem(
  item: SpeechicleItem,
  kind: TimelineItemKind,
  position: number | null,
): TimelineItem {
  return {
    id: item.id,
    text: item.text,
    voice: item.voice,
    ...(item.source === undefined ? {} : { source: item.source }),
    ...(item.inbox === undefined ? {} : { inbox: item.inbox }),
    kind,
    position,
  };
}

export function timelineItems(
  status: Pick<EngineStatus, "current" | "queue" | "history">,
): TimelineItem[] {
  return [
    ...status.queue.map((item, index) =>
      timelineItem(item, "waiting", index + 1)
    ).reverse(),
    ...(status.current ? [timelineItem(status.current, "current", null)] : []),
    ...status.history.map((item) => timelineItem(item, "history", null)),
  ];
}

export function clearedTimeline(status: RuntimeStatus): RuntimeStatus {
  const archived = [
    ...status.queue.slice().reverse(),
    ...(status.current ? [status.current] : []),
  ];
  const history = [...archived, ...status.history];
  const hasHiddenHistory = status.history_count > status.history.length;
  return {
    ...status,
    state: "idle",
    current: null,
    queue_count: 0,
    queue: [],
    history_count: status.history_count + archived.length,
    history: hasHiddenHistory ? history.slice(0, status.history.length) : history,
  };
}

export function moveSpeechicleItemBefore<T extends { id: string }>(
  items: readonly T[],
  id: string,
  beforeId: string | null,
): T[] {
  const source = items.find((item) => item.id === id);
  if (!source || beforeId === id) {
    return [...items];
  }
  const reordered = items.filter((item) => item.id !== id);
  const destination = beforeId === null
    ? reordered.length
    : reordered.findIndex((item) => item.id === beforeId);
  if (destination < 0) {
    return [...items];
  }
  reordered.splice(destination, 0, source);
  return reordered;
}

export interface VersionInfo {
  app: string;
  engine: string;
}

export type TimelineMutation =
  | { type: "enqueue"; text: string; voice: string; source?: string }
  // `restart` plays Current again from its beginning; without it, selecting Current keeps its place
  | { type: "play"; id: string; voice?: string; restart?: true }
  | {
    type: "move";
    section: "waiting" | "history";
    id: string;
    beforeId: string | null;
  }
  | { type: "archive"; id: string }
  | { type: "delete"; id: string }
  | { type: "clear" };

export type TimelineMutationResult<TSnapshot extends EngineStatus = EngineStatus> =
  | {
    outcome: "committed";
    requestId: string;
    resultId?: string;
    snapshot: TSnapshot;
  }
  | {
    outcome: "rejected" | "unconfirmed";
    requestId: string;
    error: string;
    snapshot: TSnapshot;
  };

function isVoiceId(value: unknown): value is string {
  return typeof value === "string" && VOICE_ID.test(value);
}

function isSourceLabel(value: unknown): value is string {
  if (typeof value !== "string") {
    return false;
  }
  const length = [...value].length;
  return length > 0 &&
    length <= SOURCE_LABEL_MAX &&
    value.trim() === value &&
    ![...value].some((character) => {
      const code = character.codePointAt(0) ?? 0;
      return code < 32 || code === 127;
    });
}

function isInboxPath(value: unknown): value is string {
  if (typeof value !== "string") {
    return false;
  }
  const absolute = value.startsWith("/") ||
    /^[a-z]:[\\/]/i.test(value) ||
    /^\\\\[^\\/]+[\\/][^\\/]+/.test(value);
  return absolute &&
    value.length <= INBOX_PATH_MAX &&
    value.trim() === value &&
    ![...value].some((character) => {
      const code = character.codePointAt(0) ?? 0;
      return code < 32 || code === 127;
    });
}

function isMutationRequestId(value: unknown): value is string {
  return typeof value === "string" && MUTATION_REQUEST_ID.test(value);
}

function hasOnlyFields(
  value: Record<string, unknown>,
  allowed: readonly string[],
): boolean {
  return Object.keys(value).every((field) => allowed.includes(field));
}

export function parseTimelineMutation(value: unknown): TimelineMutation | null {
  if (!value || typeof value !== "object") {
    return null;
  }
  const mutation = value as Record<string, unknown>;
  if (mutation.type === "clear") {
    return hasOnlyFields(mutation, ["type"]) ? { type: "clear" } : null;
  }
  if (mutation.type === "enqueue") {
    const text = typeof mutation.text === "string" ? mutation.text.trim() : null;
    const source = typeof mutation.source === "string"
      ? mutation.source.trim()
      : mutation.source;
    if (
      !hasOnlyFields(mutation, ["type", "text", "voice", "source"]) ||
      !text ||
      !isVoiceId(mutation.voice) ||
      (source !== undefined && !isSourceLabel(source))
    ) {
      return null;
    }
    return {
      type: "enqueue",
      text,
      voice: mutation.voice,
      ...(source === undefined ? {} : { source }),
    };
  }
  if (!isSpeechicleId(mutation.id)) {
    return null;
  }
  if (mutation.type === "play") {
    if (
      !hasOnlyFields(mutation, ["type", "id", "voice", "restart"]) ||
      (mutation.voice !== undefined && !isVoiceId(mutation.voice)) ||
      (mutation.restart !== undefined && mutation.restart !== true)
    ) {
      return null;
    }
    return {
      type: "play",
      id: mutation.id,
      ...(mutation.voice === undefined ? {} : { voice: mutation.voice }),
      ...(mutation.restart === undefined ? {} : { restart: true }),
    };
  }
  if (mutation.type === "move") {
    if (
      !hasOnlyFields(mutation, ["type", "section", "id", "beforeId"]) ||
      (mutation.section !== "waiting" && mutation.section !== "history") ||
      (mutation.beforeId !== null && !isSpeechicleId(mutation.beforeId))
    ) {
      return null;
    }
    return {
      type: "move",
      section: mutation.section,
      id: mutation.id,
      beforeId: mutation.beforeId,
    };
  }
  if (mutation.type === "archive" || mutation.type === "delete") {
    return hasOnlyFields(mutation, ["type", "id"])
      ? { type: mutation.type, id: mutation.id }
      : null;
  }
  return null;
}

const TIMELINE_MUTATION_RESULT_FIELDS = [
  "outcome",
  "request_id",
  "result_id",
  "error",
  "snapshot",
] as const;

export function parseTimelineMutationResult(
  value: unknown,
): TimelineMutationResult | null {
  if (!value || typeof value !== "object") {
    return null;
  }
  const result = value as Record<string, unknown>;
  const snapshot = parseEngineStatus(result.snapshot);
  if (!snapshot || !isMutationRequestId(result.request_id)) {
    return null;
  }
  if (result.outcome === "committed") {
    if (
      !hasOnlyFields(result, TIMELINE_MUTATION_RESULT_FIELDS) ||
      (result.error !== undefined && result.error !== null) ||
      result.result_id !== undefined &&
      result.result_id !== null &&
      !isSpeechicleId(result.result_id)
    ) {
      return null;
    }
    return {
      outcome: "committed",
      requestId: result.request_id,
      ...(typeof result.result_id === "string" ? { resultId: result.result_id } : {}),
      snapshot,
    };
  }
  if (
    (result.outcome === "rejected" || result.outcome === "unconfirmed") &&
    hasOnlyFields(result, TIMELINE_MUTATION_RESULT_FIELDS) &&
    (result.result_id === undefined || result.result_id === null) &&
    typeof result.error === "string" &&
    result.error.length > 0
  ) {
    return {
      outcome: result.outcome,
      requestId: result.request_id,
      error: result.error,
      snapshot,
    };
  }
  return null;
}

export function mutationResultMatchesRequest(
  mutation: TimelineMutation,
  result: TimelineMutationResult,
): boolean {
  if (result.outcome !== "committed") {
    return true;
  }
  if (mutation.type === "enqueue") {
    return result.resultId !== undefined;
  }
  return mutation.type !== "play" || result.resultId === mutation.id;
}

export function adoptTimelineSnapshot(
  current: RuntimeStatus,
  candidate: RuntimeStatus,
): RuntimeStatus {
  const newEngineProcess = candidate.engine_running &&
    candidate.engine_pid !== null &&
    candidate.engine_pid !== current.engine_pid;
  if (newEngineProcess && candidate.state === "loading" && current !== INITIAL_STATUS) {
    return {
      ...current,
      state: "loading",
      engine_pid: null,
      engine_running: true,
      installed: candidate.installed,
    };
  }
  // Revisions are comparable only while the same engine process owns the timeline
  const timelineIsOlder = !newEngineProcess && (
    candidate.timeline_revision < current.timeline_revision || (
      candidate.timeline_revision === current.timeline_revision &&
      candidate.updated_at < current.updated_at
    )
  );
  if (!timelineIsOlder) {
    return candidate;
  }
  if (
    candidate.engine_running === current.engine_running &&
    candidate.installed === current.installed
  ) {
    return current;
  }
  return {
    ...current,
    // Keep newer rows on screen while the supervisor replaces their dead engine
    state: runtimeStateForSnapshot(
      candidate.installed,
      candidate.engine_running,
      candidate.state === "loading"
        ? "loading"
        : current.state === "setup_required" || current.state === "stopped"
        ? undefined
        : current.state,
    ),
    engine_pid: candidate.engine_pid,
    engine_running: candidate.engine_running,
    installed: candidate.installed,
  };
}

/** Everything in a status that a window shows, so an unchanged one need not be sent */
export function shownStatusKey(status: RuntimeStatus): string {
  return JSON.stringify([
    status.state,
    status.engine_pid,
    status.engine_running,
    status.installed,
    // Changes with the rows, their order, voices, sources and inboxes
    status.timeline_revision,
    status.queue.length,
    status.history.length,
    status.waiting_for_quiet ?? false,
    status.current && [
      status.current.id,
      status.current.piece,
      status.current.piece_count,
      status.current.text.length,
    ],
  ]);
}

export function runtimeStatusForMutationSnapshot(
  snapshot: EngineStatus,
  runtime: RuntimeStatus,
): RuntimeStatus {
  if (
    !runtime.engine_running ||
    runtime.engine_pid === null ||
    snapshot.engine_pid !== runtime.engine_pid
  ) {
    return runtime;
  }
  return adoptTimelineSnapshot(runtime, {
    ...snapshot,
    state: runtimeStateForSnapshot(
      runtime.installed,
      runtime.engine_running,
      snapshot.state,
    ),
    engine_running: runtime.engine_running,
    installed: runtime.installed,
  });
}

export interface DesktopApi {
  getStatus(): Promise<RuntimeStatus>;
  loadHistory(limit: number): Promise<RuntimeStatus>;
  getVersions(): Promise<VersionInfo>;
  /** Called when what the window shows has changed */
  onStatusChange(listener: (status: RuntimeStatus) => void): void;
  setPaused(paused: boolean): Promise<RuntimeStatus>;
  mutateTimeline(
    mutation: TimelineMutation,
  ): Promise<TimelineMutationResult<RuntimeStatus>>;
  sendInboxMessage(speechicleId: string, text: string): Promise<void>;
  /** Null when this platform cannot mute microphones */
  getMuteMicrophone(): Promise<boolean | null>;
  setMuteMicrophone(enabled: boolean): Promise<void>;
  /** Null when this platform cannot tell when other apps make sound */
  getWaitForQuiet(): Promise<boolean | null>;
  setWaitForQuiet(enabled: boolean): Promise<void>;
  /** Null when this platform cannot tell when other apps make sound */
  getWaitingChime(): Promise<boolean | null>;
  setWaitingChime(enabled: boolean): Promise<void>;
  copyText(text: string): Promise<void>;
  openSetup(): Promise<void>;
  minimize(): Promise<void>;
  toggleMaximize(): Promise<void>;
  onMaximizedChange(listener: (maximized: boolean) => void): void;
  hide(): Promise<void>;
}

export function statusForEngineProcess(
  status: EngineStatus | null,
  processId: number | undefined,
): EngineStatus | null {
  return status?.engine_pid === processId ? status : null;
}

export const IPC_CHANNELS = {
  getStatus: "runtime:get-status",
  loadHistory: "runtime:load-history",
  getVersions: "runtime:get-versions",
  statusChanged: "runtime:status-changed",
  setPaused: "runtime:set-paused",
  mutateTimeline: "runtime:mutate-timeline",
  sendInboxMessage: "runtime:send-inbox-message",
  getMuteMicrophone: "settings:get-mute-microphone",
  setMuteMicrophone: "settings:set-mute-microphone",
  getWaitForQuiet: "settings:get-wait-for-quiet",
  setWaitForQuiet: "settings:set-wait-for-quiet",
  getWaitingChime: "settings:get-waiting-chime",
  setWaitingChime: "settings:set-waiting-chime",
  copyText: "runtime:copy-text",
  openSetup: "app:open-setup",
  minimize: "window:minimize",
  toggleMaximize: "window:toggle-maximize",
  maximizedChanged: "window:maximized-changed",
  hide: "window:hide",
} as const;

export const INITIAL_STATUS: RuntimeStatus = {
  version: ENGINE_STATUS_VERSION,
  timeline_revision: 0,
  state: "loading",
  updated_at: 0,
  engine_pid: null,
  engine_running: false,
  installed: true,
  current: null,
  queue_count: 0,
  queue: [],
  history_count: 0,
  history: [],
};
