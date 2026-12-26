import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import {
  ARCHIVED_VOICE_IDS,
  ENGINE_STATUS_VERSION,
  INITIAL_STATUS,
  PLAYBACK_COLLAPSED_STORAGE_KEY,
  VOICE_OPTIONS,
  adoptTimelineSnapshot,
  clearedTimeline,
  compatibleEngineIsRunning,
  currentPieceSegments,
  defaultComposerVoice,
  engineProcessIsLive,
  isSpeechicleId,
  isWaitingForQuiet,
  silentCurrentLabel,
  moveSpeechicleItemBefore,
  mutationResultMatchesRequest,
  ownedEngineRestartReason,
  parsePlaybackCollapsed,
  playbackCollapsedMeta,
  playbackPresentation,
  playbackSecondaryAction,
  playbackStateForBoundary,
  parseEngineStatus,
  parseEngineProcessStatus,
  parseTimelineMutation,
  parseTimelineMutationResult,
  runtimeStatusForMutationSnapshot,
  runtimeStatusFromEngine,
  runtimeStateForSnapshot,
  selectableVoiceOptions,
  shownStatusKey,
  replyTargets,
  statusAfterTransientRead,
  statusForEngineProcess,
  timelineItems,
  timelineRowActions,
  type EngineStatus,
  type RuntimeStatus,
} from "./runtime.ts";

function speechicleId(value: number): string {
  return `sp_${value.toString(16).padStart(32, "0")}`;
}

test("manual defaults use a selectable voice and fall back to Heart", () => {
  assert.equal(defaultComposerVoice(null, false), "af_heart");
  assert.equal(defaultComposerVoice("missing", false), "af_heart");
  assert.equal(defaultComposerVoice("af_nicole", false), "af_heart");
  assert.equal(defaultComposerVoice("af_nicole", true), "af_nicole");
  assert.equal(defaultComposerVoice("piper_alba", false), "piper_alba");
});

test("reply destinations deduplicate inboxes without merging distinct agent paths", () => {
  const rows = [
    { id: speechicleId(1), text: "a", voice: "af_heart", inbox: "C:\\Tasks\\one.jsonl" },
    { id: speechicleId(2), text: "b", voice: "af_heart", inbox: "c:/tasks/ONE.jsonl" },
    { id: speechicleId(3), text: "c", voice: "af_heart", inbox: "/tasks/One.jsonl" },
    { id: speechicleId(4), text: "d", voice: "af_heart", inbox: "/tasks/one.jsonl" },
    { id: speechicleId(5), text: "e", voice: "af_heart" },
  ];
  assert.deepEqual(replyTargets(rows).map(({ id }) => id), [rows[0].id, rows[2].id, rows[3].id]);
});

test("Alba, Chotu, Phonon, and Windows work in both new speech and voice-change commands", () => {
  const chotu = selectableVoiceOptions(true).map(([id]) => id).filter(id => id.startsWith("chotu_"));
  assert.equal(chotu.length, 8);
  for (const voice of [...chotu, "piper_alba", "phonon_default", "win_default"]) {
    const enqueue = { type: "enqueue", text: "Hello", voice };
    const play = { type: "play", id: speechicleId(1), voice };
    assert.deepEqual(parseTimelineMutation(enqueue), enqueue);
    assert.deepEqual(parseTimelineMutation(play), play);
  }
  for (const voice of ["chotu_unknown", "piper_unknown", "phonon_easton", "win_zira"]) {
    assert.equal(parseTimelineMutation({ type: "enqueue", text: "Hello", voice }), null);
  }
});

const status: EngineStatus = {
  version: ENGINE_STATUS_VERSION,
  timeline_revision: 3,
  state: "stopped",
  updated_at: 1,
  engine_pid: 41,
  current: null,
  queue_count: 0,
  queue: [],
  history_count: 0,
  history: [],
};

function liveRuntime(overrides: Partial<RuntimeStatus> = {}): RuntimeStatus {
  return {
    ...status,
    state: "idle",
    engine_running: true,
    installed: true,
    ...overrides,
  };
}

function currentItem(
  value: number,
  overrides: Partial<NonNullable<EngineStatus["current"]>> = {},
): NonNullable<EngineStatus["current"]> {
  return {
    id: speechicleId(value),
    text: "Current",
    voice: "af_heart",
    piece: 0,
    piece_count: 1,
    piece_start: null,
    piece_end: null,
    elapsed_seconds: 0,
    ...overrides,
  };
}

test("Current offers Play and Delete while it waits for quiet", () => {
  const speaking = liveRuntime({ state: "playing", current: currentItem(1) });
  const held = { ...speaking, waiting_for_quiet: true as const };
  assert.deepEqual(timelineRowActions("current", held), { play: true, restart: true, archive: true });
  assert.equal(timelineRowActions("current", speaking).archive, false);
  assert.equal(timelineRowActions("current", speaking).play, false);
  assert.equal(timelineRowActions("current", { ...held, state: "paused" }).play, false);
});

test("Current is called Preparing until its first piece plays", () => {
  const preparing = runtimeStatusFromEngine(
    parseEngineStatus({ ...status, state: "playing", current: { ...currentItem(1), piece: 0 } }),
    { state: "playing", updated_at: 1, engine_pid: 41, engine_running: true, installed: true },
  );
  assert.equal(silentCurrentLabel(preparing), "Preparing");
  assert.equal(silentCurrentLabel({ ...preparing, state: "paused" }), null);
  assert.equal(
    silentCurrentLabel({ ...preparing, current: { ...preparing.current!, piece: 1 } }),
    null,
  );
});

test("the window learns from the engine status that Current waits for quiet", () => {
  const written = {
    ...status,
    state: "playing",
    current: currentItem(1),
    waiting_for_quiet: true,
  };
  const process = {
    state: "playing" as const,
    updated_at: 1,
    engine_pid: 41,
    engine_running: true,
    installed: true,
  };

  const shown = runtimeStatusFromEngine(parseEngineStatus(written), process);

  assert.deepEqual(shown, { ...written, ...process });
  assert.equal(isWaitingForQuiet(shown), true);
  assert.equal(silentCurrentLabel(shown), "Waiting for quiet");
  const speaking = { ...written, waiting_for_quiet: undefined };
  assert.equal(
    isWaitingForQuiet(runtimeStatusFromEngine(parseEngineStatus(speaking), process)),
    false,
  );
});

test("without an engine status the window shows an empty timeline", () => {
  const process = {
    state: "stopped" as const,
    updated_at: 0,
    engine_pid: null,
    engine_running: false,
    installed: true,
  };

  assert.deepEqual(runtimeStatusFromEngine(null, process), {
    ...status,
    ...process,
    timeline_revision: 0,
  });
});

test("archives only registered voices", () => {
  assert.deepEqual(
    [...ARCHIVED_VOICE_IDS],
    ["af_nicole", "am_adam", "am_eric", "am_fenrir", "am_puck",
      "chotu_af_nicole", "chotu_am_adam", "chotu_am_fenrir"],
  );
  const registered = new Set<string>(VOICE_OPTIONS.map(([id]) => id));
  assert.equal([...ARCHIVED_VOICE_IDS].every((id) => registered.has(id)), true);
  const defaultIds = selectableVoiceOptions(false).map(([id]) => id);
  assert.equal(defaultIds.some((id) => ARCHIVED_VOICE_IDS.has(id)), false);
  assert.equal(selectableVoiceOptions(true).length, VOICE_OPTIONS.length);
  assert.equal(
    selectableVoiceOptions(false, "af_nicole").some(([id]) => id === "af_nicole"),
    true,
  );
});

test("matches the shared engine status protocol corpus", () => {
  const corpus = JSON.parse(
    readFileSync(
      new URL("../../tests/fixtures/status_protocol.json", import.meta.url),
      "utf8",
    ),
  ) as { valid: unknown[]; invalid: unknown[] };

  assert.equal(corpus.valid.every((item) => parseEngineStatus(item) !== null), true);
  assert.equal(corpus.invalid.every((item) => parseEngineStatus(item) === null), true);
});

test("accepts status from the current engine process", () => {
  assert.equal(statusForEngineProcess(status, 41), status);
});

test("ignores status from a previous engine process", () => {
  assert.equal(statusForEngineProcess(status, 42), null);
});

test("ignores status until the new engine has published its process ID", () => {
  assert.equal(statusForEngineProcess(status, undefined), null);
});

test("requires a live process and a fresh heartbeat or status", () => {
  const process = { updated_at: 100, engine_pid: 41 };
  assert.equal(engineProcessIsLive(process, true, () => false, 101), false);
  assert.equal(engineProcessIsLive(process, false, () => true, 101), true);
  assert.equal(engineProcessIsLive(process, true, () => true, 1_000), true);
  assert.equal(engineProcessIsLive(process, false, () => true, 400), false);
});

test("restarts an owned engine that hangs after becoming ready", () => {
  const health = {
    startedAtMs: 1_000,
    ready: true,
    statusUpdatedAtSeconds: 2,
  };
  assert.equal(ownedEngineRestartReason(health, 31_999, 120_000, 30_000), null);
  assert.equal(
    ownedEngineRestartReason(health, 32_000, 120_000, 30_000),
    "became unresponsive",
  );
  assert.equal(
    ownedEngineRestartReason(
      { ...health, statusUpdatedAtSeconds: 59 },
      60_000,
      120_000,
      30_000,
    ),
    null,
  );
});

test("gives an owned engine its full startup allowance", () => {
  const starting = {
    startedAtMs: 1_000,
    ready: false,
    statusUpdatedAtSeconds: null,
  };
  assert.equal(ownedEngineRestartReason(starting, 120_999, 120_000, 30_000), null);
  assert.equal(
    ownedEngineRestartReason(starting, 121_000, 120_000, 30_000),
    "did not finish starting",
  );
});

test("a stopped engine cannot be presented as active because work is queued", () => {
  assert.equal(runtimeStateForSnapshot(true, false, "playing"), "stopped");
  assert.equal(runtimeStateForSnapshot(true, true, "playing"), "playing");
  assert.equal(runtimeStateForSnapshot(false, false, undefined), "setup_required");
});

test("a supervised restart stays loading before its replacement process is live", () => {
  assert.equal(runtimeStateForSnapshot(true, false, "loading"), "loading");
});

test("an incompatible external engine cannot leave the app loading forever", () => {
  assert.equal(compatibleEngineIsRunning(null, true), false);
  assert.equal(compatibleEngineIsRunning(status, true), true);
  assert.equal(compatibleEngineIsRunning(status, false), false);
});

test("accepts a complete current-version status", () => {
  assert.equal(ENGINE_STATUS_VERSION, 23);
  assert.equal(parseEngineStatus(status), status);
});

test("accepts only normalized absolute inbox paths in status rows", () => {
  const item = {
    id: speechicleId(1),
    text: "Earlier",
    voice: "af_heart",
  };
  const withInbox = (inbox: string) => ({
    ...status,
    history_count: 1,
    history: [{ ...item, inbox }],
  });

  assert.notEqual(parseEngineStatus(withInbox("C:\\Users\\agent\\inbox.jsonl")), null);
  assert.notEqual(parseEngineStatus(withInbox("/Users/agent/inbox.jsonl")), null);
  assert.equal(parseEngineStatus(withInbox("relative/inbox.jsonl")), null);
  assert.equal(parseEngineStatus(withInbox("C:\\inbox\n.jsonl")), null);
});

test("accepts unreadable Current only as one empty piece", () => {
  const unreadable = currentItem(80, { text: "" });
  const snapshot = { ...status, state: "playing", current: unreadable };
  assert.deepEqual(parseEngineStatus(snapshot), snapshot);
  assert.equal(
    parseEngineStatus({ ...snapshot, current: { ...unreadable, piece_count: 0 } }),
    null,
  );
});

test("requires a nonnegative integer timeline revision", () => {
  assert.equal(parseEngineStatus({ ...status, timeline_revision: -1 }), null);
  assert.equal(parseEngineStatus({ ...status, timeline_revision: 1.5 }), null);
  const { timeline_revision: _revision, ...missingRevision } = status;
  assert.equal(parseEngineStatus(missingRevision), null);
});

test("accepts only stable public Speechicle IDs", () => {
  assert.equal(isSpeechicleId(speechicleId(1)), true);
  assert.equal(isSpeechicleId("sp_0123456789abcdef0123456789abcdef"), true);
  assert.equal(isSpeechicleId("sp_0123456789ABCDEF0123456789ABCDEF"), false);
  assert.equal(isSpeechicleId("001-af_heart-say"), false);
  assert.equal(isSpeechicleId("sp_1234"), false);
});

test("rejects invalid IDs and internal filenames in public status rows", () => {
  const valid = {
    id: speechicleId(1),
    text: "Earlier",
    voice: "af_heart",
  };
  assert.equal(
    parseEngineStatus({ ...status, history_count: 1, history: [{ ...valid, id: "old-name" }] }),
    null,
  );
  assert.equal(
    parseEngineStatus({
      ...status,
      history_count: 1,
      history: [{ ...valid, filename: "001-af_heart-say.txt" }],
    }),
    null,
  );
});

test("keeps the last status through a transient read failure", () => {
  assert.equal(statusAfterTransientRead(null, status), status);
  assert.equal(statusAfterTransientRead(null, null), null);
  assert.equal(statusAfterTransientRead(status, null), status);
  assert.equal(
    statusAfterTransientRead({ ...status, version: ENGINE_STATUS_VERSION - 1 }, status),
    null,
  );
});

test("rejects an older status while retaining its process metadata", () => {
  const older = { ...status, version: ENGINE_STATUS_VERSION - 1 };
  assert.equal(parseEngineStatus(older), null);
  assert.deepEqual(parseEngineProcessStatus(older), {
    engine_pid: status.engine_pid,
    updated_at: status.updated_at,
  });
});

test("rejects a partial current-version status instead of inventing missing fields", () => {
  const { history: _history, ...partial } = status;
  assert.equal(parseEngineStatus(partial), null);
});

test("rejects a status whose waiting count disagrees with its queue", () => {
  assert.equal(parseEngineStatus({ ...status, queue_count: 1 }), null);
});

test("rejects waiting speech without a playback-boundary item", () => {
  const waiting = {
    id: speechicleId(2),
    text: "Waiting",
    voice: "af_heart",
  };
  assert.equal(
    parseEngineStatus({ ...status, state: "playing", queue_count: 1, queue: [waiting] }),
    null,
  );
});

test("rejects playback states that contradict the boundary", () => {
  const current = currentItem(1);
  assert.notEqual(parseEngineStatus({ ...status, state: "holding" }), null);
  assert.equal(parseEngineStatus({ ...status, state: "playing" }), null);
  assert.equal(parseEngineStatus({ ...status, state: "paused" }), null);
  assert.equal(parseEngineStatus({ ...status, state: "idle", current }), null);
  assert.equal(parseEngineStatus({ ...status, state: "holding", current }), null);
});

test("rejects duplicate active rows", () => {
  const current = currentItem(1);
  assert.equal(
    parseEngineStatus({
      ...status,
      state: "playing",
      current,
      queue_count: 1,
      queue: [current],
    }),
    null,
  );
});

test("rejects duplicate IDs across active speech and History", () => {
  const current = currentItem(1);
  const waiting = {
    id: speechicleId(2),
    text: "Waiting",
    voice: "af_heart",
  };
  for (const duplicate of [current, waiting]) {
    assert.equal(
      parseEngineStatus({
        ...status,
        state: "playing",
        current,
        queue_count: 1,
        queue: [waiting],
        history_count: 1,
        history: [duplicate],
      }),
      null,
    );
  }
});

test("rejects impossible piece ranges and History totals", () => {
  const current = currentItem(1, {
    text: "Hello world",
    piece: 1,
    piece_start: 0,
    piece_end: 5,
  });
  const valid = { ...status, state: "playing", current };
  assert.notEqual(parseEngineStatus(valid), null);
  assert.equal(
    parseEngineStatus({ ...valid, current: { ...current, piece_start: null } }),
    null,
  );
  assert.equal(
    parseEngineStatus({ ...valid, current: { ...current, piece_end: 99 } }),
    null,
  );
  assert.equal(parseEngineStatus({ ...status, history_count: -1 }), null);
  assert.equal(parseEngineStatus({ ...status, history_count: 0.5 }), null);
  const history = [{ id: speechicleId(2), text: "Earlier", voice: "af_heart" }];
  assert.equal(parseEngineStatus({ ...status, history_count: 0, history }), null);
  assert.equal(
    parseEngineStatus({ ...status, history_count: 2, history: [history[0], history[0]] }),
    null,
  );
});

test("extracts the current Unicode piece with code-point offsets", () => {
  const item = currentItem(1, {
    text: "😀 First. Second.",
    piece: 2,
    piece_count: 2,
    piece_start: 9,
    piece_end: 16,
  });
  assert.deepEqual(currentPieceSegments(item), {
    before: "😀 First. ",
    current: "Second.",
    after: "",
  });
});

test("preserves only work-free playback states without active speech", () => {
  const waiting = {
    id: speechicleId(2),
    text: "Waiting",
    voice: "af_heart",
  };

  for (const state of ["idle", "paused", "playing"] as const) {
    assert.deepEqual(
      playbackPresentation({ ...status, state }, null),
      { state: "idle", item: null },
    );
  }
  assert.deepEqual(
    playbackPresentation({ ...status, state: "holding" }, null),
    { state: "holding", item: null },
  );
  assert.deepEqual(
    playbackPresentation({
      ...status,
      state: "idle",
      queue_count: 1,
      queue: [waiting],
    }, null),
    { state: "idle", item: null },
  );
});

test("derives playback state from one current boundary and pause intent", () => {
  assert.equal(playbackStateForBoundary(false, false), "idle");
  assert.equal(playbackStateForBoundary(false, true), "holding");
  assert.equal(playbackStateForBoundary(true, false), "playing");
  assert.equal(playbackStateForBoundary(true, true), "paused");
});

test("pending Play overrides stale paused and stopped snapshots", () => {
  const selected = {
    id: speechicleId(7),
    text: "Selected",
    voice: "bm_fable",
  };

  for (
    const [snapshotState, pendingState] of [
      ["paused", "playing"],
      ["stopped", "playing"],
    ] as const
  ) {
    const pending = { item: selected, state: pendingState };
    assert.deepEqual(
      playbackPresentation({ ...status, state: snapshotState }, pending),
      pending,
    );
  }
});

test("projects Clear directly to an idle timeline without changing row order", () => {
  const current = currentItem(2);
  const next = { id: speechicleId(3), text: "Next", voice: "af_heart" };
  const newest = { id: speechicleId(4), text: "Newest", voice: "af_heart" };
  const earlier = { id: speechicleId(1), text: "Earlier", voice: "af_heart" };

  const cleared = clearedTimeline(liveRuntime({
    state: "paused",
    current,
    queue_count: 2,
    queue: [next, newest],
    history_count: 1,
    history: [earlier],
  }));

  assert.equal(cleared.state, "idle");
  assert.equal(cleared.current, null);
  assert.deepEqual(cleared.queue, []);
  assert.equal(cleared.history_count, 4);
  assert.deepEqual(
    cleared.history.map(({ id }) => id),
    [newest.id, next.id, current.id, earlier.id],
  );
});

test("keeps newest waiting speech above current speech and history", () => {
  const current = currentItem(2, {
    text: "Now",
    piece: 1,
    piece_start: 0,
    piece_end: 3,
  });
  const next = { ...current, id: speechicleId(3), text: "Next" };
  const newest = { ...current, id: speechicleId(4), text: "Newest" };
  const earlier = { ...current, id: speechicleId(1), text: "Earlier" };

  assert.deepEqual(
    timelineItems({ current, queue: [next, newest], history: [earlier] }),
    [
      {
        id: newest.id,
        text: newest.text,
        voice: newest.voice,
        kind: "waiting",
        position: 2,
      },
      {
        id: next.id,
        text: next.text,
        voice: next.voice,
        kind: "waiting",
        position: 1,
      },
      {
        id: current.id,
        text: current.text,
        voice: current.voice,
        kind: "current",
        position: null,
      },
      {
        id: earlier.id,
        text: earlier.text,
        voice: earlier.voice,
        kind: "history",
        position: null,
      },
    ],
  );
});

test("keeps row order stable when current speech enters history", () => {
  const current = currentItem(2, {
    text: "Now",
    piece: 1,
    piece_start: 0,
    piece_end: 3,
  });
  const next = { ...current, id: speechicleId(3), text: "Next" };
  const newest = { ...current, id: speechicleId(4), text: "Newest" };
  const earlier = { ...current, id: speechicleId(1), text: "Earlier" };
  const before = timelineItems({ current, queue: [next, newest], history: [earlier] });
  const after = timelineItems({
    current: next,
    queue: [newest],
    history: [current, earlier],
  });

  assert.deepEqual(
    before.map(({ id }) => id),
    after.map(({ id }) => id),
  );
});

test("moves a Speechicle before a stable ID or to the end", () => {
  const items = [{ id: "one" }, { id: "two" }, { id: "three" }];

  assert.deepEqual(
    moveSpeechicleItemBefore(items, "three", "one").map(({ id }) => id),
    ["three", "one", "two"],
  );
  assert.deepEqual(
    moveSpeechicleItemBefore(items, "one", null).map(({ id }) => id),
    ["two", "three", "one"],
  );
  assert.deepEqual(
    moveSpeechicleItemBefore(items, "two", "missing").map(({ id }) => id),
    ["one", "two", "three"],
  );
});

test("validates every timeline mutation variant", () => {
  const id = speechicleId(8);
  const beforeId = speechicleId(9);
  const mutations = [
    { type: "enqueue", text: "Pasted article", voice: "af_heart", source: "Manual" },
    { type: "play", id },
    { type: "play", id, voice: "bm_fable" },
    { type: "play", id, restart: true },
    { type: "move", section: "waiting", id, beforeId },
    { type: "move", section: "history", id, beforeId: null },
    { type: "archive", id },
    { type: "delete", id },
    { type: "clear" },
  ];
  for (const mutation of mutations) {
    assert.deepEqual(parseTimelineMutation(mutation), mutation);
  }

  assert.deepEqual(
    parseTimelineMutation({
      type: "enqueue",
      text: "Speech",
      voice: "af_heart",
      source: "  Manual  ",
    }),
    { type: "enqueue", text: "Speech", voice: "af_heart", source: "Manual" },
  );

  const invalid = [
    { type: "play", id: "old-name" },
    {
      type: "enqueue",
      text: "Speech",
      voice: "af_heart",
      source: "line\nbreak",
    },
    { type: "enqueue", text: " ", voice: "af_heart" },
    { type: "play", id, voice: "" },
    { type: "play", id, voice: "Heart" },
    { type: "play", id, restart: false },
    { type: "clear", id },
    { type: "archive", id, beforeId: null },
    { type: "move", section: "current", id, beforeId: null },
    { type: "move", section: "waiting", id },
    { type: "unknown", id },
  ];
  for (const mutation of invalid) {
    assert.equal(parseTimelineMutation(mutation), null);
  }
});

test("normalizes committed, rejected, and unconfirmed mutation results", () => {
  const id = speechicleId(8);
  const request1 = "1".repeat(24);
  const request2 = "2".repeat(24);
  const committed = {
    outcome: "committed",
    request_id: request1,
    snapshot: status,
  };
  assert.deepEqual(
    parseTimelineMutationResult({ ...committed, result_id: id }),
    {
      outcome: "committed",
      requestId: request1,
      resultId: id,
      snapshot: status,
    },
  );
  for (const outcome of ["rejected", "unconfirmed"] as const) {
    assert.deepEqual(
      parseTimelineMutationResult({
        outcome,
        request_id: request2,
        error: "Could not commit",
        snapshot: status,
      }),
      {
        outcome,
        requestId: request2,
        error: "Could not commit",
        snapshot: status,
      },
    );
  }
  const invalid = [
    { ...committed, result_id: "old-name" },
    { ...committed, extra: true },
    { ...committed, outcome: "rejected" },
    { ...committed, error: "Contradictory" },
    {
      ...committed,
      outcome: "unconfirmed",
      result_id: id,
      error: "Contradictory",
    },
    { ...committed, snapshot: { ...status, version: ENGINE_STATUS_VERSION - 1 } },
    {
      ...committed,
      request_id: "not-a-request-id",
    },
  ];
  for (const result of invalid) {
    assert.equal(parseTimelineMutationResult(result), null);
  }
});

test("a committed Play result must identify the selected Speechicle", () => {
  const id = speechicleId(8);
  const play = { type: "play", id } as const;
  const committed = {
    outcome: "committed",
    requestId: "1".repeat(24),
    resultId: id,
    snapshot: status,
  } as const;
  assert.equal(mutationResultMatchesRequest(play, committed), true);
  assert.equal(
    mutationResultMatchesRequest(play, { ...committed, resultId: speechicleId(9) }),
    false,
  );
  const { resultId: _resultId, ...missingResultId } = committed;
  assert.equal(mutationResultMatchesRequest(play, missingResultId), false);
  assert.equal(
    mutationResultMatchesRequest({ type: "clear" }, missingResultId),
    true,
  );
  const enqueue = { type: "enqueue", text: "Speech", voice: "af_heart" } as const;
  assert.equal(mutationResultMatchesRequest(enqueue, committed), true);
  assert.equal(mutationResultMatchesRequest(enqueue, missingResultId), false);
});

test("adopts timeline snapshots by revision and then publication time", () => {
  const current = liveRuntime({
    timeline_revision: 5,
    updated_at: 20,
  });
  const olderRevision = {
    ...current,
    timeline_revision: 4,
    updated_at: 100,
  };
  const olderPublication = { ...current, updated_at: 19 };
  const newerPublication = { ...current, updated_at: 21 };
  const newerRevision = {
    ...current,
    timeline_revision: 6,
    updated_at: 1,
  };

  assert.equal(adoptTimelineSnapshot(current, olderRevision), current);
  assert.equal(adoptTimelineSnapshot(current, olderPublication), current);
  assert.equal(adoptTimelineSnapshot(current, newerPublication), newerPublication);
  assert.equal(adoptTimelineSnapshot(current, newerRevision), newerRevision);
});

test("a stale poll cannot roll back a committed snapshot", () => {
  const current = liveRuntime({
    timeline_revision: 8,
    updated_at: 80,
  });
  const stalePoll = {
    ...current,
    timeline_revision: 7,
    updated_at: 90,
    history_count: 1,
    history: [{ id: speechicleId(4), text: "Old", voice: "af_heart" }],
  };
  assert.equal(adoptTimelineSnapshot(current, stalePoll), current);

  const stoppedPoll = {
    ...stalePoll,
    state: "stopped" as const,
    engine_pid: null,
    engine_running: false,
  };
  assert.deepEqual(adoptTimelineSnapshot(current, stoppedPoll), {
    ...current,
    state: "stopped",
    engine_pid: null,
    engine_running: false,
  });
});

test("an older recovery snapshot keeps the newer timeline but renders loading", () => {
  const current = liveRuntime({
    timeline_revision: 8,
    updated_at: 50,
  });
  const recovering: RuntimeStatus = {
    ...current,
    timeline_revision: 0,
    state: "loading",
    updated_at: 0,
    engine_pid: null,
    engine_running: false,
  };

  assert.deepEqual(adoptTimelineSnapshot(current, recovering), {
    ...current,
    state: "loading",
    engine_pid: null,
    engine_running: false,
  });
});

test("a new engine Loading snapshot keeps rows until its ready snapshot arrives", () => {
  const current = liveRuntime({
    timeline_revision: 8,
    updated_at: 80,
    engine_pid: 100,
    history_count: 1,
    history: [{ id: speechicleId(10), text: "Saved", voice: "af_heart" }],
  });
  const loading = liveRuntime({
    state: "loading",
    timeline_revision: 0,
    updated_at: 1,
    engine_pid: 200,
  });
  const retained = adoptTimelineSnapshot(current, loading);

  assert.equal(retained.state, "loading");
  assert.equal(retained.engine_pid, null);
  assert.deepEqual(retained.history, current.history);

  const ready: RuntimeStatus = {
    ...loading,
    state: "idle",
    updated_at: 2,
  };
  assert.deepEqual(adoptTimelineSnapshot(retained, ready), ready);
});

test("the first rows a window gets are shown even while the engine loads", () => {
  const history = [{ id: speechicleId(10), text: "Saved", voice: "af_heart" }];
  const loading = liveRuntime({ state: "loading", engine_pid: 200, history_count: 1, history });
  assert.equal(adoptTimelineSnapshot(INITIAL_STATUS, loading), loading);

  // The previous engine's stored rows, before the new one reports
  const stored = { ...loading, engine_running: false, engine_pid: null, updated_at: 0 };
  const shown = adoptTimelineSnapshot(INITIAL_STATUS, stored);
  assert.deepEqual(shown.history, history);
  assert.deepEqual(adoptTimelineSnapshot(shown, { ...loading, history: [] }).history, history);
});

test("only a change that the window shows is sent to it", () => {
  const speaking = liveRuntime({ state: "playing", current: currentItem(1) });
  const key = shownStatusKey(speaking);
  assert.equal(shownStatusKey({
    ...speaking,
    updated_at: speaking.updated_at + 1,
    current: currentItem(1, { elapsed_seconds: 3 }),
  }), key);
  const changes: Array<Partial<RuntimeStatus>> = [
    { state: "paused" },
    { timeline_revision: speaking.timeline_revision + 1 },
    { waiting_for_quiet: true },
    { engine_running: false },
    { current: currentItem(1, { piece: 1, piece_start: 0, piece_end: 4 }) },
    { history: [{ id: speechicleId(10), text: "Older", voice: "af_heart" }] },
  ];
  for (const change of changes) {
    assert.notEqual(shownStatusKey({ ...speaking, ...change }), key, JSON.stringify(change));
  }
});

test("a new engine process starts a fresh timeline revision sequence", () => {
  const oldProcess = liveRuntime({
    timeline_revision: 80,
    updated_at: 80,
    engine_pid: 100,
  });
  const newProcess: RuntimeStatus = {
    ...oldProcess,
    timeline_revision: 0,
    updated_at: 1,
    engine_pid: 200,
  };

  assert.equal(adoptTimelineSnapshot(oldProcess, newProcess), newProcess);
});

test("a live process is adopted after the stopped state cleared the old PID", () => {
  const oldProcess = liveRuntime({
    timeline_revision: 80,
    updated_at: 80,
    engine_pid: 100,
  });
  const stopped = adoptTimelineSnapshot(oldProcess, {
    ...oldProcess,
    timeline_revision: 79,
    updated_at: 81,
    state: "stopped",
    engine_pid: null,
    engine_running: false,
  });
  const newProcess = liveRuntime({
    timeline_revision: 0,
    updated_at: 1,
    engine_pid: 200,
  });

  assert.equal(stopped.engine_pid, null);
  assert.equal(adoptTimelineSnapshot(stopped, newProcess), newProcess);
});

test("mutation snapshots must belong to the live engine process", () => {
  const runtime = liveRuntime({
    timeline_revision: 2,
    updated_at: 20,
    engine_pid: 200,
  });
  const newerSnapshot = {
    ...status,
    timeline_revision: 3,
    updated_at: 21,
    engine_pid: 200,
  };
  const lateSnapshot = {
    ...newerSnapshot,
    timeline_revision: 80,
    updated_at: 80,
    engine_pid: 100,
  };

  assert.deepEqual(runtimeStatusForMutationSnapshot(newerSnapshot, runtime), {
    ...newerSnapshot,
    engine_running: true,
    installed: true,
  });
  assert.equal(runtimeStatusForMutationSnapshot(lateSnapshot, runtime), runtime);
  const stopped = { ...runtime, state: "stopped" as const, engine_pid: null, engine_running: false };
  assert.equal(runtimeStatusForMutationSnapshot(newerSnapshot, stopped), stopped);
});

test("mutation snapshots cannot regress the live process timeline", () => {
  const runtime = liveRuntime({
    timeline_revision: 5,
    updated_at: 20,
    engine_pid: 200,
  });
  const olderRevision = {
    ...status,
    timeline_revision: 4,
    updated_at: 100,
    engine_pid: 200,
  };
  const olderPublication = {
    ...status,
    timeline_revision: 5,
    updated_at: 19,
    engine_pid: 200,
  };
  const newerSnapshot = {
    ...status,
    timeline_revision: 6,
    updated_at: 1,
    engine_pid: 200,
  };

  assert.equal(runtimeStatusForMutationSnapshot(olderRevision, runtime), runtime);
  assert.equal(runtimeStatusForMutationSnapshot(olderPublication, runtime), runtime);
  assert.deepEqual(runtimeStatusForMutationSnapshot(newerSnapshot, runtime), {
    ...newerSnapshot,
    engine_running: true,
    installed: true,
  });
});

test("playback collapse preference defaults to unfolded and reads only saved true", () => {
  assert.equal(PLAYBACK_COLLAPSED_STORAGE_KEY, "super-speech-playback-collapsed");
  assert.equal(parsePlaybackCollapsed(null), false);
  assert.equal(parsePlaybackCollapsed(""), false);
  assert.equal(parsePlaybackCollapsed("false"), false);
  assert.equal(parsePlaybackCollapsed("invalid"), false);
  assert.equal(parsePlaybackCollapsed("true"), true);
});

test("collapsed playback row chooses the matching secondary action and metadata", () => {
  assert.equal(playbackSecondaryAction(true, false), "expand");
  assert.equal(playbackSecondaryAction(true, true), "expand");
  assert.equal(playbackSecondaryAction(false, true), "compose");
  assert.equal(playbackSecondaryAction(false, false), null);

  const format = (voice: string) => voice === "af_heart" ? "Heart" : voice;
  assert.equal(playbackCollapsedMeta(null, format), "");
  assert.equal(playbackCollapsedMeta({ voice: "af_heart" }, format), "Heart");
  assert.equal(
    playbackCollapsedMeta({ voice: "af_heart", source: "Codex" }, format),
    "Heart · Codex",
  );
});
