import {
  app,
  BrowserWindow,
  clipboard,
  dialog,
  ipcMain,
  Menu,
  nativeImage,
  screen,
  shell,
  Tray,
} from "electron";
import { spawn, type ChildProcess } from "node:child_process";
import {
  closeSync,
  existsSync,
  mkdirSync,
  openSync,
  readFileSync,
  statSync,
  unlinkSync,
} from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  IPC_CHANNELS,
  compatibleEngineIsRunning,
  engineProcessIsLive,
  isSpeechicleId,
  mutationResultMatchesRequest,
  ownedEngineRestartReason,
  parseEngineStatus,
  parseEngineProcessStatus,
  parseTimelineMutation,
  parseTimelineMutationResult,
  playbackStateForBoundary,
  runtimeStateForSnapshot,
  runtimeStatusForMutationSnapshot,
  runtimeStatusFromEngine,
  statusAfterTransientRead,
  statusForEngineProcess,
  type EngineStatus,
  type EngineProcessStatus,
  type RuntimeStatus,
  type TimelineMutation,
  type TimelineMutationResult,
  type VersionInfo,
} from "../src/runtime";
import { appendAgentInboxMessage } from "./agent-inbox";
import { writeTextAtomically } from "./atomic-file";
import {
  clearEngineControlCache,
  parsePlaybackControlAck,
  runEngineControl,
  subscribeEngineEvents,
} from "./engine-control";
import {
  MUTE_MICROPHONE,
  WAIT_FOR_QUIET,
  WAITING_CHIME,
  readEngineSetting,
  writeEngineSetting,
  type EngineSetting,
} from "./engine-settings";
import {
  MANAGED_SKILL_HASH_KIND,
  managedSkillHashForTarget,
  syncManagedSkillTree,
} from "./managed-skill";
import {
  trayPlaybackAction,
  type TrayPlaybackAction,
} from "./tray-menu";
import {
  MINIMUM_WINDOW_SIZE,
  readSavedWindowState,
  restoredWindowBounds,
  writeSavedWindowState,
  type SavedWindowState,
} from "./window-state";

const HEARTBEAT_FRESHNESS_MS = 15_000;
const ENGINE_STABLE_AFTER_MS = 30_000;
const ENGINE_START_TIMEOUT_MS = 120_000;
const ENGINE_UNRESPONSIVE_TIMEOUT_MS = 30_000;
const ENGINE_TERMINATE_TIMEOUT_MS = 5_000;
const ENGINE_SHUTDOWN_TIMEOUT_MS = 2_000;
const ENGINE_RESTART_MAX_DELAY_MS = 30_000;
const ENGINE_FAILURES_BEFORE_ERROR = 3;
const MODEL_MIN_BYTES = 300_000_000;
const VOICES_MIN_BYTES = 20_000_000;
const SETUP_URL = "https://github.com/reasonmethis/super-speech#desktop-app";
const WINDOW_STATE_FILENAME = "window-state.json";
const WINDOW_STATE_SAVE_DELAY_MS = 250;
const moduleDir = path.dirname(fileURLToPath(import.meta.url));
const rendererDir = path.join(moduleDir, "..", "dist");
const smokeTest = process.argv.includes("--smoke-test");
const startHidden = smokeTest || process.argv.includes("--hidden");

let mainWindow: BrowserWindow | null = null;
let tray: Tray | null = null;
let ownedEngine: OwnedEngine | null = null;
let engineStartPromise: Promise<void> | null = null;
let engineHealthTimer: NodeJS.Timeout | null = null;
let engineRestartFailures = 0;
let engineRestartTimer: NodeJS.Timeout | null = null;
let quitting = false;
let lastEngineStatus: EngineStatus | null = null;
let lastTrayPlaybackAction: TrayPlaybackAction | undefined;
let windowStateSaveTimer: NodeJS.Timeout | null = null;
let windowStateWrite = Promise.resolve();
let quitCleanupStarted = false;
let inboxMessageWrite = Promise.resolve();
let eventStream: { pid: number; close: () => void } | null = null;
let cachedModels: { dir: string; installed: boolean; checkedAt: number } | null = null;
let cachedStatusFile: {
  path: string;
  mtimeMs: number;
  size: number;
  snapshot: unknown;
} | null = null;
let cachedEngineVersion: { pid: number; version: string } | null = null;

interface EngineLaunch {
  command: string;
  args: string[];
}

interface OwnedEngine {
  child: ChildProcess;
  startedAt: number;
  readyAt: number | null;
  terminationRequestedAt: number | null;
}

interface AgentSkillInstall {
  paths: string[];
  hash: string | null;
  hashKind: string | null;
  hashes: Record<string, string>;
}

function runtimeDir(): string {
  return process.env.SUPER_SPEECH_HOME ?? path.join(homedir(), ".super-speech");
}

function getWindowsSetting(setting: EngineSetting): boolean | null {
  if (process.platform !== "win32") {
    return null;
  }
  return readEngineSetting(runtimeDir(), setting);
}

function setWindowsSetting(setting: EngineSetting, enabled: unknown): void {
  if (process.platform !== "win32") {
    throw new Error("This setting is only available on Windows");
  }
  writeEngineSetting(runtimeDir(), setting, enabled);
}

function fileExceeds(filePath: string, minimumBytes: number): boolean {
  try {
    return statSync(filePath).size >= minimumBytes;
  } catch {
    return false;
  }
}

function modelDirectory(): string {
  if (process.env.SUPER_SPEECH_MODEL_DIR) {
    return process.env.SUPER_SPEECH_MODEL_DIR;
  }
  return app.isPackaged
    ? path.join(process.resourcesPath, "models", "kokoro")
    : path.join(app.getAppPath(), "build-resources", "models", "kokoro");
}

function modelsInstalled(models: string): boolean {
  const now = Date.now();
  if (
    cachedModels &&
    cachedModels.dir === models &&
    cachedModels.installed &&
    now - cachedModels.checkedAt < 30_000
  ) {
    return true;
  }
  const installed =
    fileExceeds(path.join(models, "kokoro-v1.0.onnx"), MODEL_MIN_BYTES) &&
    fileExceeds(path.join(models, "voices-v1.0.bin"), VOICES_MIN_BYTES);
  cachedModels = { dir: models, installed, checkedAt: now };
  return installed;
}

function engineLaunch(): EngineLaunch | null {
  const executableName = process.platform === "win32"
    ? "super-speech-engine.exe"
    : "super-speech-engine";
  const configuredEngine = process.env.SUPER_SPEECH_ENGINE_PATH;
  if (configuredEngine) {
    return { command: configuredEngine, args: [] };
  }
  const bundledEngine = app.isPackaged
    ? path.join(process.resourcesPath, "engine", executableName)
    : path.join(app.getAppPath(), "build-resources", "engine", executableName);
  if (existsSync(bundledEngine)) {
    return { command: bundledEngine, args: [] };
  }
  const python = process.env.SUPER_SPEECH_PYTHON;
  const sourceEngine = path.join(
    app.getAppPath(),
    "..",
    "skills",
    "super-speech",
    "engine",
    "super_speech_engine.py",
  );
  return python && existsSync(sourceEngine)
    ? { command: python, args: [sourceEngine] }
    : null;
}

function heartbeatIsFresh(filePath: string): boolean {
  try {
    return Date.now() - statSync(filePath).mtimeMs < HEARTBEAT_FRESHNESS_MS;
  } catch {
    return false;
  }
}

function processExists(processId: number | null | undefined): boolean {
  if (!processId) {
    return false;
  }
  try {
    process.kill(processId, 0);
    return true;
  } catch {
    return false;
  }
}

function engineIsRunning(base: string, status: EngineProcessStatus | null): boolean {
  return engineProcessIsLive(
    status,
    heartbeatIsFresh(path.join(base, "engine.alive")),
    processExists,
  );
}

function readStatusSnapshot(base: string): unknown {
  const filePath = path.join(base, "status.json");
  try {
    const stats = statSync(filePath);
    if (
      cachedStatusFile &&
      cachedStatusFile.path === filePath &&
      cachedStatusFile.mtimeMs === stats.mtimeMs &&
      cachedStatusFile.size === stats.size
    ) {
      return cachedStatusFile.snapshot;
    }
    const snapshot = JSON.parse(readFileSync(filePath, "utf8"));
    cachedStatusFile = {
      path: filePath,
      mtimeMs: stats.mtimeMs,
      size: stats.size,
      snapshot,
    };
    return snapshot;
  } catch {
    cachedStatusFile = null;
    return null;
  }
}

function closeEventStream(): void {
  if (eventStream) {
    const active = eventStream;
    eventStream = null;
    active.close();
  }
}

function pushStatusToWindow(status: RuntimeStatus): void {
  refreshTrayMenu(status);
  if (mainWindow && !mainWindow.isDestroyed() && !mainWindow.webContents.isDestroyed()) {
    mainWindow.webContents.send(IPC_CHANNELS.statusChanged, status);
  }
}

function ensureEngineEventStream(enginePid: number): void {
  if (quitting || eventStream?.pid === enginePid) {
    return;
  }
  closeEventStream();
  const base = runtimeDir();
  const subscription = subscribeEngineEvents(
    base,
    enginePid,
    (rawSnapshot) => {
      if (quitting || eventStream?.pid !== enginePid) {
        return;
      }
      const parsed = parseEngineStatus(rawSnapshot);
      if (!parsed || parsed.engine_pid !== enginePid) {
        return;
      }
      const ownedProcess = ownedEngine?.child.exitCode === null ? ownedEngine : null;
      if (ownedProcess && ownedProcess.child.pid !== enginePid) {
        return;
      }
      lastEngineStatus = parsed;
      const engineRunning = parsed.state !== "stopped";
      if (engineRunning && parsed.state !== "loading") {
        if (ownedProcess) {
          ownedProcess.readyAt ??= Date.now();
          if (Date.now() - ownedProcess.readyAt >= ENGINE_STABLE_AFTER_MS) {
            engineRestartFailures = 0;
          }
        } else {
          engineRestartFailures = 0;
        }
      }
      const installed = modelsInstalled(modelDirectory());
      const state = runtimeStateForSnapshot(
        installed,
        engineRunning,
        engineRunning ? parsed.state : undefined,
      );
      const runtimeStatus = runtimeStatusFromEngine(parsed, {
        state,
        updated_at: parsed.updated_at,
        engine_pid: engineRunning ? parsed.engine_pid : null,
        engine_running: engineRunning,
        installed,
      });
      pushStatusToWindow(runtimeStatus);
    },
    () => {
      if (eventStream?.pid === enginePid) {
        eventStream = null;
        clearEngineControlCache(base);
      }
    },
  );
  if (subscription) {
    eventStream = { pid: enginePid, close: subscription.close };
  }
}

function delay(milliseconds: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

async function stopIncompatibleEngine(base: string): Promise<void> {
  await runEngineCommand("interrupt");
  const deadline = Date.now() + 5_000;
  while (Date.now() < deadline) {
    if (!engineIsRunning(base, parseEngineProcessStatus(readStatusSnapshot(base)))) {
      return;
    }
    await delay(50);
  }
  throw new Error("Could not stop the incompatible Super Speech engine");
}

function getStatus(): RuntimeStatus {
  const base = runtimeDir();
  const installed = modelsInstalled(modelDirectory());
  const ownedProcess = ownedEngine?.child.exitCode === null ? ownedEngine : null;
  const statusUnavailable = existsSync(path.join(base, "status.failed"));
  const storedSnapshot = statusUnavailable ? {} : readStatusSnapshot(base);
  const storedEngine = statusAfterTransientRead(storedSnapshot, lastEngineStatus);
  if (storedSnapshot !== null && storedEngine) {
    lastEngineStatus = storedEngine;
  }
  const storedProcess = parseEngineProcessStatus(storedSnapshot) ??
    (storedSnapshot === null ? lastEngineStatus : null);
  const engine = ownedProcess
    ? statusForEngineProcess(storedEngine, ownedProcess.child.pid)
    : storedEngine;
  const storedProcessRunning = engineIsRunning(base, storedProcess);
  const engineProcessRunning = compatibleEngineIsRunning(
    engine,
    storedProcessRunning,
  );
  const engineReady = engineProcessRunning &&
    engine?.state !== "loading" &&
    engine?.state !== "stopped";
  if (engineReady && ownedProcess) {
    ownedProcess.readyAt ??= Date.now();
    if (Date.now() - ownedProcess.readyAt >= ENGINE_STABLE_AFTER_MS) {
      engineRestartFailures = 0;
    }
  }
  // A compatible external engine is already serving the shared runtime
  if (engineReady && !ownedProcess) {
    engineRestartFailures = 0;
  }
  const engineRunning = engineProcessRunning && engine?.state !== "stopped";
  // Start recovery now instead of waiting for the one-second health check
  const recoveryExpected = !engineRunning && engineCanRecover(installed);
  if (
    recoveryExpected &&
    !ownedProcess &&
    !engineRestartTimer
  ) {
    void startEngine();
  }
  // After three failed starts, show Stopped between retry attempts
  const recoveryVisible = recoveryExpected && (
    engineStartPromise !== null ||
    ownedProcess !== null ||
    engineRestartFailures < ENGINE_FAILURES_BEFORE_ERROR
  );

  const state = runtimeStateForSnapshot(
    installed,
    engineRunning,
    engineRunning ? engine?.state : recoveryVisible ? "loading" : undefined,
  );
  const timeline = statusUnavailable ? null : engine;
  const resolvedPid = engineRunning
    ? (timeline?.engine_pid ?? ownedProcess?.child.pid ?? null)
    : null;
  if (engineRunning && resolvedPid !== null) {
    ensureEngineEventStream(resolvedPid);
  } else if (!engineRunning && eventStream) {
    closeEventStream();
  }

  return runtimeStatusFromEngine(timeline, {
    state,
    updated_at: engine?.updated_at ?? 0,
    engine_pid: resolvedPid,
    engine_running: engineRunning,
    installed,
  });
}

function runEngineCommand(...arguments_: string[]): Promise<string> {
  const launch = engineLaunch();
  if (!launch) {
    return Promise.reject(new Error("The Super Speech engine is not installed"));
  }
  return new Promise((resolve, reject) => {
    const child = spawn(launch.command, [...launch.args, ...arguments_], {
      env: {
        ...process.env,
        SUPER_SPEECH_HOME: runtimeDir(),
        SUPER_SPEECH_MODEL_DIR: modelDirectory(),
      },
      windowsHide: true,
      stdio: ["ignore", "pipe", "pipe"],
    });
    let output = "";
    let errorText = "";
    child.stdout?.setEncoding("utf8");
    child.stdout?.on("data", (data: string) => {
      output += data;
    });
    child.stderr?.setEncoding("utf8");
    child.stderr?.on("data", (data: string) => {
      errorText += data;
    });
    child.once("error", reject);
    child.once("exit", (code) => {
      if (code === 0) {
        resolve(output.trim());
      } else {
        reject(new Error(errorText.trim() || `Engine command exited with code ${code}`));
      }
    });
  });
}

function runtimeMutationResult(
  result: TimelineMutationResult,
  enginePid: number,
): TimelineMutationResult<RuntimeStatus> {
  if (result.snapshot.engine_pid === enginePid) {
    lastEngineStatus = result.snapshot;
    const installed = modelsInstalled(modelDirectory());
    const engineRunning = result.snapshot.state !== "stopped";
    const snapshot = runtimeStatusFromEngine(result.snapshot, {
      state: runtimeStateForSnapshot(installed, engineRunning, result.snapshot.state),
      updated_at: result.snapshot.updated_at,
      engine_pid: engineRunning ? enginePid : null,
      engine_running: engineRunning,
      installed,
    });
    refreshTrayMenu(snapshot);
    return { ...result, snapshot };
  }
  const runtime = getStatus();
  const snapshot = runtimeStatusForMutationSnapshot(result.snapshot, runtime);
  return { ...result, snapshot };
}

async function controlEngine(payload: object): Promise<{
  enginePid: number;
  result: unknown;
}> {
  const status = getStatus();
  if (!status.engine_running || status.engine_pid === null) {
    throw new Error("The Super Speech engine is not running");
  }
  return {
    enginePid: status.engine_pid,
    result: await runEngineControl(runtimeDir(), status.engine_pid, payload),
  };
}

async function mutateTimeline(
  input: unknown,
): Promise<TimelineMutationResult<RuntimeStatus>> {
  const mutation = parseTimelineMutation(input);
  if (!mutation) {
    throw new Error("Invalid timeline mutation");
  }
  const { enginePid, result: value } = await controlEngine({ command: "mutate", mutation });
  const result = parseTimelineMutationResult(value);
  if (!result) {
    throw new Error("Engine protocol error: incomplete timeline mutation result");
  }
  if (!mutationResultMatchesRequest(mutation, result)) {
    throw new Error("Engine protocol error: timeline mutation did not confirm the selected ID");
  }
  return runtimeMutationResult(result, enginePid);
}

async function loadHistory(limit: unknown): Promise<RuntimeStatus> {
  if (typeof limit !== "number" || !Number.isSafeInteger(limit) || limit < 50 || limit > 1_000_000) {
    throw new Error("Invalid History limit");
  }
  const { enginePid, result } = await controlEngine({ command: "history", limit });
  const snapshot = parseEngineStatus(result);
  if (!snapshot) {
    throw new Error("Invalid History snapshot");
  }
  if (snapshot.engine_pid === enginePid) {
    lastEngineStatus = snapshot;
    const installed = modelsInstalled(modelDirectory());
    const engineRunning = snapshot.state !== "stopped";
    return runtimeStatusFromEngine(snapshot, {
      state: runtimeStateForSnapshot(installed, engineRunning, snapshot.state),
      updated_at: snapshot.updated_at,
      engine_pid: engineRunning ? enginePid : null,
      engine_running: engineRunning,
      installed,
    });
  }
  return runtimeStatusForMutationSnapshot(snapshot, getStatus());
}

function sendInboxMessage(speechicleId: unknown, text: unknown): Promise<void> {
  if (!isSpeechicleId(speechicleId) || typeof text !== "string") {
    return Promise.reject(new Error("Invalid agent message"));
  }
  const write = inboxMessageWrite.then(async () => {
    const status = getStatus();
    const item = [
      ...(status.current ? [status.current] : []),
      ...status.queue,
      ...status.history,
    ].find(({ id }) => id === speechicleId);
    if (!item?.inbox) {
      throw new Error("This Speechicle does not have an agent inbox");
    }
    await appendAgentInboxMessage(item.inbox, {
      speechicleId,
      ...(item.source === undefined ? {} : { source: item.source }),
      text,
    });
  });
  inboxMessageWrite = write.catch(() => undefined);
  return write;
}

async function getVersions(): Promise<VersionInfo> {
  const status = getStatus();
  if (status.engine_pid !== null && cachedEngineVersion?.pid === status.engine_pid) {
    return { app: app.getVersion(), engine: cachedEngineVersion.version };
  }
  // Prefer the already-running engine's control endpoint to avoid spawning a second frozen process
  const deadline = Date.now() + 5_000;
  while (!quitting && Date.now() < deadline) {
    const current = getStatus();
    if (current.engine_running && current.engine_pid !== null) {
      try {
        const version = await runEngineControl(
          runtimeDir(),
          current.engine_pid,
          { command: "version" },
          2_000,
        );
        if (typeof version === "string" && version.length > 0) {
          cachedEngineVersion = { pid: current.engine_pid, version };
          return { app: app.getVersion(), engine: version };
        }
      } catch {
        // Control server may still be starting during early loading
      }
    }
    if (!engineStartPromise && !ownedEngine && !current.engine_running) {
      break;
    }
    await delay(50);
  }
  const engine = await runEngineCommand("--version").catch(() => "unavailable");
  return { app: app.getVersion(), engine };
}

function packagedSkillDirectory(): string {
  return app.isPackaged
    ? path.join(process.resourcesPath, "integrations", "super-speech")
    : path.join(app.getAppPath(), "..", "skills", "super-speech");
}

function previousAgentSkillInstall(base: string): AgentSkillInstall {
  try {
    const manifest = JSON.parse(
      readFileSync(path.join(base, "install.json"), "utf8"),
    ) as Record<string, unknown>;
    const paths = Array.isArray(manifest.agent_skills)
      ? manifest.agent_skills.filter((item): item is string => typeof item === "string")
      : [];
    const hashes = manifest.agent_skill_hashes &&
        typeof manifest.agent_skill_hashes === "object"
      ? Object.fromEntries(
          Object.entries(manifest.agent_skill_hashes).filter(
            (entry): entry is [string, string] => typeof entry[1] === "string",
          ),
        )
      : {};
    return {
      paths,
      hash: typeof manifest.agent_skill_hash === "string"
        ? manifest.agent_skill_hash
        : null,
      hashKind: typeof manifest.agent_skill_hash_kind === "string"
        ? manifest.agent_skill_hash_kind
        : null,
      hashes,
    };
  } catch {
    return { paths: [], hash: null, hashKind: null, hashes: {} };
  }
}

function installAgentSkills(previous: AgentSkillInstall): AgentSkillInstall {
  const agentHome = process.env.SUPER_SPEECH_AGENT_HOME;
  if ((!app.isPackaged && !agentHome) || process.env.SUPER_SPEECH_SKIP_SKILL_INSTALL) {
    return previous;
  }
  const sourceDirectory = packagedSkillDirectory();
  const sourceSkill = path.join(sourceDirectory, "SKILL.md");
  if (!existsSync(sourceSkill)) {
    return previous;
  }

  const home = agentHome ?? homedir();
  const installed: string[] = [];
  const hashes: Record<string, string> = {};
  let sourceHash: string | null = null;
  for (const agentDirectory of [".codex", ".claude"]) {
    const agentRoot = path.join(home, agentDirectory);
    if (!existsSync(agentRoot)) {
      continue;
    }
    const targetDirectory = path.join(agentRoot, "skills", "super-speech");
    const target = path.join(targetDirectory, "SKILL.md");
    const previousHash = managedSkillHashForTarget(
      previous.hashKind,
      previous.hash,
      previous.hashes,
      target,
    );
    try {
      const result = syncManagedSkillTree(
        sourceDirectory,
        targetDirectory,
        previousHash,
      );
      if (result.hash) {
        hashes[target] = result.hash;
        sourceHash = result.sourceHash;
      }
    } catch (error) {
      console.error(`Could not update the agent skill at ${targetDirectory}`, error);
      if (previousHash) {
        hashes[target] = previousHash;
      }
    }
    installed.push(target);
  }
  return {
    paths: installed,
    hash: sourceHash ?? previous.hash,
    hashKind: Object.keys(hashes).length > 0
      ? MANAGED_SKILL_HASH_KIND
      : previous.hashKind,
    hashes,
  };
}

async function writeInstallManifest(
  base: string,
  launch: EngineLaunch | null,
  agentSkills: AgentSkillInstall,
): Promise<void> {
  await writeTextAtomically(
    path.join(base, "install.json"),
    `${JSON.stringify(
      {
        version: app.getVersion(),
        app_path: process.execPath,
        engine_path: launch?.args.length === 0 ? launch.command : null,
        runtime_home: base,
        model_directory: modelDirectory(),
        agent_skills: agentSkills.paths,
        agent_skill_hash: agentSkills.hash,
        agent_skill_hash_kind: agentSkills.hashKind,
        agent_skill_hashes: agentSkills.hashes,
      },
      null,
      2,
    )}\n`,
  );
}

function scheduleEngineRestart(): void {
  if (quitting || engineRestartTimer) {
    return;
  }
  const delayMilliseconds = Math.min(
    1_000 * 2 ** engineRestartFailures,
    ENGINE_RESTART_MAX_DELAY_MS,
  );
  engineRestartFailures += 1;
  engineRestartTimer = setTimeout(() => {
    engineRestartTimer = null;
    void startEngine();
  }, delayMilliseconds);
}

function startEngine(): Promise<void> {
  if (quitting) {
    return Promise.resolve();
  }
  if (!engineStartPromise) {
    // App startup, status polling, and the watchdog may all notice the same stopped engine
    engineStartPromise = startEngineOnce()
      .catch((error) => {
        console.error("Super Speech engine startup failed", error);
        scheduleEngineRestart();
      })
      .finally(() => {
        engineStartPromise = null;
      });
  }
  return engineStartPromise;
}

async function startEngineOnce(): Promise<void> {
  if (quitting) {
    return;
  }
  const base = runtimeDir();
  mkdirSync(path.join(base, "queue"), { recursive: true });
  mkdirSync(path.join(base, "spoken"), { recursive: true });
  mkdirSync(path.join(base, "failed"), { recursive: true });
  const launch = engineLaunch();

  const storedSnapshot = readStatusSnapshot(base);
  const storedEngine = parseEngineStatus(storedSnapshot);
  const storedProcess = parseEngineProcessStatus(storedSnapshot);
  let externalCompatible = false;
  if (engineIsRunning(base, storedProcess)) {
    if (storedEngine) {
      externalCompatible = true;
    } else {
      await stopIncompatibleEngine(base);
      if (quitting) {
        return;
      }
    }
  }
  if (
    !externalCompatible &&
    ownedEngine?.child.exitCode !== null &&
    launch &&
    modelsInstalled(modelDirectory()) &&
    !quitting
  ) {
    const logDescriptor = openSync(path.join(base, "engine.log"), "a");
    try {
      const child = spawn(launch.command, [...launch.args, "serve"], {
        env: {
          ...process.env,
          SUPER_SPEECH_HOME: base,
          SUPER_SPEECH_MODEL_DIR: modelDirectory(),
        },
        windowsHide: true,
        stdio: ["ignore", logDescriptor, logDescriptor],
      });
      const engine: OwnedEngine = {
        child,
        startedAt: Date.now(),
        readyAt: null,
        terminationRequestedAt: null,
      };
      ownedEngine = engine;
      const restartAfterUnexpectedExit = () => {
        if (ownedEngine !== engine) {
          return;
        }
        ownedEngine = null;
        scheduleEngineRestart();
      };
      child.once("error", restartAfterUnexpectedExit);
      child.once("exit", restartAfterUnexpectedExit);
    } finally {
      closeSync(logDescriptor);
    }
  }

  // Yield so createWindow() and createTray() run before optional skill hashing
  await new Promise<void>((resolve) => setImmediate(resolve));
  const previousAgentSkills = previousAgentSkillInstall(base);
  let agentSkills = previousAgentSkills;
  try {
    agentSkills = installAgentSkills(previousAgentSkills);
  } catch (error) {
    console.error("Could not synchronize the optional agent skill", error);
  }
  await writeInstallManifest(base, launch, agentSkills);
}

function engineCanRecover(installed: boolean): boolean {
  return !quitting && installed && engineLaunch() !== null;
}

function startEngineHealthMonitor(): void {
  if (engineHealthTimer) {
    return;
  }
  engineHealthTimer = setInterval(() => {
    const status = getStatus();
    refreshTrayMenu(status);
    const engine = ownedEngine;
    if (
      engine &&
      engine.child.exitCode === null &&
      engine.terminationRequestedAt !== null
    ) {
      if (
        Date.now() - engine.terminationRequestedAt >=
        ENGINE_TERMINATE_TIMEOUT_MS
      ) {
        console.error("Super Speech engine did not exit after termination; forcing it");
        engine.child.kill("SIGKILL");
        engine.terminationRequestedAt = Date.now();
      }
      return;
    }
    if (engine?.child.exitCode === null) {
      const ownedPublication = statusForEngineProcess(
        lastEngineStatus,
        engine.child.pid,
      );
      const restartReason = ownedEngineRestartReason(
        {
          startedAtMs: engine.startedAt,
          ready: engine.readyAt !== null,
          statusUpdatedAtSeconds: ownedPublication?.updated_at ?? null,
        },
        Date.now(),
        ENGINE_START_TIMEOUT_MS,
        ENGINE_UNRESPONSIVE_TIMEOUT_MS,
      );
      if (restartReason) {
        console.error(`Super Speech engine ${restartReason}; restarting`);
        if (engine.child.kill()) {
          engine.terminationRequestedAt = Date.now();
        }
        return;
      }
    }
    if (
      !engineRestartTimer &&
      engineCanRecover(status.installed) &&
      !status.engine_running
    ) {
      void startEngine();
    }
  }, 1_000);
}

function stopEngineHealthMonitor(): void {
  if (engineHealthTimer) {
    clearInterval(engineHealthTimer);
    engineHealthTimer = null;
  }
}

function stopOwnedEngine(): void {
  if (engineRestartTimer) {
    clearTimeout(engineRestartTimer);
    engineRestartTimer = null;
  }
  const engine = ownedEngine;
  ownedEngine = null;
  if (!engine || engine.child.exitCode !== null) {
    return;
  }
  engine.child.kill();
  const heartbeat = path.join(runtimeDir(), "engine.alive");
  if (existsSync(heartbeat)) {
    unlinkSync(heartbeat);
  }
}

// A killed engine skips its cleanup, including unmuting microphones it muted,
// so quitting asks it to exit first and kills it only if it does not
async function shutDownOwnedEngine(): Promise<void> {
  closeEventStream();
  const engine = ownedEngine;
  const pid = engine?.child.pid;
  if (engine && pid !== undefined && engine.child.exitCode === null) {
    const exited = new Promise<void>((resolve) => {
      engine.child.once("exit", () => resolve());
    });
    try {
      await writeTextAtomically(
        path.join(runtimeDir(), "INTERRUPT"),
        JSON.stringify({ engine_pid: pid }),
      );
      void runEngineControl(runtimeDir(), pid, { command: "wake" }, 300).catch(
        () => undefined,
      );
      await Promise.race([exited, delay(ENGINE_SHUTDOWN_TIMEOUT_MS)]);
    } catch (error) {
      console.error("Could not ask the Super Speech engine to exit", error);
    }
  }
  stopOwnedEngine();
}

function failSmokeTest(interval: NodeJS.Timeout, message: string): void {
  clearInterval(interval);
  quitting = true;
  stopOwnedEngine();
  console.error(message);
  app.exit(1);
}

function runSmokeTest(): void {
  const startedAt = Date.now();
  let firstEnginePid: number | null = null;
  let restartedAt: number | null = null;
  const interval = setInterval(() => {
    const status = getStatus();
    const engineIdle = status.engine_running &&
      status.state === "idle" &&
      status.queue_count === 0 &&
      !status.current;
    if (firstEnginePid === null && engineIdle) {
      const engine = ownedEngine;
      if (
        !engine?.child.pid ||
        status.engine_pid !== engine.child.pid ||
        !engine.child.kill()
      ) {
        failSmokeTest(
          interval,
          "Super Speech desktop smoke test could not stop its engine fixture",
        );
        return;
      }
      firstEnginePid = status.engine_pid;
      return;
    }
    if (
      firstEnginePid !== null &&
      status.engine_pid !== firstEnginePid &&
      engineIdle
    ) {
      restartedAt ??= Date.now();
      if (Date.now() - restartedAt >= 5_000) {
        clearInterval(interval);
        console.log("Super Speech desktop supervision smoke test passed");
        app.quit();
      }
      return;
    }
    restartedAt = null;
    if (
      status.state === "setup_required" ||
      (firstEnginePid === null && status.state === "stopped")
    ) {
      failSmokeTest(interval, `Super Speech desktop smoke test failed: ${status.state}`);
      return;
    }
    if (Date.now() - startedAt > 90_000) {
      failSmokeTest(interval, "Super Speech desktop smoke test timed out");
    }
  }, 250);
}

async function setPaused(paused: boolean): Promise<RuntimeStatus> {
  const { enginePid, result } = await controlEngine({
    command: paused ? "pause" : "resume",
  });
  const ack = parsePlaybackControlAck(result, enginePid);
  if (!ack) {
    throw new Error("Engine protocol error: playback command returned invalid acknowledgement");
  }
  const runtime = getStatus();
  if (runtime.engine_pid !== enginePid) {
    throw new Error("The Super Speech engine restarted during the playback command");
  }
  const status: RuntimeStatus = {
    ...runtime,
    state: ack.state,
    updated_at: Math.max(runtime.updated_at, ack.updated_at),
  };
  const expectedState = playbackStateForBoundary(runtime.current !== null, paused);
  if (status.state !== expectedState) {
    throw new Error("The engine did not enter the requested playback state");
  }
  refreshTrayMenu(status);
  return status;
}

function assetPath(name: string): string {
  return app.isPackaged
    ? path.join(process.resourcesPath, "assets", name)
    : path.join(app.getAppPath(), "build", name);
}

function noticesPath(): string {
  return app.isPackaged
    ? path.join(process.resourcesPath, "THIRD_PARTY_NOTICES.md")
    : path.join(app.getAppPath(), "..", "THIRD_PARTY_NOTICES.md");
}

function windowStatePath(): string {
  return path.join(app.getPath("userData"), WINDOW_STATE_FILENAME);
}

function persistWindowState(window: BrowserWindow): Promise<void> {
  const state: SavedWindowState = {
    bounds: window.getNormalBounds(),
    maximized: window.isMaximized(),
  };
  windowStateWrite = windowStateWrite
    .then(() => writeSavedWindowState(windowStatePath(), state))
    .catch((error) => {
      console.error("Could not save window position", error);
    });
  return windowStateWrite;
}

function scheduleWindowStateSave(window: BrowserWindow): void {
  if (windowStateSaveTimer) {
    clearTimeout(windowStateSaveTimer);
  }
  windowStateSaveTimer = setTimeout(() => {
    windowStateSaveTimer = null;
    if (!window.isDestroyed()) {
      void persistWindowState(window);
    }
  }, WINDOW_STATE_SAVE_DELAY_MS);
}

function flushWindowState(window: BrowserWindow): Promise<void> {
  if (windowStateSaveTimer) {
    clearTimeout(windowStateSaveTimer);
    windowStateSaveTimer = null;
  }
  return persistWindowState(window);
}

function showWindow(): void {
  const window = mainWindow;
  if (!window || window.isDestroyed()) {
    createWindow();
    return;
  }
  if (window.isMinimized()) {
    window.restore();
  }
  window.show();
  window.focus();
}

function createWindow(): void {
  const primaryDisplay = screen.getPrimaryDisplay();
  const displayWorkAreas = [
    primaryDisplay.workArea,
    ...screen.getAllDisplays()
      .filter(({ id }) => id !== primaryDisplay.id)
      .map(({ workArea }) => workArea),
  ];
  const savedWindowState = readSavedWindowState(windowStatePath());
  const initialBounds = restoredWindowBounds(savedWindowState, displayWorkAreas);
  const window = new BrowserWindow({
    title: "Super Speech",
    ...initialBounds,
    minWidth: Math.min(MINIMUM_WINDOW_SIZE.width, initialBounds.width),
    minHeight: Math.min(MINIMUM_WINDOW_SIZE.height, initialBounds.height),
    resizable: true,
    maximizable: true,
    fullscreenable: false,
    frame: false,
    roundedCorners: false,
    transparent: false,
    backgroundColor: "#0b0d14",
    show: false,
    autoHideMenuBar: true,
    icon: assetPath("icon.ico"),
    webPreferences: {
      preload: path.join(moduleDir, "preload.mjs"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      backgroundThrottling: false,
    },
  });
  mainWindow = window;
  window.on("close", (event) => {
    if (!quitting) {
      event.preventDefault();
      window.hide();
    }
  });
  window.on("closed", () => {
    if (mainWindow === window) {
      mainWindow = null;
    }
  });
  const scheduleStateSave = () => scheduleWindowStateSave(window);
  window.on("move", scheduleStateSave);
  window.on("resize", scheduleStateSave);
  window.on("maximize", () => {
    window.webContents.send(IPC_CHANNELS.maximizedChanged, true);
    scheduleStateSave();
  });
  window.on("unmaximize", () => {
    window.webContents.send(IPC_CHANNELS.maximizedChanged, false);
    scheduleStateSave();
  });
  window.once("ready-to-show", () => {
    // Reapply saved bounds after Windows creates the frameless native window
    window.setBounds(initialBounds);
    if (savedWindowState?.maximized) {
      window.maximize();
    }
    if (!startHidden) {
      window.show();
    }
  });
  window.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith("https://") || url.startsWith("http://")) {
      void shell.openExternal(url);
    }
    return { action: "deny" };
  });

  if (process.env.VITE_DEV_SERVER_URL) {
    void window.loadURL(process.env.VITE_DEV_SERVER_URL);
  } else {
    void window.loadFile(path.join(rendererDir, "index.html"));
  }
}

function refreshTrayMenu(status = getStatus()): void {
  if (!tray) {
    return;
  }
  const action = trayPlaybackAction(status.state);
  if (action === lastTrayPlaybackAction) {
    return;
  }
  lastTrayPlaybackAction = action;
  const paused = action === "resume";
  tray.setContextMenu(
    Menu.buildFromTemplate([
      { label: "Open Super Speech", click: showWindow },
      {
        label: paused ? "Resume Speech" : "Pause Speech",
        enabled: action !== null,
        click: () => {
          void setPaused(!paused).catch((error) => {
            console.error(
              `Could not ${paused ? "resume" : "pause"} speech from the tray`,
              error,
            );
            dialog.showErrorBox(
              "Super Speech",
              `Could not ${paused ? "resume" : "pause"} speech. Try again.`,
            );
          });
        },
      },
      { label: "Open runtime folder", click: () => void shell.openPath(runtimeDir()) },
      { label: "Third-party notices", click: () => void shell.openPath(noticesPath()) },
      { type: "separator" },
      {
        label: "Quit",
        click: () => {
          quitting = true;
          app.quit();
        },
      },
    ]),
  );
}

function createTray(): void {
  const name = process.platform === "darwin" ? "tray-iconTemplate.png" : "tray-icon.ico";
  const image = nativeImage.createFromPath(assetPath(name));
  tray = new Tray(image);
  tray.setToolTip("Super Speech");
  tray.on("click", showWindow);
  refreshTrayMenu();
}

function registerIpc(): void {
  ipcMain.handle(IPC_CHANNELS.getStatus, getStatus);
  ipcMain.handle(IPC_CHANNELS.loadHistory, (_event, limit) => loadHistory(limit));
  ipcMain.handle(IPC_CHANNELS.getVersions, getVersions);
  ipcMain.handle(IPC_CHANNELS.setPaused, (_event, paused: boolean) => setPaused(paused));
  ipcMain.handle(IPC_CHANNELS.mutateTimeline, (_event, mutation: TimelineMutation) =>
    mutateTimeline(mutation)
  );
  ipcMain.handle(IPC_CHANNELS.sendInboxMessage, (_event, speechicleId, text) =>
    sendInboxMessage(speechicleId, text)
  );
  ipcMain.handle(IPC_CHANNELS.getMuteMicrophone, () =>
    getWindowsSetting(MUTE_MICROPHONE)
  );
  ipcMain.handle(IPC_CHANNELS.setMuteMicrophone, (_event, enabled: unknown) =>
    setWindowsSetting(MUTE_MICROPHONE, enabled)
  );
  ipcMain.handle(IPC_CHANNELS.getWaitForQuiet, () =>
    getWindowsSetting(WAIT_FOR_QUIET)
  );
  ipcMain.handle(IPC_CHANNELS.setWaitForQuiet, (_event, enabled: unknown) =>
    setWindowsSetting(WAIT_FOR_QUIET, enabled)
  );
  ipcMain.handle(IPC_CHANNELS.getWaitingChime, () =>
    getWindowsSetting(WAITING_CHIME)
  );
  ipcMain.handle(IPC_CHANNELS.setWaitingChime, (_event, enabled: unknown) =>
    setWindowsSetting(WAITING_CHIME, enabled)
  );
  ipcMain.handle(IPC_CHANNELS.copyText, (_event, text: string) => clipboard.writeText(text));
  ipcMain.handle(IPC_CHANNELS.openSetup, () => shell.openExternal(SETUP_URL));
  ipcMain.handle(IPC_CHANNELS.minimize, (event) => {
    BrowserWindow.fromWebContents(event.sender)?.minimize();
  });
  ipcMain.handle(IPC_CHANNELS.toggleMaximize, (event) => {
    const window = BrowserWindow.fromWebContents(event.sender);
    if (!window) {
      return;
    }
    if (window.isMaximized()) {
      window.unmaximize();
      return;
    }
    window.maximize();
  });
  ipcMain.handle(IPC_CHANNELS.hide, (event) => {
    BrowserWindow.fromWebContents(event.sender)?.hide();
  });
}

const hasSingleInstanceLock = app.requestSingleInstanceLock();
if (!hasSingleInstanceLock) {
  app.quit();
} else {
  app.on("second-instance", (_event, argv) => {
    if (!argv.includes("--hidden")) {
      showWindow();
    }
  });
  app.on("before-quit", (event) => {
    quitting = true;
    stopEngineHealthMonitor();
    if (quitCleanupStarted) {
      stopOwnedEngine();
      return;
    }
    event.preventDefault();
    quitCleanupStarted = true;
    const window = mainWindow;
    const windowSaved = window && !window.isDestroyed()
      ? flushWindowState(window)
      : Promise.resolve();
    void Promise.allSettled([windowSaved, shutDownOwnedEngine()]).finally(() => app.quit());
  });
  app.on("activate", showWindow);
  app.on("window-all-closed", () => {
    // The tray owns the app lifetime
  });
  void app.whenReady().then(() => {
    Menu.setApplicationMenu(null);
    registerIpc();
    createWindow();
    createTray();
    void startEngine();
    startEngineHealthMonitor();
    if (smokeTest) {
      runSmokeTest();
    }
  });
}
