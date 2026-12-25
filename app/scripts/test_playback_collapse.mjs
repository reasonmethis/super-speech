import assert from "node:assert/strict";
import { existsSync, mkdirSync, readFileSync } from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";

const appDirectory = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const distDirectory = path.join(appDirectory, "dist");
const screenshotDirectory = process.env.SUPER_SPEECH_SCREENSHOT_DIR || "";

const MIME_TYPES = {
  ".css": "text/css; charset=utf-8",
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".png": "image/png",
  ".svg": "image/svg+xml",
};

function findBrowserExecutable() {
  if (process.env.PLAYWRIGHT_CHROME_PATH && existsSync(process.env.PLAYWRIGHT_CHROME_PATH)) {
    return process.env.PLAYWRIGHT_CHROME_PATH;
  }
  const candidates = process.platform === "win32"
    ? [
        "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
        "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
        "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
      ]
    : process.platform === "darwin"
      ? [
          "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
          "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ]
      : [
          "/usr/bin/chromium",
          "/usr/bin/chromium-browser",
          "/usr/bin/google-chrome",
        ];
  return candidates.find((candidate) => existsSync(candidate));
}

function startStaticServer(root) {
  return new Promise((resolve, reject) => {
    const server = http.createServer((request, response) => {
      const cleanPath = (request.url || "/").split("?")[0];
      const relativePath = cleanPath === "/" ? "index.html" : cleanPath.replace(/^\/+/, "");
      const filePath = path.resolve(root, relativePath);
      if (!filePath.startsWith(root) || !existsSync(filePath)) {
        response.writeHead(404);
        response.end("Not found");
        return;
      }
      const extension = path.extname(filePath).toLowerCase();
      response.writeHead(200, { "Content-Type": MIME_TYPES[extension] || "application/octet-stream" });
      response.end(readFileSync(filePath));
    });
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      if (!address || typeof address === "string") {
        reject(new Error("Could not resolve static server address"));
        return;
      }
      resolve({ server, url: `http://127.0.0.1:${address.port}` });
    });
  });
}

function activeSnapshot(overrides = {}) {
  return {
    version: 23,
    timeline_revision: 1,
    state: "playing",
    updated_at: 100,
    engine_pid: 4821,
    engine_running: true,
    installed: true,
    current: {
      id: "sp_00000000000000000000000000000014",
      text: "The build finished cleanly and every unit test passed. You can collapse the top box into one calm row while keeping pause, follow, and status right at hand.",
      voice: "af_heart",
      source: "Agent task",
      piece: 1,
      piece_count: 2,
      piece_start: 0,
      piece_end: 54,
      elapsed_seconds: 3.1,
    },
    queue_count: 2,
    queue: [
      {
        id: "sp_00000000000000000000000000000015",
        text: "When you expand a longer Speechicle in the list below, collapsing the top playback widget frees roughly three hundred pixels of vertical room. That extra space lets multi-sentence explanations stay readable without constantly scrolling back and forth, while the single compact row above keeps large click targets ready for pausing, resuming, following the active piece, or typing a new message.",
        voice: "bm_fable",
        source: "Review notes",
      },
      {
        id: "sp_00000000000000000000000000000016",
        text: "Every voice and source label stays easy to distinguish across waiting and history entries.",
        voice: "af_bella",
        source: "Build watch",
      },
    ],
    history_count: 3,
    history: [
      {
        id: "sp_00000000000000000000000000000013",
        text: "Earlier replies stay in History so you can expand or replay any of them whenever you need.",
        voice: "bm_george",
      },
      {
        id: "sp_00000000000000000000000000000012",
        text: "Reordering waiting items never discards the currently playing audio buffer.",
        voice: "af_aoede",
      },
      {
        id: "sp_00000000000000000000000000000011",
        text: "Clear all moves active speech into History in one atomic update.",
        voice: "af_heart",
      },
    ],
    ...overrides,
  };
}

function idleSnapshot(overrides = {}) {
  const base = activeSnapshot();
  return {
    ...base,
    timeline_revision: 2,
    state: "idle",
    updated_at: 200,
    current: null,
    queue_count: 0,
    queue: [],
    ...overrides,
  };
}

async function setMockSnapshot(page, snapshot) {
  await page.evaluate((next) => {
    window.__setMockStatus(next);
  }, snapshot);
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await page.waitForFunction(
    (expectedState) => document.body.dataset.state === expectedState,
    snapshot.state,
  );
}

async function assertFoldedRowGeometry(page, label) {
  const metrics = await page.evaluate(() => {
    const rect = (selector) => {
      const element = document.querySelector(selector);
      if (!element) {
        return null;
      }
      const style = getComputedStyle(element);
      if (style.display === "none" || style.visibility === "hidden") {
        return null;
      }
      const box = element.getBoundingClientRect();
      return {
        left: box.left,
        right: box.right,
        top: box.top,
        bottom: box.bottom,
        width: box.width,
        height: box.height,
      };
    };
    const card = rect("#playback-card");
    const toggle = rect("#playback-toggle");
    const secondary = rect("#playback-secondary-action");
    const playback = rect("#playback-button");
    const targets = [
      { name: "toggle", box: toggle },
      ...(secondary ? [{ name: "secondary", box: secondary }] : []),
      { name: "playback", box: playback },
    ];
    return {
      card,
      targets,
      shellOverflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
      cardOverflow: document.querySelector("#playback-card").scrollWidth >
        document.querySelector("#playback-card").clientWidth + 1,
    };
  });

  assert.equal(metrics.shellOverflow, false, `${label}: horizontal page overflow`);
  assert.equal(metrics.cardOverflow, false, `${label}: horizontal playback-card overflow`);
  assert(metrics.card.height <= 80, `${label}: folded card should stay one compact row (got ${metrics.card.height}px)`);
  for (const { name, box } of metrics.targets) {
    assert(box, `${label}: missing target ${name}`);
    assert(box.width >= 40, `${label}: ${name} width ${box.width}px < 40px`);
    assert(box.height >= 40, `${label}: ${name} height ${box.height}px < 40px`);
    assert(box.left >= metrics.card.left, `${label}: ${name} clipped on left`);
    assert(box.right <= metrics.card.right + 0.5, `${label}: ${name} clipped on right`);
  }
  for (let index = 0; index < metrics.targets.length - 1; index += 1) {
    const current = metrics.targets[index];
    const next = metrics.targets[index + 1];
    const gap = next.box.left - current.box.right;
    assert(
      gap >= 8,
      `${label}: gap between ${current.name} and ${next.name} is ${gap.toFixed(1)}px (< 8px)`,
    );
  }
}

async function maybeScreenshot(page, name) {
  if (!screenshotDirectory) {
    return;
  }
  mkdirSync(screenshotDirectory, { recursive: true });
  await page.mouse.move(0, 0);
  await page.evaluate(() => {
    if (document.activeElement instanceof HTMLElement && document.activeElement.id !== "composer-text") {
      document.activeElement.blur();
    }
  });
  await page.waitForTimeout(220);
  await page.screenshot({ path: path.join(screenshotDirectory, `${name}.png`) });
}

assert(existsSync(path.join(distDirectory, "index.html")), "Build app/dist before running this test");

const executablePath = findBrowserExecutable();
assert(executablePath, "No Chromium-based browser executable found for headless renderer test");

const { server, url } = await startStaticServer(distDirectory);
const browser = await chromium.launch({ executablePath, headless: true });

try {
  const context = await browser.newContext({ viewport: { width: 420, height: 680 } });
  const initialStatus = activeSnapshot();
  await context.addInitScript((seed) => {
    let snapshot = seed;
    window.__setMockStatus = (next) => {
      snapshot = next;
    };
    window.superSpeech = {
      async getStatus() {
        return snapshot;
      },
      async loadHistory() {
        return snapshot;
      },
      async getVersions() {
        return { app: "0.7.2", engine: "0.7.2" };
      },
      async setPaused(paused) {
        snapshot = {
          ...snapshot,
          updated_at: snapshot.updated_at + 1,
          state: snapshot.current
            ? (paused ? "paused" : "playing")
            : (paused ? "holding" : "idle"),
        };
        return snapshot;
      },
      async mutateTimeline(mutation) {
        if (mutation.type === "enqueue") {
          const id = "sp_00000000000000000000000000000099";
          snapshot = {
            ...snapshot,
            timeline_revision: snapshot.timeline_revision + 1,
            updated_at: snapshot.updated_at + 1,
            state: "playing",
            current: {
              id,
              text: mutation.text,
              voice: mutation.voice,
              source: mutation.source,
              piece: 1,
              piece_count: 1,
              piece_start: 0,
              piece_end: Array.from(mutation.text).length,
              elapsed_seconds: 0,
            },
          };
          return { outcome: "committed", requestId: "1".repeat(24), resultId: id, snapshot };
        }
        return { outcome: "committed", requestId: "1".repeat(24), snapshot };
      },
      async sendInboxMessage() {},
      async getMuteMicrophone() {
        return null;
      },
      async setMuteMicrophone() {},
      async getWaitForQuiet() {
        return null;
      },
      async setWaitForQuiet() {},
      async getWaitingChime() {
        return null;
      },
      async setWaitingChime() {},
      async copyText() {},
      async openSetup() {},
      async minimize() {},
      async toggleMaximize() {},
      onMaximizedChange() {},
      async hide() {},
    };
  }, initialStatus);

  const page = await context.newPage();
  await page.goto(url, { waitUntil: "networkidle" });
  await page.waitForFunction(() => document.body.dataset.state === "playing");

  // 1. Default unfolded state and screen reader attributes
  const toggle = page.locator("#playback-toggle");
  assert.equal(await toggle.getAttribute("aria-expanded"), "true");
  assert.equal(await toggle.getAttribute("aria-label"), "Collapse playback panel");
  assert.equal(await page.locator("#status-live").getAttribute("role"), "status");

  const unfoldedMetrics = await page.evaluate(() => {
    const toggleBox = document.querySelector("#playback-toggle").getBoundingClientRect();
    const chevronBox = document.querySelector(".playback-toggle-chevron").getBoundingClientRect();
    return {
      card: document.querySelector("#playback-card").getBoundingClientRect().toJSON(),
      toggle: toggleBox.toJSON(),
      chevronCenter: {
        x: chevronBox.left + chevronBox.width / 2,
        y: chevronBox.top + chevronBox.height / 2,
      },
      list: document.querySelector("#speechicle-list").getBoundingClientRect().toJSON(),
    };
  });

  // 2. Clicking the header folds the box into one row with zero header jump
  await toggle.click();
  assert.equal(await toggle.getAttribute("aria-expanded"), "false");
  assert.equal(await toggle.getAttribute("aria-label"), "Expand playback panel");
  assert.equal(
    await page.evaluate(() => localStorage.getItem("super-speech-playback-collapsed")),
    "true",
  );
  await assertFoldedRowGeometry(page, "active 420px");

  const foldedMetrics = await page.evaluate(() => {
    const toggleBox = document.querySelector("#playback-toggle").getBoundingClientRect();
    const chevronBox = document.querySelector(".playback-toggle-chevron").getBoundingClientRect();
    return {
      card: document.querySelector("#playback-card").getBoundingClientRect().toJSON(),
      toggle: toggleBox.toJSON(),
      chevronCenter: {
        x: chevronBox.left + chevronBox.width / 2,
        y: chevronBox.top + chevronBox.height / 2,
      },
      list: document.querySelector("#speechicle-list").getBoundingClientRect().toJSON(),
    };
  });

  assert(
    Math.abs(foldedMetrics.card.x - unfoldedMetrics.card.x) <= 0.5,
    `Card X shifted when folding (${unfoldedMetrics.card.x} -> ${foldedMetrics.card.x})`,
  );
  assert(
    Math.abs(foldedMetrics.card.y - unfoldedMetrics.card.y) <= 0.5,
    `Card Y shifted when folding (${unfoldedMetrics.card.y} -> ${foldedMetrics.card.y})`,
  );
  assert(
    Math.abs(foldedMetrics.toggle.x - unfoldedMetrics.toggle.x) <= 0.5 &&
      Math.abs(foldedMetrics.toggle.y - unfoldedMetrics.toggle.y) <= 0.5 &&
      Math.abs(foldedMetrics.toggle.height - unfoldedMetrics.toggle.height) <= 0.5,
    `Header toggle jumped (${JSON.stringify(unfoldedMetrics.toggle)} -> ${JSON.stringify(foldedMetrics.toggle)})`,
  );
  assert(
    Math.abs(foldedMetrics.chevronCenter.x - unfoldedMetrics.chevronCenter.x) <= 0.5 &&
      Math.abs(foldedMetrics.chevronCenter.y - unfoldedMetrics.chevronCenter.y) <= 0.5,
    `Fold chevron jumped (${JSON.stringify(unfoldedMetrics.chevronCenter)} -> ${JSON.stringify(foldedMetrics.chevronCenter)})`,
  );
  assert(
    foldedMetrics.list.height - unfoldedMetrics.list.height >= 240,
    `Expected speechicle list to gain >= 240px height, gained ${foldedMetrics.list.height - unfoldedMetrics.list.height}`,
  );

  // 3. Clicking the playback button in the folded row only toggles pause/resume, never unfolds
  await page.locator("#playback-button").click();
  await page.waitForFunction(() => document.body.dataset.state === "paused");
  assert.equal(await toggle.getAttribute("aria-expanded"), "false");
  await page.locator("#playback-button").click();
  await page.waitForFunction(() => document.body.dataset.state === "playing");
  assert.equal(await toggle.getAttribute("aria-expanded"), "false");

  // 4. Clicking the secondary button while speaking opens full-text follow view and Escape returns folded
  const secondary = page.locator("#playback-secondary-action");
  await secondary.click();
  assert.equal(
    await page.locator("#playback-card").evaluate((el) => el.classList.contains("is-expanded")),
    true,
  );
  await page.keyboard.press("Escape");
  assert.equal(
    await page.locator("#playback-card").evaluate((el) => el.classList.contains("is-expanded")),
    false,
  );
  assert.equal(await toggle.getAttribute("aria-expanded"), "false");
  assert.equal(
    await page.evaluate(() => document.activeElement?.id),
    "playback-secondary-action",
  );

  // 5. Persistence across reload
  await page.reload({ waitUntil: "networkidle" });
  await page.waitForFunction(() => document.body.dataset.state === "playing");
  assert.equal(await toggle.getAttribute("aria-expanded"), "false");
  await assertFoldedRowGeometry(page, "reloaded 420px");

  // 6. Keyboard toggling with Enter and Space
  await toggle.focus();
  await page.keyboard.press("Enter");
  assert.equal(await toggle.getAttribute("aria-expanded"), "true");
  assert.equal(
    await page.evaluate(() => localStorage.getItem("super-speech-playback-collapsed")),
    "false",
  );
  await page.keyboard.press("Space");
  assert.equal(await toggle.getAttribute("aria-expanded"), "false");

  // 7. Waiting for quiet state at minimum width (380px)
  await page.setViewportSize({ width: 380, height: 620 });
  await setMockSnapshot(page, activeSnapshot({ waiting_for_quiet: true, updated_at: 105 }));
  assert.equal(await page.locator("#status-label").textContent(), "Waiting for quiet");
  await assertFoldedRowGeometry(page, "waiting-for-quiet 380px");
  // Verify status label is not truncated at 380px
  const statusTruncated = await page.locator("#status-label").evaluate(
    (el) => el.scrollWidth > el.clientWidth + 1,
  );
  assert.equal(statusTruncated, false, "Waiting for quiet status label must not truncate at 380px");
  await maybeScreenshot(page, "folded-waiting-for-quiet-dark-380");

  // 8. Idle state while folded: composer opens without unfolding, and playback button holds without unfolding
  await setMockSnapshot(page, idleSnapshot());
  await assertFoldedRowGeometry(page, "idle 380px");
  await maybeScreenshot(page, "folded-idle-dark-380");

  await secondary.click();
  assert.equal(await page.locator("#speech-composer").isVisible(), true);
  assert.equal(await toggle.getAttribute("aria-expanded"), "false");
  await maybeScreenshot(page, "folded-composer-dark-380");
  await page.keyboard.press("Escape");
  assert.equal(await page.locator("#speech-composer").isVisible(), false);
  assert.equal(await toggle.getAttribute("aria-expanded"), "false");
  assert.equal(
    await page.evaluate(() => document.activeElement?.id),
    "playback-secondary-action",
  );

  await page.locator("#playback-button").click();
  await page.waitForFunction(() => document.body.dataset.state === "holding");
  assert.equal(await toggle.getAttribute("aria-expanded"), "false");
  await assertFoldedRowGeometry(page, "holding 380px");

  // 9. Capture comparison screenshots across themes, widths, and folded/unfolded with a long Speechicle expanded
  await setMockSnapshot(page, activeSnapshot({ timeline_revision: 3, updated_at: 300 }));
  // Expand the long waiting Speechicle entry so both states show expanded-entry readability
  await page.locator('[data-item-id="sp_00000000000000000000000000000015"] .speechicle-content').click();
  await page.waitForFunction(() =>
    document.querySelector('[data-item-id="sp_00000000000000000000000000000015"]')
      ?.classList.contains("is-expanded")
  );

  const matrix = [
    { width: 420, height: 680, widthLabel: "420" },
    { width: 380, height: 620, widthLabel: "380" },
  ];
  for (const { width, height, widthLabel } of matrix) {
    await page.setViewportSize({ width, height });
    for (const theme of ["dark", "light"]) {
      await page.evaluate((nextTheme) => {
        localStorage.setItem("super-speech-theme", nextTheme);
        document.body.dataset.theme = nextTheme;
      }, theme);

      // Folded
      if ((await toggle.getAttribute("aria-expanded")) !== "false") {
        await toggle.click();
      }
      await assertFoldedRowGeometry(page, `folded ${theme} ${widthLabel}`);
      await maybeScreenshot(page, `folded-${theme}-${widthLabel}`);

      // Unfolded
      await toggle.click();
      assert.equal(await toggle.getAttribute("aria-expanded"), "true");
      await maybeScreenshot(page, `unfolded-${theme}-${widthLabel}`);
    }
  }

  // Also capture light idle at 420px to inspect button contrast without hover
  await page.setViewportSize({ width: 420, height: 680 });
  await page.evaluate(() => {
    document.body.dataset.theme = "light";
  });
  await setMockSnapshot(page, idleSnapshot({ timeline_revision: 4, updated_at: 400 }));
  if ((await toggle.getAttribute("aria-expanded")) !== "false") {
    await toggle.click();
  }
  await assertFoldedRowGeometry(page, "idle light 420px");
  await maybeScreenshot(page, "folded-idle-light-420");

  console.log("Playback collapse headless browser checks passed.");
} finally {
  await browser.close();
  server.close();
}
