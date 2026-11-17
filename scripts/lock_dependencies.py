"""Pin the installed dependency closure; run after an intentional dependency update."""

from importlib.metadata import distribution
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from pathlib import Path

# No Python package is installed into the images' interpreter. The image build's model export has its own
# lock (deploy/photo-export-requirements.lock) and never ships.
roots = []
# Test client, fixtures and oracles; never installed in an image.
test_roots = ["boto3", "fastapi", "psycopg[binary,pool]", "argon2-cffi", "httpx", "cryptography", "python-multipart",
              "mcp", "croniter", "pyotp", "icalendar", "defusedxml", "pypdfium2", "pillow"]


def closure(names):
    seen = {}
    todo = [Requirement(r) for r in names]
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
    return seen


seen = closure(roots)
tests = {name: extras for name, extras in closure(test_roots).items() if name not in seen}
Path("requirements.lock").write_text("".join(f"{n}=={distribution(n).version}\n" for n in sorted(seen)))
Path("requirements-test.lock").write_text("".join(f"{n}=={distribution(n).version}\n" for n in sorted(tests)))
Path("requirements-dev.txt").write_text(
    "-r requirements.lock\n# Test client, fixtures and oracles only; the images do not install these.\n"
    "-r requirements-test.lock\npytest==9.1.1\npytest-asyncio==1.4.0\nruff==0.16.10\npip-audit==2.10.1\n"
    "python-dotenv==1.2.4\npypdf==6.19.0\n"
)
print(f"{len(seen)} runtime and {len(tests)} test packages pinned.")
