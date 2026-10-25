"""Proxy only the dev server assigned by this project's isolated runtime."""
import http.client
import select
from urllib.parse import urlsplit, parse_qs

HOP = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
       'te', 'trailer', 'transfer-encoding', 'upgrade'}


class RawResponse(http.client.HTTPResponse):
    def __init__(self, socket, *args, **kwargs):
        super().__init__(socket, *args, **kwargs)
        self.fp.close()
        self.fp = socket.makefile('rb', buffering=0)


def serve(handler, repo, url):
    engine = handler.server.projects.engine(repo)
    port = engine['preview_port']
    path = '/' + '/'.join(url.path.split('/')[5:])
    if url.query:
        path += '?' + url.query
    websocket = handler.headers.get('Upgrade', '').lower() == 'websocket'
    headers = {key: value for key, value in handler.headers.items()
               if key.lower() not in HOP | {'authorization', 'host', 'content-length'}
               and not key.lower().startswith('x-lumen-')}
    headers['Host'] = handler.headers.get('X-Lumen-Preview-Host', '127.0.0.1:' + str(port))
    if value := handler.headers.get('X-Lumen-App-Authorization'):
        headers['Authorization'] = value
    if websocket:
        headers.update(Upgrade='websocket', Connection='Upgrade')
    upstream = http.client.HTTPConnection('127.0.0.1', port, timeout=30)
    if websocket:
        upstream.response_class = RawResponse
    try:
        body = handler.chunks() if handler.command not in ('GET', 'HEAD') else None
        upstream.request(handler.command, path, body=body, headers=headers, encode_chunked=body is not None)
        response = upstream.getresponse()
        handler.send_response(response.status)
        for key, value in response.getheaders():
            if key.lower() not in HOP:
                handler.send_header(key, value)
        if websocket and response.status == 101:
            handler.send_header('Upgrade', 'websocket')
            handler.send_header('Connection', 'Upgrade')
        else:
            handler.send_header('Connection', 'close')
        handler.end_headers()
        handler.close_connection = True
        if websocket and response.status == 101:
            handler.wfile.flush()
            sockets = [handler.connection, upstream.sock]
            while True:
                ready, _, _ = select.select(sockets, [], [], 1)
                for source in ready:
                    data = source.recv(65536)
                    if not data:
                        return
                    sockets[1 if source is sockets[0] else 0].sendall(data)
        else:
            while chunk := response.read1(65536):
                handler.wfile.write(chunk)
                handler.wfile.flush()
    finally:
        upstream.close()
