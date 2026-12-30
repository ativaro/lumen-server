# Local speech synthesis

Radio offers an explicitly installed CPU voice. A finished audio script is copied
into the editable source text through “Use text”; “Generate speech” starts a
durable task. Choose the language deliberately: German, English, French, Italian,
Spanish, Portuguese, Russian, Chinese, Japanese, Korean. No word-based language
rules or secret cloud TTS connection.
The audio version is its own immutable WAV artifact of the authorized task;
playback is started by the user, download and desktop handover are kept.

## Limits and requirements

- Administrative download: fixed GGUF files, about 1.5 GB together, streamed,
  length/SHA-256 check and atomic replacement. No freely selectable model URLs.
- Model: Qwen3-TTS-12Hz-1.7B-Base (Apache-2.0), ggml-org quantization;
  native llama.cpp b11433 (MIT) from a pinned source archive. Original notices and
  inventory are in the repository. No Qwen Python/Transformers dependencies.
- At least 8 GiB host RAM; the executing worker needs a memory limit of at least
  6 GiB or no smaller hard limit. The Docker package [sizes the worker for the host](storage.md#docker-resources).
  If the default is below 6 GiB, set `LUMEN_WORKER_MEMORY` only if the host has enough RAM. Other tasks keep running in the meantime and need their
  memory in addition
  ([tasks at the same time](storage.md)). A limit reserves no working memory.
  Without suitable equipment the speech synthesis is rejected; other apps stay
  usable.
- At most 18,000 characters, 64 MB WAV and 30 minutes of computing time. The
  native vocoder's memory use demands short, limited Unicode sections: whole
  sentences up to 100 characters, the first sentence alone, longer sentences
  wrapped. Date, time of day, number and common abbreviation end no sentence.
  Transitions can be audible; no real-time streaming and no selectable human
  voice.
- The first version uses a synthetic base voice without a reference recording.
  No voice cloning function. The language is fixed by choice; mixed language is
  possible, but not at the same quality as with a language change per section.
  Check the output: generative speech can pronounce words imprecisely or change
  them.

## Access and execution

`POST /api/media/speak` uses the existing idempotent queue, user and area limits,
fresh membership, generation and lease. `lumen_speak` needs the task share;
retrieving the artifact separately needs artifact rights.
No implicit note, memory or service source, no LLM call. Submitted text is a
deliberate copy and stays preserved with the authorized task.

A native child process sees only its own working folder, system libraries and two
readable model files. Landlock and seccomp block the network and other user data.
Time, memory and file limits apply per section; cancel and withdrawal of rights
stop the process. Failure of the parent ends it through PDEATHSIG; queue recovery
removes remaining temporary sections. Reaching the native frame limit counts as
an error, not as a complete speech synthesis. The WAV file is only stored when
the task completes successfully, never shown piece by piece as a finished result.

While a “Generate speech” task is running, its finished sections can be heard:
`GET /api/tasks/{id}/speech` names `total` and `ready`, `GET /api/tasks/{id}/speech/{n}`
delivers section n (from 1) as WAV. Both only for whoever may read the task. The
sections lie in the working folder of the run and disappear with it, also on
cancel; before and after the run nothing is ready.

References: [llama.cpp TTS](https://github.com/ggml-org/llama.cpp/blob/b11433/tools/tts/README.md),
[Qwen model card](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-Base),
[pinned GGUF](https://huggingface.co/ggml-org/Qwen3-TTS-12Hz-1.7B-Base-GGUF/tree/ca27d74bc954b73dadab5b71ca265d87fc861a7c).

## Conversation in the search field

The microphone button offers “Dictate” as the default and “Conversation” as a
deliberate choice. Only “Start conversation” opens the microphone. Recognition
runs locally; the recognized text goes as a normal conversation task to the
configured AI provider. Selected contexts and the previous conversation branch
are taken over. Text drafts are kept. Answers and their WAV versions remain as
normal tasks and artifacts of the account, the recording itself is deleted as
with dictation. The choice of the spoken language controls TTS; recognition
detects the input language automatically.

After three seconds of silence the recognized text goes to Lumen. During answer
and speech synthesis the microphone is closed. After playback, Lumen listens
again. “Interrupt response” starts the next listening section; “End
conversation”, Escape, navigation and a hidden browser tab end the loop.
Quiet/Normal/Loud adjusts the speech threshold; twelve seconds without speech end
the section. This is level detection, not perfect semantic speaker recognition.
If the browser prevents autoplay, “Play response” appears.

Permissions and errors end the automatic flow with a pointer to Tasks. A running
known task is cancelled on ending; a creation not yet confirmed is cancelled
after its ID is received. If the connection is lost during creation, the result
is uncertain and is explicitly reported. CPU recognition, model answer and speech
synthesis happen one after the other; answer latency depends on server and
provider. No real-time streaming.
