# Architecture

## Scope

This is the main technical guide for both Super Speech installations. Start
with [README.md](README.md) for the product overview.

The desktop app and headless skill use one Python speech engine. Electron adds
the window, tray, installer, and process supervision. It does not have another
timeline storage or playback implementation.

## System at a glance

Four parts work together:

1. The platform launcher is the command that an agent uses
2. The Python engine stores speech, creates audio, and plays it
3. Electron main starts and watches the engine, then passes approved commands
   between the window and the engine
4. The renderer draws the window from engine status

The launcher uses the desktop engine when `~/.super-speech/install.json` points
to a valid installation. Otherwise, it uses the private engine inside the
headless skill.

## Words used in this guide

- A **Speechicle** is one complete spoken reply. It stays one timeline row and
  one replay target
- A **piece** is a smaller sentence-sized part prepared inside a Speechicle
- **Waiting** contains the Speechicles that will play after Current
- **History** contains inactive Speechicles. Rows enter it after playback
  finishes, Skip, Clear all, manual archive, or a synthesis failure after
  playback began
- The **playback boundary** is the dividing point between Waiting and History
- **Current** is the one Speechicle occupying the playback boundary
- **Queue** contains Current and all Waiting Speechicles
- A **row** is the card that represents a Speechicle in the desktop window

Older command names and internal variables sometimes use `chunk` for a
Speechicle. A `piece` always means one smaller synthesis unit inside it.

## One spoken reply from start to finish

1. The agent calls the platform launcher once with the complete spoken reply
2. The launcher chooses the desktop or headless engine
3. The engine stores one Speechicle in Queue
4. The engine splits its text into pieces and prepares them in order
5. Playback begins as soon as the first piece is ready
6. Engine status tells the app which piece is current
7. After the last piece finishes, the stored file moves from Queue to `spoken/`
   and appears in History

Preparing smaller pieces reduces the delay before speech begins. The first piece
is often one sentence. Each later piece may be as long as the text before it and
the first piece together, up to 250 characters, so it is usually ready before the
speech reaches it. The pieces do not become separate rows and do not change
replay behavior.

## Stored data

Desktop state lives in `~/.super-speech/`. Headless state lives in `runtime/`
inside the installed skill.

Each runtime has three speech directories:

- `queue/` owns Current and Waiting membership
- `spoken/` owns History membership
- `failed/` holds speech that could not be prepared

Optional source labels and agent inbox paths are stored in `sources/` as small
versioned JSON files keyed by public Speechicle ID. The directory keeps its
legacy name, but version 2 records both fields. Metadata therefore follows the
same Speechicle across voice changes and moves between Queue and History.
Version 1 source-only files remain readable. Missing or damaged metadata never
prevents playback.

A Queue filename looks like:

```text
001-sp_0123456789abcdef0000000000000001-af_heart-g250-say.txt
```

The filename stores a local sequence, public ID, voice, and optional gap. The
public ID stays with the Speechicle when it moves or changes voice. Callers copy
the ID exactly and do not need to understand the filename.

`next-sequence.json` stores a random installation ID and the next number to use.
Startup creates or repairs it after checking the complete stored timeline.
Normal `speak` calls then advance this small file without scanning History. The
installation ID and sequence together form each public ID. The counter advances
before its Queue file is published, so a crash can leave a skipped number but
cannot reuse the reserved public ID during normal operation.

Physical directories decide which section contains a Speechicle.
`queue-order.json` and `history-order.json` store only the relative display
order inside their sections. Startup can repair a valid order file that missed
a completed file move. It can also remove one proven exact Queue and History
copy left by an old interrupted playback. It stops on malformed data, duplicate
live sequences, or any duplicate ID whose ownership is unclear.

Older installations may contain `speechicle-index.json`. It is read only while
upgrading old filenames, then deleted after the new files and order data have
been checked.

## Timeline and playback rules

The visible window keeps newest Waiting rows above Current and History below
Current. When Current finishes, the same row crosses into the top of History
without changing the order of the cards around it.

Selecting a row moves the playback boundary without reordering the list:

- Selecting Current resumes it from the same sample when paused; a
  double-click in the window restarts it from its beginning (`restart` on
  the play mutation)
- Selecting a Waiting row moves Current and the older Waiting rows below it
  into History
- Selecting a History row makes it Current and makes the rows above it Waiting
- Selecting another voice keeps the same ID, text, and row position

Only a drag changes relative order. Reordering Waiting or History does not
replace Current or discard its audio.

Current remains Current while its first piece is being prepared, while it is
playing, while paused, and during a gap between pieces. Idle and Holding both
mean there is no Current and no Waiting. Holding also means the pause request
is saved, so the next Speechicle becomes paused Current speech. These rules keep
Paused without Current and Waiting without Current out of engine status and the
window model.

## Status sent to the app

The engine writes a versioned `status.json` snapshot. Source code owns the exact
version number and field checks.

Each snapshot contains:

- Current, all Waiting rows, and an initially 50-row History view
- The total History count, which may be larger than the visible list
- Engine process ID, lifecycle state, and publication time
- A timeline revision that increases when visible identity, order, voice, or
  source label, inbox availability, or History count changes
- The current piece number and its Unicode text offsets
- `waiting_for_quiet: true` while Current waits for other apps to go quiet
  or for the user to finish dictating, and not once its audio plays. The
  field is absent otherwise, so older readers still accept the snapshot

For historical protocol compatibility, JSON `current` contains Current while
JSON `queue` contains Waiting only. The conceptual Queue is both fields
together.

The renderer uses the piece offsets to show the current piece without
changing the text's line breaks. It uses the revision before the publication
time, so a late status read cannot undo a newer command result.

The engine writes status to a temporary file and then swaps it into place, so
the app never reads half a snapshot. Short Windows replacement collisions are
retried. A persistent failure creates `status.failed`; the app then stops
trusting the previous snapshot.

While it plays, the engine publishes the elapsed time four times a second. A
command publishes its result at once. Otherwise the engine publishes once a
second, only to show that it is alive.

Electron main watches the file and sends the window each status in which
something visible changed. The window also asks for the status every five
seconds, in case a change was missed. It keeps the nodes of rows that did not
change and rebuilds only those that did.

Load more asks the control endpoint to grow that same History view by 50 rows.
The engine keeps the larger limit until restart and acknowledges it with a
published snapshot. Status updates, mutation results, reply lookup, and the bottom-of-
History drag target all use this one view. The renderer does not merge a second
list of older rows into changing playback state.

## Waiting for other apps to go quiet

On Windows, the Settings option "Wait until other apps are quiet" creates the
`WAIT_FOR_QUIET` file in the runtime folder. While it exists and speech is
queued, a background thread reads Windows' per-app sound meters on every active
output device 20 times a second, skipping the engine's own process. Another
app counts as playing when its meter is above about -50 dBFS. An idle engine
reads no meters, because each read costs about 2 ms of CPU.

Before each Speechicle starts, after its usual short gap, the engine waits
until it has seen one second with no sound from other apps, so pauses between
another voice's words do not count as quiet. Quiet counts only from when
sampling began, so the first reply after idle time waits at least that second
from when it was queued, usually while its first piece is still being prepared.
Current shows "Waiting for quiet" in the window meanwhile. The wait has no time
limit: speech never starts over another app's sound by itself. Pause, Skip,
Play, and other commands work during the wait. Quiet while speech is paused does
not end it: Resume checks again whether other apps are quiet. A row started with
Play never waits for other apps, in any of its pieces; the rows after it do.

Each later piece of any other Speechicle waits the same way before it starts.
The gap while the next piece is prepared can pass one second, and another app
that waits for quiet may start speaking in it. Without this wait, both would
speak at once. The engine's own speech never counts, so a short gap between its
pieces does not make it wait. Skip, Stop and Interrupt end the wait at once.
Stop and Interrupt leave the Speechicle queued, so the next engine reads it
from its beginning. Stop during playback still lets speech finish.

### The waiting chime

Someone watching a film cannot see that speech waits for it, so a soft chime of
two notes says so. It sounds when another app has been playing for a full
second, and once more if speech still waits ten seconds later. The second of
quiet that every reply waits for, even in a silent room, and a short
notification sound therefore stay without a chime.

A wait lasts until speech starts or the queue empties, and it chimes at most
twice, so a long film is not disturbed all evening. Speech that joins the queue
meanwhile, or takes over from a skipped row, does not chime anew. Another app
that pauses for under a second is still the same wait. If it pauses for longer
and nothing else holds speech, speech starts, which ends the wait, so the next
Speechicle may chime again. So may a later piece of the same one, when the other
app has started again.

The chime never starts while the user dictates, as marked by `dictating.alive`
(see below), or while speech is paused. If another app still plays once that
ends, the chime sounds then. Dictation or Pause that begins during the chime
cuts it off, and so does speech or a Queue that empties. An open microphone
alone does not silence the chime, because apps that listen for a spoken name
keep one open all day. In a call, the other person's voice holds speech back and
chimes, like a film.

The engine makes the notes itself, with a peak equal to the loudest that other
apps' meters read in the last second. A chime therefore stands out over a loud
video and stays soft over a quiet one. The peak never goes below 0.1 or above
0.6 of full scale. The engine plays the notes from its own process, so the sound
meters skip them as they skip speech. The chime is not a Speechicle and appears
in neither the timeline nor status. It is no speech either, so other apps do not
find it in `audible-spans.json`, and the microphone mute does not cover it. The
chime is on unless the runtime folder holds `WAITING_CHIME_OFF`, which the
Settings option "Play a soft chime when waiting" creates and removes.

### Waiting while the user dictates

A local dictation app can hold speech while the user talks to it. While a
dictation is being recorded, the app keeps touching `dictating.alive` in the
runtime folder, and it removes the file as soon as the recording ends. The
same wait, before each Speechicle and each later piece, also holds while that
file exists and was touched under two seconds ago. So speech starts as soon as
the recording ends, not when the text has been pasted. A dictation app that
crashes cannot remove the file, so a file left untouched for two seconds counts
as removed. No setting turns this on; only a dictation app writes the file, on
any platform. Current shows "Waiting for quiet" meanwhile. The wait gives up
after 10 minutes, so a signal that never ends cannot hold speech forever.
Speech then still waits for other apps to go quiet, when that is turned on. A
row the user picks to play skips the wait before its first piece, as it does for
other apps. WhisperPilot writes this file.

## Voice models

Kokoro loads at startup. `SpeechSynthesizer` delegates Kokoro voices to it and
loads the separate Piper Alba model only when `piper_alba` is first requested.
Alba uses sherpa-onnx with two CPU threads and returns 22,050 Hz samples; Kokoro
returns 24,000 Hz samples. Both feed the existing piece buffer and audio player.
There is no provider-specific playback state or drainer.

The Alba archive is SHA-256 pinned and includes its eSpeak data. The desktop
installer bundles it and headless setup downloads it alongside Kokoro. Lazy
loading avoids extra memory for users who never select Alba. Both loaded models
are retained to avoid repeatedly loading them for interleaved voices.

Chotu voices prefix the corresponding Kokoro IDs with `chotu_`. They use
Kokoro's eSpeak tokenizer with the voice's US or UK accent. The synthesizer
maps the phonemes to Chotu's vocabulary and runs the unquantized (fp32) ONNX
graph once per player piece. It reuses the session and resets decoder state
between pieces. No extra speech runtime or network access is needed at playback.

`phonon_default` is Gradium's Phonon 31m model with its stock voice, run by
the `ptts` package. It loads on first use with two CPU threads and returns
24,000 Hz samples for each piece into the same buffer and player. Its four
files come from a pinned Hugging Face revision and are downloaded and
SHA-256-checked by the same engine code that installs Kokoro. The desktop
installer bundles them and headless setup downloads them alongside Kokoro and
Alba. The Windows runtime needs AVX2; without it, the voice is refused when
queued instead of stopping the engine.

On Windows, `win_default` uses the default voice set in Control Panel's Text
to Speech dialog (`sapi.cpl`). Its first use starts one hidden Windows
PowerShell process that loads System.Speech. That process then renders each
piece into 22,050 Hz 16-bit samples, which feed the same buffer and player. A failed or exited helper fails
that piece and is replaced on the next one. One ID covers the system default
because installed Windows voices differ between machines, while voice IDs are
fixed in filenames and the app's voice list. Other platforms reject this voice
when it is queued.

The manual composer's default voice is a local UI preference, not an override
for agents. Agent commands still choose their own voice. Turning off extra
voices resets an archived manual default to Heart.

### Rendered audio that is kept

The synthesizer keeps the last 64 MB of rendered pieces in memory, about eleven
minutes of speech. Hearing a reply again, or playing a Waiting row after a
reorder dropped its rendered pieces, then needs no new synthesis. Audio is kept
per voice and text. It is lost when the engine exits. The Windows voice is not
kept, because the user can change it in Control Panel at any time.

Work that nobody waits for any more must not delay what the user just asked for.
Kokoro and Chotu renderings can be ended within milliseconds, so the engine ends
the rest of a row's rendering when a command takes its place.

## Commands and saved timeline changes

Headless callers send commands through the engine CLI. Electron sends desktop
commands to an authenticated loopback endpoint owned by the already-running
engine. This avoids starting a Python process for each click while keeping
command behavior in Python. The endpoint file includes a random token and the
owning process ID, so Electron rejects stale endpoints after an engine restart.

The player and the worker wait for a signal, not for the next look at the disk.
A command from the window sets it inside the engine. `speak` runs in its own
process, so after it has stored the speech it sends `wake` to the endpoint. Both
threads still look every 200 ms, so speech starts even if that signal is lost or
the running engine is older than the command.

Pause and Resume use an ordered `PAUSE` marker, so paused Current speech and an
empty Holding timeline stay paused across an engine restart. Skip, Stop, and
Interrupt name the engine process they belong to, so an old destructive command
cannot affect a replacement process.

Pause and Resume return only after the live audio object acknowledges the
applied state. A single ordered background writer then saves the compatibility
marker, so disk latency is not part of the click-to-audio path. The renderer
does not predict the result. While awaiting the reply, it keeps the confirmed
playback state and the button's hover and focus appearance. It marks the button
busy and rejects repeated commands without applying native disabled styling.
The acknowledgement supplies the next playback state; a failed command leaves
the confirmed state visible.

Clear all owns a separate Clearing state. It closes
the live audio gate before publishing the saved timeline transaction and keeps
the old stream silent until that stream detaches. Clearing never writes a Pause
marker or exposes Paused, and Ready appears only after the engine confirms the
commit.

Enqueue from the desktop, Play, move, archive, delete, voice change, and clear
use one kind of saved change file. Requests are stored on disk and handled one
at a time in creation order. Each result says:

- `committed` when the change finished
- `rejected` when nothing changed and the engine can explain why
- `unconfirmed` when storage may have changed but the engine cannot prove the
  result

An unconfirmed result stops further timeline changes until startup recovery
finishes the saved plan. The app adopts the engine's result snapshot instead of
guessing from local UI state.

## Agent inbox messages

An agent may pass one absolute file path with `speak --inbox`. The path becomes
optional metadata for that Speechicle. It is not part of Queue order or
playback state.

For an inbox-enabled row, the renderer can ask Electron main to send a message
using only the public Speechicle ID and text. Electron main reads checked engine
status again, finds the matching inbox itself, and appends one JSON object plus
a newline. The renderer never chooses a destination path. Appends are
serialized, flushed before success is reported, and do not change the timeline
revision.

The main composer uses the same send operation. It lists unique inboxes from
loaded Speechicles and submits the selected Speechicle ID, never an arbitrary
path. Selecting an inbox changes the action to Send reply and hides the voice
control, because the message is written to the agent rather than spoken.

Every message has protocol version 1, kind `user_message`, a unique message ID,
UTC time, the Speechicle ID, optional source label, and user text. The engine's
`listen-inbox` command creates the file, emits complete saved lines, and then
follows complete new lines. JSON Lines keeps message boundaries clear and lets
an agent deduplicate after restarting its listener.

The inbox is durable delivery, not an agent wake-up service. The receiving task
must keep a listener running or inspect saved messages when it resumes.

See [skills/super-speech/SKILL.md](skills/super-speech/SKILL.md) for the exact
agent commands.

## Startup, locking, and crash recovery

Only the process holding `engine.lock` may prepare the runtime. It first removes
stale command markers from the previous process, then publishes Loading status
and a heartbeat. The app can show a real startup state even when an old timeline
takes time to upgrade.

Preparation runs before normal work:

1. Finish an interrupted old identity or timeline change
2. Upgrade old filenames and order files when needed
3. Check the current files and repair safe order gaps
4. Create or repair the sequence counter
5. Remove the old identity index
6. Open the runtime to commands

Agent commands wait for startup checks to finish before touching the timeline.

The engine then answers commands and publishes its normal state while the voice
model, the slowest part of startup, still loads on the worker thread. Speech
queued meanwhile becomes Current and starts once the model is ready. If the
model cannot load within two minutes, or synthesis fails for good, the engine
stops with the error in its log. The app starts another; without the app, the
next command does.

The window opens before the engine starts and shows the rows of the last stored
status. A command sent from it before the engine answers waits up to 20 seconds.

`TimelineStorage` uses one thread lock and one cross-process `timeline.lock` for
changes that must agree across several files. Normal enqueue reads only the
small counter and writes Queue, so its lock time does not grow with History.
Playback-side moves wait for the current writer rather than killing the engine
after an arbitrary timeout. Separate command processes still have a time limit,
so a truly stuck command can report an error.

Multi-file changes first save their intended final layout in
`timeline-intent.json`. Startup checks that plan and finishes it before another
timeline change can begin.

## Desktop process boundary

Electron main starts the standalone engine and watches it. If an agent command
started a compatible engine first, the app uses that same process. If it later
exits, the app starts a replacement with increasing delays between repeated
failures.

The preload script exposes a small list of approved functions to the window.
The renderer cannot read files, start programs, or use Node.js. It receives
checked status and sends commands through Electron main.

## Code map

- `skills/super-speech/engine/timeline_storage.py` owns stored speech files,
  section order, allocation, locks, upgrade plans, and crash recovery
- `skills/super-speech/engine/file_lock.py` provides the small cross-process lock
  used by the engine and timeline storage
- `skills/super-speech/engine/engine_control.py` owns the authenticated local
  endpoint and audio-state acknowledgement. `control_http.py` is its HTTP part,
  which only a running engine loads
- `skills/super-speech/engine/super_speech_engine.py` owns synthesis, playback,
  commands, engine lifecycle, and status
- `skills/super-speech/engine/pauseable_audio.py` owns sample-accurate pause and
  resume in the audio callback
- `skills/super-speech/engine/speech_synthesizer.py` routes voice synthesis,
  installs the pinned Alba bundle, lists voices this machine cannot render, and
  runs the Windows speech helper
- `skills/super-speech/engine/speechicle_identity.py` describes old-to-current
  filename upgrades
- `skills/super-speech/engine/mutation_protocol.py` checks timeline mutation
  requests and results
- `skills/super-speech/engine/inbox_listener.py` follows complete agent inbox
  messages
- `skills/super-speech/engine/waiting_chime.py` decides when the chime for
  waiting speech sounds, and makes and plays it
- `skills/super-speech/engine/audibility.py` tracks when speech is audible and
  publishes those stretches for local apps that must ignore Super Speech
- `skills/super-speech/engine/microphone_mute.py` mutes Windows microphones
  while speech is audible and restores them after a recent engine crash
- `skills/super-speech/engine/other_audio.py` notices when other apps make
  sound, so speech can wait for quiet
- `skills/super-speech/engine/windows_audio.py` calls the Windows Core Audio
  API for the microphone and other-app sound modules
- `app/electron/main.ts` owns the window, tray, engine supervision, installer
  integration, and calls from the renderer
- `app/electron/agent-inbox.ts` validates and appends user messages without
  accepting a path from the renderer
- `app/electron/engine-control.ts` validates the endpoint and sends desktop
  commands to the running engine
- `app/electron/engine-settings.ts` reads and writes the settings that reach the
  engine as files
- `app/electron/atomic-file.ts` safely replaces the desktop install manifest
- `app/electron/managed-skill.ts` preserves or updates app-managed agent skills
- `app/electron/tray-menu.ts` maps engine state to the tray playback action
- `app/src/runtime.ts` checks engine status and defines the desktop data shapes
- `app/src/main.ts` renders the window and handles its controls
- `app/src/timeline-drag-model.ts` contains the pure drag state machine
- `tests/test_timeline_storage.py` covers storage directly
- `tests/engine_test_support.py` provides shared, silent engine test fixtures
- `tests/test_engine_protocol.py` covers public status and mutation shapes
- `tests/test_engine_lifecycle.py` covers commands, status, startup, and controls
- `tests/test_engine_playback.py` covers selection, synthesis, and playback
- `tests/test_engine_timeline.py` covers engine-level mutations and recovery
- `tests/test_engine_responsiveness.py` covers acting on signals and loading the
  voice model while commands are answered
- `tests/test_waiting_chime.py` covers when the chime sounds, on a test clock
- `app/src/*.test.ts` covers desktop status and drag logic without audio
- `app/scripts/smoke_*.mjs` covers real Electron behavior with silent audio

## Distribution and licensing boundaries

- Build the standalone engine separately for Windows x64 and macOS arm64
- Keep installed code and models read-only, with mutable desktop state in the
  user's home directory
- Keep every headless component inside its installed skill folder
- Ship engine source, dependency notices, and license files with the installer
- Sign the Electron app, installer, engine, and native libraries for a public
  Windows release
- Sign nested macOS code, then notarize the complete app

The standalone engine contains GPL-covered phonemization components. The
Electron frontend remains a separate MIT process. See
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for dependency details.

## Options considered

### Python-only app

This would use one language, but a polished cross-platform tray UI would still
need Qt/QML or another large UI runtime. The earlier Tkinter and pystray
prototype was Windows-focused and did not meet this app's UI goal.

### Electron plus Python

This keeps the working Kokoro, ONNX Runtime, eSpeak, NumPy, PortAudio, and
sample-accurate pause code. The standalone engine also keeps synthesis and audio
failures outside the renderer.

This is the selected design.

### Electron and TypeScript only

This removes Python source but still needs native inference, phonemization,
audio, device recovery, buffering, and pause behavior. It is an engine rewrite,
not a packaging shortcut.

### Tauri plus Python

This adds Rust as a third language without removing the Python engine. An
earlier Tauri attempt also had enough desktop integration problems that this
project chose Electron instead.
