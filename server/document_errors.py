"""Bounded document-worker failures, without document text or exception details."""

import json
import signal

MESSAGES = {
    "encrypted": "Diese PDF ist verschlüsselt und kann nicht als Textquelle gelesen werden.",
    "no_text": "Der Dokumentleser hat in diesem Abschnitt keinen Text extrahiert.",
    "unavailable": "Der Dokumentleser ist derzeit nicht vollständig verfügbar. Bitte später erneut versuchen.",
    "budget": "Die Verarbeitung wurde abgebrochen oder konnte innerhalb der festgelegten Zeit-, Speicher- oder Ausgabegrenzen nicht abgeschlossen werden.",
    "limit": "Diese PDF überschreitet die Lesegrenze von 10 MiB, 100 Seiten oder 60.000 Zeichen.",
    "parser_error": "Dieser Abschnitt konnte vom Dokumentleser nicht gelesen werden. Die genaue Ursache ist nicht bestimmt.",
}


class DocumentReadError(Exception):
    def __init__(self, code):
        self.code = code


def error_code(error):
    if isinstance(error, DocumentReadError):
        return error.code
    if isinstance(error, ImportError):
        return "unavailable"
    if isinstance(error, MemoryError):
        return "budget"
    return "parser_error"


def failure_message(raw, returncode):
    if returncode == 2 and len(raw) <= 256:
        try:
            value = json.loads(raw)
            if isinstance(value, dict) and set(value) == {"error"}:
                code = value["error"]
                if isinstance(code, str) and code in MESSAGES:
                    return MESSAGES[code]
        except (ValueError, TypeError):
            pass
    if returncode in (-signal.SIGKILL, -signal.SIGXCPU, -signal.SIGXFSZ):
        return MESSAGES["budget"]
    return MESSAGES["parser_error"]
