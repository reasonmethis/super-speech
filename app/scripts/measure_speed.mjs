// Time what a user waits for in the real app with the real engine, silently and
// in a temporary runtime. It prints one JSON line, so two builds can be compared:
//   node scripts/measure_speed.mjs [--app DIR] [--engine EXE] [--history ROWS] [--rounds N]
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";
import { _electron as electron } from "playwright-core";

const home = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const suffix = process.platform === "win32" ? ".exe" : "";
const { values: options } = parseArgs({
  options: {
    app: { type: "string", default: home },
    engine: {
      type: "string",
      default: path.join(home, "build-resources", "engine", `super-speech-engine${suffix}`),
    },
    history: { type: "string", default: "1000" },
    rounds: { type: "string", default: "5" },
  },
});
const rounds = Number(options.rounds);
const root = mkdtempSync(path.join(tmpdir(), "super-speech-speed-"));
const runtime = path.join(root, "runtime");
const environment = {
  ...process.env,
  SUPER_SPEECH_ENGINE_PATH: options.engine,
  SUPER_SPEECH_HOME: runtime,
  SUPER_SPEECH_MODEL_DIR: path.join(home, "build-resources", "models", "kokoro"),
  SUPER_SPEECH_SILENT: "1",
  SUPER_SPEECH_SKIP_SKILL_INSTALL: "1",
};
const samples = {};
const sleep = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));

function record(name, milliseconds) {
  (samples[name] ??= []).push(Math.round(milliseconds));
}

function seedHistory(count) {
  for (const directory of ["queue", "spoken", "failed", "sources"]) {
    mkdirSync(path.join(runtime, directory), { recursive: true });
  }
  const ids = [];
  for (let sequence = 1; sequence <= count; sequence += 1) {
    const id = `sp_00112233445566aa${sequence.toString(16).padStart(16, "0")}`;
    ids.unshift(id);
    writeFileSync(
      path.join(runtime, "spoken", `${String(sequence).padStart(3, "0")}-${id}-af_heart-say.txt`),
      `Change number ${sequence} is ready for you to look at. All the checks passed. ` +
        "It also covers the case you asked about yesterday, so nothing else is waiting on it.",
    );
    writeFileSync(
      path.join(runtime, "sources", `${id}.json`),
      JSON.stringify({ version: 2, source: "Speed test", inbox: null }),
    );
  }
  writeFileSync(path.join(runtime, "history-order.json"), JSON.stringify({ version: 2, ids }));
  writeFileSync(
    path.join(runtime, "next-sequence.json"),
    JSON.stringify({ version: 1, namespace: "00112233445566aa", next_sequence: count + 1 }),
  );
}

function status() {
  try {
    return JSON.parse(readFileSync(path.join(runtime, "status.json"), "utf8"));
  } catch {
    return null;
  }
}

async function until(read, message, timeout = 60_000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = await read();
    if (value) {
      return value;
    }
    await sleep(5);
  }
  throw new Error(message);
}

/**
 * Epoch time at which the speaker ran for this row. Once it runs, the engine logs how long
 * the silence before this speech was. The first speech of a run has no silence before it, so
 * for that one this returns when the engine was about to open the speaker
 */
function soundStartedAt(id, since, isFirst = false) {
  return until(() => {
    for (const line of readFileSync(path.join(runtime, "log.txt"), "utf8").split(/\r?\n/)) {
      const match = /^(\d\d):(\d\d):(\d\d)\.(\d{3}) (play|boundary) (.*)$/.exec(line);
      if (match?.[5] === (isFirst ? "play" : "boundary") && match[6].includes(id)) {
        const time = new Date();
        time.setHours(Number(match[1]), Number(match[2]), Number(match[3]), Number(match[4]));
        if (time.getTime() >= since) {
          return time.getTime();
        }
      }
    }
    return null;
  }, `No sound was logged for ${id}`);
}

/** Run `act` in the window and time how long until `done` is true and painted */
function timed(page, act, done, argument) {
  return page.evaluate(async ([actSource, doneSource, value]) => {
    const evaluate = (source) => (0, eval)(`(${source})`);
    const isDone = evaluate(doneSource);
    const started = performance.now();
    evaluate(actSource)(value);
    await new Promise((resolve, reject) => {
      const deadline = started + 60_000;
      const check = () => {
        if (isDone(value)) {
          requestAnimationFrame(() => setTimeout(resolve));
        } else if (performance.now() > deadline) {
          reject(new Error(`Timed out: ${doneSource}`));
        } else {
          setTimeout(check);
        }
      };
      check();
    });
    return performance.now() - started;
  }, [act.toString(), done.toString(), argument]);
}

function speak(text) {
  return new Promise((resolve, reject) => {
    const child = spawn(options.engine, ["speak", text, "--source", "Speed test"], {
      env: environment,
      windowsHide: true,
      stdio: ["ignore", "pipe", "inherit"],
    });
    let output = "";
    child.stdout.on("data", (data) => {
      output += data;
    });
    child.once("error", reject);
    child.once("exit", (code) =>
      code === 0 ? resolve(output.trim()) : reject(new Error(`speak exited with ${code}`)));
  });
}

async function settle(page) {
  await page.evaluate(() => window.superSpeech.mutateTimeline({ type: "clear" }));
  await until(
    async () => await page.locator("body").getAttribute("data-state") === "idle" &&
      await page.locator(".speechicle-item.is-current").count() === 0,
    "The app did not become idle",
  );
  // Let every timer in the app and the engine reach its idle rhythm
  await sleep(300 + Math.random() * 700);
}

let app;
try {
  seedHistory(Number(options.history));
  const launched = Date.now();
  app = await electron.launch({
    executablePath: path.join(home, "node_modules", "electron", "dist", `electron${suffix}`),
    args: [options.app, `--user-data-dir=${path.join(root, "profile")}`],
    env: environment,
  });
  const page = await app.firstWindow();
  const shown = await page.evaluate(() => new Promise((resolve) => {
    new PerformanceObserver((list) => {
      const paint = list.getEntriesByName("first-contentful-paint")[0];
      if (paint) {
        resolve(performance.timeOrigin + paint.startTime);
      }
    }).observe({ type: "paint", buffered: true });
  }));
  record("open app: window painted", shown - launched);
  await until(async () => await page.locator(".speechicle-item").count() > 0, "No rows appeared");
  record("open app: history on screen", Date.now() - launched);
  // An agent speaks before the voice model has loaded
  const early = await speak("The app has just opened.");
  record("open app: first speech starts", await soundStartedAt(early, launched, true) - launched);
  // Let it finish, because older engines log the silence before a speech only after that
  await until(() => status()?.state === "idle", "The first speech did not finish");
  await settle(page);

  for (let round = 0; round < rounds; round += 1) {
    // An agent speaks: the row must reach the window and the sound must start
    const text = `Round ${round} is ready for you.`;
    const seen = page.evaluate((wanted) => new Promise((resolve) => {
      const check = () => {
        const found = [...document.querySelectorAll(".speechicle-item .queue-copy p")]
          .some((element) => element.textContent === wanted);
        found ? resolve(performance.timeOrigin + performance.now()) : setTimeout(check);
      };
      check();
    }), text);
    const spoke = Date.now();
    const id = await speak(text);
    record("agent speaks: command returns", Date.now() - spoke);
    record("agent speaks: row on screen", await seen - spoke);
    record("agent speaks: sound starts", await soundStartedAt(id, spoke) - spoke);
    await settle(page);

    // Double-click it to hear it again, then an older row that was never heard since launch
    const replay = async (name, target) => {
      const clicked = Date.now();
      const update = timed(
        page,
        (row) => document.querySelector(`[data-item-id="${row}"] .speechicle-content`)
          .dispatchEvent(new MouseEvent("dblclick", { bubbles: true })),
        (row) => document.querySelector(`[data-item-id="${row}"]`)?.matches(".is-current") &&
          document.querySelector(`[data-item-id="${row}"] .speechicle-status`)
            .textContent === "Speaking",
        target,
      );
      record(`${name}: sound starts`, await soundStartedAt(target, clicked) - clicked);
      record(`${name}: row updated`, await update);
    };
    await replay("replay a reply heard before", id);

    record("pause", await timed(
      page,
      () => document.querySelector("#playback-button").click(),
      () => document.body.dataset.state === "paused",
    ));
    record("resume", await timed(
      page,
      () => document.querySelector("#playback-button").click(),
      () => document.body.dataset.state !== "paused",
    ));
    await settle(page);

    const rows = await page.locator(".speechicle-item.is-history").evaluateAll((elements) =>
      elements.map((element) => element.dataset.itemId));
    await replay("play an older reply", rows.at(-1 - round));
    record("clear all", await timed(
      page,
      () => document.querySelector("#clear-queue-button").click(),
      () => document.querySelector("#clear-queue-button").matches(".is-hidden") &&
        !document.querySelector("#clear-queue-button").disabled,
    ));
    await settle(page);

    await page.locator(`[data-item-id="${rows[10]}"]`).scrollIntoViewIfNeeded();
    await sleep(200 + Math.random() * 300);
    record("delete a row", await timed(
      page,
      (row) => {
        document.querySelector(`[data-item-id="${row}"] .queue-menu-button`).click();
        document.querySelector("#queue-action-menu .is-delete").click();
      },
      (row) => !document.querySelector(`[data-item-id="${row}"]`),
      rows[10],
    ));
    await sleep(Math.random() * 300);
    record("reorder a row", await timed(
      page,
      (row) => document.querySelector(`[data-item-id="${row}"] .timeline-drag-handle`)
        .dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowUp", bubbles: true })),
      (row) => document.querySelector(`[data-item-id="${row}"]`)
        .nextElementSibling?.dataset.itemId === document.body.dataset.above &&
        !document.querySelector(`[data-item-id="${row}"] .timeline-drag-handle`).disabled,
      await page.evaluate((row) => {
        document.body.dataset.above =
          document.querySelector(`[data-item-id="${row}"]`).previousElementSibling.dataset.itemId;
        return row;
      }, rows[8]),
    ));
    await sleep(Math.random() * 300);
    record("expand a row", await timed(
      page,
      (row) => document.querySelector(`[data-item-id="${row}"] .speechicle-content`).click(),
      (row) => document.querySelector(`[data-item-id="${row}"]`).matches(".is-expanded"),
      await page.locator(".speechicle-item.is-history:not(.is-expanded)").nth(3)
        .getAttribute("data-item-id"),
    ));
    await sleep(Math.random() * 300);
    record("load 50 more", await timed(
      page,
      () => {
        document.body.dataset.rows = document.querySelectorAll(".speechicle-item").length;
        document.querySelector(".load-history-button").click();
      },
      () => document.querySelectorAll(".speechicle-item").length >
        Number(document.body.dataset.rows) + 40,
    ));
    await sleep(200);
  }

  const summary = Object.fromEntries(Object.entries(samples).map(([name, values]) => {
    const sorted = [...values].sort((first, second) => first - second);
    return [name, { median: sorted[Math.floor(sorted.length / 2)], samples: values }];
  }));
  console.log(JSON.stringify(summary));
} catch (error) {
  console.error("Partial samples", JSON.stringify(samples), JSON.stringify(status())?.slice(0, 600));
  throw error;
} finally {
  await app?.close().catch(() => undefined);
  rmSync(root, { recursive: true, force: true, maxRetries: 20, retryDelay: 250 });
}
