"""Pin the installed dependency closure; run after an intentional dependency update."""

from importlib.metadata import distribution
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from pathlib import Path

roots = [
    "boto3",
    "fastapi",
    "uvicorn[standard]",
    "psycopg[binary,pool]",
    "argon2-cffi",
    "httpx[http2]",
    "cryptography",
    "python-multipart",
    "mcp",
    "procrastinate",
    "croniter",
    "pyotp",
    "icalendar",
    "defusedxml",
    "pillow",
    "pypdfium2",
]
seen = {}
todo = [Requirement(r) for r in roots]
while todo:
    requirement = todo.pop()
    name = canonicalize_name(requirement.name)
    extras = requirement.extras | {""}
    if name in seen and extras <= seen[name]:
        continue
    seen.setdefault(name, set()).update(extras)
    d = distribution(name)
    for raw in d.requires or []:
        child = Requirement(raw)
        if not child.marker or any(child.marker.evaluate({"extra": extra}) for extra in seen[name]):
            todo.append(child)
Path("requirements.lock").write_text("".join(f"{n}=={distribution(n).version}\n" for n in sorted(seen)))
Path("requirements-dev.txt").write_text(
    '-r requirements.lock\npytest==9.1.1\npytest-asyncio==1.4.0\nruff==0.16.10\npip-audit==2.10.1\npython-dotenv==1.2.4\npypdf==6.19.0\n'
)

print(f"{len(seen)} runtime packages pinned.")
