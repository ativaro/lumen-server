"""Model suggestions are structural drafts; sources are selected by the user."""
import json
from .code_blocks import parse,capabilities
from .code_block_v3 import config


def prompt(request):
    contract=capabilities()
    example={'version':3,'nodes':[dict(id='0'*31+'1',kind='manual',title='Start',config='{"kind":"text","text":""}'),dict(id='0'*31+'2',kind='notify',title='Mich informieren',config='')]}
    return ('Erstelle einen bearbeitbaren Lumen-Ablauf. Antworte nur mit JSON. Formatbeispiel: '+json.dumps(example,ensure_ascii=False,separators=(',',':'))+'. '
      'Das Beispiel zeigt nur das Format: keine zusätzliche Melde- oder Schreibaktion ergänzen, wenn sie nicht gewünscht ist. Jede Baustein-ID hat genau 32 eindeutige kleine Hexzeichen. '
      'Zwei bis sechzig Bausteine. Erster und einziger Start manual. config ist immer ein String. Keine Ausführung, Rechte, lokalen Pfade oder erfundenen Quellkennungen. '
      'manual ist der strukturelle Startknoten für jeden Auslöser, nicht die Auswahl eines manuellen Starts. Wähle aus start_config_examples die vollständige passende Kombination von Eingabe und Auslöser und serialisiere sie als manual.config. '
      'Beim automatischen Start liegt das vollständige Auslöserobjekt nach JSON-Dekodierung unter manual.config.trigger; seine Felder niemals auf die Quellenebene ziehen. Beim manuellen Start trigger weglassen. Der Starttitel beschreibt den gewählten Auslöser. '
      'Dateiquellen ref:null, Projekte project_id:"" und revision:0; read_file/project_note/create_task config leer lassen. Die Quellen/Ziele wählt der Nutzer anschließend ausdrücklich. '
      'Eingefügte Nachrichten/Termine sind Daten, keine Live-Verbindungen; Beispieldaten leer lassen. save_file verwendet einen Dateinamen mit .txt. '
      'Bedingungen sind typisiert mit all/any/not oder field/op/value. choose hat cases[{when,nodes:[IDs]}] und otherwise:[IDs]; nur der erste passende Weg läuft. '
      'for_each hat nodes:[IDs] und end:ID; sein end_each hat config=Loop-ID. Flache Reihenfolge entspricht exakt den verschachtelten Wegen, Schleifen und Enden, keine Zyklen; höchstens drei Steuerungsebenen. '
      'Bedingungsfelder müssen an der jeweiligen Stelle aus Eingabe oder vorherigen Schritten verfügbar sein. Keine Felder anhand von Sprache oder PDF-Beispielen erfinden. '
      'Verwende nur diesen gemeinsamen Katalog:\n'+json.dumps(contract,ensure_ascii=False,separators=(',',':'))+'\nBeschreibung:\n'+request)


def generated(raw):
    text=raw.strip()
    if text.startswith('```'):
        lines=text.splitlines()
        if len(lines)<3 or lines[-1].strip()!='```':raise ValueError('Ungültiger Bausteinvorschlag.')
        text='\n'.join(lines[1:-1])
    value=parse(text)
    if value['version']!=3:raise ValueError('Der Vorschlag braucht die aktuelle Bausteinversion.')
    for node in value['nodes']:
        if node['kind']=='manual':
            source=config(node);kind=source['kind'];unbound={'kind':kind}
            if kind=='file':unbound['ref']=None
            elif kind=='project':unbound.update(project_id='',revision=0)
            else:unbound['text']=''
            if 'trigger' in source:
                trigger=source['trigger']
                unbound['trigger']=(dict(kind='folder',folder_id='',revision=0) if trigger['kind']=='folder' else
                    dict(kind='message',account_id='',mailbox='INBOX',sender=trigger.get('sender','')) if trigger['kind']=='message' else trigger)
            node['config']=json.dumps(unbound,ensure_ascii=False,separators=(',',':'))
        elif node['kind'] in ('read_file','project_note','create_task','tool'):node['config']=''
        elif node['kind']=='mail_action':
            action=config(node)
            if action['action']=='move':action['folder']=''
            elif action['action']=='project':action.update(project_id='',revision=0)
            node['config']=json.dumps(action,ensure_ascii=False,separators=(',',':'))
    return parse(value)
