"""New mobile modules require individual grants; reads never grant mutations."""
from test_mobile_scopes import paired_mobile
from uuid import uuid4

def test_mobile_catalog_and_activity_use_explicit_current_rights():
    owner, user, mobile, identity = paired_mobile()
    catalog = mobile.get('/api/mobile/catalog')
    assert catalog.status_code == 200
    assert {'drive','notes','photos','vault','projects','code'} <= set(catalog.json()['apps'])
    for route in ('/api/tasks','/api/notifications','/api/project-collections','/api/code-library'):
        assert mobile.get(route).status_code == 200, route
    path = '/api/devices/'+identity+'/data-access'
    access = owner.get(path).json()
    assert owner.put(path, json={'areas':['notes'], 'revision':access['revision']}).status_code == 200
    assert mobile.get('/api/mobile/catalog').json()['apps'] == ['notes']
    for route in ('/api/tasks','/api/notifications','/api/project-collections','/api/code-library'):
        assert mobile.get(route).status_code == 403, route
    assert mobile.get('/api/devices').status_code == 403
    assert mobile.get('/api/auth/mobile/sessions').status_code == 403

def test_modules_do_not_allow_edits_without_their_explicit_grant():
    owner, user, mobile, identity = paired_mobile()
    path = '/api/devices/' + identity + '/data-access'
    assert owner.put(path, json=dict(areas=['notes'], revision=owner.get(path).json()['revision'])).status_code == 200
    for route in ('/api/code-library','/api/project-collections'):
        assert mobile.post(route,json={}).status_code == 403,route
    assert mobile.post('/api/tasks/'+str(uuid4())+'/cancel',json={}).status_code == 403
    assert mobile.put('/api/devices/'+identity+'/permissions',json={'capabilities':['desktop']}).status_code == 403

def test_translate_needs_own_grant_and_keeps_idempotent_read_only_task():
    owner, user, mobile, identity = paired_mobile()
    body = dict(text='Synthetic text', mode='correct', idempotency_key=str(uuid4()))
    first = mobile.post('/api/translate', json=body)
    assert first.status_code == 200,first.text
    assert first.json()['kind'] == 'text_transform' and not first.json()['tools_enabled']
    assert mobile.post('/api/translate',json=body).json()['id'] == first.json()['id']
    path = '/api/devices/'+identity+'/data-access'; revision = owner.get(path).json()['revision']
    owner.put(path,json={'areas':['tasks','notes'],'revision':revision})
    assert mobile.post('/api/translate',json=body).status_code == 403
    # Using the generic task route must not bypass the module grant.
    assert mobile.post('/api/tasks',json=dict(prompt='x',kind='text_transform',idempotency_key=str(uuid4()))).status_code == 403


def test_mobile_proposals_preserve_exact_revision_and_target_permissions():
    from test_proposals import proposal
    from test_auth import account
    owner, user, mobile, identity = paired_mobile()
    other, _ = account()
    doc = owner.post('/api/documents',json=dict(title='Before',body='Keep original',ai_allowed=True)).json()
    note = proposal(owner,user,doc)
    memory = proposal(owner,user)
    path = '/api/devices/'+identity+'/data-access'
    def scopes(areas):
        r = owner.get(path).json()['revision']
        assert owner.put(path,json={'areas':areas,'revision':r}).status_code == 200
    scopes(['tasks','notes'])
    assert mobile.get('/api/tasks/'+note['task_id']+'/proposals').json()[0]['before']['body'] == 'Keep original'
    assert mobile.get('/api/tasks/'+memory['task_id']+'/proposals').json() == []
    assert mobile.post('/api/proposals/'+memory['id']+'/approve',json={}).status_code == 403
    assert mobile.delete('/api/proposals/'+memory['id']).status_code == 403
    # A different account cannot observe or decide this proposal.
    assert other.get('/api/tasks/'+note['task_id']+'/proposals').status_code == 404
    assert other.post('/api/proposals/'+note['id']+'/approve',json={}).status_code == 404
    assert mobile.post('/api/proposals/'+note['id']+'/approve',json={}).status_code == 200
    assert mobile.post('/api/proposals/'+note['id']+'/approve',json={}).status_code == 409
    assert owner.get('/api/documents/'+doc['id']).json()['revision'] == 2
    stale = proposal(owner,user,owner.get('/api/documents/'+doc['id']).json())
    owner.patch('/api/documents/'+doc['id'],json=dict(revision=2,title='Manual',body='Newer content'))
    assert mobile.post('/api/proposals/'+stale['id']+'/approve',json={}).status_code == 409
    assert owner.get('/api/documents/'+doc['id']).json()['body'] == 'Newer content'
    scopes(['tasks','memory_sync'])
    assert mobile.get('/api/tasks/'+stale['task_id']+'/proposals').json() == []
    assert mobile.delete('/api/proposals/'+stale['id']).status_code == 403
    assert mobile.post('/api/proposals/'+memory['id']+'/approve',json={}).status_code == 200
    scopes(['tasks'])
    assert mobile.get('/api/tasks/'+memory['task_id']+'/proposals').json() == []


def test_mobile_task_list_contains_metadata_without_answer_bodies():
    owner, user, mobile, _ = paired_mobile()
    body = dict(text='Synthetic correction', mode='correct', idempotency_key=str(uuid4()))
    task = mobile.post('/api/translate',json=body).json()
    from server.db import connection
    with connection(user['id']) as db:
        db.execute("UPDATE tasks SET result=repeat('x',3000000),state='completed' WHERE id=%s",(task['id'],))
    listing = mobile.get('/api/tasks')
    assert listing.status_code == 200 and len(listing.content)<4000
    row = next(x for x in listing.json() if x['id']==task['id'])
    assert row['state']=='completed' and 'result' not in row and 'prompt' not in row
    assert len(mobile.get('/api/tasks/'+task['id']).json()['result'])==3000000
    # Browser/desktop contracts still expose full task details as before.
    assert len(next(x for x in owner.get('/api/tasks').json() if x['id']==task['id'])['result'])==3000000


def test_translate_does_not_offer_unusable_jobs_without_task_permission():
    owner, user, mobile, identity = paired_mobile()
    path = '/api/devices/'+identity+'/data-access'
    revision = owner.get(path).json()['revision']
    assert owner.put(path,json={'areas':['translate'],'revision':revision}).status_code == 200
    assert 'translate' not in mobile.get('/api/mobile/catalog').json()['apps']
    body = dict(text='Text',mode='correct',idempotency_key=str(uuid4()))
    assert mobile.post('/api/translate',json=body).status_code == 403
    from server.db import connection
    with connection(user['id']) as db:
        assert not db.execute('SELECT 1 FROM tasks WHERE actor_id=%s',(user['id'],)).fetchone()


def test_small_app_has_mobile_viewport_without_widening_sandbox():
    from html.parser import HTMLParser
    from test_code_library import make
    owner, user, mobile, _ = paired_mobile()
    saved=make(owner,kind='app',title='Small app',definition=dict(html='<button>Run</button>'))
    response=mobile.get('/api/code-library/'+saved['id']+'/document')
    assert response.status_code==200
    class Page(HTMLParser):
        def __init__(self):super().__init__();self.viewports=[];self.child=None
        def handle_starttag(self,tag,attrs):
            values=dict(attrs)
            if tag=='meta' and values.get('name')=='viewport':self.viewports.append(values['content'])
            if tag=='iframe':
                assert values['sandbox']=='allow-scripts allow-forms'
                self.child=values['srcdoc']
    outer=Page();outer.feed(response.text);inner=Page();inner.feed(outer.child)
    assert outer.viewports==inner.viewports==['width=device-width, initial-scale=1']
    assert "connect-src 'none'" in response.headers['content-security-policy']
    assert 'allow-same-origin' not in response.text
