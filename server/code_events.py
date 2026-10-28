"""Only one authorized OpenCode conversation's events may leave its profile."""
import json

KINDS = {'message.updated', 'message.removed', 'message.part.updated', 'message.part.removed',
         'message.part.delta', 'permission.asked', 'permission.replied', 'question.asked',
         'question.replied', 'question.rejected', 'session.status', 'session.idle', 'session.error'}


def visible(value, session):
    if not isinstance(value, dict) or value.get('type') not in KINDS:
        return False
    properties = value.get('properties', {})
    return isinstance(properties, dict) and properties.get('sessionID') == session


def stream(handler, projects, engine, session):
    with projects.engine_request(engine, 'GET', '/event') as upstream:
        handler.send_response(200)
        handler.send_header('Content-Type', 'text/event-stream')
        handler.send_header('Cache-Control', 'no-store')
        handler.send_header('X-Accel-Buffering', 'no')
        handler.send_header('Connection', 'close')
        handler.end_headers()
        handler.streaming = handler.close_connection = True
        handler.wfile.write(b'data: {"type":"ready"}\n\n')
        handler.wfile.flush()
        data = []
        size = 0
        while line := upstream.readline(1024 * 1024 + 1):
            size += len(line)
            if size > 1024 * 1024:
                raise ValueError('OpenCode event exceeds stream budget')
            if line.startswith(b'data:'):
                data.append(line[5:].strip())
            if line.strip():
                continue
            if data:
                value = json.loads(b'\n'.join(data))
                if visible(value, session):
                    handler.wfile.write(b'data: ' + json.dumps(value).encode() + b'\n\n')
            # Heartbeats also let the authenticated API check revocation during idle periods.
            handler.wfile.write(b': heartbeat\n\n')
            handler.wfile.flush()
            data, size = [], 0
