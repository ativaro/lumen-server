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
    'save_file': ('Handeln', 'Datei speichern', 'Ergebnis als neue Textdatei (.txt) in Lumen Drive ablegen.'),
    'save_note': ('Handeln', 'Notiz speichern', 'Eine neue Notiz in Lumen Notes anlegen.'),
    'create_task': ('Handeln', 'Aufgabe erstellen', 'Eine offene Aufgabe im gewählten Lumen-Projekt anlegen.'),
    'notify': ('Handeln', 'Mich informieren', 'Ergebnis in den Lumen-Benachrichtigungen zeigen.'),
}
LEGACY_KINDS=frozenset(CATALOG)
CATALOG.update({
    'condition':('Steuern','Nur wenn','Mit typisierten Bedingungen fortfahren.'),
    'choose':('Steuern','Wege wählen','Mehrere Bedingungen und einen Sonst-Weg bearbeiten.'),
    'ai_check':('Verarbeiten','Mit KI prüfen','Eine Prüffrage mit Ja/Nein und Begründung beantworten.'),
    'for_each':('Steuern','Für jede Textzeile','Bis zu zwanzig Zeilen nacheinander verarbeiten.'),
    'end_each':('Steuern','Ergebnisse sammeln','Ergebnisse der Wiederholung zusammenführen.'),
    'mail_action':('Handeln','Mail bearbeiten','Verschieben, markieren, ablegen oder eine Antwort vorbereiten.'),
    'agent':('Verarbeiten','Mit Lumen erledigen','Mit freigegebenen Werkzeugen und Skills arbeiten; im Test nur simulieren.'),
    'tool':('Verarbeiten','Werkzeug ausführen','Eine ausgewählte gespeicherte Werkzeugfassung mit Lumen ausführen.'),
    'delay':('Steuern','Warten','Die Wartezeit dauerhaft speichern und danach fortsetzen.'),
    'filter_text':('Verarbeiten','Text filtern','Passende Textzeilen behalten.'),
    'project_note':('Handeln','Projekt ergänzen','Das Ergebnis in die gewählte Projektnotiz übernehmen.'),
})
def node(kind, config='', title=None):
    return dict(id=uuid4().hex, kind=kind, title=title or tr(CATALOG[kind][1]), config=config)


def starter():
    return dict(version=2, nodes=[node('manual'),node('read_file'),node('ai',tr('Fasse den Inhalt zusammen und nenne offene Punkte.')),node('approval'),node('save_note'),node('notify')])


def parse(value):
    if isinstance(value,str):
        if len(value)>30000:raise ValueError('Ablauf ist zu groß.')
        try:value=json.loads(value)
        except (TypeError,ValueError):raise ValueError('Ungültiger Bausteinablauf.') from None
    if isinstance(value,dict) and value.get('version')==3:
        from .code_block_v3 import validate
        return validate(value)
    if not isinstance(value,dict) or set(value)!={'version','nodes'} or type(value['version']) is not int or value['version']!=2:
        raise ValueError('Ungültige Bausteinversion.')
    nodes=value['nodes']
    if not isinstance(nodes,list) or not 2<=len(nodes)<=14:raise ValueError('Zwei bis vierzehn Bausteine sind erforderlich.')
    ids=set();read=False
    for index,n in enumerate(nodes):
        if not isinstance(n,dict) or set(n)!={'id','kind','title','config'}:raise ValueError('Ungültiger Baustein.')
        if not isinstance(n['kind'],str) or n['kind'] not in LEGACY_KINDS:raise ValueError('Dieser Baustein wird noch nicht unterstützt.')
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
    return '\n'.join(str(i+1)+'. '+CATALOG[n['kind']][1]+(': '+n['config'] if n['kind'] in ('ai','agent') else '') for i,n in enumerate(parse(plan)['nodes']))


def capabilities():
    from .code_block_v3 import KINDS,SOURCE_FIELDS,MAX_LOOP_ITEMS,MAX_EXECUTIONS,source
    from .code_conditions import FIELDS,OPERATORS
    from .context import ContextRef
    from .code_clock import default
    examples={
        'manual':{'kind':'text','text':''},'read_file':{'id':'explicit-selected-UUID','kind':'file','revision':1,'mode':'reference'},
        'condition':{'all':[{'field':'text','op':'contains','value':'example'},{'not':{'field':'success','op':'equals','value':False}}]},
        'choose':{'cases':[{'when':{'field':'text','op':'contains','value':'example'},'nodes':['owned-node-id']}],'otherwise':['other-owned-node-id']},
        'for_each':{'nodes':['owned-node-id'],'end':'end-node-id'},'project_note':{'project_id':'explicit-selected-UUID','revision':1},
        'create_task':{'project_id':'explicit-selected-UUID','parent_id':'explicit-selected-initiative-UUID'},
        'tool':{'id':'explicit-selected-UUID','revision':1},'mail_action':{'action':'important'},
    }
    contract=dict(version=3,kinds={kind:dict(group=CATALOG[kind][0],title=CATALOG[kind][1],description=CATALOG[kind][2]) for kind in sorted(KINDS)},
        source_kinds=sorted(SOURCE_FIELDS),condition_fields_by_source={kind:sorted(fields) for kind,fields in SOURCE_FIELDS.items()},
        source_config_examples=dict(text=dict(kind='text',text=''),file=dict(kind='file',ref=None),message=dict(kind='message',text='',sender='',subject='',has_attachment=False),calendar=dict(kind='calendar',text='',subject=''),project=dict(kind='project',project_id='',revision=0)),context_ref=ContextRef.model_json_schema(),
        fields={key:dict(title=title,type=kind,operators=list(OPERATORS[kind])) for key,(title,kind) in FIELDS.items()},
        config_examples={**{kind:json.dumps(value,ensure_ascii=False,separators=(',',':')) for kind,value in examples.items()},'ai':'Describe the transformation','agent':'Describe the task. Ordinary tools and approvals apply; test runs only simulate.', 'ai_check':'Question answered with matched:boolean and text:string','filter_text':'Keep lines containing this text','delay':'30','end_each':'matching-for_each-node-id','save_file':'result.txt','save_note':'Result title','approval':'','notify':'','if_pdf':''},
        triggers=dict(manual=None,clock=dict(kind='clock',clock=default(),timezone='Europe/Zurich'),file=dict(kind='file'),project=dict(kind='project'),folder=dict(kind='folder',folder_id='',revision=0),note=dict(kind='note',event='changed'),message=dict(kind='message',account_id='',mailbox='INBOX',sender=''),calendar=dict(kind='calendar',account_id='',calendar='',event='upcoming',minutes=30),service=dict(kind='service',service_id='',revision=0,event='')),
        rules=['Every node has id:32 unique lowercase hex, kind, title and config:string.','First and only start node is manual for every trigger. Its kind does not select a manual trigger; its title describes the chosen start. Serialize one complete start_config_examples object as JSON for manual.config. condition_fields_by_source describes runtime fields, not allowed source config keys.','Source kind selects the input. For automatic starts the complete selected trigger object from triggers is nested at manual.config.trigger, never merged into the source. Manual start omits trigger.','Node IDs and branch/loop ownership are local to this plan.','Use current explicit ContextRef/project IDs and revisions; unbound file refs may be null and project IDs empty in drafts.','For unified native/provider calendar selection use event-sources category=calendar with unified=true, then calendar_id; use the returned calendar_id and actual sample. Never invent calendar IDs. Message/calendar without trigger are pasted data. Their explicit message/calendar triggers use selected owned IMAP/CalDAV accounts and real selected samples; use event-catalog/event-sources, never invent connector IDs. Service triggers require an explicitly configured bearer-authenticated incoming connection; Notes created requires a selected project and independently readable sample.','Clock trigger is optional on any source. File/project triggers match that input kind; file follows only the selected Drive version family.','choose takes first matching typed case, else otherwise. all/any/not are condition groups. Flat node order must match nested ownership; no cycles.','for_each owns its body and matching end_each; the latter config is the loop node ID.','Only the one-node initial draft is temporary. Saving pauses starts and never runs or activates.','Read current plan before CAS edit. Test reads/AI but creates no result actions; activation requires that exact plan\'s successful test.','AI and AI checks return JSON text; ai_check also returns matched:boolean. Human approval is never given by a tool.'],
        folder_trigger_rules=['Folder is a Drive folder ID and its current revision, never a local path or ContextRef.','Use a file source with an explicitly selected readable test file in that folder; recursive:true explicitly includes its authorized subtree, false is the compatible default. Unbound drafts use source.ref:null and source.trigger:{kind:"folder",folder_id:"",revision:0}; no successful test or activation without a real test file.','After activation only new uploads, changes, moves and restores of current user files in the explicitly chosen scope are eligible. Existing backlog never starts. Optional event created/changed filters; any is the default. A new family replaced before polling is still created and uses its latest head; subsequent replacements are changed.','Each run binds its actual event file ID, family, content version and metadata revision. Move-out, replacement, trash or lost access stops further effects.'],
        limits=dict(nodes=60,nesting=3,condition_depth=4,conditions_per_group=8,plan_utf8_bytes=30000,condition_utf8_bytes=12000,input_text=8000,loop_items=MAX_LOOP_ITEMS,executions=MAX_EXECUTIONS,delay_seconds=3600,automated_runs_per_day=24),
        legacy_version2=dict(kinds=sorted(LEGACY_KINDS),preserved=True))
    contract['start_config_examples']={}
    contract['event_settings_version']=1
    contract['mail_actions']={'important':{},'read':{},'unread':{},'label':{'label':'Label text'},'move':{'folder':'explicit-selected-IMAP-folder'},'snooze':{'minutes':60},'reply':{},'attachments':{},'project':{'project_id':'explicit-selected-UUID','revision':1}}
    contract['rules'].extend(['mail_action requires a live message trigger and action plus its exact fields from mail_actions. A reply is only a pending draft; no send. The source is the actual triggering mail, not guessed IDs.','agent executes the stored instruction with normal Lumen tools and approvals. Test mode only simulates agent/tool steps without tools. tool executes the exact selected saved tool ID/revision; never invent it.'])
    contract['rules'].append('An editor changing an existing extended event source must send event_settings_version:1 on PUT; retaining the source while editing actions needs no capability marker. Never drop unknown trigger settings.')
    contract['content_blocks']=dict(config_key='blocks',max_blocks=6,
        examples=[dict(kind='tasks',project_id='explicit-project-UUID',scope='open',ids=[]),
                  dict(kind='tasks',project_id='explicit-project-UUID',scope='due',ids=[]),
                  dict(kind='conversations',project_id=None,scope='new',ids=['explicit-conversation-UUID']),
                  dict(kind='sources',project_id=None,scope='selected',refs=[dict(kind='note',id='explicit-note-UUID')]),
                  dict(kind='changes',project_id='explicit-project-UUID',scope='new'),dict(kind='text',text='User input')],
        rules=['Optional manual.config.blocks replaces the old single input text while preserving its independent trigger.',
               'Resolve current authorized versions on every run; a project narrows selection but never grants source access.',
               'tasks scopes open/due/selected; due requires an actual due date within the next seven days; selected requires ids.',
               'conversations scopes all/new and explicit conversation IDs; sources accepts explicit note/file/url references.',
               'changes/new uses the last successful real run of this saved revision; tests do not consume changes; first run includes the current state.',
               'Web links provide the stored address only. No implicit network fetch. IDs must come from normal discovery tools; never guess them.'])
    for name,trigger in contract['triggers'].items():
        starts=[]
        for value in contract['source_config_examples'].values():
            start={**value,**({'trigger':trigger} if trigger is not None else {})}
            try:source(start)
            except ValueError:continue
            starts.append(start)
        contract['start_config_examples'][name]=starts
    return contract


