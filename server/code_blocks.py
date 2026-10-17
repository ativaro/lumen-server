"""Versioned native block plans. Paths and grants never leave portable templates."""
import json
from uuid import uuid4
def tr(value):return value

CATALOG = {
    'manual': ('Start', 'Manuell starten', 'Mit einem Knopf einen Durchlauf beginnen.'),
    'read_file': ('Verarbeiten', 'Datei lesen', 'Text aus einer ausgewählten Datei oder einem PDF lesen.'),
    'if_pdf': ('Steuern', 'Wenn PDF / Sonst', 'PDF weiterverarbeiten; andere Dateien direkt zum Melden überspringen.'),
    'ai': ('Verarbeiten', 'KI befragen', 'Lesen, vergleichen, übersetzen oder zusammenfassen; ohne Werkzeuge.'),
    'approval': ('Steuern', 'Auf Bestätigung warten', 'Ergebnis prüfen, bevor die nächsten Aktionen laufen.'),
    'save_file': ('Handeln', 'Datei speichern', 'Ergebnis als neue Textdatei im gewählten Ordner ablegen.'),
    'save_note': ('Handeln', 'Notiz speichern', 'Eine neue Notiz in Lumen Notes anlegen.'),
    'create_task': ('Handeln', 'Aufgabe erstellen', 'Eine offene Aufgabe im gewählten Lumen-Projekt anlegen.'),
    'notify': ('Handeln', 'Mich informieren', 'Ergebnis in den Lumen-Benachrichtigungen zeigen.'),
}
LATER = {'Start': ['Zeitpunkt', 'Neue Datei in Drive', 'Nachricht', 'Termin', 'Projektänderung'],
         'Verarbeiten': ['Quellen durchsuchen'], 'Handeln': ['Projekt ergänzen'],
         'Steuern': ['Mehrere Elemente durchlaufen']}


def node(kind, config='', title=None):
    return dict(id=uuid4().hex, kind=kind, title=title or tr(CATALOG[kind][1]), config=config)


def starter():
    return dict(version=2, nodes=[node('manual'),node('read_file'),node('ai',tr('Fasse den Inhalt zusammen und nenne offene Punkte.')),node('approval'),node('save_note'),node('notify')])


def parse(value):
    if isinstance(value,str):
        if len(value)>30000:raise ValueError('Ablauf ist zu groß.')
        try:value=json.loads(value)
        except (TypeError,ValueError):raise ValueError('Ungültiger Bausteinablauf.') from None
    if not isinstance(value,dict) or set(value)!={'version','nodes'} or type(value['version']) is not int or value['version']!=2:
        raise ValueError('Ungültige Bausteinversion.')
    nodes=value['nodes']
    if not isinstance(nodes,list) or not 2<=len(nodes)<=14:raise ValueError('Zwei bis vierzehn Bausteine sind erforderlich.')
    ids=set();read=False
    for index,n in enumerate(nodes):
        if not isinstance(n,dict) or set(n)!={'id','kind','title','config'}:raise ValueError('Ungültiger Baustein.')
        if not isinstance(n['kind'],str) or n['kind'] not in CATALOG:raise ValueError('Dieser Baustein wird noch nicht unterstützt.')
        for key,limit in [('id',32),('title',160),('config',4096)]:
            if not isinstance(n[key],str) or len(n[key])>limit or '\0' in n[key]:raise ValueError('Ungültiges Bausteinfeld: '+key)
        if len(n['id'])!=32 or any(c not in '0123456789abcdef' for c in n['id']) or n['id'] in ids:raise ValueError('Ungültige Bausteinkennung.')
        ids.add(n['id'])
        if not n['title'].strip():raise ValueError('Der Baustein braucht einen Namen.')
        if (index==0)!=(n['kind']=='manual'):raise ValueError('Der erste und einzige Start ist Manuell starten.')
        if n['kind']=='read_file':read=True
        if n['kind']=='if_pdf' and (not read or not any(x['kind']=='notify' for x in nodes[index+1:])):
            raise ValueError('Wenn PDF braucht zuerst Datei lesen und danach Mich informieren für den Sonst-Pfad.')
    if len(json.dumps(value))>30000:raise ValueError('Ablauf ist zu groß.')
    return json.loads(json.dumps(value))


def encode(plan):
    return json.dumps(parse(plan),ensure_ascii=False,separators=(',',':'))


def portable_prompt(plan):
    # Only instructions travel. Source/output paths, grants and identity never do.
    return '\n'.join(str(i+1)+'. '+CATALOG[n['kind']][1]+(': '+n['config'] if n['kind']=='ai' else '') for i,n in enumerate(parse(plan)['nodes']))


