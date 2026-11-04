"""Read-only app prerequisites. No content, credentials, network probes or repairs."""
import os
from typing import Literal
from .db import connection

App = Literal['lumen', 'drive', 'photos', 'notes', 'projects', 'code', 'compose', 'audio', 'vault', 'inbox']
AREAS = dict(lumen='tasks', drive='drive', photos='photos', notes='notes', projects='projects',
             code='code', compose='translate', audio='media', vault='vault_sync', inbox='inbox')
STORES = dict(drive=('data',), photos=('photos',), notes=('app_data',), projects=('app_data',),
              code=('app_data',), compose=('app_data',), audio=('data', 'app_data'), vault=('vault',))


def diagnose(app: App, user):
    from .devices import require
    from .engine import load_config, anonymous_opencode
    if 'device_id' in user:
        require(user, AREAS[app])
    checks = [dict(component='session', state='ready', evidence='authenticated_current_caller')]
    with connection() as db:
        db.execute("SET LOCAL statement_timeout='2s'")
        checked = db.execute('SELECT clock_timestamp() AS checked').fetchone()['checked']
        checks.append(dict(component='database', state='ready', evidence='query_completed'))
        if app not in ('drive', 'photos', 'vault'):
            worker = db.execute("SELECT extract(epoch FROM clock_timestamp()-seen) AS age FROM service_health WHERE name='worker'").fetchone()
            age = float(worker['age']) if worker else None
            checks.append(dict(component='worker', state='ready' if age is not None and 0 <= age < 30 else 'unavailable',
                               evidence='heartbeat', age_seconds=round(age, 1) if age is not None else None))
        for category in STORES.get(app, ()):
            row = db.execute('''SELECT t.checked_at,t.budget_bytes,
                (SELECT coalesce(sum(size + CASE WHEN header IS NULL THEN 0 ELSE 48+16*greatest(1,(size+65535)/65536) END),0)
                 FROM storage_objects WHERE target_id=t.id) AS used
                FROM storage_classes c JOIN storage_targets t ON t.id=c.target_id WHERE c.name=%s''', (category,)).fetchone()
            state = ('not_configured' if not row else 'unavailable' if row['used'] >= row['budget_bytes'] else 'not_checked')
            checks.append(dict(component='storage', category=category, state=state,
                               evidence='not_assigned' if not row else 'budget_exhausted' if state == 'unavailable' else 'assignment_only',
                               last_checked_at=row['checked_at'] if row else None))
    if app not in ('drive', 'photos', 'vault'):
        cfg = load_config(user['id'])
        checks.append(dict(component='text_engine', state='configured' if cfg.get('model') and not anonymous_opencode(cfg) else 'not_configured',
                           evidence='account_configuration_only', inference='not_tested'))
    if app == 'audio':
        from . import speech, voice
        for component, module in (('speech_recognition', speech), ('speech_output', voice)):
            try:
                ready = module.ready()
                state, evidence = ('ready', 'binary_and_model_size') if ready else ('unavailable', 'binary_or_model_missing')
            except OSError:
                state, evidence = 'unavailable', 'model_not_accessible'
            checks.append(dict(component=component, state=state, evidence=evidence, local=True,
                               inference='not_tested', integrity='not_checked'))
    for check in checks:
        if check['state'] not in ('not_configured', 'unavailable'):
            continue
        component = check['component']
        if component == 'text_engine':
            check.update(message='Für dein Konto ist noch kein Textmodell ausgewählt.',
                         setup_url='?app=settings&section=provider')
        elif component == 'worker':
            check.update(message='Der Server-Worker meldet sich gerade nicht. Die Serververwaltung kann seinen Zustand prüfen.',
                         setup_url='?app=settings&section=administration')
        elif component == 'storage':
            check.update(message=('Für diesen Datenbereich ist kein Speicherziel zugewiesen.'
                                  if check['state'] == 'not_configured' else 'Das zugewiesene Speicherbudget ist ausgeschöpft.')
                         + ' Die Serververwaltung kann den Speicher einrichten.',
                         setup_url='?app=settings&section=storage')
        elif component in ('speech_recognition', 'speech_output'):
            check.update(message=('Die lokale Spracherkennung ist nicht bereit.' if component == 'speech_recognition'
                                  else 'Die lokale Sprachausgabe ist nicht bereit.')
                         + ' Die Serververwaltung kann die fehlenden Komponenten in Audio Studio prüfen.',
                         setup_url='?app=audio')
        if 'setup_url' in check:
            check['setup_url'] = os.getenv('LUMEN_ORIGIN', '').rstrip('/') + '/' + check['setup_url']
    return dict(scope='server', app=app, checked_at=checked, checks=checks)
