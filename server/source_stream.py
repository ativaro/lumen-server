"""Pin a version with bounded buffers and preserve working disk space."""

import hashlib
import shutil
from time import monotonic


def verified_copy(source, output, row, directory, check=lambda: None):
    reserve = max(256 * 1024**2, shutil.disk_usage(directory).total // 100)
    if shutil.disk_usage(directory).free - row["size"] < reserve:
        raise OSError("Für die Verarbeitung fehlt freier temporärer Speicher.")
    digest, count, started = hashlib.sha256(), 0, monotonic()
    while block := source.read(1024**2):
        check()
        count += len(block)
        if count > row["size"]:
            raise ValueError("Der Dateiinhalt stimmt nicht mit dieser Version überein.")
        if monotonic() - started > 120:
            raise OSError("Die Übertragung in den temporären Speicher dauert zu lange.")
        if count % (16 * 1024**2) < 1024**2 and shutil.disk_usage(directory).free < reserve:
            raise OSError("Für die Verarbeitung fehlt freier temporärer Speicher.")
        digest.update(block)
        output.write(block)
    if count != row["size"] or (row["sha256"] is not None and digest.hexdigest() != row["sha256"]):
        raise ValueError("Der Dateiinhalt stimmt nicht mit dieser Version überein.")
    output.flush()
    output.seek(0)
    return digest.hexdigest()
