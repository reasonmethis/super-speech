import assert from "node:assert/strict";
import { createServer } from "node:http";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import {
  clearEngineControlCache,
  parseEngineControlEndpoint,
  parsePlaybackControlAck,
  runEngineControl,
  subscribeEngineEvents,
} from "./engine-control.ts";

const ENGINE_PID = 123;

test("accepts only a strict endpoint owned by the current engine process", () => {
  const endpoint = {
    version: 1,
    engine_pid: ENGINE_PID,
    port: 4567,
    token: "a".repeat(64),
  };

  assert.deepEqual(parseEngineControlEndpoint(endpoint, ENGINE_PID), {
    port: endpoint.port,
    token: endpoint.token,
  });
  assert.equal(parseEngineControlEndpoint(endpoint, 456), null);
  assert.equal(
    parseEngineControlEndpoint({ ...endpoint, token: "unsafe" }, ENGINE_PID),
    null,
  );
  assert.equal(
    parseEngineControlEndpoint({ ...endpoint, port: 0 }, ENGINE_PID),
    null,
  );
  assert.equal(
    parseEngineControlEndpoint({ ...endpoint, extra: true }, ENGINE_PID),
    null,
  );
});

test("accepts only strict playback acknowledgements from the current engine", () => {
  const ack = {
    version: 1,
    engine_pid: ENGINE_PID,
    state: "paused",
    updated_at: 100,
    audio_state: "paused",
  };

  assert.deepEqual(parsePlaybackControlAck(ack, ENGINE_PID), {
    state: ack.state,
    updated_at: ack.updated_at,
  });
  assert.deepEqual(
    parsePlaybackControlAck(
      { ...ack, state: "holding", audio_state: "idle" },
      ENGINE_PID,
    ),
    { state: "holding", updated_at: ack.updated_at },
  );
  assert.equal(parsePlaybackControlAck(ack, 456), null);
  assert.equal(
    parsePlaybackControlAck({ ...ack, state: "loading" }, ENGINE_PID),
    null,
  );
  assert.equal(
    parsePlaybackControlAck({ ...ack, audio_state: "loading" }, ENGINE_PID),
    null,
  );
  assert.equal(
    parsePlaybackControlAck({ ...ack, extra: true }, ENGINE_PID),
    null,
  );
});

test("sends authenticated commands to the running engine endpoint", async () => {
  const runtime = await mkdtemp(path.join(tmpdir(), "super-speech-control-"));
  const token = "b".repeat(64);
  const requests: unknown[] = [];
  const server = createServer((request, response) => {
    let body = "";
    request.setEncoding("utf8");
    request.on("data", (chunk) => {
      body += chunk;
    });
    request.on("end", () => {
      assert.equal(request.url, "/v1/control");
      assert.equal(request.headers.authorization, `Bearer ${token}`);
      requests.push(JSON.parse(body));
      response.writeHead(200, { "Content-Type": "application/json" });
      response.end(JSON.stringify({ result: { state: "paused" } }));
    });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  try {
    const address = server.address();
    assert(address && typeof address === "object");
    await writeFile(
      path.join(runtime, "control.json"),
      JSON.stringify({
        version: 1,
        engine_pid: ENGINE_PID,
        port: address.port,
        token,
      }),
    );

    assert.deepEqual(
      await runEngineControl(runtime, ENGINE_PID, { command: "pause" }),
      { state: "paused" },
    );
    assert.deepEqual(requests, [{ command: "pause" }]);
  } finally {
    clearEngineControlCache(runtime);
    await new Promise<void>((resolve, reject) => {
      server.close((error) => error ? reject(error) : resolve());
    });
    await rm(runtime, { recursive: true, force: true });
  }
});

test("streams status snapshots from /v1/events", async () => {
  const runtime = await mkdtemp(path.join(tmpdir(), "super-speech-events-"));
  const token = "c".repeat(64);
  const server = createServer((request, response) => {
    assert.equal(request.url, "/v1/events");
    assert.equal(request.headers.authorization, `Bearer ${token}`);
    response.writeHead(200, { "Content-Type": "text/event-stream" });
    response.write(`data: ${JSON.stringify({ state: "idle", timeline_revision: 1 })}\n\n`);
    response.write(`data: ${JSON.stringify({ state: "playing", timeline_revision: 2 })}\n\n`);
    response.end();
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  try {
    const address = server.address();
    assert(address && typeof address === "object");
    await writeFile(
      path.join(runtime, "control.json"),
      JSON.stringify({
        version: 1,
        engine_pid: ENGINE_PID,
        port: address.port,
        token,
      }),
    );

    const events: unknown[] = [];
    await new Promise<void>((resolve, reject) => {
      const sub = subscribeEngineEvents(
        runtime,
        ENGINE_PID,
        (snapshot) => events.push(snapshot),
        () => resolve(),
      );
      if (!sub) {
        reject(new Error("subscription was not created"));
      }
    });
    assert.deepEqual(events, [
      { state: "idle", timeline_revision: 1 },
      { state: "playing", timeline_revision: 2 },
    ]);
  } finally {
    clearEngineControlCache(runtime);
    await new Promise<void>((resolve, reject) => {
      server.close((error) => error ? reject(error) : resolve());
    });
    await rm(runtime, { recursive: true, force: true });
  }
});
