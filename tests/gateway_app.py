"""The HTTP client object of the tests: conftest sends every API, bridge, MCP and backup request to the native owner."""
from fastapi import FastAPI

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
