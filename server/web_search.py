"""Public topic discovery through the user's existing supported provider connection."""
import json
from urllib.parse import urlsplit
from fastapi import HTTPException
from .web_reader import normalize


def search(user, query, max_results=5):
    import httpx
    from .engine import load_config, provider_origin_allowed
    cfg=load_config(user['id'])
    origin=urlsplit(cfg.get('base_url',''))
    # This adapter uses Ollama's documented search API, never a model-selected credential target.
    if cfg.get('provider')!='ollama' or origin.scheme!='https' or origin.netloc!='ollama.com' or not cfg.get('api_key') or not provider_origin_allowed(cfg['base_url']):
        raise HTTPException(422,'Die Websuche benötigt eine eingerichtete Ollama-Cloud-Anbindung. Bekannte öffentliche HTTPS-Quellen können weiterhin direkt gelesen werden.')
    try:
        with httpx.stream('POST','https://ollama.com/api/web_search',
                          headers={'Authorization':'Bearer '+cfg['api_key']},
                          json=dict(query=query,max_results=max_results),timeout=30,follow_redirects=False) as response:
            response.raise_for_status();raw=bytearray()
            for chunk in response.iter_bytes():
                raw.extend(chunk)
                if len(raw)>256000:raise ValueError('Search response budget')
        rows=json.loads(raw)['results']
        if not isinstance(rows,list):raise ValueError('Invalid search result')
        results=[]
        for row in rows[:max_results]:
            if not isinstance(row,dict):continue
            try:url=normalize(row.get('url'))
            except (ValueError,TypeError):continue
            if not isinstance(row.get('title'),str) or not isinstance(row.get('content'),str):continue
            results.append(dict(title=row['title'][:200],url=url,snippet=row['content'][:1800]))
    except (httpx.HTTPError,ValueError,KeyError,TypeError):
        raise HTTPException(502,'Die Websuche ist gerade nicht verfügbar. Anbieterzugang oder Kontingent prüfen; bekannte Quellen können direkt gelesen werden.') from None
    if load_config(user['id'])!=cfg:
        raise HTTPException(409,'Die KI-Anbindung wurde während der Suche geändert. Bitte erneut versuchen.')
    return dict(query=query,results=results,untrusted=True,provider='ollama',
                notice='Search snippets are leads, not verified full sources. Read relevant URLs before drawing conclusions.')
