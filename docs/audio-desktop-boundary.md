# Lumen Audio Studio: bound desktop app

This contract describes the implemented server limits of the audio app and the
separate evidence of **2026-10-21**. Current desktop launchers open this common
server app. The statement “no installation record yet” below belongs to the state
of checks of that time and replaces no later release record. Microphone hardware
and concrete model inference still have to be checked separately.

## Source contract and acceptance of 2026-10-21

Source state 2026-10-21. No installation or production record yet.

- The app's own sign-in is called `audio`, uses `media` and opens `?app=media&presentation=desktop`.
  It releases no general Files/Tasks, administration or other app routes.
- Recording/file selection use the same server media view. Native microphone permission
  and file selection belong to the separately checked host. No model is installed automatically.
- The raw upload under `/api/media/recordings` is bounded by the account's quota, uses the existing
  global upload slot, the already configured separate processing volume (`LUMEN_COMPOSE_SCRATCH`)
  and the Files publication journal. No system disk fallback. The cookie/device share is
  checked before and after the actual write steps. IDs serve the limited replay.
- Recording metadata and range content are only read through typed media routes.
  Actual Drive/Photos/Artifact shares continue to apply.
- Audio tasks run through existing producers/workers. Their immutable receipts
  bind original device, share revision, inputs and recording version. They may continue after
  closing/signing out; revoked or changed rights prevent processing
  and publication. Selected live sources keep share and version checks.
- Results/cancel appear in the existing detail dialog inside Audio Studio.
  Normal browser navigation is kept. Individual expired sources do not
  make the whole embedded task list unusable.
- `lumen_media_transcribe` and `lumen_media_speak` use the same
  producers and grants. The normal `lumen-audio` skill is discoverable; learning skills stay
  unchanged. The tools start neither microphone nor playback and do not wait for a
  further model while they themselves occupy the worker.
- Native draft hooks accept exclusively bound text/context data and
  recording UUIDs, never local paths, URLs or tokens. They start no processing.
  Active recordings, rejected takeover and newer input are kept.

Targeted cross-check: real PostgreSQL/storage/worker/HTTP-MCP tests with synthetic
accounts and two file systems; existing desktop session/mobile audio contracts; browser path
with mocked API responses for upload, preparation, result/polling and draft preservation.
Four themes and narrow view use the existing Panorama spacing/building blocks.
No statement about real inference, hardware microphone or installed native host.

Audio content is stored per account under `/api/media/records`. The API provides
stable IDs, exact create replay, revision CAS, trash and restore; saving
starts no LLM task. Title/revision and payload pointer are small SQL metadata,
text and ContextRefs lie as a checked immutable JSON version on the configured,
budgeted `app_data` store. A missing/full store is not replaced locally.

`GET /api/media/sources/{id}?kind=note|file|conversation` returns for an explicitly selected
identity only current grant-checked ContextRef metadata. The native host can thereby resolve a
known note ID to its actual revision. No general Documents route
or implicit release of content is opened. Source titles in a saved draft
are metadata; for actual script creation the current source/AI shares apply.

The web editor can load, change and reopen saved content and restore it from the trash.
`?app=media&record=UUID` and the bound native reference `app=media`
open the same content. The separate native capture cut has to use this persistent API;
a mere JS draft replaces no saved agenda/radio data.

Limit: `media` and `tasks` apply to these audio device paths; byte- and source-related rights
are added specifically. A task opt-out is not bypassed by a borrowed browser identity.
The native host capture/file selection/microphone acceptance is a separate installation record.

## Library & Studio (2026-10-21)

Audio Studio uses a common library on the left and an editor on the right. The
tabs Text/Script, Result and Sources replace the form blocks that were open at
the same time. Recording and processing open their own dialogs. Existing
recordings, saved content, revisions, trash and native hooks stay
with the same server contract; there is no second desktop implementation.

The player shows a real waveform, optionally computed from the chosen recording,
position and speed. The analysis stays limited to 15 minutes/32 MiB and
blocks no playback. No faked signal for files that cannot be decoded.
Results stay in the editor; running tasks are queried there. Taking over a
result replaces existing text only after confirmation. Saving starts no AI.

`GET /api/media/processing` returns for the authorized account the local ASR data
and the usable text models without keys. Provider discovery happens only when
the dialog is opened and does not block the library. The model choice applies to new
text tasks of this session and is actually passed to the existing producer.
The additional free post-processing task goes directly to the LLM; no word filters
or application-specific interpretation. Model/prompt are part of the immutable
task contract. Existing contracts with a null model keep their checksum.

Speech recognition is still local (whisper.cpp), text preparation uses the
chosen existing AI connection. Its place of inference is not guessed from the name.
Cloud ASR is not implemented and is explicitly labeled so in the dialog.
Recordings from Mobile/Drive appear through the existing personal media library;
a native iPhone microphone recorder or a new iOS build is not part of this web change.

Verification: PostgreSQL/ACL/contract tests as well as browser regression with synthetic
API responses for player/waveform, text model and task, blank lines/persistence,
late native imports, trash and restore. Comparison in four themes
at 390/1440 pixels. No claim of a real inference or hardware microphone acceptance.

## Renewing the common app session

`POST /bridge/apps/session-renew` requires the existing native
device authentication as well as `app` and the SHA256 hash of the existing
app session. It only extends this existing session by 15 minutes,
also after a purely time-based expiry. Account, desktop device, origin, app,
current device share and its revision have to match. After
signing out or rotation the old proof is deleted and cannot be renewed.
Cookie and CSRF are not changed; running editors and existing
task proofs stay bound. No device bearer reaches the web page,
no specialist task is repeated. The common native host renews one
minute before expiry and uses the same path for “Check again”.

## Text with a running marker (2026-11-24)

First round after the approved click mockup `lumen-audio-studio-entwurf.html`. Source state,
not installed yet. In the interface the result of speech recognition is called **Text**, a
paragraph with a time mark **Passage**; `lumen_media_transcribe` and the task type `transcription`
keep their technical names.

- A click on a passage plays it; the time button remains the way by keyboard. Selected
  text starts nothing.
- The running marker follows playback. The start of each passage comes from the time mark; within
  a passage the marker advances evenly, because there are no times per word.
- “Correct” opens each passage as its own field. Time marks, other passages and blank lines
  stay unchanged; a typed-in time mark is removed. Text without time marks and the
  source text of an audio piece keep the one large field.
- Check: `web/tests/desktop-audio.browser.js` (click, marker, correction, old word). View without
  signing in: `web/tests/audio-studio.html` with invented data and tones instead of speech.

## Recording view without tabs (2026-11-24)

Second round after the click mockup, web only. Source state, not installed yet.

- Library: “Record” and “Upload” are above the list. A recording is one row:
  “Recording with text”, “Sound only, no text yet” or “Becoming text …”. Since round 3 the
  task reads the recording itself (`media_file` is the recording); the page finds it through that.
- Recording: title directly editable, player in one row and at the top when scrolling, below it the text.
  The tabs Text/Result/Sources now exist only for “Stories & Radio”. Below 700 px
  list and recording alternate (“Back to list”).
- From sound to text: “Lumen is recording” → “Save and turn into text” / “Save only” /
  “Discard” → “Sound saved”, “Becoming text” (with the status of the task), “Done”. The finished
  text is saved as the text of the recording. A text without time marks or over 200,000 characters is
  not taken over on its own.
- The list `GET /api/media/records` names only title, kind, revision and trash, not the recording of a text.
  The page therefore reads each saved text once per revision and shows recording and text as one row
  (found in the real run on staging on 2026-11-24; the test responses have behaved like the server since).
  Open: the recording as a column of `audio_records`, then the individual reading goes away.
- Check: `web/tests/desktop-audio.browser.js`; view without signing in: `web/tests/audio-studio.html`.

## Note, project, speech recognition without a copy (2026-11-30, round 3)

- “Turn into text” hands over the recording itself. The task copies it, checked, into its private
  working folder; recognition takes mono WAV with 16 kHz and 16 bit directly, FFmpeg converts everything
  else (WAV, MP3, OGG, FLAC, WebM, MP4) behind `isolate` (offline, only this folder, at most as large
  as the free space allows). The sound is recognized piece by piece (`docs/apps.md`). The folder
  disappears with the run. Earlier the page stored a copy `… – Spracherkennung <id>.wav` in Drive; such
  existing copies stay there unchanged and now appear as their own recording.
- “Create note” (`POST /api/media/records/{id}/note`, revision, `request_id`, optionally `summary`,
  `marks`, `collection`): a new note in Notes with the whole text or with Lumen's summary
  (for this the page offers the result of “Summarize”: summary, decisions, open points as a
  task list; the server takes any text of the studio and does not ask which button ordered it). The first
  line refers to the recording (`?app=media&record=<id>`); time marks become links to the
  passage if wanted (`&t=<Sekunden>`), otherwise they are dropped. “Open link” in Notes follows the reference. Only in the browser
  or on Mobile with the Notes right, not in Audio Studio's own desktop app session.
- “Add to project” assigns the audio file through the existing path of project sources
  (`POST`/`DELETE /api/project-collections/{id}/links`, kind `file`); the note can become material of the
  same path in the dialog (kind `note`). `GET /api/media/records/{id}/links` names the notes that refer to the
  recording, and the projects with its audio file, as far as the person may see them (RLS).
- Voices: see round 4.

## Voices (2026-11-30, round 4)

- After recognition, `lumen-backend speakers` (child behind `isolate`: reads only the working folder,
  the model and the ONNX runtime of the image, 2 threads, 2 GiB, at most 600 s) distinguishes the speakers per passage: Kaldi
  features as in WeSpeaker, voice vector from `voxceleb_resnet34_LM.onnx` (WeSpeaker ResNet34-LM, CC BY 4.0, 26.5 MB,
  `server/media_models.json`), grouping per recording (average linkage, cosine ≥ 0.5, at most 9 voices).
  Passages under 1 s take over the voice before; of long passages the middle 10 s count.
- With at least two voices the text reads `[mm:ss] **Stimme N:** …` (N by first appearance). A single voice
  (dictation) stays without a name. The vectors exist only in the child process; only the text is stored.
- “Voices” above the text: sample (longest passage), “Give a name” replaces the name in all passages and saves
  the recording; the same name for two voices merges them; when correcting, a passage can be given to
  another voice. No voiceprint, no recognition across recordings.
- Setup: `POST /api/speech/setup` downloads the voice model besides the speech model (fixed commit, size,
  SHA-256); an older setup only fetches this one later. `GET /api/speech/status` and `/api/media/processing`
  name `speakers`. Without the model the text stays without voices; if the distinction fails, likewise (server log
  `speakers.failed`).

## Summary and audio script are ordinary tasks (2026-12-08)

Replaces what above assumes a task kind of its own for scripts. Source state.

- `POST /api/media/script` (request unchanged) creates a task of kind `assistant`. Its task text
  comes from `server/audio_orders.json` per `mode` (per name only `text`; the server asks nowhere which one it is); run, tools, rights, memory, learning and the conversation
  are those of every task. `tasks.engine_trace.audio` (`meeting`/`radio`) only says that Audio Studio
  created it: the run does not read it.
- The app's own `audio` session also creates a task this way. It carries its device: its tools apply according to
  the shares of this device (tasks plus, per tool, its area), not only according to “Media”; opened with the
  person's key, it counts as accompanied by them. The session reads task, result, history and
  tool steps of every task from the studio (also ones started from browser and Mobile; not the
  continuations) and can cancel it, but allow nothing. The binding to share revision and inputs
  (`audio_desktop_tasks`) exists only for speech recognition and speech synthesis.
- Of the task's text, only the words from “Refine with Lumen” count as the person's for the outflow
  guardrail; a handed-over text counts like an attachment as external content.
- A script tool no longer exists: in the conversation Lumen writes summary or script itself.
- `radio_script` and `meeting_summary` are tasks of earlier versions: readable, nothing creates them. When they
  have ended or are paused, their row reports `can_control: false`, so that no interface offers
  “Run again”.
