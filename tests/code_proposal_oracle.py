"""Expected proposal prompt and native draft checks for proposal contract tests."""
import json
from uuid import uuid4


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
    """Read raw model output through the native first-proposal draft route."""
    from test_auth import account
    from database import connection
    client,user=account()
    task=client.post('/api/code-library/block-proposal',json={'request':'Contract draft','idempotency_key':uuid4().hex})
    assert task.status_code==200,task.text
    with connection(user['id']) as db:
        db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s",(raw,task.json()['id']))
    response=client.get('/api/code-library/block-proposal/'+task.json()['id'])
    if response.status_code!=200:
        raise ValueError(response.json()['detail'])
    return response.json()


def capabilities():
    """The shared Code capability contract (server/code_capabilities.json) with today's example date."""
    import json
    from datetime import datetime, timezone
    from pathlib import Path
    contract = json.loads((Path(__file__).resolve().parents[1] / 'server/code_capabilities.json').read_text(encoding='utf-8'))
    today = datetime.now(timezone.utc).date().isoformat()
    contract['triggers']['clock']['timezone'] = 'UTC'
    contract['triggers']['clock']['clock']['date'] = today
    for start in contract['start_config_examples']['clock']:
        start['trigger']['timezone'] = 'UTC'
        start['trigger']['clock']['date'] = today
    return contract
