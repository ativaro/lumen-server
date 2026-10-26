"""Exact app-session routes for the shared Inbox product."""
ROUTES = {
    "GET": {
        "/api/inbox/destinations", "/api/inbox/projects", "/api/inbox/targets", "/api/inbox/accounts", "/api/inbox/accounts/{identity}/settings",
        "/api/inbox/accounts/{identity}/folders", "/api/inbox/accounts/{identity}/messages",
        "/api/inbox/accounts/{identity}/messages/{uid}",
        "/api/inbox/accounts/{identity}/messages/{uid}/attachments/{part}",
        "/api/inbox/drafts/{identity}", "/api/inbox/drafts/{identity}/attachments/{attachment_id}", "/api/inbox/drafts", "/api/inbox/tasks", "/api/inbox/tasks/{identity}", "/api/inbox/tasks/{identity}/content",
        "/api/inbox/contacts", "/api/inbox/preferences", "/api/inbox/rules", "/api/inbox/organized",
        "/api/inbox/messages/{identity}", "/api/inbox/messages/{identity}/compose", "/api/inbox/messages/{identity}/analyses", "/api/inbox/messages/{identity}/images/{index}",
        "/api/inbox/message-actions/{identity}",
        "/api/calendar/accounts", "/api/calendar/accounts/{identity}/settings", "/api/calendar/accounts/{identity}/calendars",
        "/api/calendar/accounts/{identity}/events", "/api/calendar/proposals",
        "/api/calendar/local", "/api/calendar/local/{identity}/events", "/api/calendar/local/{identity}/events/{event_id}", "/api/calendar/local/{identity}/shares",
    },
    "POST": {
        "/api/inbox/drafts/{identity}/attachments/{attachment_id}", "/api/inbox/accounts", "/api/inbox/accounts/{identity}/check", "/api/inbox/drafts", "/api/inbox/tasks",
        "/api/inbox/drafts/{identity}/approve", "/api/inbox/drafts/{identity}/decline", "/api/inbox/drafts/{identity}/cancel",
        "/api/inbox/messages/{identity}/handoff", "/api/inbox/messages/{identity}/analyses", "/api/inbox/messages/actions", "/api/inbox/contacts", "/api/inbox/rules", "/api/inbox/rules/preview", "/api/inbox/rules/order",
        "/api/calendar/accounts", "/api/calendar/accounts/{identity}/check", "/api/calendar/proposals",
        "/api/calendar/proposals/{identity}/approve", "/api/calendar/proposals/{identity}/decline",
        "/api/calendar/local", "/api/calendar/local/{identity}/events",
        "/api/calendar/local/{identity}/shares", "/api/calendar/local/{identity}/membership",
    },
    "PUT": {
        "/api/inbox/drafts/{identity}", "/api/inbox/tasks/{identity}", "/api/inbox/contacts/{identity}", "/api/inbox/preferences", "/api/inbox/rules/{identity}",
        "/api/calendar/local/{identity}", "/api/calendar/local/{identity}/events/{event_id}",
        "/api/calendar/local/{identity}/shares/{grant_id}",
    },
    "PATCH": {"/api/calendar/accounts/{identity}/settings", "/api/inbox/tasks/{identity}", "/api/inbox/accounts/{identity}/settings", "/api/inbox/messages/{identity}"},
    "DELETE": {
        "/api/inbox/drafts/{identity}/attachments/{attachment_id}", "/api/inbox/accounts/{identity}", "/api/inbox/contacts/{identity}", "/api/inbox/rules/{identity}",
        "/api/calendar/accounts/{identity}", "/api/calendar/local/{identity}/events/{event_id}",
        "/api/calendar/local/{identity}/shares/{grant_id}",
    },
}
