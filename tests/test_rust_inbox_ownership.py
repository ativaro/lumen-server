"""Every R16 HTTP entry resolves on the native server without reaching a fallback."""
from test_rust_api import rust_server as rust_server


def test_r16_routes_are_native_and_require_authority(rust_server):
    identity='00000000-0000-4000-8000-000000000001'
    paths={
        'GET':['destinations','drafts','drafts/{id}','drafts/{id}/attachments/{id}',
               'drive','drive/{id}/link','labels','message-actions/{id}','messages/{id}',
               'messages/ahead','messages/{id}/compose','messages/{id}/images/0','messages/{id}/links','messages/{id}/reference',
               'messages/{id}/thread','organized','preferences','projects','rule-templates','rules','rules/{id}','task-templates'],
        'POST':['drafts','drafts/{id}/approve','drafts/{id}/attachments/{id}',
                'drafts/{id}/cancel','drafts/{id}/decline','drafts/{id}/drive-attachments/{id}',
                'drafts/{id}/restore','drafts/{id}/source-attachments/0','messages/actions',
                'messages/{id}/attachments/0/copy','messages/{id}/handoff','rules','task-automations'],
        'PUT':['drafts/{id}','preferences'],
        'PATCH':['messages/{id}'],
        'DELETE':['drafts/{id}/attachments/{id}'],
    }
    for method, routes in paths.items():
        for route in routes:
            path='/api/inbox/'+route.format(id=identity)
            response=rust_server.request(method,path,**({'json':{}} if method in ('POST','PUT','PATCH') else {}))
            assert response.status_code in (400,401,403,422), (method,path,response.status_code,response.text)
