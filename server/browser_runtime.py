"""Private browser MCP sessions on explicitly granted external SSH hosts."""
import atexit
import hashlib
import json
import shlex
import threading
import time
from uuid import UUID

from mcp.client.stdio import StdioServerParameters

try:
    from . import code_ssh, code_stdio, browser_relay
except ImportError:
    import code_ssh, code_stdio, browser_relay


relay = browser_relay.Relay()

def providers(owner):
    return {**relay.providers(owner), **{key: value for key, value in code_ssh.targets(owner).items() if value.get('browser')}}

def send(transport, method, params):
    return transport['send'](method, params) if 'send' in transport else code_stdio.send(transport, method, params)


def public(item):
    return {key: item[key] for key in ('id', 'context', 'target', 'title', 'paused', 'revision')}


class Sessions:
    def __init__(self):
        self.items = {}
        self.starting = {}
        self.lock = threading.RLock()
        self.watching = False
        atexit.register(self.close_all)

    def listing(self, owner, context):
        owner, context = str(UUID(str(owner))), str(UUID(str(context)))
        with self.lock:
            items = [public(item) for (user, _), item in self.items.items()
                     if user == owner and item['context'] == context]
        return dict(items=items, providers=[dict(id=key, title=value['title'], kind='desktop' if value.get('desktop') else 'ssh')
                                          for key, value in providers(owner).items()])

    def current(self, owner, identity, context):
        key = (str(UUID(str(owner))), str(UUID(str(identity))))
        with self.lock:
            item = self.items.get(key)
            if not item or item['context'] != str(UUID(str(context))):
                raise ValueError('Diese Browsersitzung ist nicht verfügbar.')
            target = providers(key[0]).get(item['target'])
            if target != item['configuration']:
                raise ValueError('Der Browserrechner wurde geändert oder ist nicht mehr freigegeben.')
            if time.monotonic() - item['touched'] > 1200:
                raise ValueError('Die Browsersitzung ist abgelaufen. Bitte neu starten.')
            return item

    def start(self, owner, identity, context, target_id):
        owner, identity, context = (str(UUID(str(value))) for value in (owner, identity, context))
        key = (owner, identity)
        with self.lock:
            if key in self.items:
                item = self.current(owner, identity, context)
                if item['target'] != target_id:
                    raise ValueError('Diese Browseranfrage gehört bereits zu einem anderen Rechner.')
                return public(item)
            target = providers(owner).get(target_id)
            if not target:
                raise ValueError('Bitte zuerst einen Browserrechner freigeben.')
            if key in self.starting:
                raise ValueError('Diese Browsersitzung startet bereits.')
            active=[*self.items,*self.starting]
            if len(active) >= 12 or sum(user == owner for user, _ in active) >= 3:
                raise ValueError('Bitte zuerst eine bestehende Browsersitzung beenden.')
            claim=object();self.starting[key]=claim
        transport=None
        try:
            if target.get('desktop'):
                transport = relay.connect(owner, target, identity)
            else:
                parameters = StdioServerParameters(command='ssh', args=code_ssh.arguments(target) + [
                    shlex.join(target['browser']['command'])],
                    env=dict(PATH='/usr/bin:/bin', HOME='/nonexistent', LANG='C.UTF-8'))
                transport = code_stdio.connect(parameters)
            tools = send(transport, 'tools/list', {})['tools']
            names = {tool['name'] for tool in tools}
            if not {'browser_navigate', 'browser_snapshot', 'browser_take_screenshot', 'browser_tabs'} <= names:
                raise ValueError('Dieser Dienst bietet keine vollständigen Browserwerkzeuge an.')
            with self.lock:
                if self.starting.get(key) is not claim or providers(owner).get(target_id) != target:
                    raise ValueError('Die Browserfreigabe wurde während des Starts geändert.')
                item = dict(transport, id=identity, context=context, target=target_id,
                            title=target['title'], configuration=target, paused=False, revision=1,
                            touched=time.monotonic(), tools=tools, calls={})
                self.items[key] = item
                if not self.watching:
                    self.watching = True
                    threading.Thread(target=self.watch, daemon=True).start()
                return public(item)
        except BaseException:
            if transport:transport['stack'].close()
            raise
        finally:
            with self.lock:
                if self.starting.get(key) is claim:self.starting.pop(key)

    def change(self, owner, identity, context, revision, paused):
        item = self.current(owner, identity, context)
        # Mark takeover immediately; an already running action may still finish.
        with self.lock:
            if self.current(owner, identity, context) is not item:
                raise ValueError('Diese Browsersitzung wurde beendet.')
            if item['revision'] != revision:
                raise ValueError('Die Browsersteuerung wurde inzwischen geändert.')
            item['paused'] = paused
            item['revision'] += 1
            item['touched'] = time.monotonic()
            return public(item)

    def call(self, owner, identity, context, method, params, *, human=False, call_id=None):
        item = self.current(owner, identity, context)
        with item['lock']:
            if self.current(owner, identity, context) is not item:
                raise ValueError('Diese Browsersitzung wurde beendet.')
            if method == 'tools/list':
                return dict(tools=item['tools'])
            if method != 'tools/call' or params.get('name') not in {tool['name'] for tool in item['tools']}:
                raise ValueError('Dieses Browserwerkzeug ist nicht verfügbar.')
            if not human and item['paused']:
                raise ValueError('Der Browser ist von dir übernommen. Lumen wartet auf die Rückgabe.')
            readonly = params['name'] in ('browser_snapshot','browser_take_screenshot') or (params['name']=='browser_tabs' and params.get('arguments',{}).get('action')=='list')
            if human and not item['paused'] and not readonly:
                raise ValueError('Bitte zuerst den Browser übernehmen.')
            if len(json.dumps(params).encode()) > 65536:
                raise ValueError('Die Browseraktion ist zu groß.')
            key = str(UUID(str(call_id))) if call_id else None
            digest = hashlib.sha256(json.dumps(params,sort_keys=True).encode()).hexdigest()
            if key in item['calls']:
                old, state = item['calls'][key]
                if old != digest:
                    raise ValueError('Eine wiederholte Browseraktion enthält andere Angaben.')
                return {'isError':True,'content':[{'type':'text','text':state+' Erst den aktuellen Browserzustand prüfen; die Aktion wird nicht wiederholt.'}]}
            if key:
                if len(item['calls']) >= 2048:
                    raise ValueError('Die Browsersitzung hat ihre Aktionsgrenze erreicht. Bitte neu starten.')
                item['calls'][key] = (digest, 'Ausgang der Browseraktion unbekannt.')
            result = send(item, method, params)
            if self.current(owner, identity, context) is not item:
                raise ValueError('Diese Browsersitzung wurde beendet.')
            if not human or not readonly:
                item['touched'] = time.monotonic()
            if key:
                item['calls'][key] = (digest,'Diese Browseraktion wurde bereits ausgeführt.')
            return result

    def close(self, owner, identity):
        with self.lock:
            key=(str(UUID(str(owner))),str(UUID(str(identity))))
            self.starting.pop(key,None)
            item = self.items.pop(key,None)
        if item:
            item['stack'].close()

    def close_all(self):
        for owner, identity in list(self.items):self.close(owner,identity)

    def watch(self):
        while True:
            time.sleep(2)
            with self.lock:items=list(self.items.items())
            for (owner,identity),item in items:
                try:self.current(owner,identity,item['context'])
                except (ValueError,OSError,KeyError):self.close(owner,identity)
