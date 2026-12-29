# Meeting & Radio on the web

One common app entry with two tabs. The media library shows the account's
authorized content and uses existing file versions, quotas and RLS limits. New
recordings are personal; existing media keep their identity and rights. There is
no global project selection. No secret microphone recording or automatic transfer
to providers.

1. Meeting: upload/play an explicitly chosen recording, edit an existing
   transcript and create a durable summary task with selected sources. Reference
   original and transcript separately.
2. Radio: turn exclusively selected notes/text files into an audio script, keep
   the sources visible, check the result and offer playback in the browser.
3. Transcription and speech synthesis: a separate optional server speech
   service; the media library must not report unconfigured services as
   available. Limited files, cancel/queue, owner rights after waiting times and a
   real speech acceptance. Browser recording and speech dialog build on the same
   service.
4. MCP: with the existing task/artifact shares; read the library under the
   artifact right, start processing under the task right. No freely selectable
   URLs, local paths or unconfirmed recording. Source shares are checked again at
   execution.

In the conversation, `lumen_media_transcribe` starts a durable task and returns
its ID. `lumen_media_result` later reads status and finished transcript with the
media share and the source rights that are still valid. Running tasks return no
finished text; long results have `next_offset`. Lumen writes summary and audio
script itself in the conversation; the buttons in Audio Studio create ordinary
tasks for this (`docs/audio-desktop-boundary.md`). The LLM can thus use the result
itself, without renewed transcription or manual copying. It does not wait for a
downstream task within the same model round: when the request needs the result, it
calls `lumen_wait` with the task, the exchange ends, and the same run goes on once the
job has ended (`docs/agent-continuity.md`). Private results stay private.

Acceptance per complete path: synthetic file, browser playback, verifiable
transcript/result artifact, repetition/cancel, withdrawal and a second user,
DE/EN, keyboard and mobile view. An upload without real transcription completes
neither this app epic nor the speech item.

## Browser recording

Microphone exclusively after a click and browser permission. Mono PCM at 16 kHz,
at most 15 minutes; the AudioWorklet writes no sound to the output. Level,
recording time, stop and discard stay visible. Optionally end after three seconds
of silence (ambient level adjustable), after twelve seconds without speech.
Without audio data a watchdog ends the recording; data already captured is kept
on an interruption. Stopping, navigation and a late permission release tracks. The
recording stays in the browser as a blob and is only transferred to the personal
account through “Save only” or “Save and turn into text”. Navigation warns of
loss; switching to Radio while a recording is unsaved stays blocked. What is
saved is the same recording as AAC in MP4 where the browser can record that,
else the WAV.

Recognition follows as a deliberate separate task: through “Save and turn into
text” or later through “Turn into text” on the recording. The finished text is
saved with the recording. No automatic sending to the LLM yet, no permanently
listening dialog. `Permissions-Policy` allows microphone access only to the own
origin. Native browser controls serve playback.

References: [AudioWorklet contract](https://developer.mozilla.org/en-US/docs/Web/API/AudioWorkletProcessor/process),
[browser permission](https://developer.mozilla.org/en-US/docs/Web/API/MediaDevices/getUserMedia),
[AudioContext output](https://developer.mozilla.org/en-US/docs/Web/API/AudioContext/AudioContext).

## Dictation in the common search field

The microphone button opens a small recording view. “Start dictation” allows
transfer to your own server after the end of speech (3 seconds of silence; 12
seconds without a voice; at most 90 seconds). The ambient level stays
adjustable. The result is appended to the existing draft, never sent
automatically to the LLM.

`POST /api/speech/dictate` accepts limited mono PCM/WAV at 16 kHz. It uses the
same offline recognition as Audio Studio. Dictations run per API one after the
other in the order they arrive; a dictation does not wait for a recording of the
worker and is not turned away because another recognition is running. The
recognizer uses as many threads as the process may use processors (assignment and
CPU quota of the container), at most four. Session and account status are checked
again during and after recognition. The audio is only in a private temporary
directory (Compose: API tmpfs); no file, task, memory or event entry is created.
Cancel, loss of connection and time limit stop the child process and clean up. A
container restart also removes tmpfs data left over after a hard process failure.
The meanwhile existing [speech dialog with spoken replies](voice-contract.md#conversation-in-the-search-field)
is a separate mode that is started explicitly. Dictating alone still sends no
task to the LLM.

Local radio speech synthesis: [contract and resources](voice-contract.md).

Implicit media lists in shared conversations filter private candidates before the
result limit. The personal library itself stays account-wide. See
[account contract and technical transitions](account-resources.md).
