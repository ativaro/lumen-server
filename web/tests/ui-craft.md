# Lumen UI craft fixture

The real web application runs against synthetic responses in this Vite-only,
loopback-only entrypoint. No account, provider, device, database or production
session is used. API mutations return a fixture error instead of being saved.
The page and its data are not inputs to the production build.

Start the existing development server on its dedicated test port:

```sh
npm --prefix web run dev -- --port 18821 --strictPort
```

Open `http://127.0.0.1:18821/tests/ui-craft.html?app=code&data=worst`.
The bottom control switches between Demo, Worst case, Empty, One, 1,000 items,
Error and Loading. Parameters `theme` and `lang` select the existing appearance
and language. `reference=1&app=conversations` reproduces the lighting conversation
from the approved Panorama reference; select its first conversation.
`states=1&app=code` displays every task state from the application's own catalog.

The fixture preserves the real list contracts: projects paginate at 50 rows,
notes and Code at 100 rows; projects omit their full notes in list responses.
The 1,000-item dataset exercises these pages and the Code project's full picker,
not an impossible 1,000-row server response. Long Code descriptions stay within
the existing 2,000-character contract.
Snapshot labels follow the existing 80-character contract.

`ui-craft.browser.js` is a Playwright CLI callback covering twelve main views,
six populated data surfaces, four themes, narrow/wide layouts and an equivalent
200% viewport/DPR rendering. `ui-craft-interactions.browser.js` records small-row
geometry, keyboard motion, singular counts, grapheme rendering, a read-only note
and English layouts. The callbacks collect findings; a zero-overflow result is
not a visual approval. Screenshots omit the fixture control bar.

The focused callback also asserts readable narrow Code rows, the complete
description and native Escape/focus behavior, singular backup labels, preserved
emoji graphemes and immediate keyboard navigation. Its local API overrides test
favorite updates, CSRF headers, stale archive confirmation, and delayed archive
reads after selection changes or leaving Code. These are synthetic UI contracts;
they do not replace the backend's authorization or real archive tests. Reloading
restores the fixture's default blocked-write boundary before its isolation check.

`desktop-code.browser.js` checks the shared collection, tool and automation
surfaces with a mocked Desktop bridge. Current OpenCode navigation and loading
have their own `code-project-navigation.browser.js` and
`code-project-load.browser.js` callbacks; the removed Code editor's fields and
API mocks are not part of the Desktop contract. These are browser contracts,
not acceptance on a personal Desktop device.

With a Playwright command-line wrapper (and a host browser configuration if
needed), run from the repository root:

```sh
mkdir -p output/playwright/ui-craft
LUMEN_PLAYWRIGHT_CLI="${LUMEN_PLAYWRIGHT_CLI:?path to a playwright-cli wrapper script}"
bash "$LUMEN_PLAYWRIGHT_CLI" -s=lumen-ui-craft open 'http://127.0.0.1:18821/tests/ui-craft.html?app=code&data=worst'
bash "$LUMEN_PLAYWRIGHT_CLI" -s=lumen-ui-craft run-code "$(cat web/tests/ui-craft.browser.js)"
bash "$LUMEN_PLAYWRIGHT_CLI" -s=lumen-ui-craft run-code "$(cat web/tests/ui-craft-interactions.browser.js)"
```

Configured mail accounts, real encrypted Vault contents, photo gestures and
backend authorization are outside this fixture. Their existing dedicated checks
remain necessary. No production UI fixes are included with this review fixture.
