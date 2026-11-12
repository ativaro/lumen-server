"""Exact Python app-session routes for the Inbox app; every other Inbox/Calendar route is native."""

ROUTES = {
    "GET": {
        "/api/tasks/{identity}",
        "/api/tasks/{identity}/history",
        "/api/tasks/{identity}/tools",
        "/api/tasks/{identity}/proposals",
    },
    "POST": {
        "/api/tasks/{identity}/cancel",
    },
}
