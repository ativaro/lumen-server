"""Proxy only the dev server assigned by this project's isolated runtime."""
import http.client
import select
import socket
from urllib.parse import urlsplit, parse_qs

HOP = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
       'te', 'trailer', 'transfer-encoding', 'upgrade'}


class RawResponse(http.client.HTTPResponse):
    def __init__(self, socket, *args, **kwargs):
        super().__init__(socket, *args, **kwargs)
        self.fp.close()
        self.fp = socket.makefile('rb', buffering=0)


def serve(handler, repo, url, *, local_port=None):
    engine = handler.server.projects.scope(repo) if local_port is None else {'preview_port':local_port,'ports':{}}
    port = engine['preview_port']
    path = '/' + '/'.join(url.path.split('/')[5 if local_port is None else 3:])
    if path.startswith('/_lumen/services/'):
        pieces = path.split('/', 4)
        if len(pieces) < 4 or pieces[3] not in engine['ports']:
            from fastapi import HTTPException
            raise HTTPException(404, 'Dieser Dienst gehört nicht zur App.')
        port = engine['ports'][pieces[3]]
        path = '/' + (pieces[4] if len(pieces)>4 else '')
    if url.query:
        path += '?' + url.query
    websocket = handler.headers.get('Upgrade', '').lower() == 'websocket'
    headers = {key: value for key, value in handler.headers.items()
               if key.lower() not in HOP | {'authorization', 'host', 'content-length'}
               and not key.lower().startswith('x-lumen-')}
    headers['Host'] = handler.headers.get('X-Lumen-Preview-Host') or '127.0.0.1:' + str(port)
    if value := handler.headers.get('X-Lumen-App-Authorization'):
        headers['Authorization'] = value
    if websocket:
        headers.update(Upgrade='websocket', Connection='Upgrade')
    if local_port is None:
        box=handler.server.projects.workload(repo)
        address=box['container'].address
        path='/preview/'+str(port)+path
        if value:=headers.pop('Authorization',None):headers['X-Lumen-App-Authorization']=value
        headers['Authorization']='Bearer '+box['token']
        port=8034
    else:address='127.0.0.1'
    upstream = http.client.HTTPConnection(address, port, timeout=30)
    if websocket:
        upstream.response_class = RawResponse
    try:
        body = handler.chunks() if handler.command not in ('GET', 'HEAD') else None
        upstream.request(handler.command, path, body=body, headers=headers, encode_chunked=body is not None)
        response = upstream.getresponse()
        handler.streaming=True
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
    except (ConnectionError,socket.timeout):
        if getattr(handler,'streaming',False):return
        running=any(job['process'].poll() is None for job in (handler.server.projects.jobs.get(str(repo.root),{}) if local_port is None else handler.server.jobs.items).values())
        message='Deine App startet …' if running else 'Der App-Server läuft nicht.'
        detail='Diese Ansicht öffnet sich automatisch, sobald der Server bereit ist.' if running else 'Die Ausgabe findest du im Code-Fenster unter Prozesse.'
        raw=('<!doctype html><html lang="de"><head><meta charset="utf-8">'
             +('<meta http-equiv="refresh" content="1">' if running else '')
             +'<title>Lumen App</title><style>body{font:16px system-ui;background:#20313b;color:#edf5f6;display:grid;place-items:center;min-height:95vh}main{max-width:36em;padding:32px}a{color:#9cddd3}</style></head>'
             +'<body><main><h1>'+message+'</h1><p>'+detail+'</p><a href="">Erneut prüfen</a></main></body></html>').encode()
        handler.send_response(503)
        handler.send_header('Content-Type','text/html; charset=utf-8')
        handler.send_header('Content-Length',str(len(raw)))
        handler.send_header('Cache-Control','no-store')
        handler.end_headers()
        if handler.command!='HEAD':handler.wfile.write(raw)
    finally:
        upstream.close()
