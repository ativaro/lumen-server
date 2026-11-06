"""A turn-scoped model capability: provider credentials stay in the trusted API."""
import httpx
import re
import time
from urllib.parse import parse_qsl, urlencode
from starlette.responses import Response, StreamingResponse

# Defaults live in vercel/ai packages/<name>/src/<name>-provider.ts.
SDK_BASE_URLS = {
    '@ai-sdk/openai': 'https://api.openai.com/v1',
    '@ai-sdk/anthropic': 'https://api.anthropic.com/v1',
    '@ai-sdk/google': 'https://generativelanguage.googleapis.com/v1beta',
    '@ai-sdk/mistral': 'https://api.mistral.ai/v1',
    '@ai-sdk/groq': 'https://api.groq.com/openai/v1',
    '@ai-sdk/xai': 'https://api.x.ai/v1',
    '@ai-sdk/togetherai': 'https://api.together.xyz/v1',
    '@ai-sdk/cerebras': 'https://api.cerebras.ai/v1',
    '@ai-sdk/deepinfra': 'https://api.deepinfra.com/v1',
    '@ai-sdk/perplexity': 'https://api.perplexity.ai',
    '@ai-sdk/cohere': 'https://api.cohere.com/v2',
}


async def forward(request, provider, check):
    check()
    path = request.url.path.removeprefix('/model/').lstrip('/')
    inference = re.fullmatch(r'(?:(?:openai/)?chat/completions|chat|responses|messages(?:/count_tokens)?|completions|embeddings|models/[^/:]+:(?:generateContent|streamGenerateContent|countTokens|embedContent)|model/[^/]+/(?:invoke|invoke-with-response-stream|converse|converse-stream))', path)
    if request.method != 'POST' or not inference:
        return Response('Diese Modellfunktion gehört nicht zur Inferenzfreigabe.', status_code=403)
    headers = {name: request.headers[name] for name in ('content-type', 'accept', 'anthropic-version', 'anthropic-beta')
               if name in request.headers}
    key = provider.get('api_key', '')
    if key:
        headers.update({'Authorization': 'Bearer ' + key, 'x-api-key': key, 'api-key': key, 'x-goog-api-key': key})
    url = provider['base_url'].rstrip('/') + '/' + path
    query = [(name, value) for name, value in parse_qsl(request.url.query) if name.lower() not in ('key', 'api_key', 'token')]
    if query:
        url += '?' + urlencode(query)
    client = httpx.AsyncClient(timeout=httpx.Timeout(180, connect=10, write=30, pool=10), follow_redirects=False)
    try:
        upstream = await client.send(client.build_request(request.method, url, headers=headers,
                                                          content=await request.body()), stream=True)
    except httpx.HTTPError:
        await client.aclose()
        return Response('Der Modellanbieter ist nicht erreichbar.', status_code=502)
    if not upstream.is_success:
        try:
            content = await upstream.aread()
            check()
            return Response(content.replace(key.encode(), b'[redacted]') if key else content,
                            status_code=upstream.status_code,
                            media_type=upstream.headers.get('content-type', 'application/json'))
        finally:
            await upstream.aclose()
            await client.aclose()

    async def content():
        checked = time.monotonic()
        try:
            async for chunk in upstream.aiter_bytes():
                if time.monotonic() - checked > 1:
                    check()
                    checked = time.monotonic()
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()
    return StreamingResponse(content(), status_code=upstream.status_code,
        headers={'Content-Type': upstream.headers.get('content-type', 'application/json'), 'Cache-Control': 'no-store'})
