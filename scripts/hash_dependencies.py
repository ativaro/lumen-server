"""Record reviewed PyPI wheel digests for the exact runtime lock; never resolve new versions."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


def wheel_hashes(requirement):
    if not re.fullmatch(r"[a-z0-9-]+==[a-zA-Z0-9.+]+", requirement):
        raise ValueError("Expected exact package pin")
    name, version = requirement.split("==")
    with urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=30) as response:
        data = json.load(response)
    hashes = sorted(
        {
            item["digests"]["sha256"]
            for item in data["urls"]
            if item["packagetype"] == "bdist_wheel" and not item["yanked"]
        }
    )
    if not hashes or not all(re.fullmatch("[0-9a-f]{64}", value) for value in hashes):
        raise ValueError("No valid wheel hashes for " + name)
    return requirement + " \\\n" + " \\\n".join("    --hash=sha256:" + value for value in hashes) + "\n"


def main():
    requirements = (ROOT / "requirements.lock").read_text().splitlines()
    with ThreadPoolExecutor(max_workers=6) as pool:
        rows = list(pool.map(wheel_hashes, requirements))
    target = ROOT / "requirements-hashed.txt"
    temporary = target.with_suffix(".tmp")
    temporary.write_text(
        "# Generated from requirements.lock and PyPI release metadata. Review changes before commit.\n"
        + "".join(rows)
    )
    temporary.replace(target)
    print(f"Pinned hashes for {len(rows)} runtime packages.")


if __name__ == "__main__":
    main()
