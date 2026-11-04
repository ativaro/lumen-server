"""Ephemeral MCP mailboxes for authenticated, outbound-only Desktop connectors."""
from collections import deque
from contextlib import ExitStack
import json
import threading
import time
from uuid import UUID, uuid4


class Relay:
    def __init__(self):
        self.condition = threading.Condition(threading.RLock())
        self.peers = {}
        self.calls = {}

    def grants(self, owner, grants):
        with self.condition:
            for key, peer in list(self.peers.items()):
                if key[0] == owner and grants.get(key[1]) != peer['grant']:
                    self.peers.pop(key)
            self.condition.notify_all()

    def providers(self, owner):
        with self.condition:
            return {'desktop-' + device.replace('-', ''):
                    dict(title=peer['title'], desktop=device, instance=peer['instance'], grant=peer['grant'])
                    for (user, device), peer in self.peers.items()
                    if user == owner and time.monotonic() - peer['seen'] < 90}

    def peer(self, owner, target):
        key = (owner, target['desktop'])
        peer = self.peers.get(key)
        if (not peer or peer['instance'] != target['instance'] or peer['grant'] != target['grant']
                or time.monotonic() - peer['seen'] >= 90):
            raise ValueError('Der Desktop ist nicht mehr verbunden. Die Aktion wird nicht wiederholt.')
        return key, peer

    def poll(self, owner, device, instance, grant, title):
        key = (owner, device)
        with self.condition:
            peer = self.peers.get(key)
            if not peer or peer['instance'] != instance or peer['grant'] != grant:
                if not peer and len(self.peers) >= 200:
                    for old, value in list(self.peers.items()):
                        if time.monotonic() - value['seen'] >= 90:self.peers.pop(old)
                    if len(self.peers) >= 200:raise ValueError('Zu viele Browserverbindungen.')
                peer = dict(instance=instance, grant=grant, title=title, seen=time.monotonic(), queue=deque())
                self.peers[key] = peer
                self.condition.notify_all()
                return {'reset':True}
            if peer.get('polling'):raise ValueError('Dieser Desktop wartet bereits auf Browseraufgaben.')
            peer['seen'] = time.monotonic()
            peer['polling'] = True
            end = time.monotonic() + 15
            try:
                while not peer['queue']:
                    if self.peers.get(key) is not peer:
                        raise ValueError('Die Desktop-Verbindung wurde ersetzt oder entzogen.')
                    remaining = end - time.monotonic()
                    if remaining <= 0:return None
                    self.condition.wait(remaining)
                command=peer['queue'].popleft()
                self.calls[(*key,command['id'])]['claimed']=True
                return command
            finally:peer['polling']=False

    def reply(self, owner, device, instance, identity, result):
        if len(json.dumps(result).encode()) > 4 * 1024 * 1024:
            raise ValueError('Die Browserantwort ist zu groß.')
        with self.condition:
            call = self.calls.get((owner, device, identity))
            if not call or call['instance'] != instance or not call['claimed']:
                raise ValueError('Diese Browserantwort ist nicht mehr angefordert.')
            if call['done']:raise ValueError('Diese Browserantwort wurde bereits übergeben.')
            call.update(result=result, done=True)
            self.condition.notify_all()

    def request(self, owner, target, session, method, params):
        with self.condition:
            key, peer = self.peer(owner, target)
            identity = str(uuid4())
            call = dict(instance=peer['instance'], done=False, claimed=False)
            call_key = (*key, identity)
            self.calls[call_key] = call
            peer['queue'].append(dict(id=identity, session=session, method=method, params=params))
            self.condition.notify_all()
            end = time.monotonic() + 55
            try:
                while not call['done']:
                    self.peer(owner, target)
                    remaining = end - time.monotonic()
                    if remaining <= 0:
                        raise ValueError('Die Browserantwort fehlt. Ausgang unbekannt; nicht ungeprüft wiederholen.')
                    self.condition.wait(min(remaining, 2))
                self.peer(owner, target)
                result = call['result']
                if set(result) != {'value'} or not isinstance(result['value'], dict):
                    raise ValueError('Der Desktop konnte die Browseraktion nicht abschließen.')
                return result['value']
            finally:
                self.calls.pop(call_key, None)
                peer['queue'] = deque(item for item in peer['queue'] if item['id'] != identity)

    def connect(self, owner, target, identity):
        self.request(owner, target, identity, 'start', {})
        stack = ExitStack()
        def close():
            # Closing is best-effort; the Desktop also expires sessions independently.
            try:self.request(owner, target, identity, 'close', {})
            except (ValueError, OSError):pass
        stack.callback(close)
        return dict(stack=stack, lock=threading.Lock(),
                    send=lambda method, params:self.request(owner, target, identity, method, params))
