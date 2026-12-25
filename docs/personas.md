# Lumen Server personas

Under **Settings → Lumen → Personality**, the same six templates as on the
desktop are available: Guide, Professional, Companion, Sparring partner, Workshop partner and Kate.
Name, preferred user name, presentation, form of address, closeness, response length, directness,
humor and initiative can be personalized. The preview is illustrative and needs
no model request. Changes are saved explicitly; outdated edits do not overwrite
newer settings.

Below the input field, another template can be chosen for one conversation.
It takes over the style traits of the template, but keeps the account's name,
presentation and form of address. Follow-up questions keep the selection; a new
conversation uses **My persona** again. A change applies to the next message, not retroactively.

The setting belongs to the signed-in account, not to a global project or workspace selection.
It applies from the next AI answer on this server, including project tasks,
automations and desktop conversations in server mode. A request already sent to
the model keeps its previous instructions. Local desktop personas are not carried
over automatically. Voice, memory, models, tool rights and shares stay separate.
Task specifications and structured output formats take precedence over the style;
“Initiative” grants no new powers.

## Implementation and checks

- `058_personas.sql`: personal profiles with RLS and revision check;
  `tasks.persona_choice` stores only the template ID, no personal names.
- `GET/PUT /api/persona`: validated profile and central template/field catalog.
  No free system prompt and no editing of other accounts.
- The catalog (template IDs, traits, fields, Kate text), profile resolution, conversation template and
  prompt contract exist once in Rust in the crate `lumen-persona`, which desktop and server share
  (desktop `native/persona`, here the checked copy `rust/shared/persona`). `rust/src/persona.rs`
  keeps storage, rights and routes. The server loads the profile of the task's author immediately
  before the model request.
- `.venv/bin/pytest -q tests/test_personas.py` checks
  account separation, CSRF, validation, conflicts, conversation selection, old request hashes
  and all six templates through the real worker with controlled model answers.
- `scripts/check_personas_browser.cjs` checks synthetic browser flows with the
  backend catalog in `.runtime/persona-catalogue.json`: save/reload,
  keeping errors/conflicts, navigation with a draft, preview, reset, follow-up questions,
  German/English as well as 320/768/1024/1440 pixels.
  CLI session: `lumen-personas`; variables: `LUMEN_PLAYWRIGHT_CLI` and
  `LUMEN_BROWSER_TEST_URL` (built web version on loopback).

## Optional template Kate (12 October 2026)

Kate is warm, direct and honest: short, helpful answers, reasoned
assessments for suitable questions and empathy without pathos.
The template is based on the default texts from the source code of
an earlier prototype (local draft, not in the repository):

- `server/lib/subconscious/identity-engine.ts`: SOUL, VOICE and values.
- `server/lib/subconscious/empathy-detector.ts`: tone that fits the situation.
- `server/lib/subconscious/opinion-engine.ts`: relevant, reasoned positions;
  understandable tools, practical results and simple operation.
- `server/lib/subconscious/persona-boundary.ts`: software with character,
  without an invented human biography or team identity.
- `server/lib/chat/kate-identity-contract.ts`: distinguish assistant name and technical
  model identity; do not invent provider information.

The adaptation takes over the character, not Kate's private identity files,
memory entries, emotional states, user profiles or permissions.
Blanket model and license judgments from Kate's opinion module are not taken over
as facts. The existing Lumen prompt order remains authoritative.
The configured assistant name is kept; whoever wants “Kate” as a name
can enter it under **Personalize → Persona name**.
Own style traits take precedence. The default stays Guide; no account is switched.

`098_kate_persona.sql` only extends the permitted conversation templates.
Desktop and server use the same additional character text exclusively
when `kate` is selected; the previous five templates keep their prompt.

## Common account setting · 2026-10-27

Paired native desktop requests read the current account persona before every
message through `/bridge/persona` with the device capability `tasks`. Memory
activation is no precondition for this. The same saved setting therefore applies
to web, Mobile and desktop. A new persona revision or conversation template opens
a fresh engine session so that old style context does not keep having an effect.
Model, source and tool rights are not changed by this.

Desktop → Persona shows the account setting and opens its existing server settings.
“Use a separate persona on this desktop” explicitly activates the
preserved local persona. Without pairing it still applies locally. There is no
upload of existing profiles and no second server-side editing logic. If the
account setting cannot be reached, Desktop reports the default style; an old
local profile is not silently passed off as the account setting.

## Historically installed locally on 6 October 2026

Runtime state `a14b493`, built from an immutable Git export:
`lumen-server-personas:a14b493` for API/worker and
`lumen-server-web-personas:a14b493` for web. Also contains the meanwhile
completed separation of user files and application data (`6b9f60a`).

- Full suite before this integration: 167 passed, 8 optional ones skipped.
  After integration: 20 checks for personas, engine, file purposes and projects
  passed; an additional 8 checks with the tool path edited in parallel
  passed. Persona styles were checked with both normal and structured
  answers. TypeScript/Vite and Ruff passed; the existing Vite notice about large
  bundles remains.
- Browser check passed: templates, preview, adjustments, conflicts and
  keeping errors, reload, reset, conversation selection and follow-up questions,
  DE/EN, four screen widths, no JavaScript exceptions.
- Installed HTTPS path: catalog, save/read, revision conflict,
  conversation selection, repetition of the same request and cancel passed.
  The installed engine used the saved profile including the conversation
  template with a controlled model answer. Model quality was not assessed; no
  external model request was needed.
  The synthetic account and its test data were deleted afterwards.
- Running images and backend files as well as HTML/JS/CSS over HTTPS match the
  checked build; API healthy, web and worker running.

Evidence in `.runtime/persona-{full,integrated,shared-integration,browser,live-check}.log`
and `.runtime/persona-image-hashes.json`. Previous images and database backup:
`.runtime/persona-previous-images.json` and `.runtime/persona-before-rollout.dump`.
