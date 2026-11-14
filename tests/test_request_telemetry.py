import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from server import request_telemetry as telemetry


def test_only_slow_or_failed_requests_are_exported():
    exporter = InMemorySpanExporter()
    provider = TracerProvider(resource=Resource({'service.name': 'test'}))
    processor = telemetry.SlowRequests(exporter, max_queue_size=128, max_export_batch_size=16)
    provider.add_span_processor(processor)
    tracer = provider.get_tracer('test')
    for name, duration, error in [('fast', 10_000_000, False), ('slow', 600_000_000, False), ('error', 10_000_000, True)]:
        span = tracer.start_span(name, start_time=1_000_000_000)
        if error:
            span.set_status(StatusCode.ERROR)
        span.end(end_time=1_000_000_000+duration)
    provider.force_flush()
    assert [span.name for span in exporter.get_finished_spans()] == ['slow', 'error']
    provider.shutdown()


def test_trace_has_only_route_template_and_timings_even_on_error(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider(resource=Resource({"service.name": "test"}))
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(telemetry, 'request_tracer', lambda: provider.get_tracer('test'))
    app = FastAPI()
    app.add_middleware(telemetry.RequestTelemetry)

    @app.get('/private/{identity}')
    def read(identity: str):
        telemetry.queries.get().add(.012)
        telemetry.queries.get().add_acquire(.003, pooled=True)
        telemetry.queries.get().add_acquire(.004, pooled=False)
        if identity == 'broken':
            raise RuntimeError('secret-exception-content')
        return {'content': 'secret-response-content'}

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get('/private/secret-identity?token=secret-query', headers={'Authorization':'Bearer secret-header'})
        assert response.status_code == 200 and 'db;dur=12.00' in response.headers['server-timing']
        assert 'db_pool;dur=3.00' in response.headers['server-timing']
        assert 'db_connect;dur=4.00' in response.headers['server-timing']
        assert client.get('/private/broken').status_code == 500
    spans = exporter.get_finished_spans()
    assert len(spans) == 2
    assert spans[0].attributes['db.query.count'] == 1
    assert spans[0].attributes['db.pool.acquire_ms'] == 3
    assert spans[0].attributes['db.connection.create_ms'] == 4
    assert spans[0].name == 'GET /private/{identity}'
    assert spans[1].status.status_code.name == 'ERROR'
    assert 'secret-' not in json.dumps([json.loads(span.to_json()) for span in spans])
    assert telemetry.queries.get() is None
    provider.shutdown()


def test_database_timings_are_request_local(isolated_database):
    from server.db import connection
    stats = telemetry.QueryTiming()
    token = telemetry.queries.set(stats)
    try:
        with connection() as db:
            before = stats.count
            assert db.execute('SELECT 42 AS n').fetchone()['n'] == 42
            assert stats.count == before + 1 and stats.seconds > 0
        assert stats.pool_seconds > 0 and stats.connect_seconds == 0
        with connection(pooled=False) as db:
            db.execute('SELECT 1')
        assert stats.connect_seconds > 0
    finally:
        telemetry.queries.reset(token)
    before = stats.count, stats.pool_seconds, stats.connect_seconds
    with connection() as db:
        db.execute('SELECT 1')
    assert (stats.count, stats.pool_seconds, stats.connect_seconds) == before


def test_real_boundary_correlates_server_generated_request_id(monkeypatch):
    from gateway_app import app

    exporter = InMemorySpanExporter()
    provider = TracerProvider(resource=Resource({'service.name': 'test'}))
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(telemetry, 'request_tracer', lambda: provider.get_tracer('test'))
    client = TestClient(app)
    try:
        response = client.get('/not-a-lumen-route?token=secret-query', headers={'X-Request-ID': 'secret-forged-id'})
        assert response.status_code == 404
        request_id = response.headers['x-request-id']
        assert len(request_id) == 32 and int(request_id, 16) > 0
        spans = exporter.get_finished_spans()
        assert len(spans) == 1 and spans[0].attributes['lumen.request.id'] == request_id
        assert 'secret-' not in spans[0].to_json()
    finally:
        client.close()
        provider.shutdown()


@pytest.mark.parametrize('pooled', [True, False])
@pytest.mark.parametrize('acquisition_fails', [True, False])
def test_acquisition_records_failures_without_timing_transaction_body(monkeypatch, pooled, acquisition_fails):
    from server import db as database

    clock = [100.0]
    released = []

    @contextmanager
    def acquire():
        clock[0] += .125
        if acquisition_fails:
            raise TimeoutError('synthetic pool timeout')
        try:
            yield object()
        finally:
            released.append(True)

    monkeypatch.setattr(database, 'perf_counter', lambda: clock[0])
    monkeypatch.setattr(database, '_connections', lambda: SimpleNamespace(connection=acquire))
    monkeypatch.setattr(database.psycopg, 'connect', lambda *a, **kw: acquire())
    monkeypatch.setattr(database, 'register_owner', lambda *a, **kw: None)
    stats = telemetry.QueryTiming()
    token = telemetry.queries.set(stats)
    depth = database._active.__dict__.get('depth', 0)
    try:
        with pytest.raises(TimeoutError if acquisition_fails else ValueError):
            with database.connection(pooled=pooled):
                clock[0] += 10
                raise ValueError('synthetic transaction error')
        assert stats.pool_seconds == (.125 if pooled else 0)
        assert stats.connect_seconds == (0 if pooled else .125)
        assert stats.seconds == 0 and stats.count == 0
        assert released == ([] if acquisition_fails else [True])
        assert database._active.__dict__.get('depth', 0) == depth
    finally:
        telemetry.queries.reset(token)
