"""Pin the installed dependency closure; run after an intentional dependency update."""

from importlib.metadata import distribution
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from pathlib import Path

# The images have no Python; the image build's model export has its own lock (deploy/photo-export-requirements.lock).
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


tests = closure(test_roots)
Path("requirements-test.lock").write_text("".join(f"{n}=={distribution(n).version}\n" for n in sorted(tests)))
Path("requirements-dev.txt").write_text(
    "# Test client, fixtures and oracles only; the images do not install these.\n"
    "-r requirements-test.lock\npytest==9.1.1\npytest-asyncio==1.4.0\nruff==0.16.10\npip-audit==2.10.1\n"
    "python-dotenv==1.2.4\npypdf==6.19.0\n"
    # The S3 emulator of the storage and upload tests (tests/test_rust_content.py, test_rust_upload*.py).
    "moto[server]==5.2.3\n"
)
print(f"{len(tests)} test packages pinned.")
