import assert from "node:assert/strict";
import { mkdtemp, readdir, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import {
  MUTE_MICROPHONE,
  WAIT_FOR_QUIET,
  WAITING_CHIME,
  readEngineSetting,
  writeEngineSetting,
} from "./engine-settings.ts";

async function withRuntimeFolder(run: (directory: string) => Promise<void>): Promise<void> {
  const parent = await mkdtemp(path.join(tmpdir(), "super-speech-settings-"));
  try {
    // The app may change a setting before the engine has created its folder
    await run(path.join(parent, "runtime"));
  } finally {
    await rm(parent, { recursive: true, force: true });
  }
}

test("only the waiting chime is on before the user changes a setting", async () => {
  await withRuntimeFolder(async (directory) => {
    assert.equal(readEngineSetting(directory, MUTE_MICROPHONE), false);
    assert.equal(readEngineSetting(directory, WAIT_FOR_QUIET), false);
    assert.equal(readEngineSetting(directory, WAITING_CHIME), true);
  });
});

test("the engine finds a file while waiting is on or the chime is off", async () => {
  await withRuntimeFolder(async (directory) => {
    writeEngineSetting(directory, WAIT_FOR_QUIET, true);
    writeEngineSetting(directory, WAITING_CHIME, false);
    assert.deepEqual((await readdir(directory)).sort(), [
      "WAITING_CHIME_OFF",
      "WAIT_FOR_QUIET",
    ]);
    assert.equal(readEngineSetting(directory, WAIT_FOR_QUIET), true);
    assert.equal(readEngineSetting(directory, WAITING_CHIME), false);

    writeEngineSetting(directory, WAIT_FOR_QUIET, false);
    writeEngineSetting(directory, WAITING_CHIME, true);
    assert.deepEqual(await readdir(directory), []);
    assert.equal(readEngineSetting(directory, WAITING_CHIME), true);
  });
});

test("a setting that is not true or false changes nothing", async () => {
  await withRuntimeFolder(async (directory) => {
    writeEngineSetting(directory, WAITING_CHIME, false);
    assert.throws(() => writeEngineSetting(directory, WAITING_CHIME, "yes"), /true or false/);
    assert.equal(readEngineSetting(directory, WAITING_CHIME), false);
  });
});
