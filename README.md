# Super Speech

Super Speech gives AI coding agents private voice replies. Kokoro, Piper, Chotu, and
Phonon speech synthesis runs on the user's computer, without an API key or
per-word bill.

One agent reply becomes one Speechicle. A Speechicle stays one row and one
replay target even though the engine prepares it in smaller pieces. Queue
contains one Current Speechicle plus any Waiting Speechicles. Current is the
reply being prepared, played, paused, or held for playback. It sits between
Waiting and History at the playback boundary.
Finished, skipped, cleared, or manually archived Speechicles appear in History.

## Choose an installation

### Desktop app

Choose the desktop app for a tray icon, pause and resume controls, a visible
timeline, replay, reordering, voice changes, typed or pasted speech, and Light
or Dark appearance. Agents can also opt into an inbox so the user can send a
reply directly from a Speechicle or the main composer. The installer contains the app, speech engine,
models, voices, and agent skill. It does not need a separate Python or Node.js
installation.

The Windows x64 installer is tested locally from this repository. A public
download has not been published yet. The Electron app is designed to support
macOS, but the current macOS engine requires Apple Silicon and macOS 14 or
newer, and that package has not been tested on Mac hardware.

See [app/README.md](app/README.md) to build and test the desktop app.

### Headless skill

Choose the headless skill when spoken replies are useful but the desktop UI is
not. It installs the same speech engine, model, and voices inside the skill
folder. Python 3.11, 3.12, or 3.13 is required for installation.

See [SETUP.md](SETUP.md) for the complete headless installation guide.

## Use Super Speech

Ask your agent:

> Use Super Speech for your replies until I tell you otherwise

The agent sends the complete spoken reply to the platform launcher once. The
launcher uses the desktop engine when the app is installed. Otherwise, it uses
the engine packaged inside the headless skill. The app and the skill share the
same Queue and playback implementation.

## Desktop controls

- A Reply button beside a Speechicle's voice means its agent supplied an inbox.
  Click it to write back. Delivery writes to that inbox; the agent must have
  arranged to watch it and wake its task
- Click the idle explanation to type. Choose Speak aloud and a voice, or choose
  an agent inbox and Send reply. Inbox destinations come from the loaded
  Speechicles, with one choice per inbox file
- Settings includes a default voice for new typed speech, initially Heart
- Alba is the Scottish female Piper voice also used in WhisperPilot. Its model
  loads on first use and stays available for subsequent speech. Kokoro voices
  remain available; switching voices does not change pause or replay behavior
- Chotu-TTS v0.3 has eight voices. Pick Chotu Heart in the app or pass
  `--voice chotu_af_heart`. The other IDs are `chotu_af_bella`, `chotu_af_nicole`,
  `chotu_am_adam`, `chotu_am_fenrir`, `chotu_am_michael`, `chotu_bf_emma`, and
  `chotu_bm_lewis`. Enable extra voices for Nicole, Adam, and Fenrir.
  Unprefixed names still select Kokoro. Chotu needs far less CPU than Phonon or
  Kokoro, so it suits a busy computer. It loads on first use and stays loaded
- Phonon is Gradium's Phonon 31m model with its stock voice, the voice
  WhisperPilot speaks with by default. It renders faster and with less CPU than
  Kokoro. It loads beside Kokoro on first use and stays loaded, adding about
  150 to 200 MB. On Windows it needs a processor with AVX2
- On Windows, the Windows voice uses the operating system's built-in speech.
  It needs far less CPU than Kokoro, so it suits a busy computer. It speaks with
  the default voice set in Control Panel's Text to Speech dialog (`sapi.cpl`)
- At the bottom of History, Load 50 more reveals older Speechicles. Loaded rows
  remain available until the engine restarts

- Pause stops at the current audio sample. When nothing is queued, Pause holds
  future Speechicles until Resume is clicked
- Click a Speechicle to expand its text, or double-click it to play it from
  the beginning, even while it is playing
- Click the voice beneath any Speechicle to play the same text with another
  installed voice
- Drag Waiting and History rows to reorder them
- Use a row's three-dot menu for the actions that apply there. Current has
  Pause or Resume while active and Play when stopped; Waiting and History have
  Play. While Current says "Waiting for quiet", Play starts it from the
  beginning over other apps' sound, just like a double-click.
  All rows have Copy text. Delete moves a Waiting row or Current held for
  quiet into History. In History it removes the row permanently. A row
  also has Reply when its agent is listening on an inbox
- Clear all stops Current and moves active speech into History
- When Super Speech is idle, type or paste text into the main card, choose a
  voice, and add it as a Speechicle
- Click the main text area to follow the current piece in a larger view
- Use Settings to switch appearance or reveal extra voices hidden by default
- On Windows, turn on "Wait until other apps are quiet" in Settings so a new
  reply, and each later part of a long reply, waits until other apps, such as
  another voice assistant, have been silent for a second, however long that
  takes. It is off by default
- While that setting is on, a soft chime plays when another app keeps speech
  from starting, so you know a reply is waiting and can pause the other app or
  go on. It plays about as loud as the other app, and once more after ten
  seconds if speech still waits. It stays silent while speech is paused and
  while you dictate into an app that tells Super Speech so, such as
  WhisperPilot. Turn it off with "Play a soft chime when waiting"

Agents can attach a short source label to spoken replies. The app shows that
label beside the voice so simultaneous agent tasks remain distinguishable. An
agent can also attach a private inbox file. The app then lets the user send a
durable reply back to that task without exposing the file path in the window.
Agents attach an inbox only after arranging a live path that wakes or resumes
their task when a reply arrives. The file alone is storage and cannot wake an
agent.

## How it works

The shared Python engine owns text splitting, synthesis, playback, the speech
timeline, and recovery after an interrupted file change. Electron displays that
state and sends commands to the same engine.

Desktop state lives in `~/.super-speech/`. Headless state lives in `runtime/`
inside the installed skill, so the headless installation is self-contained.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the data model, process boundary,
startup rules, and code map.

## Project guides

- [Architecture](ARCHITECTURE.md)
- [Headless setup](SETUP.md)
- [Desktop development and packaging](app/README.md)
- [Agent skill contract](skills/super-speech/SKILL.md)
- [Product backlog](BACKLOG.md)

## License and redistribution

The Electron app and original Super Speech source are MIT licensed. The
self-contained installer also contains a separate speech engine with
GPL-licensed phonemization and eSpeak NG components, Apache-2.0 Kokoro,
Chotu, and Phonon model files, and other permissively licensed libraries. Read
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) before redistributing the
installer or building a closed-source commercial edition.
