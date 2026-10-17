# Lumen Mobile Audio

Meeting and Radio reuse the server's media library and durable jobs. Mobile gains
an explicit `media` device grant; existing sessions keep their previous grants.
Owners can enable Audio under Devices → Server data. The catalogue adds
`supported_apps` without changing the filtered `apps` contract of older clients.
New Audio clients request `/api/mobile/catalog?client=2`; older clients do not
receive an unusable Audio launch entry. New clients can explain missing permission rather than hiding an installed app.

- `GET /api/media/library`: at most 200 audio-file metadata rows, filtered by
  both account ACLs and the current file-area grants (Drive, Photos, results,
  conversation context or note assets). Playback uses the existing authenticated
  file content route, not public URLs.
- `GET /api/media/tasks`: at most 100 lightweight job rows, requiring media and
  tasks. Response bodies are fetched one at a time. The ordinary task list also
  omits Audio jobs when media is revoked; opening an Audio task checks its current
  media/source grants. Worker checks abort processing after grant withdrawal.
- `POST /api/media/transcribe`, `/script`, `/speak`: existing typed/idempotent
  media operations; media plus tasks required. Original file/source grants,
  audience, quotas, local-model readiness and execution limits remain enforced.
  Arbitrary desktop jobs, service access and model installation stay unavailable.

The app prepares a separate local mono/16-kHz/16-bit WAV using bounded streaming
conversion before the ordinary explicit Drive upload (up to 15 minutes/64 MiB
input). The source stays intact. The protected preparation copy is deleted after
upload/dismissal; durable Drive upload staging keeps its existing retry semantics.
Conversion uses Apple's [AVAudioConverter sample-rate interface](https://developer.apple.com/documentation/technotes/tn3136-avaudioconverter-performing-sample-rate-conversions).

Playback is explicit and uses a protected, bounded local preview; leaving the
view, backgrounding or grant changes stop it and remove its own preview. Drafts
and an unresolved operation ID are protected and account/origin-bound; retrying
an uncertain request retains that ID and payload. Radio and meeting text is only
sent to the user's configured provider after an explicit request. Transcription
and synthesis keep their existing local server engines. No model download,
background microphone, automatic personal library import or public sharing is
introduced. Native microphone recording is a separate follow-up, not implied by
the Audio import button.

Focused contracts: `tests/test_mobile_audio.py`, existing mobile scopes/hub and
speech/voice tests. Native conversion, job drafts, source preservation and safe
endpoints are tested in the Mobile suite. Simulator acceptance and internal
TestFlight publication must be reported separately from source-level checks.
