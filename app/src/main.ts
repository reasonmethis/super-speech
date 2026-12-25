import {
  AGENT_MESSAGE_TEXT_MAX,
  ARCHIVED_VOICE_IDS,
  ENGINE_STATUS_VERSION,
  INITIAL_STATUS,
  PLAYBACK_COLLAPSED_STORAGE_KEY,
  VOICE_OPTIONS,
  adoptTimelineSnapshot,
  clearedTimeline,
  currentPieceSegments,
  defaultComposerVoice,
  isWaitingForQuiet,
  moveSpeechicleItemBefore,
  parsePlaybackCollapsed,
  playbackCollapsedMeta,
  playbackPresentation,
  playbackSecondaryAction,
  playbackStateForBoundary,
  selectableVoiceOptions,
  replyTargets,
  timelineItems,
  timelineRowActions,
  type PendingPlayback,
  type PlaybackPresentation,
  type PlaybackSecondaryAction,
  type RuntimeStatus,
  type TimelineItem,
  type TimelineMutation,
} from "./runtime";
import {
  isHistoryDropArea,
  pointerMovedBeyondThreshold,
  sectionDropBeforeId,
  startTimelineDrag,
  transitionTimelineDrag,
  type TimelineDragState,
} from "./timeline-drag-model";

const demoStatus: RuntimeStatus = {
  version: ENGINE_STATUS_VERSION,
  timeline_revision: 1,
  state: "playing",
  updated_at: Date.now() / 1000,
  engine_pid: 4821,
  engine_running: true,
  installed: true,
  current: {
    id: "sp_00000000000000000000000000000014",
    text: "The first desktop version is taking shape. You can pause it without losing your place.",
    voice: "af_heart",
    source: "Codex demo",
    piece: 1,
    piece_count: 2,
    piece_start: 0,
    piece_end: 42,
    elapsed_seconds: 4.2,
  },
  queue_count: 2,
  queue: [
    {
      id: "sp_00000000000000000000000000000015",
      text: "Click this speech item to expand it, or double-click to play it from the beginning.",
      voice: "bm_fable",
      source: "Claude demo",
    },
    {
      id: "sp_00000000000000000000000000000016",
      text: "Every voice and source app will be easy to spot at a glance.",
      voice: "af_bella",
    },
  ],
  history_count: 2,
  history: [
    {
      id: "sp_00000000000000000000000000000013",
      text: "Earlier speech stays available here whenever you want to hear it again.",
      voice: "bm_george",
    },
    {
      id: "sp_00000000000000000000000000000012",
      text: "The app keeps waiting speech intact when you choose something else.",
      voice: "af_aoede",
    },
  ],
};

const playbackButton = requiredElement<HTMLButtonElement>("playback-button");
const playbackIcon = requiredElement<HTMLSpanElement>("playback-icon");
const playbackToggle = requiredElement<HTMLButtonElement>("playback-toggle");
const playbackSecondaryActionButton = requiredElement<HTMLButtonElement>("playback-secondary-action");
const statusDot = requiredElement<HTMLSpanElement>("status-dot");
const statusLabel = requiredElement<HTMLSpanElement>("status-label");
const statusLive = requiredElement<HTMLSpanElement>("status-live");
const collapsedMeta = requiredElement<HTMLSpanElement>("collapsed-meta");
const collapsedPreview = requiredElement<HTMLSpanElement>("collapsed-preview");
const playbackCard = requiredElement<HTMLElement>("playback-card");
const playbackCopy = requiredElement<HTMLDivElement>("playback-copy");
const playbackTitle = requiredElement<HTMLHeadingElement>("playback-title");
const currentText = requiredElement<HTMLParagraphElement>("current-text");
const speechComposer = requiredElement<HTMLFormElement>("speech-composer");
const composerText = requiredElement<HTMLTextAreaElement>("composer-text");
const composerVoice = requiredElement<HTMLButtonElement>("composer-voice");
const composerSubmit = requiredElement<HTMLButtonElement>("composer-submit");
const composerInbox = requiredElement<HTMLButtonElement>("composer-inbox");
const composerStatus = requiredElement<HTMLDivElement>("composer-status");
const defaultVoiceButton = requiredElement<HTMLButtonElement>("default-voice");
const settingsPanel = requiredElement<HTMLDivElement>("settings-panel");
const voicePill = requiredElement<HTMLSpanElement>("voice-pill");
const voiceLabel = requiredElement<HTMLSpanElement>("voice-label");
const sourcePill = requiredElement<HTMLSpanElement>("source-pill");
const sourceLabel = requiredElement<HTMLSpanElement>("source-label");
const metadataRow = requiredElement<HTMLDivElement>("metadata-row");
const clearQueueButton = requiredElement<HTMLButtonElement>("clear-queue-button");
const speechicleList = requiredElement<HTMLDivElement>("speechicle-list");
const queueActionMenu = requiredElement<HTMLDivElement>("queue-action-menu");
const voiceMenu = requiredElement<HTMLDivElement>("voice-menu");
const inboxReplyDialog = requiredElement<HTMLDialogElement>("inbox-reply-dialog");
const inboxReplyForm = requiredElement<HTMLFormElement>("inbox-reply-form");
const inboxReplyTitle = requiredElement<HTMLHeadingElement>("inbox-reply-title");
const inboxReplyText = requiredElement<HTMLTextAreaElement>("inbox-reply-text");
const inboxReplyStatus = requiredElement<HTMLDivElement>("inbox-reply-status");
const inboxReplySubmit = requiredElement<HTMLButtonElement>("inbox-reply-submit");
const inboxReplyCancel = requiredElement<HTMLButtonElement>("inbox-reply-cancel");
const inboxReplyClose = requiredElement<HTMLButtonElement>("inbox-reply-close");
inboxReplyText.maxLength = AGENT_MESSAGE_TEXT_MAX;
const commandStatus = requiredElement<HTMLDivElement>("command-status");
commandStatus.removeAttribute("role");
commandStatus.removeAttribute("aria-live");
const versionLabel = requiredElement<HTMLSpanElement>("version-label");
const ambientRings = [...document.querySelectorAll<HTMLElement>(".ring")];
const playbackBackground = [
  ...document.querySelectorAll<HTMLElement>(".timeline-section, footer"),
];
const desktopApi = window.superSpeech;
const themeButtons = [...document.querySelectorAll<HTMLButtonElement>("[data-theme-choice]")];
const extraVoicesToggle = requiredElement<HTMLInputElement>("extra-voices-toggle");
const microphoneSettings = requiredElement<HTMLElement>("microphone-settings");
const muteMicrophoneToggle = requiredElement<HTMLInputElement>("mute-microphone-toggle");
const otherAppsSettings = requiredElement<HTMLElement>("other-apps-settings");
const waitForQuietToggle = requiredElement<HTMLInputElement>("wait-for-quiet-toggle");
const waitingChimeToggle = requiredElement<HTMLInputElement>("waiting-chime-toggle");

type Theme = "dark" | "light";

function applyTheme(theme: Theme): void {
  document.body.dataset.theme = theme;
  document.querySelector<HTMLMetaElement>('meta[name="theme-color"]')?.setAttribute(
    "content",
    theme === "light" ? "#f5f6f9" : "#0b0d14",
  );
  for (const button of themeButtons) {
    button.setAttribute("aria-pressed", String(button.dataset.themeChoice === theme));
  }
}

const savedTheme = localStorage.getItem("super-speech-theme");
applyTheme(savedTheme === "light" ? "light" : "dark");
for (const button of themeButtons) {
  button.addEventListener("click", () => {
    const theme = button.dataset.themeChoice === "light" ? "light" : "dark";
    localStorage.setItem("super-speech-theme", theme);
    applyTheme(theme);
  });
}

type PlayMutation = Extract<TimelineMutation, { type: "play" }>;
type EnqueueMutation = Extract<TimelineMutation, { type: "enqueue" }>;
type RowMutation = Extract<
  TimelineMutation,
  { type: "move" | "archive" | "delete" }
>;
type ClearMutation = Extract<TimelineMutation, { type: "clear" }>;

type PendingTimelineMutation =
  | {
    kind: "play";
    mutation: PlayMutation;
    item: TimelineItem;
    playbackState: "playing" | "paused";
  }
  | { kind: "enqueue"; mutation: EnqueueMutation }
  | { kind: "row"; mutation: RowMutation; item: TimelineItem }
  | { kind: "clear"; mutation: ClearMutation };

interface TimelineMutationFailure {
  id: string | null;
  type: TimelineMutation["type"];
}

type DraggableKind = Exclude<TimelineItem["kind"], "current">;

interface TimelinePointerDrag {
  state: TimelineDragState;
  startX: number;
  startY: number;
  pointerOffsetX: number;
  pointerOffsetY: number;
  width: number;
  height: number;
}

interface SpeechiclePointerGesture {
  pointerId: number;
  button: HTMLButtonElement;
  startX: number;
  startY: number;
  moved: boolean;
}

/** A click that a second one may still turn into a double-click, which must leave expansion unchanged */
interface UnsettledExpansion {
  previousItemId: string | null;
  timeoutId: number;
}

type TimelineSection = TimelineItem["kind"];

/** One row's nodes, kept so an update touches only the rows and the parts that changed */
interface TimelineRow {
  item: TimelineItem;
  element: HTMLElement;
  content: HTMLButtonElement;
  dragHandle: HTMLButtonElement | null;
  voice: HTMLButtonElement;
  reply: HTMLButtonElement | null;
  status: HTMLElement;
  menuButton: HTMLButtonElement;
  fullText: HTMLElement;
  shownState: string;
}

type OpenMenuState =
  | { kind: "action"; itemId: string }
  | { kind: "voice"; itemId: string }
  | { kind: "composer-voice" | "composer-inbox" | "default-voice" };

let currentStatus = desktopApi ? INITIAL_STATUS : demoStatus;
let commandPending = false;
let pendingTimelineMutation: PendingTimelineMutation | null = null;
let failedTimelineMutation: TimelineMutationFailure | null = null;
let expandedItemId: string | null = null;
let renderedTimelineKey: string | null = null;
const timelineRows = new Map<string, TimelineRow>();
const timelineDividers = new Map<TimelineSection, HTMLElement>();
let timelinePointerDrag: TimelinePointerDrag | null = null;
let speechiclePointerGesture: SpeechiclePointerGesture | null = null;
const suppressedSpeechicleClicks = new WeakSet<HTMLButtonElement>();
let unsettledExpansion: UnsettledExpansion | null = null;
let openMenu: OpenMenuState | null = null;
let revealedCurrentItemId: string | null = null;
let ringSettlingAnimations: Animation[] = [];
let playbackCollapsed = parsePlaybackCollapsed(
  localStorage.getItem(PLAYBACK_COLLAPSED_STORAGE_KEY),
);
let playbackExpanded = false;
let lastFollowedPieceKey: string | null = null;
let composerOpen = false;
let composerVoiceId = "af_heart";
let composerInboxId = "";
let composerSending = false;
let historyLoading = false;
const loadHistoryButton = document.createElement("button");
loadHistoryButton.type = "button";
loadHistoryButton.className = "load-history-button";
loadHistoryButton.textContent = "Load 50 more";
let inboxReplyItemId: string | null = null;
let inboxReplyPending = false;
let versionsRequested = false;

const POINTER_GESTURE_THRESHOLD = 5;
const QUEUE_REORDER_ANIMATION_MS = 140;
const CHUNK_DOUBLE_CLICK_MS = 400;
const STATUS_CHECK_MS = 5_000;
// A pointer that rests on a row this long may be about to play it
const PREPARE_AFTER_MS = 150;
const MANUAL_SOURCE = "Manual";

function timelineMutationBlocked(): boolean {
  return commandPending || pendingTimelineMutation !== null;
}

function pendingPlaybackForPresentation(): PendingPlayback | null {
  const pending = pendingTimelineMutation;
  if (pending?.kind === "play") {
    return {
      item: pending.item,
      state: pending.playbackState,
    };
  }
  return null;
}

function requiredElement<T extends HTMLElement>(id: string): T {
  const element = document.getElementById(id);
  if (!element) {
    throw new Error(`Missing required element #${id}`);
  }
  return element as T;
}

const voiceLabels = new Map<string, string>(
  VOICE_OPTIONS.map(([id, label]) => [id, label]),
);
let allowExtraVoices = localStorage.getItem("super-speech-extra-voices") === "true";
extraVoicesToggle.checked = allowExtraVoices;
let defaultVoiceId = defaultComposerVoice(localStorage.getItem("super-speech-default-voice"), allowExtraVoices);
composerVoiceId = defaultVoiceId;
defaultVoiceButton.textContent = formatVoice(defaultVoiceId);

function formatVoice(voice: string): string {
  return voiceLabels.get(voice) ?? voice.replace(/^[a-z]{2}_/, "").replaceAll("_", " ");
}

extraVoicesToggle.addEventListener("change", () => {
  allowExtraVoices = extraVoicesToggle.checked;
  localStorage.setItem("super-speech-extra-voices", String(allowExtraVoices));
  if (!allowExtraVoices && ARCHIVED_VOICE_IDS.has(composerVoiceId)) {
    composerVoiceId = defaultComposerVoice(defaultVoiceId, allowExtraVoices);
  }
  saveDefaultVoice(defaultComposerVoice(defaultVoiceId, allowExtraVoices));
  render(currentStatus);
  if (openMenu) {
    setOpenMenu(openMenu);
  }
});

// The engine owns these settings, so they are read from the app rather than localStorage
function bindEngineSetting(
  toggle: HTMLInputElement,
  section: HTMLElement,
  read: (() => Promise<boolean | null>) | undefined,
  write: ((enabled: boolean) => Promise<void>) | undefined,
  name: string,
  onChange?: (enabled: boolean) => void,
): void {
  void read?.().then((enabled) => {
    if (enabled !== null) {
      toggle.checked = enabled;
      section.hidden = false;
      onChange?.(enabled);
    }
  });
  toggle.addEventListener("change", () => {
    const enabled = toggle.checked;
    onChange?.(enabled);
    write?.(enabled).catch((error: unknown) => {
      console.error(`Could not change the ${name} setting`, error);
      toggle.checked = !enabled;
      onChange?.(!enabled);
    });
  });
}

bindEngineSetting(
  muteMicrophoneToggle,
  microphoneSettings,
  desktopApi?.getMuteMicrophone,
  desktopApi?.setMuteMicrophone,
  "microphone",
);
bindEngineSetting(
  waitForQuietToggle,
  otherAppsSettings,
  desktopApi?.getWaitForQuiet,
  desktopApi?.setWaitForQuiet,
  "wait for quiet",
  // Without that wait, no other app holds speech back and nothing would chime
  (waits) => {
    waitingChimeToggle.disabled = !waits;
  },
);
bindEngineSetting(
  waitingChimeToggle,
  otherAppsSettings,
  desktopApi?.getWaitingChime,
  desktopApi?.setWaitingChime,
  "waiting chime",
);

function saveDefaultVoice(voice: string): void {
  defaultVoiceId = voice;
  localStorage.setItem("super-speech-default-voice", voice);
  defaultVoiceButton.textContent = formatVoice(voice);
}

function inboxLabel(item: { source?: string; inbox?: string }): string {
  return item.source || item.inbox?.split(/[\\/]/).pop() || "Agent";
}

function renderComposerControls(): void {
  const hasText = composerText.value.trim() !== "";
  const blocked = timelineMutationBlocked() || composerSending;
  if (blocked && (openMenu?.kind === "composer-voice" || openMenu?.kind === "composer-inbox")) {
    setOpenMenu(null);
  }
  const target = timelineItems(currentStatus).find(({ id }) => id === composerInboxId);
  composerInbox.textContent = composerInboxId ? (target ? inboxLabel(target) : "Inbox unavailable") : "Speak aloud";
  composerInbox.disabled = blocked;
  composerVoice.closest(".composer-voice")!.classList.toggle("is-hidden", Boolean(composerInboxId));
  composerSubmit.textContent = composerSending ? "Sending" : composerInboxId ? "Send reply" : "Add to Speechicles";
  if (composerInboxId) {
    composerText.maxLength = AGENT_MESSAGE_TEXT_MAX;
  } else {
    composerText.removeAttribute("maxlength");
  }
  composerText.disabled = blocked;
  composerVoice.disabled = blocked;
  composerVoice.textContent = formatVoice(composerVoiceId);
  composerVoice.setAttribute(
    "aria-label",
    `Voice for new speech: ${formatVoice(composerVoiceId)}`,
  );
  composerSubmit.disabled = blocked || !hasText || Boolean(composerInboxId && !target?.inbox);
}

function timelineAction(
  item: TimelineItem,
  pending: PendingTimelineMutation | null,
  failed: boolean,
): string {
  if (pending) {
    const pendingLabels: Partial<Record<TimelineMutation["type"], string>> = {
      play: "Starting...",
      move: "Moving...",
      archive: "Moving...",
      delete: "Deleting...",
    };
    return pendingLabels[pending.mutation.type] ?? "Working...";
  }
  if (failed) {
    return failedTimelineMutation?.type === "play"
      ? "Could not start / Try again"
      : "Could not update / Try again";
  }
  if (item.kind !== "current") {
    return "";
  }
  const labels: Partial<Record<RuntimeStatus["state"], string>> = {
    loading: "Preparing",
    playing: "Speaking",
    paused: "Paused",
    setup_required: "Setup needed",
    stopped: "Stopped",
  };
  if (isWaitingForQuiet(currentStatus)) {
    return "Waiting for quiet";
  }
  return labels[currentStatus.state] ?? "";
}

function visibleTimelineItems(status = currentStatus): TimelineItem[] {
  return timelineItems(status);
}

function itemReference(
  item: TimelineItem,
  waitingPosition = item.position,
): string {
  const summary = item.text.trim().slice(0, 40);
  if (item.kind === "current") {
    return "current speech";
  }
  if (item.kind === "waiting") {
    return `waiting speech ${waitingPosition}, ${summary}`;
  }
  return `history speech, ${summary}`;
}

function speechicleActionLabel(
  item: TimelineItem,
  expanded: boolean,
  reference = itemReference(item),
): string {
  return `${expanded ? "Collapse" : "Expand"} full text for ${reference}`;
}

function statusCopy(presentation: PlaybackPresentation) {
  if (presentation.state === "setup_required") {
    return {
      label: "Install incomplete",
      title: "Speech files are missing",
      body: "Reinstall Super Speech to restore its bundled engine and voices.",
    };
  }
  if (presentation.state === "stopped") {
    return {
      label: "Engine stopped",
      title: "Super Speech could not start",
      body: "Open the runtime folder from the tray and inspect engine.log for details.",
    };
  }
  if (presentation.state === "loading") {
    return {
      label: "Loading",
      title: "Preparing your voice",
      body: "Kokoro is loading locally. This normally takes a few seconds.",
    };
  }
  if (presentation.state === "paused" || presentation.state === "playing") {
    return {
      label: presentation.state === "playing"
        ? "Speaking"
        : "Paused",
      title: formatVoice(presentation.item.voice),
      body: presentation.item.text,
    };
  }
  if (presentation.state === "holding") {
    return {
      label: "Holding",
      title: "Speech is paused",
      body: "New Speechicles will wait until you resume.",
    };
  }
  return {
    label: "Ready",
    title: "Ready when you are",
    body: "Your next voice reply will appear here, or click to type something.",
  };
}

function setPlaybackExpanded(expanded: boolean): void {
  playbackExpanded = expanded && playbackCopy.dataset.expandable === "true";
  if (!playbackExpanded) {
    lastFollowedPieceKey = null;
  }
  playbackCard.classList.toggle("is-expanded", playbackExpanded);
  document.body.classList.toggle("playback-expanded", playbackExpanded);
  for (const element of playbackBackground) {
    element.inert = playbackExpanded;
  }
}

function setPlaybackCollapsed(collapsed: boolean): void {
  playbackCollapsed = collapsed;
  localStorage.setItem(PLAYBACK_COLLAPSED_STORAGE_KEY, String(collapsed));
  if (collapsed) {
    if (playbackExpanded) {
      setPlaybackExpanded(false);
    }
    if (composerOpen) {
      closeComposer(false);
    }
  }
}

function secondaryActionIconMarkup(action: Exclude<PlaybackSecondaryAction, null>): string {
  if (action === "expand") {
    return '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M9.5 2.5h4v4M13.5 2.5 8.8 7.2M6.5 13.5h-4v-4M2.5 13.5l4.7-4.7" /></svg>';
  }
  return '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M11.3 2.7a1.5 1.5 0 0 1 2.1 2.1L5.8 12.4 2.5 13.5l1.1-3.3 7.7-7.5Z" /></svg>';
}

function openComposer(): void {
  composerOpen = true;
  if (!composerText.value) {
    composerVoiceId = defaultVoiceId;
    composerStatus.textContent = "";
  }
  render(currentStatus);
  requestAnimationFrame(() => composerText.focus());
}

function renderCurrentSpeechText(
  fallback: string,
  current: RuntimeStatus["current"],
): void {
  const segments = current ? currentPieceSegments(current) : null;
  if (!playbackExpanded) {
    currentText.textContent = segments?.current ?? fallback;
    return;
  }
  if (!current || !segments) {
    currentText.textContent = fallback;
    return;
  }
  const active = document.createElement("mark");
  active.className = "current-piece";
  active.textContent = segments.current;
  currentText.replaceChildren(
    document.createTextNode(segments.before),
    active,
    document.createTextNode(segments.after),
  );
  const pieceKey = `${current.id}:${current.piece}`;
  if (pieceKey !== lastFollowedPieceKey) {
    lastFollowedPieceKey = pieceKey;
    requestAnimationFrame(() => {
      active.scrollIntoView({
        block: "center",
        behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
          ? "auto"
          : "smooth",
      });
    });
  }
}

type PlaybackAction = "pause" | "resume" | "setup" | "inactive";

function playbackAction(state: PlaybackPresentation["state"]): PlaybackAction {
  if (state === "setup_required") {
    return "setup";
  }
  if (state === "paused" || state === "holding") {
    return "resume";
  }
  return state === "playing" || state === "idle" ? "pause" : "inactive";
}

function playbackIconMarkup(state: PlaybackPresentation["state"]): string {
  if (state === "setup_required") {
    return '<svg viewBox="0 0 32 32"><path d="M16 7v14m-6-5 6 6 6-6M8 25h16"/></svg>';
  }
  if (state === "paused" || state === "holding") {
    return '<svg viewBox="0 0 32 32"><path class="solid" d="m8 5 19 11L8 27Z"/></svg>';
  }
  if (state === "playing") {
    return '<svg viewBox="0 0 32 32"><rect class="solid" x="7" y="5" width="7" height="22" rx="2.5"/><rect class="solid" x="18" y="5" width="7" height="22" rx="2.5"/></svg>';
  }
  if (state === "stopped") {
    return '<svg viewBox="0 0 32 32"><path d="M16 8v9m0 6v1"/></svg>';
  }
  return `
    <svg class="idle-icon" viewBox="0 0 512 512">
      <rect x="103" y="212" width="44" height="88" rx="22" fill="#009A91"/>
      <rect x="176" y="180" width="44" height="151" rx="22" fill="#F57033"/>
      <rect x="249" y="148" width="44" height="215" rx="22" fill="#CD377D"/>
      <rect x="322" y="117" width="44" height="278" rx="22" fill="#4153BE"/>
    </svg>
    <svg class="idle-hover-icon" viewBox="0 0 32 32">
      <rect class="solid" x="7" y="5" width="7" height="22" rx="2.5"/>
      <rect class="solid" x="18" y="5" width="7" height="22" rx="2.5"/>
    </svg>
  `;
}

function setPlaybackState(state: PlaybackPresentation["state"]): void {
  const previous = document.body.dataset.state;
  if (state === "playing") {
    for (const animation of ringSettlingAnimations) {
      animation.cancel();
    }
    ringSettlingAnimations = [];
  }
  if (
    previous !== "playing" ||
    state === "playing" ||
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  ) {
    document.body.dataset.state = state;
    return;
  }

  const snapshots = ambientRings.map((ring) => {
    const style = getComputedStyle(ring);
    return { opacity: style.opacity, transform: style.transform };
  });
  document.body.dataset.state = state;
  ringSettlingAnimations = ambientRings.map((ring, index) => ring.animate(
    [snapshots[index], { opacity: "1", transform: "scale(1)" }],
    { duration: 520, easing: "ease-out" },
  ));
}

function render(status: RuntimeStatus): void {
  const waitChanged = isWaitingForQuiet(status) !== isWaitingForQuiet(currentStatus);
  if (status.state !== currentStatus.state) {
    commandStatus.textContent = "";
  }
  currentStatus = status;
  const displayedStatus = pendingTimelineMutation?.kind === "clear"
    ? clearedTimeline(status)
    : status;
  const presentation = playbackPresentation(
    displayedStatus,
    pendingPlaybackForPresentation(),
  );
  const copy = statusCopy(presentation);
  const action = playbackAction(presentation.state);
  const canCompose = presentation.state === "idle" ||
    presentation.state === "holding";
  if (!canCompose) {
    if (openMenu?.kind === "composer-voice" || openMenu?.kind === "composer-inbox") {
      setOpenMenu(null);
    }
    composerOpen = false;
  }
  const showComposer = canCompose && composerOpen;
  const canOpenComposer = canCompose && !composerOpen;
  setPlaybackState(presentation.state);

  statusDot.className = `status-dot state-${presentation.state}`;
  const statusText = commandStatus.textContent || (
    presentation.state === "playing" && isWaitingForQuiet(displayedStatus)
      ? "Waiting for quiet"
      : copy.label
  );
  statusLabel.textContent = statusText;
  if (statusLive.textContent !== statusText) {
    statusLive.textContent = statusText;
  }
  playbackTitle.textContent = copy.title;
  currentText.classList.toggle("is-hidden", showComposer);
  speechComposer.classList.toggle("is-hidden", !showComposer);
  renderComposerControls();
  const followedCurrent = displayedStatus.current?.id === presentation.item?.id
    ? displayedStatus.current
    : null;
  const canExpand = followedCurrent !== null;
  playbackCopy.dataset.expandable = String(canExpand);
  playbackCopy.classList.toggle("is-expandable", canExpand);
  currentText.dataset.composable = String(canOpenComposer);
  currentText.classList.toggle("is-composable", canOpenComposer);
  if (!canExpand && playbackExpanded) {
    const restoreFocus = playbackCopy.contains(document.activeElement);
    setPlaybackExpanded(false);
    if (restoreFocus) {
      speechicleList.focus({ preventScroll: true });
    }
  }
  const visuallyCollapsed = playbackCollapsed && !playbackExpanded;
  playbackCard.classList.toggle("is-collapsed", visuallyCollapsed);
  playbackCard.classList.toggle("is-composing", visuallyCollapsed && showComposer);
  playbackToggle.setAttribute("aria-expanded", String(!visuallyCollapsed));
  playbackToggle.setAttribute(
    "aria-label",
    visuallyCollapsed ? "Expand playback panel" : "Collapse playback panel",
  );
  const current = presentation.item;
  const metaText = playbackCollapsedMeta(current, formatVoice);
  collapsedMeta.textContent = metaText ? `· ${metaText}` : "";
  collapsedMeta.classList.toggle("is-hidden", !metaText);
  const previewText = followedCurrent
    ? currentPieceSegments(followedCurrent)?.current ?? copy.body
    : current?.text ?? copy.title;
  collapsedPreview.textContent = previewText;
  collapsedPreview.classList.toggle("is-hidden", !previewText);
  const secondaryAction = playbackSecondaryAction(canExpand, canCompose);
  playbackSecondaryActionButton.classList.toggle("is-hidden", secondaryAction === null);
  if (secondaryAction !== null) {
    if (playbackSecondaryActionButton.dataset.action !== secondaryAction) {
      playbackSecondaryActionButton.dataset.action = secondaryAction;
      playbackSecondaryActionButton.innerHTML = secondaryActionIconMarkup(secondaryAction);
    }
    const secondaryLabel = secondaryAction === "expand"
      ? "Expand current speech text"
      : composerOpen
        ? "Close speech composer"
        : "Type a Speechicle";
    playbackSecondaryActionButton.setAttribute("aria-label", secondaryLabel);
    playbackSecondaryActionButton.title = secondaryLabel;
    playbackSecondaryActionButton.setAttribute(
      "aria-expanded",
      String(secondaryAction === "compose" ? composerOpen : playbackExpanded),
    );
    playbackSecondaryActionButton.disabled = secondaryAction === "compose" && composerSending;
  } else {
    delete playbackSecondaryActionButton.dataset.action;
    playbackSecondaryActionButton.removeAttribute("aria-expanded");
  }
  if (canExpand) {
    playbackCopy.tabIndex = 0;
    playbackCopy.setAttribute("role", "button");
    playbackCopy.setAttribute("aria-expanded", String(playbackExpanded));
    playbackCopy.setAttribute("aria-describedby", "playback-title current-text");
    playbackCopy.setAttribute(
      "aria-label",
      playbackExpanded ? "Collapse current speech text" : "Expand current speech text",
    );
  } else {
    playbackCopy.removeAttribute("tabindex");
    playbackCopy.removeAttribute("role");
    playbackCopy.removeAttribute("aria-expanded");
    playbackCopy.removeAttribute("aria-describedby");
    playbackCopy.removeAttribute("aria-label");
  }
  if (canOpenComposer) {
    currentText.tabIndex = 0;
    currentText.setAttribute("role", "button");
    currentText.setAttribute("aria-label", "Type a Speechicle");
  } else {
    currentText.removeAttribute("tabindex");
    currentText.removeAttribute("role");
    currentText.removeAttribute("aria-label");
  }
  renderCurrentSpeechText(copy.body, followedCurrent);

  const actionLabels: Record<PlaybackAction, string> = {
    pause: presentation.state === "idle" ? "Pause incoming speech" : "Pause speech",
    resume: "Resume speech",
    setup: "Open setup guide",
    inactive: presentation.state === "loading"
      ? "Preparing speech"
      : "Ready for speech",
  };
  playbackButton.dataset.action = action;
  playbackButton.setAttribute("aria-label", actionLabels[action]);
  const nonPlaybackMutationPending = pendingTimelineMutation !== null &&
    pendingTimelineMutation.kind !== "play";
  // Keep hover and focus intact while a command awaits the engine's reply
  playbackButton.disabled = nonPlaybackMutationPending ||
    action === "inactive";
  playbackButton.setAttribute(
    "aria-disabled",
    String(commandPending || playbackButton.disabled),
  );
  playbackButton.setAttribute(
    "aria-busy",
    String(commandPending || pendingTimelineMutation !== null ||
      presentation.state === "loading"),
  );
  if (playbackIcon.dataset.state !== presentation.state) {
    playbackIcon.dataset.state = presentation.state;
    playbackIcon.innerHTML = playbackIconMarkup(presentation.state);
  }

  metadataRow.classList.toggle("is-hidden", !current);
  voicePill.classList.toggle("is-hidden", !current);
  sourcePill.classList.toggle("is-hidden", !current?.source);
  if (current) {
    voiceLabel.textContent = formatVoice(current.voice);
    sourceLabel.textContent = current.source ?? "";
  }

  const visibleItems = visibleTimelineItems(displayedStatus);
  const activeCount = displayedStatus.queue.length +
    (displayedStatus.current ? 1 : 0);
  const clearPending = pendingTimelineMutation?.kind === "clear";
  const clearFailed = failedTimelineMutation?.type === "clear";
  clearQueueButton.classList.toggle("is-hidden", activeCount === 0);
  clearQueueButton.disabled = commandPending || pendingTimelineMutation !== null;
  clearQueueButton.setAttribute("aria-disabled", String(clearQueueButton.disabled));
  clearQueueButton.setAttribute("aria-busy", String(clearPending));
  clearQueueButton.setAttribute(
    "aria-label",
    clearPending
      ? "Clearing speech"
      : clearFailed
        ? "Retry clearing speech"
        : `Move ${activeCount} active speech ${activeCount === 1 ? "item" : "items"} to History`,
  );
  clearQueueButton.textContent = clearPending
    ? "Clearing..."
    : clearFailed
      ? "Retry clear all"
      : "Clear all";
  renderTimeline(visibleItems, displayedStatus.history_count);
  if (waitChanged && openMenu?.kind === "action" && openMenu.itemId === status.current?.id) {
    setOpenMenu(openMenu);
  }
}

function clearHistoryDropIndicator(): void {
  for (const element of speechicleList.querySelectorAll(".is-history-drop")) {
    element.classList.remove("is-history-drop");
  }
}

function beginTimelinePointerDrag(
  event: PointerEvent,
  id: string,
  row: HTMLElement,
  handle: HTMLButtonElement,
  kind: DraggableKind,
): void {
  if (
    event.button !== 0 ||
    !event.isPrimary ||
    timelineMutationBlocked()
  ) {
    return;
  }

  cancelTimelinePointerDrag();
  event.preventDefault();
  const bounds = row.getBoundingClientRect();
  const visualOrder = kind === "waiting"
    ? [...currentStatus.queue].reverse().map(({ id }) => id)
    : currentStatus.history.map(({ id }) => id);
  const state = startTimelineDrag(
    event.pointerId,
    id,
    visualOrder,
    kind,
  );
  if (!state) {
    return;
  }
  handle.focus({ preventScroll: true });
  speechicleList.setPointerCapture(event.pointerId);
  timelinePointerDrag = {
    state,
    startX: event.clientX,
    startY: event.clientY,
    pointerOffsetX: event.clientX - bounds.left,
    pointerOffsetY: event.clientY - bounds.top,
    width: bounds.width,
    height: bounds.height,
  };
}

function draggableRow(kind: DraggableKind, id: string): HTMLElement | null {
  return [...speechicleList.querySelectorAll<HTMLElement>(`.speechicle-item.is-${kind}`)]
    .find((row) => row.dataset.itemId === id) ?? null;
}

function activateTimelinePointerDrag(drag: TimelinePointerDrag): boolean {
  const row = draggableRow(drag.state.kind, drag.state.sourceId);
  if (!row) {
    return false;
  }
  const bounds = row.getBoundingClientRect();
  const ghost = row.cloneNode(true) as HTMLElement;
  ghost.classList.add("timeline-drag-ghost");
  ghost.setAttribute("aria-hidden", "true");
  for (const element of ghost.querySelectorAll<HTMLElement>(
    "[id], [aria-controls], [aria-labelledby], [aria-describedby]",
  )) {
    element.removeAttribute("id");
    element.removeAttribute("aria-controls");
    element.removeAttribute("aria-labelledby");
    element.removeAttribute("aria-describedby");
  }
  for (const button of ghost.querySelectorAll<HTMLButtonElement>("button")) {
    button.disabled = true;
    button.tabIndex = -1;
  }
  ghost.style.left = `${bounds.left}px`;
  ghost.style.top = `${bounds.top}px`;
  ghost.style.width = `${bounds.width}px`;
  ghost.style.height = `${bounds.height}px`;
  document.body.append(ghost);
  speechicleList.classList.add("is-timeline-dragging");
  row.classList.add("is-drag-source");
  return true;
}

function clearTimelineDragVisuals(): void {
  for (const ghost of document.querySelectorAll(".timeline-drag-ghost")) {
    ghost.remove();
  }
  for (const row of speechicleList.querySelectorAll(".is-drag-source")) {
    row.classList.remove("is-drag-source");
  }
  speechicleList.classList.remove("is-timeline-dragging");
  clearHistoryDropIndicator();
}

function releaseQueuePointer(pointerId: number): void {
  try {
    if (speechicleList.hasPointerCapture(pointerId)) {
      speechicleList.releasePointerCapture(pointerId);
    }
  } finally {
    clearTimelineDragVisuals();
  }
}

function beginSpeechiclePointerGesture(
  event: PointerEvent,
  button: HTMLButtonElement,
): void {
  if (
    event.button !== 0 ||
    !event.isPrimary ||
    button.disabled ||
    speechiclePointerGesture
  ) {
    return;
  }
  speechiclePointerGesture = {
    pointerId: event.pointerId,
    button,
    startX: event.clientX,
    startY: event.clientY,
    moved: false,
  };
}

function suppressNextSpeechicleClick(button: HTMLButtonElement): void {
  suppressedSpeechicleClicks.add(button);
  window.setTimeout(() => suppressedSpeechicleClicks.delete(button), 0);
}

function recordSpeechiclePointerMovement(
  gesture: SpeechiclePointerGesture,
  event: PointerEvent,
): void {
  gesture.moved ||= pointerMovedBeyondThreshold(
    gesture.startX,
    gesture.startY,
    event.clientX,
    event.clientY,
    POINTER_GESTURE_THRESHOLD,
  );
}

function updateSpeechiclePointerGesture(event: PointerEvent): void {
  const gesture = speechiclePointerGesture;
  if (!gesture || event.pointerId !== gesture.pointerId) {
    return;
  }
  if ((event.buttons & 1) === 0) {
    finishSpeechiclePointerGesture(event);
    return;
  }
  recordSpeechiclePointerMovement(gesture, event);
}

function finishSpeechiclePointerGesture(event: PointerEvent): void {
  const gesture = speechiclePointerGesture;
  if (!gesture || event.pointerId !== gesture.pointerId) {
    return;
  }
  recordSpeechiclePointerMovement(gesture, event);
  if (gesture.moved) {
    suppressNextSpeechicleClick(gesture.button);
  }
  speechiclePointerGesture = null;
}

function cancelSpeechiclePointerGesture(pointerId?: number): void {
  if (pointerId !== undefined && speechiclePointerGesture?.pointerId !== pointerId) {
    return;
  }
  speechiclePointerGesture = null;
}

/** Expand or collapse a clicked row at once, and finish once no double-click can follow */
function toggleSpeechicleExpansion(itemId: string, event: MouseEvent): void {
  settleSpeechicleExpansion();
  const previousItemId = expandedItemId;
  const expanding = expandedItemId !== itemId;
  expandedItemId = expanding ? itemId : null;
  const row = timelineRows.get(itemId);
  if (!row) {
    return;
  }
  showExpansion(row);
  // A second click must land on this row too, so what would move the row waits:
  // collapsing another row, or collapsing this one from under the pointer
  if (
    !expanding && event.detail > 0 &&
    !row.element.contains(document.elementFromPoint(event.clientX, event.clientY))
  ) {
    row.element.classList.add("is-expanded");
  }
  unsettledExpansion = {
    previousItemId,
    timeoutId: window.setTimeout(() => {
      settleSpeechicleExpansion();
      if (expanding) {
        timelineRows.get(itemId)?.element.scrollIntoView({ block: "nearest" });
      }
    }, CHUNK_DOUBLE_CLICK_MS),
  };
}

function settleSpeechicleExpansion(): void {
  if (!unsettledExpansion) {
    return;
  }
  window.clearTimeout(unsettledExpansion.timeoutId);
  unsettledExpansion = null;
  showExpandedItem();
}

/** Undo what the first click of a double-click did */
function revertSpeechicleExpansion(): void {
  if (unsettledExpansion) {
    expandedItemId = unsettledExpansion.previousItemId;
    settleSpeechicleExpansion();
  }
}

function applyDragVisualOrder(kind: DraggableKind, visualOrder: readonly string[]): void {
  const rows = [...speechicleList.querySelectorAll<HTMLElement>(`.speechicle-item.is-${kind}`)];
  const currentOrder = rows.map((row) => row.dataset.itemId ?? "");
  if (
    visualOrder.length === currentOrder.length &&
    visualOrder.every((id, index) => id === currentOrder[index])
  ) {
    return;
  }
  const visualTops = new Map(rows.map((row) => [row, row.getBoundingClientRect().top]));
  for (const row of rows) {
    for (const animation of row.getAnimations()) {
      if (animation.id === "queue-reorder") {
        animation.cancel();
      }
    }
  }
  const rowsById = new Map(rows.map((row) => [row.dataset.itemId ?? "", row]));
  const anchor = kind === "waiting"
    ? speechicleList.querySelector<HTMLElement>(
        '.timeline-divider[data-section="current"], .timeline-divider[data-section="history"]',
      )
    : loadHistoryButton;
  for (const id of visualOrder) {
    const row = rowsById.get(id);
    if (row) {
      speechicleList.insertBefore(row, anchor);
    }
  }
  updateTimelineRows(visibleTimelineItems());
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    return;
  }
  for (const row of rows) {
    const previousTop = visualTops.get(row);
    if (previousTop === undefined) {
      continue;
    }
    const distance = previousTop - row.getBoundingClientRect().top;
    if (Math.abs(distance) < 0.5) {
      continue;
    }
    const animation = row.animate(
      [
        { transform: `translateY(${distance}px)` },
        { transform: "translateY(0)" },
      ],
      { duration: QUEUE_REORDER_ANIMATION_MS, easing: "ease-out" },
    );
    animation.id = "queue-reorder";
  }
}

function updateTimelinePointerDrag(event: PointerEvent): void {
  const drag = timelinePointerDrag;
  if (!drag || event.pointerId !== drag.state.pointerId) {
    return;
  }
  if ((event.buttons & 1) === 0) {
    cancelTimelinePointerDrag();
    return;
  }
  event.preventDefault();
  if (drag.state.phase === "armed") {
    if (!pointerMovedBeyondThreshold(
      drag.startX,
      drag.startY,
      event.clientX,
      event.clientY,
      POINTER_GESTURE_THRESHOLD,
    )) {
      return;
    }
    if (!activateTimelinePointerDrag(drag)) {
      cancelTimelinePointerDrag();
      return;
    }
  }

  const listBounds = speechicleList.getBoundingClientRect();
  const left = Math.min(
    Math.max(event.clientX - drag.pointerOffsetX, listBounds.left),
    listBounds.right - drag.width,
  );
  const ghost = document.querySelector<HTMLElement>(".timeline-drag-ghost");
  if (!ghost) {
    cancelTimelinePointerDrag();
    return;
  }
  const ghostTop = event.clientY - drag.pointerOffsetY;
  ghost.style.left = `${left}px`;
  ghost.style.top = `${ghostTop}px`;

  clearHistoryDropIndicator();
  if (drag.state.kind === "waiting") {
    const pointed = document.elementFromPoint(event.clientX, event.clientY);
    const historyTarget = pointed instanceof Element
      ? pointed.closest<HTMLElement>(".history-drop-target, .speechicle-item.is-history")
      : null;
    const historyDivider = speechicleList.querySelector<HTMLElement>(
      ".timeline-divider.history-drop-target",
    );
    const overHistory = historyTarget && speechicleList.contains(historyTarget)
      ? historyTarget
      : historyDivider && isHistoryDropArea(
          listBounds,
          historyDivider.getBoundingClientRect().top,
          event.clientX,
          event.clientY,
        )
        ? historyDivider
        : null;
    if (overHistory) {
      overHistory.classList.add("is-history-drop");
      const transition = transitionTimelineDrag(drag.state, {
        type: "preview-history",
        pointerId: event.pointerId,
      });
      if (transition.state) {
        drag.state = transition.state;
      }
      if (transition.visualOrder) {
        applyDragVisualOrder(drag.state.kind, transition.visualOrder);
      }
      return;
    }
  }

  const rows = [
    ...speechicleList.querySelectorAll<HTMLElement>(`.speechicle-item.is-${drag.state.kind}`),
  ];
  const beforeId = sectionDropBeforeId(
    drag.state.sourceId,
    rows.map((row) => {
      const bounds = row.getBoundingClientRect();
      const transform = window.getComputedStyle(row).transform;
      const animatedOffsetY = transform === "none"
        ? 0
        : new DOMMatrixReadOnly(transform).m42;
      return {
        id: row.dataset.itemId ?? "",
        top: bounds.top - animatedOffsetY,
        height: bounds.height,
      };
    }),
    ghostTop + drag.height / 2,
  );
  const transition = transitionTimelineDrag(drag.state, {
    type: "preview-section",
    pointerId: event.pointerId,
    beforeId,
  });
  if (transition.state) {
    drag.state = transition.state;
  }
  if (transition.visualOrder) {
    applyDragVisualOrder(drag.state.kind, transition.visualOrder);
  }
}

function settleTimelineDragPresentation(
  drag: TimelinePointerDrag,
  visualOrder: readonly string[] | null,
  errorMessage: string,
): boolean {
  let projectionFailed = false;
  try {
    if (visualOrder) {
      applyDragVisualOrder(drag.state.kind, visualOrder);
    }
  } catch (error) {
    console.error(errorMessage, error);
    projectionFailed = true;
  } finally {
    releaseQueuePointer(drag.state.pointerId);
  }
  if (projectionFailed) {
    renderedTimelineKey = null;
    render(currentStatus);
  }
  return !projectionFailed;
}

function finishTimelinePointerDrag(event: PointerEvent, commit: boolean): void {
  const drag = timelinePointerDrag;
  if (!drag || event.pointerId !== drag.state.pointerId) {
    return;
  }
  const transition = transitionTimelineDrag(drag.state, {
    type: "finish",
    pointerId: event.pointerId,
    commit,
  });
  timelinePointerDrag = null;
  if (!settleTimelineDragPresentation(
    drag,
    transition.visualOrder,
    "Could not settle timeline drag",
  )) {
    return;
  }
  const command = transition.command;
  if (command?.type === "archive") {
    void archiveWaitingItem(command.id);
  } else if (command?.type === "move") {
    if (command.kind === "waiting") {
      void moveWaitingItem(command.id, command.beforeId);
    } else {
      void moveHistoryItem(command.id, command.beforeId);
    }
  }
}

function cancelTimelinePointerDrag(): void {
  const drag = timelinePointerDrag;
  if (!drag) {
    clearTimelineDragVisuals();
    return;
  }
  const transition = transitionTimelineDrag(drag.state, { type: "cancel" });
  timelinePointerDrag = null;
  settleTimelineDragPresentation(
    drag,
    transition.visualOrder,
    "Could not cancel timeline drag",
  );
}

function handleQueueReorderKey(event: KeyboardEvent, id: string): void {
  const ids = currentStatus.queue.map((item) => item.id);
  const index = ids.indexOf(id);
  if (index < 0 || timelineMutationBlocked()) {
    return;
  }
  let beforeId: string | null | undefined;
  if (event.key === "ArrowUp" && index < ids.length - 1) {
    beforeId = ids[index + 2] ?? null;
  } else if (event.key === "ArrowDown" && index > 0) {
    beforeId = ids[index - 1];
  } else if (event.key === "Home" && index < ids.length - 1) {
    beforeId = null;
  } else if (event.key === "End" && index > 0) {
    beforeId = ids[0];
  }
  if (beforeId !== undefined) {
    event.preventDefault();
    void moveWaitingItem(id, beforeId);
  }
}

function handleHistoryReorderKey(event: KeyboardEvent, id: string): void {
  const ids = currentStatus.history.map((item) => item.id);
  const index = ids.indexOf(id);
  if (index < 0 || timelineMutationBlocked()) {
    return;
  }
  let beforeId: string | null | undefined;
  if (event.key === "ArrowUp" && index > 0) {
    beforeId = ids[index - 1];
  } else if (event.key === "ArrowDown" && index < ids.length - 1) {
    beforeId = ids[index + 2] ?? null;
  } else if (event.key === "Home" && index > 0) {
    beforeId = ids[0];
  } else if (event.key === "End" && index < ids.length - 1) {
    beforeId = null;
  }
  if (beforeId !== undefined) {
    event.preventDefault();
    void moveHistoryItem(id, beforeId);
  }
}

function timelineRenderKey(items: TimelineItem[], historyTotal: number): string {
  return JSON.stringify([
    historyTotal,
    items.map(({ id, text, voice, source, inbox, kind, position }) => [
      id,
      text,
      voice,
      source,
      inbox,
      kind,
      position,
    ]),
  ]);
}

function requiredTimelineSections(items: TimelineItem[]): TimelineSection[] {
  const present = new Set(items.map(({ kind }) => kind));
  if (present.has("waiting")) {
    present.add("history");
  }
  return (["waiting", "current", "history"] as const)
    .filter((section) => present.has(section));
}

/** Whether a row built for one item still shows the other. Its position is updated separately */
function rowShows(row: TimelineRow, item: TimelineItem): boolean {
  return row.item.kind === item.kind &&
    row.item.voice === item.voice &&
    row.item.source === item.source &&
    row.item.inbox === item.inbox &&
    row.item.text === item.text;
}

/** Put these nodes in the list in this order, moving as few as possible */
function placeTimelineNodes(nodes: readonly HTMLElement[]): void {
  const wanted = new Set<Element>(nodes);
  for (const child of [...speechicleList.children]) {
    if (!wanted.has(child)) {
      child.remove();
    }
  }
  let next = speechicleList.firstElementChild;
  for (const node of nodes) {
    if (next && next !== node && next.nextElementSibling === node) {
      // One node moved further down; it returns at its own place
      next.remove();
      next = node;
    }
    if (next === node) {
      next = node.nextElementSibling;
    } else {
      speechicleList.insertBefore(node, next);
    }
  }
}

function positionMenu(
  menu: HTMLElement,
  button: HTMLElement,
  horizontalAlignment: "start" | "end",
  scope: "timeline" | "window" = "timeline",
): void {
  const edgeGap = 8;
  const itemGap = 4;
  const scopeBounds = scope === "timeline"
    ? speechicleList.getBoundingClientRect()
    : { top: 0, right: window.innerWidth, bottom: window.innerHeight, left: 0 };
  const buttonBounds = button.getBoundingClientRect();
  const availableTop = Math.max(edgeGap, scopeBounds.top + edgeGap);
  const availableBottom = Math.min(window.innerHeight - edgeGap, scopeBounds.bottom - edgeGap);
  menu.style.maxHeight = `${Math.max(0, availableBottom - availableTop)}px`;
  const menuBounds = menu.getBoundingClientRect();
  const availableLeft = Math.max(edgeGap, scopeBounds.left);
  const availableRight = Math.min(window.innerWidth - edgeGap, scopeBounds.right);
  const preferredLeft = horizontalAlignment === "start"
    ? buttonBounds.left
    : buttonBounds.right - menuBounds.width;
  const left = Math.min(
    Math.max(availableLeft, preferredLeft),
    availableRight - menuBounds.width,
  );
  const below = buttonBounds.bottom + itemGap;
  const above = buttonBounds.top - menuBounds.height - itemGap;
  const top = below + menuBounds.height <= availableBottom
    ? below
    : above >= availableTop
      ? above
      : Math.min(Math.max(availableTop, buttonBounds.top), availableBottom - menuBounds.height);
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
}

function showTimelineMenu(
  menu: HTMLElement,
  itemId: string | null,
  buttonSelector: ".queue-menu-button" | ".speechicle-voice",
): { item: TimelineItem; button: HTMLButtonElement } | null {
  let target: { item: TimelineItem; button: HTMLButtonElement } | null = null;
  if (itemId) {
    const item = visibleTimelineItems().find(({ id }) => id === itemId);
    const row = item
      ? speechicleList.querySelector<HTMLElement>(`[data-item-id="${item.id}"]`)
      : null;
    const button = row?.querySelector<HTMLButtonElement>(buttonSelector);
    const rowBounds = row?.getBoundingClientRect();
    const listBounds = speechicleList.getBoundingClientRect();
    if (
      item &&
      button &&
      rowBounds &&
      rowBounds.bottom > listBounds.top &&
      rowBounds.top < listBounds.bottom
    ) {
      target = { item, button };
    }
  }

  const openItemId = target?.item.id ?? null;
  for (const row of speechicleList.querySelectorAll<HTMLElement>(".speechicle-item")) {
    row.querySelector<HTMLButtonElement>(buttonSelector)?.setAttribute(
      "aria-expanded",
      String(row.dataset.itemId === openItemId),
    );
  }
  menu.hidden = !target;
  if (!target) {
    menu.replaceChildren();
  }
  return target;
}

function renderActionMenu(
  target: { item: TimelineItem; button: HTMLButtonElement },
  shouldFocus: boolean,
): void {
  const { item, button } = target;
  const actions: HTMLElement[] = [];
  const row = timelineRowActions(item.kind, currentStatus);
  if (row.play) {
    actions.push(createMenuAction(
      "Play",
      () => void playTimelineItem(item, undefined, row.restart),
    ));
  }
  if (item.kind === "current" && ["playing", "paused"].includes(currentStatus.state)) {
    actions.push(createMenuAction(
      currentStatus.state === "paused" ? "Resume" : "Pause",
      () => void runPlaybackAction(),
      "is-playback",
    ));
  }
  if (item.inbox) {
    actions.push(createMenuAction(
      "Reply",
      () => openInboxReply(item),
    ));
  }
  actions.push(createMenuAction(
    "Copy text",
    () => void desktopApi?.copyText(item.text),
  ));
  if (row.archive) {
    actions.push(createMenuAction(
      "Delete",
      () => void archiveWaitingItem(item.id),
      "is-delete",
    ));
  } else if (item.kind === "history") {
    actions.push(createMenuAction(
      "Delete",
      () => void deleteHistoryItem(item.id),
      "is-delete",
    ));
  }
  queueActionMenu.replaceChildren(...actions);
  positionMenu(queueActionMenu, button, "end");
  if (shouldFocus) {
    queueActionMenu.querySelector<HTMLElement>("button")?.focus();
  }
}

function renderChoiceMenu(
  button: HTMLButtonElement,
  selected: string,
  choices: ReadonlyArray<readonly [string, string, string]>,
  select: (id: string) => void,
  shouldFocus: boolean,
  scope: "timeline" | "window" = "timeline",
): void {
  const contents: HTMLElement[] = [];
  let activeGroup: string | null = null;
  for (const [id, label, group] of choices) {
    if (group !== activeGroup) {
      const heading = document.createElement("div");
      heading.className = "voice-menu-group";
      heading.textContent = group;
      contents.push(heading);
      activeGroup = group;
    }
    const option = document.createElement("button");
    option.className = "voice-menu-option";
    option.type = "button";
    option.role = "option";
    option.dataset.voice = id;
    option.textContent = label;
    option.setAttribute("aria-selected", String(id === selected));
    option.disabled = timelineMutationBlocked();
    option.addEventListener("click", () => {
      setOpenMenu(null);
      button.focus({ preventScroll: true });
      select(id);
    });
    contents.push(option);
  }
  voiceMenu.replaceChildren(...contents);
  positionMenu(voiceMenu, button, "start", scope);
  if (shouldFocus) {
    voiceMenu.querySelector<HTMLElement>('[aria-selected="true"]')?.focus();
  }
}

function menuKey(menu: OpenMenuState | null): string {
  if (!menu) {
    return "";
  }
  return "itemId" in menu ? `${menu.kind}:${menu.itemId}` : menu.kind;
}

function setOpenMenu(next: OpenMenuState | null): void {
  const previous = openMenu;
  const actionTarget = showTimelineMenu(
    queueActionMenu,
    next?.kind === "action" ? next.itemId : null,
    ".queue-menu-button",
  );
  const voiceTarget = showTimelineMenu(
    voiceMenu,
    next?.kind === "voice" ? next.itemId : null,
    ".speechicle-voice",
  );
  const composerTarget = next?.kind === "composer-voice" && composerOpen && !composerVoice.disabled;
  const inboxTarget = next?.kind === "composer-inbox" && composerOpen && !composerInbox.disabled;
  const defaultTarget = next?.kind === "default-voice" && settingsPanel.matches(":popover-open");
  composerVoice.setAttribute("aria-expanded", String(composerTarget));
  composerInbox.setAttribute("aria-expanded", String(inboxTarget));
  defaultVoiceButton.setAttribute("aria-expanded", String(defaultTarget));
  // Keep the default picker in the settings popover's top layer
  (defaultTarget ? settingsPanel : document.body).append(voiceMenu);
  voiceMenu.setAttribute("aria-label", inboxTarget ? "Send to" : "Choose voice");

  if (next?.kind === "action" && actionTarget) {
    openMenu = { kind: "action", itemId: actionTarget.item.id };
  } else if (next?.kind === "voice" && voiceTarget) {
    openMenu = { kind: "voice", itemId: voiceTarget.item.id };
  } else if (composerTarget) {
    openMenu = { kind: "composer-voice" };
  } else if (inboxTarget) {
    openMenu = { kind: "composer-inbox" };
  } else if (defaultTarget) {
    openMenu = { kind: "default-voice" };
  } else {
    openMenu = null;
  }
  if (!openMenu) {
    return;
  }

  const shouldFocus = menuKey(previous) !== menuKey(openMenu);
  if (openMenu.kind === "action" && actionTarget) {
    renderActionMenu(actionTarget, shouldFocus);
  } else if (openMenu.kind === "voice" && voiceTarget) {
    const { item, button } = voiceTarget;
    renderChoiceMenu(button, item.voice, selectableVoiceOptions(allowExtraVoices, item.voice), (voice) => {
      if (voice !== item.voice) {
        void playTimelineItem(item, voice);
      }
    }, shouldFocus);
  } else if (openMenu.kind === "composer-voice") {
    voiceMenu.hidden = false;
    renderChoiceMenu(composerVoice, composerVoiceId, selectableVoiceOptions(allowExtraVoices, composerVoiceId), (voice) => {
      composerVoiceId = voice;
      renderComposerControls();
    }, shouldFocus, "window");
  } else if (openMenu.kind === "default-voice") {
    voiceMenu.hidden = false;
    renderChoiceMenu(defaultVoiceButton, defaultVoiceId, selectableVoiceOptions(allowExtraVoices, defaultVoiceId), saveDefaultVoice, shouldFocus, "window");
  } else if (openMenu.kind === "composer-inbox") {
    voiceMenu.hidden = false;
    const targets = replyTargets(timelineItems(currentStatus));
    const choices: Array<[string, string, string]> = [["", "Speak aloud", "Destination"]];
    for (const item of targets) {
      const label = inboxLabel(item);
      const duplicateLabel = targets.some((other) => other.id !== item.id && inboxLabel(other) === label);
      choices.push([item.id, duplicateLabel ? `${label} - ${item.inbox}` : label, "Agent inboxes"]);
    }
    renderChoiceMenu(composerInbox, composerInboxId, choices, (id) => {
      composerInboxId = id;
      composerStatus.textContent = "";
      renderComposerControls();
    }, shouldFocus, "window");
  }
}

function toggleMenu(next: OpenMenuState): void {
  setOpenMenu(menuKey(openMenu) === menuKey(next) ? null : next);
}

function closeMenu(restoreFocus: boolean): void {
  const open = openMenu;
  let button: HTMLButtonElement | null = null;
  if (restoreFocus && open) {
    if (!("itemId" in open)) {
      button = open.kind === "composer-voice" ? composerVoice
        : open.kind === "composer-inbox" ? composerInbox : defaultVoiceButton;
    } else {
      const buttonSelector = open.kind === "action"
        ? ".queue-menu-button"
        : ".speechicle-voice";
      button = speechicleList.querySelector<HTMLButtonElement>(
        `[data-item-id="${open.itemId}"] ${buttonSelector}`,
      );
    }
  }
  setOpenMenu(null);
  if (button) {
    button.focus({ preventScroll: true });
  } else if (!restoreFocus && open?.kind === "action") {
    speechicleList.focus({ preventScroll: true });
  }
}

function createMenuAction(
  label: string,
  action: () => void,
  className = "",
): HTMLButtonElement {
  const button = document.createElement("button");
  button.className = `queue-menu-action ${className}`.trim();
  button.type = "button";
  button.textContent = label;
  button.addEventListener("click", () => {
    closeMenu(className !== "is-delete");
    action();
  });
  return button;
}

function renderInboxReplyControls(): void {
  const hasMessage = inboxReplyText.value.trim().length > 0;
  inboxReplyText.disabled = inboxReplyPending;
  inboxReplySubmit.disabled = inboxReplyPending || !hasMessage;
  inboxReplyCancel.disabled = inboxReplyPending;
  inboxReplyClose.disabled = inboxReplyPending;
  inboxReplySubmit.textContent = inboxReplyPending ? "Sending" : "Send";
}

function openInboxReply(item: TimelineItem): void {
  if (!item.inbox) {
    return;
  }
  inboxReplyItemId = item.id;
  inboxReplyTitle.textContent = item.source
    ? `Reply to ${item.source}`
    : "Reply to agent";
  inboxReplyText.value = "";
  inboxReplyStatus.textContent = "";
  renderInboxReplyControls();
  inboxReplyDialog.showModal();
  requestAnimationFrame(() => inboxReplyText.focus());
}

function closeInboxReply(): void {
  if (!inboxReplyPending && inboxReplyDialog.open) {
    inboxReplyDialog.close();
  }
}

function updateTimelineDividers(items: TimelineItem[], historyTotal: number): void {
  const waitingCount = items.filter(({ kind }) => kind === "waiting").length;
  const historyCount = items.filter(({ kind }) => kind === "history").length;
  const stateLabel = ({
      loading: "Preparing",
      playing: "Playing",
      paused: "Paused",
      holding: "Holding",
      setup_required: "Setup needed",
      stopped: "Stopped",
      idle: "Idle",
    } satisfies Record<RuntimeStatus["state"], string>)[currentStatus.state];
  const currentLabel = isWaitingForQuiet(currentStatus) ? "Waiting for quiet" : stateLabel;
  const labels: Record<TimelineSection, [string, string]> = {
    waiting: ["Waiting", waitingCount.toLocaleString()],
    current: ["Current", currentLabel],
    history: [
      "History",
      historyCount < historyTotal
        ? `${historyCount.toLocaleString()} recent of ${historyTotal.toLocaleString()}`
        : historyCount.toLocaleString(),
    ],
  };
  for (const [section, divider] of timelineDividers) {
    const [title, count] = labels[section];
    divider.querySelector<HTMLElement>(".timeline-divider-title")!.textContent = title;
    divider.querySelector<HTMLElement>(".timeline-divider-count")!.textContent = count;
  }
  loadHistoryButton.hidden = historyCount >= historyTotal;
  loadHistoryButton.disabled = historyLoading || timelineMutationBlocked();
  loadHistoryButton.textContent = historyLoading ? "Loading..." : "Load 50 more";
}

function createTimelineDivider(section: TimelineSection): HTMLDivElement {
  const divider = document.createElement("div");
  divider.className = `timeline-divider${section === "history" ? " history-drop-target" : ""}`;
  divider.dataset.section = section;
  divider.innerHTML = '<span class="timeline-divider-title"></span><span class="timeline-divider-count"></span>';
  return divider;
}

function revealCurrentItem(): void {
  const currentId = currentStatus.current?.id ?? null;
  if (!currentId) {
    if (
      (currentStatus.state === "idle" || currentStatus.state === "holding") &&
      currentStatus.queue_count === 0
    ) {
      revealedCurrentItemId = null;
    }
    return;
  }
  if (currentId === revealedCurrentItemId) {
    return;
  }
  const row = speechicleList.querySelector<HTMLElement>(`[data-item-id="${currentId}"]`);
  if (row) {
    row.scrollIntoView({ block: "center" });
    revealedCurrentItemId = currentId;
  }
}

function renderTimeline(items: TimelineItem[], historyTotal: number): void {
  const itemIds = new Set(items.map(({ id }) => id));
  if (expandedItemId !== null && !itemIds.has(expandedItemId)) {
    settleSpeechicleExpansion();
    expandedItemId = null;
  }
  const failedItemId = failedTimelineMutation?.id;
  if (failedItemId && !itemIds.has(failedItemId)) {
    failedTimelineMutation = null;
  }
  const timelineKey = timelineRenderKey(items, historyTotal);
  if (timelineKey !== renderedTimelineKey) {
    placeTimeline(items);
    renderedTimelineKey = timelineKey;
  }
  if (items.length === 0) {
    return;
  }
  updateTimelineDividers(items, historyTotal);
  updateTimelineRows(items);
  revealCurrentItem();
}

/** Bring the list's nodes in line with the items, keeping every row that still shows its item */
function placeTimeline(items: TimelineItem[]): void {
  const itemById = new Map(items.map((item) => [item.id, item]));
  const obsolete = [...timelineRows.values()].filter((row) => {
    const next = itemById.get(row.item.id);
    return !next || !rowShows(row, next);
  });
  const sections = requiredTimelineSections(items);
  if (
    obsolete.length > 0 ||
    items.some(({ id }) => !timelineRows.has(id)) ||
    sections.length !== timelineDividers.size
  ) {
    cancelTimelinePointerDrag();
    if (openMenu && "itemId" in openMenu) {
      setOpenMenu(null);
    }
  }

  // Moving or replacing a node drops its focus, so remember which control had it
  const focused = document.activeElement instanceof HTMLElement &&
      speechicleList.contains(document.activeElement)
    ? document.activeElement
    : null;
  const focusedItemId = focused?.closest<HTMLElement>(".speechicle-item")?.dataset.itemId;
  const focusedControlClass = [
    "timeline-drag-handle",
    "speechicle-content",
    "speechicle-voice",
    "queue-menu-button",
  ].find((className) => focused?.classList.contains(className));

  for (const { item } of obsolete) {
    timelineRows.delete(item.id);
  }
  for (const section of timelineDividers.keys()) {
    if (!sections.includes(section)) {
      timelineDividers.delete(section);
    }
  }
  if (items.length === 0) {
    const empty = document.createElement("div");
    empty.className = "queue-empty";
    empty.innerHTML = '<span class="empty-check">&#10003;</span><span>No speech yet</span>';
    speechicleList.replaceChildren(empty);
    return;
  }

  const nodes: HTMLElement[] = [];
  for (const section of sections) {
    let divider = timelineDividers.get(section);
    if (!divider) {
      divider = createTimelineDivider(section);
      timelineDividers.set(section, divider);
    }
    nodes.push(divider);
    for (const item of items) {
      if (item.kind !== section) {
        continue;
      }
      let row = timelineRows.get(item.id);
      if (!row) {
        row = createTimelineRow(item);
        timelineRows.set(item.id, row);
      }
      row.item = item;
      nodes.push(row.element);
    }
  }
  nodes.push(loadHistoryButton);
  const previousScrollTop = speechicleList.scrollTop;
  placeTimelineNodes(nodes);
  speechicleList.scrollTop = previousScrollTop;

  if (focused && focusedItemId && document.activeElement !== focused) {
    const row = timelineRows.get(focusedItemId)?.element;
    const preferred = row?.querySelector<HTMLButtonElement>(
      `.${focusedControlClass ?? "speechicle-content"}`,
    );
    const fallback = row?.querySelector<HTMLButtonElement>(".queue-menu-button");
    (preferred?.disabled ? fallback : preferred)?.focus({ preventScroll: true });
  }
}

function createTimelineRow(item: TimelineItem): TimelineRow {
  const row = document.createElement("div");
  row.className = "speechicle-item";
  row.dataset.itemId = item.id;
  row.dataset.voice = item.voice;
  row.dataset.source = item.source ?? "";
  row.dataset.inbox = item.inbox ?? "";
  const isExpanded = item.id === expandedItemId;
  row.classList.add(`is-${item.kind}`);
  if (item.kind === "current") {
    row.setAttribute("aria-current", "true");
  }

  let dragHandle: HTMLButtonElement | null = null;
  if (item.kind !== "current") {
    dragHandle = document.createElement("button");
    dragHandle.className = "timeline-drag-handle";
    dragHandle.type = "button";
    dragHandle.title = item.kind === "history"
      ? "Drag to reorder History"
      : "Drag to reorder waiting speech";
    dragHandle.innerHTML = '<span aria-hidden="true"></span>';
    dragHandle.addEventListener("keydown", (event) => {
      if (item.kind === "history") {
        handleHistoryReorderKey(event, item.id);
      } else {
        handleQueueReorderKey(event, item.id);
      }
    });
    row.append(dragHandle);
  }

  const body = document.createElement("div");
  body.className = "speechicle-body";

  const speechicle = document.createElement("button");
  speechicle.className = "speechicle-content";
  speechicle.type = "button";

  const copy = document.createElement("div");
  copy.className = "queue-copy";
  const text = document.createElement("p");
  text.textContent = item.text;
  copy.append(text);
  speechicle.append(copy);

  const meta = document.createElement("div");
  meta.className = "queue-meta";
  const inlineVoice = document.createElement("button");
  inlineVoice.className = "speechicle-voice";
  inlineVoice.type = "button";
  inlineVoice.setAttribute("aria-haspopup", "listbox");
  inlineVoice.setAttribute("aria-expanded", "false");
  inlineVoice.setAttribute("aria-controls", voiceMenu.id);
  inlineVoice.addEventListener("click", () => {
    toggleMenu({ kind: "voice", itemId: item.id });
  });
  const source = document.createElement("span");
  source.className = "speechicle-source";
  source.textContent = item.source ?? "";
  source.classList.toggle("is-hidden", !item.source);
  const action = document.createElement("span");
  action.className = "speechicle-status";
  meta.append(inlineVoice, source, action);
  let reply: HTMLButtonElement | null = null;
  if (item.inbox) {
    reply = document.createElement("button");
    reply.type = "button";
    reply.className = "speechicle-reply";
    reply.title = `Reply to ${inboxLabel(item)}`;
    reply.setAttribute("aria-label", reply.title);
    reply.innerHTML = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M6.5 3 2 7l4.5 4M2 7h6a5 5 0 0 1 5 5" /></svg><span>Reply</span>';
    reply.addEventListener("click", () => openInboxReply(item));
    meta.append(reply);
  }
  body.append(speechicle, meta);

  const accessibleText = document.createElement("div");
  accessibleText.id = `speech-full-${item.id}`;
  accessibleText.className = "sr-only queue-full-text";
  accessibleText.hidden = !isExpanded;
  accessibleText.setAttribute("role", "region");
  accessibleText.textContent = item.text;
  speechicle.setAttribute("aria-controls", accessibleText.id);
  speechicle.setAttribute("aria-expanded", String(isExpanded));
  speechicle.addEventListener("click", (event) => {
    if (suppressedSpeechicleClicks.delete(speechicle)) {
      event.preventDefault();
      return;
    }
    if (event.detail <= 1) {
      toggleSpeechicleExpansion(item.id, event);
    }
  });
  // A double-click plays the row from its beginning, Current included
  speechicle.addEventListener("dblclick", (event) => {
    event.preventDefault();
    revertSpeechicleExpansion();
    void playTimelineItem(item, undefined, true);
  });

  const actions = document.createElement("div");
  actions.className = "speechicle-actions";
  const menuButton = document.createElement("button");
  menuButton.className = "queue-menu-button";
  menuButton.type = "button";
  menuButton.setAttribute("aria-haspopup", "dialog");
  menuButton.setAttribute("aria-expanded", "false");
  menuButton.innerHTML = '<span aria-hidden="true"></span>';
  menuButton.setAttribute("aria-controls", queueActionMenu.id);
  menuButton.addEventListener("click", () => {
    toggleMenu({ kind: "action", itemId: item.id });
  });
  actions.append(menuButton);
  row.classList.toggle("is-expanded", isExpanded);
  row.append(body, actions, accessibleText);
  return {
    item,
    element: row,
    content: speechicle,
    dragHandle,
    voice: inlineVoice,
    reply,
    status: action,
    menuButton,
    fullText: accessibleText,
    shownState: "",
  };
}

function updateTimelineRows(items: TimelineItem[]): void {
  const displayedWaitingRows = [
    ...speechicleList.querySelectorAll<HTMLElement>(".speechicle-item.is-waiting"),
  ];
  const displayedWaitingPositions = new Map(
    displayedWaitingRows.map((row, index) => [
      row.dataset.itemId,
      displayedWaitingRows.length - index,
    ]),
  );
  const pendingId = pendingTimelineMutation?.kind === "play" ||
      pendingTimelineMutation?.kind === "row"
    ? pendingTimelineMutation.item.id
    : null;
  const timelineCommandInFlight = commandPending || pendingTimelineMutation !== null;
  for (const item of items) {
    const row = timelineRows.get(item.id);
    if (!row) {
      continue;
    }
    const reference = itemReference(
      item,
      displayedWaitingPositions.get(item.id) ?? item.position,
    );
    const pending = item.id === pendingId ? pendingTimelineMutation : null;
    const failed = item.id === failedTimelineMutation?.id;
    const status = timelineAction(item, pending, failed);
    const state = JSON.stringify([
      reference, status, pending !== null, failed, timelineCommandInFlight,
    ]);
    if (state === row.shownState) {
      continue;
    }
    row.shownState = state;
    row.element.classList.toggle("is-pending", pending !== null);
    row.element.classList.toggle("is-error", failed);
    row.content.setAttribute("aria-busy", String(pending !== null));
    row.content.setAttribute(
      "aria-label",
      speechicleActionLabel(item, item.id === expandedItemId, reference),
    );
    if (row.dragHandle) {
      row.dragHandle.disabled = timelineCommandInFlight;
      row.dragHandle.setAttribute(
        "aria-label",
        `Reorder ${reference}. Drag, or use the arrow keys`,
      );
    }
    if (row.reply) {
      row.reply.disabled = timelineCommandInFlight;
    }
    row.menuButton.disabled = timelineCommandInFlight;
    row.menuButton.setAttribute("aria-label", `Actions for ${reference}`);
    row.menuButton.setAttribute("aria-busy", String(pending !== null));
    row.fullText.setAttribute("aria-label", `Full text for ${reference}`);
    row.voice.disabled = timelineCommandInFlight;
    row.voice.textContent = formatVoice(item.voice);
    row.voice.setAttribute("aria-label", `Voice for ${reference}`);
    row.status.textContent = status;
    row.status.classList.toggle("is-hidden", status === "");
  }
  const playbackMenuAction = queueActionMenu.querySelector<HTMLButtonElement>(
    ".queue-menu-action.is-playback",
  );
  if (playbackMenuAction) {
    playbackMenuAction.textContent = currentStatus.state === "paused" ? "Resume" : "Pause";
  }
  for (const action of queueActionMenu.querySelectorAll<HTMLButtonElement>(
    ".queue-menu-action",
  )) {
    action.disabled = timelineCommandInFlight;
  }
}

function showExpansion(row: TimelineRow): void {
  const expanded = row.item.id === expandedItemId;
  row.element.classList.toggle("is-expanded", expanded);
  row.content.setAttribute("aria-expanded", String(expanded));
  row.content.setAttribute("aria-label", speechicleActionLabel(row.item, expanded));
  row.fullText.hidden = !expanded;
}

function showExpandedItem(): void {
  for (const row of timelineRows.values()) {
    if (row.element.classList.contains("is-expanded") !== (row.item.id === expandedItemId)) {
      showExpansion(row);
    }
  }
}

// `restart` plays Current again from its beginning; without it, Current keeps its place, so selecting it while it
// plays or is paused changes nothing
async function playTimelineItem(
  item: TimelineItem,
  voice?: string,
  restart = false,
): Promise<void> {
  if (item.kind === "current" && !voice && !restart && currentStatus.state !== "stopped") {
    return;
  }
  await runTimelineMutation(
    {
      kind: "play",
      mutation: {
        type: "play",
        id: item.id,
        ...(voice ? { voice } : {}),
        ...(restart ? { restart: true as const } : {}),
      },
      item: voice ? { ...item, voice } : item,
      playbackState: "playing",
    },
    "Could not start selected speech. Try again.",
  );
}

async function moveWaitingItem(id: string, beforeId: string | null): Promise<void> {
  const item = visibleTimelineItems().find((entry) => entry.id === id);
  if (!item || item.kind !== "waiting") {
    return;
  }
  const reordered = moveSpeechicleItemBefore(currentStatus.queue, id, beforeId);
  if (reordered.every((item, index) => item.id === currentStatus.queue[index]?.id)) {
    return;
  }
  await runTimelineMutation(
    {
      kind: "row",
      mutation: { type: "move", section: "waiting", id, beforeId },
      item,
    },
    "Could not reorder waiting speech. Try again.",
  );
}

async function moveHistoryItem(id: string, beforeId: string | null): Promise<void> {
  const item = visibleTimelineItems().find((entry) => entry.id === id);
  if (!item || item.kind !== "history") {
    return;
  }
  const reordered = moveSpeechicleItemBefore(currentStatus.history, id, beforeId);
  if (reordered.every((item, index) => item.id === currentStatus.history[index]?.id)) {
    return;
  }
  await runTimelineMutation(
    {
      kind: "row",
      mutation: { type: "move", section: "history", id, beforeId },
      item,
    },
    "Could not reorder History speech. Try again.",
  );
}

async function archiveWaitingItem(id: string): Promise<void> {
  const item = visibleTimelineItems().find((entry) => entry.id === id);
  if (!item || !timelineRowActions(item.kind, currentStatus).archive) {
    return;
  }
  await runTimelineMutation(
    {
      kind: "row",
      mutation: { type: "archive", id },
      item,
    },
    "Could not move waiting speech to History. Try again.",
  );
}

async function deleteHistoryItem(id: string): Promise<void> {
  const item = currentStatus.history.find((entry) => entry.id === id);
  if (!item) {
    return;
  }
  await runTimelineMutation(
    {
      kind: "row",
      mutation: { type: "delete", id },
      item: { ...item, kind: "history", position: null },
    },
    "Could not delete speech from History. Try again.",
  );
}

async function runTimelineMutation(
  pending: PendingTimelineMutation,
  failureMessage: string,
): Promise<boolean> {
  if (timelineMutationBlocked()) {
    return false;
  }
  const { mutation } = pending;
  const failureId = pending.kind === "play" || pending.kind === "row"
    ? pending.item.id
    : null;
  const restoreTimelineFocus = pending.kind === "clear" &&
    document.activeElement === clearQueueButton;
  pendingTimelineMutation = pending;
  failedTimelineMutation = null;
  commandStatus.textContent = "";
  render(currentStatus);
  let committed = false;
  try {
    if (!desktopApi) {
      console.info("Demo timeline mutation requested", mutation);
      await new Promise((resolve) => window.setTimeout(resolve, 250));
      return true;
    }
    const result = await desktopApi.mutateTimeline(mutation);
    currentStatus = adoptTimelineSnapshot(currentStatus, result.snapshot);
    if (result.outcome === "rejected") {
      failedTimelineMutation = { id: failureId, type: mutation.type };
      commandStatus.textContent = failureMessage;
      console.error("Timeline mutation was rejected", result.error);
    } else if (result.outcome === "unconfirmed") {
      commandStatus.textContent = "Command result was unconfirmed. Speech state was refreshed.";
      console.error("Timeline mutation result was unconfirmed", result.error);
    } else {
      committed = true;
    }
  } catch (error) {
    console.error("Could not update the speech timeline", error);
    failedTimelineMutation = { id: failureId, type: mutation.type };
    commandStatus.textContent = error instanceof Error &&
        error.message.includes("Engine protocol error")
      ? "The app and speech engine returned incompatible data. Restart or reinstall Super Speech."
      : failureMessage;
  } finally {
    pendingTimelineMutation = null;
    renderedTimelineKey = null;
    render(currentStatus);
    if (restoreTimelineFocus) {
      speechicleList.focus({ preventScroll: true });
    }
  }
  return committed;
}

function showStatus(status: RuntimeStatus): void {
  render(adoptTimelineSnapshot(currentStatus, status));
  if (!versionsRequested && status.state !== "loading") {
    // Asking for the engine's version starts a process, so let the engine start first
    versionsRequested = true;
    void showVersions();
  }
}

async function refreshStatus(): Promise<void> {
  if (!desktopApi) {
    render(currentStatus);
    return;
  }
  try {
    showStatus(await desktopApi.getStatus());
  } catch (error) {
    console.error("Could not read Super Speech status", error);
    render(adoptTimelineSnapshot(currentStatus, {
      ...currentStatus,
      state: "stopped",
      engine_running: false,
    }));
    statusLabel.textContent = "Disconnected";
    statusLive.textContent = "Disconnected";
  }
}

async function showVersions(): Promise<void> {
  try {
    const { app, engine } = await desktopApi!.getVersions();
    versionLabel.textContent = `App ${app} | Engine ${engine}`;
  } catch {
    versionLabel.textContent = "App unavailable | Engine unavailable";
  }
}

async function runPlaybackAction(): Promise<void> {
  const action = playbackAction(
    playbackPresentation(currentStatus, pendingPlaybackForPresentation()).state,
  );
  if (
    commandPending ||
    (pendingTimelineMutation && pendingTimelineMutation.kind !== "play") ||
    timelinePointerDrag ||
    action === "inactive"
  ) {
    return;
  }
  const paused = action === "pause";
  commandPending = true;
  commandStatus.textContent = "";
  render(currentStatus);
  const pendingPlay = pendingTimelineMutation?.kind === "play"
    ? pendingTimelineMutation
    : null;
  try {
    if (action === "setup") {
      await desktopApi?.openSetup();
    } else if (desktopApi) {
      const status = await desktopApi.setPaused(paused);
      if (pendingPlay && pendingTimelineMutation === pendingPlay) {
        pendingPlay.playbackState = paused ? "paused" : "playing";
      }
      render(adoptTimelineSnapshot(currentStatus, status));
    } else {
      const state = playbackStateForBoundary(currentStatus.current !== null, paused);
      render({ ...currentStatus, state });
    }
  } catch (error) {
    if (action === "setup") {
      console.error("Could not open the setup guide", error);
    } else {
      console.error("Could not change playback state", error);
      commandStatus.textContent = paused
        ? "Could not pause speech. Try again."
        : "Could not resume speech. Try again.";
    }
  } finally {
    commandPending = false;
    render(currentStatus);
  }
}

function closeComposer(restoreFocus: boolean): void {
  if (!composerOpen || composerSending) {
    return;
  }
  if (openMenu?.kind === "composer-voice" || openMenu?.kind === "composer-inbox") {
    setOpenMenu(null);
  }
  composerOpen = false;
  render(currentStatus);
  if (restoreFocus) {
    (playbackCollapsed ? playbackSecondaryActionButton : currentText).focus({
      preventScroll: true,
    });
  }
}

playbackButton.addEventListener("click", () => void runPlaybackAction());
playbackToggle.addEventListener("click", () => {
  if (playbackExpanded) {
    setPlaybackExpanded(false);
    setPlaybackCollapsed(true);
  } else {
    setPlaybackCollapsed(!playbackCollapsed);
  }
  render(currentStatus);
});
playbackSecondaryActionButton.addEventListener("click", () => {
  const action = playbackSecondaryActionButton.dataset.action;
  if (action === "expand" && playbackCopy.dataset.expandable === "true") {
    setPlaybackExpanded(true);
    render(currentStatus);
  } else if (action === "compose") {
    if (composerOpen) {
      closeComposer(true);
    } else {
      openComposer();
    }
  }
});

composerText.addEventListener("input", () => {
  composerStatus.textContent = "";
  renderComposerControls();
});
composerVoice.addEventListener("click", () => {
  toggleMenu({ kind: "composer-voice" });
});
composerInbox.addEventListener("click", () => toggleMenu({ kind: "composer-inbox" }));
defaultVoiceButton.addEventListener("click", () => toggleMenu({ kind: "default-voice" }));
settingsPanel.addEventListener("toggle", () => {
  if (!settingsPanel.matches(":popover-open") && openMenu?.kind === "default-voice") {
    setOpenMenu(null);
  }
});
loadHistoryButton.addEventListener("click", async () => {
  if (!desktopApi || historyLoading || timelineMutationBlocked()) {
    return;
  }
  historyLoading = true;
  commandStatus.textContent = "";
  render(currentStatus);
  try {
    const snapshot = await desktopApi.loadHistory(currentStatus.history.length + 50);
    render(adoptTimelineSnapshot(currentStatus, snapshot));
  } catch {
    commandStatus.textContent = "Could not load older speech. Try again.";
  } finally {
    historyLoading = false;
    render(currentStatus);
  }
});

speechComposer.addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = composerText.value.trim();
  if (!text || composerSending || timelineMutationBlocked()) {
    return;
  }
  composerStatus.textContent = "";
  if (composerInboxId) {
    if (!desktopApi) {
      return;
    }
    composerSending = true;
    renderComposerControls();
    try {
      await desktopApi.sendInboxMessage(composerInboxId, text);
      composerText.value = "";
      composerStatus.textContent = "Reply sent";
    } catch {
      composerStatus.textContent = "Could not send. Your message is still here.";
    } finally {
      composerSending = false;
      renderComposerControls();
    }
    return;
  }
  const committed = await runTimelineMutation(
    {
      kind: "enqueue",
      mutation: {
        type: "enqueue",
        text,
        voice: composerVoiceId,
        source: MANUAL_SOURCE,
      },
    },
    "Could not add speech. Try again.",
  );
  if (committed) {
    composerOpen = false;
    composerText.value = "";
    render(currentStatus);
  }
});

inboxReplyText.addEventListener("input", renderInboxReplyControls);
inboxReplyCancel.addEventListener("click", closeInboxReply);
inboxReplyClose.addEventListener("click", closeInboxReply);
inboxReplyDialog.addEventListener("cancel", (event) => {
  if (inboxReplyPending) {
    event.preventDefault();
  }
});
inboxReplyDialog.addEventListener("close", () => {
  inboxReplyItemId = null;
  inboxReplyText.value = "";
  inboxReplyStatus.textContent = "";
});
inboxReplyForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const speechicleId = inboxReplyItemId;
  const text = inboxReplyText.value.trim();
  if (!speechicleId || !text || inboxReplyPending || !desktopApi) {
    return;
  }
  inboxReplyPending = true;
  inboxReplyStatus.textContent = "";
  renderInboxReplyControls();
  try {
    await desktopApi.sendInboxMessage(speechicleId, text);
    inboxReplyDialog.close();
  } catch {
    inboxReplyStatus.textContent = "Could not send. Try again.";
  } finally {
    inboxReplyPending = false;
    renderInboxReplyControls();
  }
});

playbackCopy.addEventListener("click", () => {
  if (playbackCopy.dataset.expandable === "true") {
    setPlaybackExpanded(!playbackExpanded);
    render(currentStatus);
  }
});
currentText.addEventListener("click", () => {
  if (currentText.dataset.composable === "true") {
    openComposer();
  }
});
playbackCopy.addEventListener("keydown", (event) => {
  if (event.target === playbackCopy && (event.key === "Enter" || event.key === " ")) {
    event.preventDefault();
    playbackCopy.click();
  }
});
currentText.addEventListener("keydown", (event) => {
  if (event.target === currentText && (event.key === "Enter" || event.key === " ")) {
    event.preventDefault();
    currentText.click();
  }
});

clearQueueButton.addEventListener("click", async () => {
  if (!currentStatus.current && currentStatus.queue.length === 0) {
    return;
  }
  await runTimelineMutation(
    { kind: "clear", mutation: { type: "clear" } },
    "Could not clear speech. Try again.",
  );
});

requiredElement<HTMLButtonElement>("minimize-button").addEventListener("click", () => {
  void desktopApi?.minimize();
});

const maximizeButton = requiredElement<HTMLButtonElement>("maximize-button");
function renderMaximizedState(maximized: boolean): void {
  document.body.classList.toggle("is-maximized", maximized);
  maximizeButton.classList.toggle("is-maximized", maximized);
  maximizeButton.setAttribute("aria-label", maximized ? "Restore" : "Maximize");
}

maximizeButton.addEventListener("click", () => {
  void desktopApi?.toggleMaximize();
});
desktopApi?.onMaximizedChange(renderMaximizedState);

requiredElement<HTMLButtonElement>("hide-button").addEventListener("click", () => {
  void desktopApi?.hide();
});

let preparedItemId: string | null = null;
let prepareTimer: number | undefined;

/** Have the engine render a row's start before the user asks to hear it */
function prepareSpeech(event: Event, delay: number): void {
  window.clearTimeout(prepareTimer);
  const id = event.target instanceof Element
    ? event.target.closest<HTMLElement>(".speechicle-item.is-history")?.dataset.itemId
    : undefined;
  if (!id || id === preparedItemId) {
    return;
  }
  prepareTimer = window.setTimeout(() => {
    preparedItemId = id;
    void desktopApi?.prepareSpeech(id);
  }, delay);
}

speechicleList.addEventListener("pointerover", (event) => prepareSpeech(event, PREPARE_AFTER_MS));
speechicleList.addEventListener("pointerdown", (event) => prepareSpeech(event, 0));
speechicleList.addEventListener("focusin", (event) => prepareSpeech(event, PREPARE_AFTER_MS));

function cancelTransientInteractions(): void {
  cancelTimelinePointerDrag();
  cancelSpeechiclePointerGesture();
  settleSpeechicleExpansion();
  setOpenMenu(null);
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    cancelTransientInteractions();
  } else {
    void refreshStatus();
  }
});
window.addEventListener("focus", () => void refreshStatus());

speechicleList.addEventListener("pointerdown", (event) => {
  const target = event.target;
  if (!(target instanceof Element)) {
    return;
  }
  const handle = target.closest<HTMLButtonElement>(".timeline-drag-handle");
  const row = handle?.closest<HTMLElement>(
    ".speechicle-item.is-waiting, .speechicle-item.is-history",
  );
  const id = row?.dataset.itemId;
  if (handle && row && id) {
    beginTimelinePointerDrag(
      event,
      id,
      row,
      handle,
      row.classList.contains("is-history") ? "history" : "waiting",
    );
    return;
  }
  const speechicle = target.closest<HTMLButtonElement>(".speechicle-content");
  if (speechicle && speechicleList.contains(speechicle)) {
    beginSpeechiclePointerGesture(event, speechicle);
  }
});
speechicleList.addEventListener("scroll", () => {
  if (openMenu?.kind === "action" || openMenu?.kind === "voice") {
    setOpenMenu(openMenu);
  }
}, { passive: true });
voiceMenu.addEventListener("keydown", (event) => {
  const options = [
    ...voiceMenu.querySelectorAll<HTMLButtonElement>(".voice-menu-option:not(:disabled)"),
  ];
  const currentIndex = options.findIndex((option) => option === document.activeElement);
  let nextIndex: number | null = null;
  if (event.key === "ArrowDown") {
    nextIndex = (currentIndex + 1) % options.length;
  } else if (event.key === "ArrowUp") {
    nextIndex = (currentIndex - 1 + options.length) % options.length;
  } else if (event.key === "Home") {
    nextIndex = 0;
  } else if (event.key === "End") {
    nextIndex = options.length - 1;
  }
  if (nextIndex !== null && options[nextIndex]) {
    event.preventDefault();
    options[nextIndex].focus();
  }
});
window.addEventListener("pointermove", updateTimelinePointerDrag, true);
window.addEventListener("pointermove", updateSpeechiclePointerGesture, true);
window.addEventListener("pointerup", (event) => {
  finishTimelinePointerDrag(event, true);
  finishSpeechiclePointerGesture(event);
}, true);
window.addEventListener("pointercancel", (event) => {
  finishTimelinePointerDrag(event, false);
  cancelSpeechiclePointerGesture(event.pointerId);
}, true);
speechicleList.addEventListener("lostpointercapture", (event) => {
  if (timelinePointerDrag?.state.pointerId === event.pointerId) {
    cancelTimelinePointerDrag();
  }
});
window.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    if (openMenu) {
      event.preventDefault();
      closeMenu(true);
      return;
    }
    // Let native dialogs and popovers close without dismissing the editor behind them
    if (inboxReplyDialog.open || settingsPanel.matches(":popover-open")) {
      return;
    }
    cancelTimelinePointerDrag();
    closeComposer(true);
    if (playbackExpanded) {
      setPlaybackExpanded(false);
      render(currentStatus);
      (playbackCollapsed ? playbackSecondaryActionButton : playbackCopy).focus({
        preventScroll: true,
      });
    }
  }
});
document.addEventListener("pointerdown", (event) => {
  const target = event.target;
  if (!(target instanceof Element)) {
    return;
  }
  const isInComposerVoiceMenu = (openMenu?.kind === "composer-voice" || openMenu?.kind === "composer-inbox") &&
    target.closest("#voice-menu");
  if (
    composerOpen &&
    !target.closest("#speech-composer, #playback-secondary-action, #playback-toggle") &&
    !isInComposerVoiceMenu
  ) {
    closeComposer(false);
  }
  const openMenuSelector = openMenu?.kind === "action"
    ? ".speechicle-actions, #queue-action-menu"
    : openMenu?.kind === "voice"
      ? ".speechicle-voice, #voice-menu"
      : openMenu?.kind === "composer-voice" || openMenu?.kind === "composer-inbox"
        ? "#speech-composer, #voice-menu"
        : openMenu?.kind === "default-voice" ? "#default-voice, #voice-menu"
        : null;
  if (openMenuSelector && !target.closest(openMenuSelector)) {
    setOpenMenu(null);
  }
}, true);
window.addEventListener("blur", () => {
  cancelTransientInteractions();
  closeComposer(false);
});

render(currentStatus);
if (desktopApi) {
  desktopApi.onStatusChange(showStatus);
  // Changes arrive on their own; this only catches one that was missed
  window.setInterval(() => void refreshStatus(), STATUS_CHECK_MS);
} else {
  versionLabel.textContent = "App demo | Engine demo";
}
void refreshStatus();
