"""Rebuild the vendored, reduced GeoNames snapshot from the verified upstream ZIP."""

import gzip
import hashlib
import json
from pathlib import Path
import sys
import zipfile

SOURCE_SHA256 = "81dc87b0348cae3fdcd8cf7b7edad32f21d485ed71a8c54f4886c453dde67173"


def build(source, output):
    assert hashlib.sha256(source.read_bytes()).hexdigest() == SOURCE_SHA256, "Unexpected GeoNames snapshot"
    with zipfile.ZipFile(source) as archive:
        rows = []
        for line in archive.read("cities1000.txt").decode("utf-8").splitlines():
            fields = line.split("\t")
            identity, name, latitude, longitude, country = int(fields[0]), fields[1], float(fields[4]), float(fields[5]), fields[8]
            assert 0 < identity and 0 < len(name) <= 200 and -90 <= latitude <= 90 and -180 <= longitude <= 180
            rows.append([identity, name, country, latitude, longitude])
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(gzip.compress(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode(), mtime=0))
    print(len(rows), "places; output SHA256:", hashlib.sha256(output.read_bytes()).hexdigest())


if __name__ == "__main__":
    build(Path(sys.argv[1]), Path(sys.argv[2]))
