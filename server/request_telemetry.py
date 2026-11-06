"""Bounded local OpenTelemetry diagnostics without URLs, SQL, credentials or content."""
from contextvars import ContextVar
from functools import lru_cache
from time import perf_counter
from threading import Lock
import sys

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter
from opentelemetry.trace import StatusCode
from starlette.middleware.base import BaseHTTPMiddleware


class SlowRequests(BatchSpanProcessor):
    def on_end(self, span):
        if span.end_time - span.start_time >= 500_000_000 or span.status.status_code == StatusCode.ERROR:
            super().on_end(span)


@lru_cache(maxsize=1)
def request_tracer():
    provider = TracerProvider(resource=Resource({"service.name": "lumen-api"}))
    provider.add_span_processor(SlowRequests(ConsoleSpanExporter(out=sys.__stdout__, formatter=lambda span: span.to_json(indent=None) + "\n"),
                                           max_queue_size=128, max_export_batch_size=16))
    return provider.get_tracer(__name__)


class QueryTiming:
    def __init__(self):
        self.count = 0
        self.seconds = 0.0
        self.pool_seconds = 0.0
        self.connect_seconds = 0.0
        self.lock = Lock()

    def add(self, seconds):
        with self.lock:
            self.count += 1
            self.seconds += seconds

    def add_acquire(self, seconds, *, pooled):
        with self.lock:
            if pooled:
                self.pool_seconds += seconds
            else:
                self.connect_seconds += seconds


queries: ContextVar[QueryTiming | None] = ContextVar("lumen_request_queries", default=None)


class RequestTelemetry(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        stats = QueryTiming()
        token = queries.set(stats)
        started = perf_counter()
        status = 500
        with request_tracer().start_as_current_span("HTTP", record_exception=False, set_status_on_exception=False) as span:
            try:
                response = await call_next(request)
                status = response.status_code
                response.headers["Server-Timing"] = (
                    f"app;dur={(perf_counter()-started)*1000:.2f}, db;dur={stats.seconds*1000:.2f}, "
                    f"db_pool;dur={stats.pool_seconds*1000:.2f}, db_connect;dur={stats.connect_seconds*1000:.2f}"
                )
                return response
            finally:
                # Only the framework's route template is recorded, never the actual URL or query.
                route = getattr(request.scope.get("route"), "path", "unmatched")
                span.update_name(request.method + " " + route)
                span.set_attributes({"http.route": route, "http.request.method": request.method,
                                     "http.response.status_code": status, "db.query.count": stats.count,
                                     "db.query.duration_ms": stats.seconds * 1000,
                                     "db.pool.acquire_ms": stats.pool_seconds * 1000,
                                     "db.connection.create_ms": stats.connect_seconds * 1000,
                                     "http.response.headers.duration_ms": (perf_counter()-started)*1000})
                if request_id := getattr(request.state, 'request_id', None):
                    span.set_attribute('lumen.request.id', request_id)
                if status >= 500:
                    span.set_status(StatusCode.ERROR)
                queries.reset(token)
