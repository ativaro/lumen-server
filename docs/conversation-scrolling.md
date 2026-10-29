# Lumen conversation scrolling

A new selected user turn starts at the top, including after asynchronous history
loading. Its answer grows below it without chasing the end. Wheel, touch,
scrollbar and scroll keys detach the anchor. The accessible latest-message button
jumps to the real end and does not restart automatic following on the next chunk.

The final turn reserves the remaining viewport, so even a short prompt can start
at the top. A ResizeObserver measures both transcript and viewport for composer,
responsive layout and answer changes. Browser scroll anchoring is disabled in
this transcript so Markdown table replacement cannot independently move the view.
No content, tools, permissions, API, worker or schema changes.

Local browser coverage uses the real ConversationPage and Markdown renderer with
synthetic responses: history insertion, answer extension, tables, manual reading,
latest, next turn, composer height and 390/1024 px resizing. The test fixture is
under web/tests and is not part of the production Vite entry points. Staging also
checks an actual synthetic conversation with the deployed server, without API
mocking. Production uses the identical pinned web image after acceptance.

Source links to Drive Reader, Notes and memory use the existing in-app navigation
without reloading the document. The conversation remains mounted while another
source is open. Browser Back preserves the draft and scroll position; Reader also
offers an explicit return to the conversation. Modified clicks and downloads keep
normal browser behavior. Leaving a changed Notes editor still asks before discarding.
No draft text is put in URLs or browser history.

The existing Code activity view retains public progress and tool results in order;
private reasoning is not rendered. Its regression covers streaming, failures, missing
final responses and keyboard operation. The conversation regression additionally
covers source return, typing while streaming, stop/retry and four Panorama themes.
