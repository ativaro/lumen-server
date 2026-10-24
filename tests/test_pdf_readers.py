"""Local PDF reader regressions: real parser children, no database or model."""

from io import BytesIO
import json
import re
import signal
import subprocess

import pytest
from fastapi import HTTPException
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from server import code_pdf, resource_text


EVIDENCE = "Synthetic PDF evidence 37"
PRIVATE = "SYNTHETIC_PRIVATE_PARSER_CANARY_83"
MESSAGES = {
    "encrypted": "Diese PDF ist verschlüsselt und kann nicht als Textquelle gelesen werden.",
    "no_text": "Der Dokumentleser hat in diesem Abschnitt keinen Text extrahiert.",
    "parser_error": "Dieser Abschnitt konnte vom Dokumentleser nicht gelesen werden. Die genaue Ursache ist nicht bestimmt.",
    "unavailable": "Der Dokumentleser ist derzeit nicht vollständig verfügbar. Bitte später erneut versuchen.",
    "budget": "Die Verarbeitung wurde abgebrochen oder konnte innerhalb der festgelegten Zeit-, Speicher- oder Ausgabegrenzen nicht abgeschlossen werden.",
    "limit": "Diese PDF überschreitet die Lesegrenze von 10 MiB, 100 Seiten oder 60.000 Zeichen.",
}


def pdf(*, text=EVIDENCE, password=None):
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=200)
    if text:
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        content = DecodedStreamObject()
        content.set_data(f"BT /F1 12 Tf 20 120 Td ({text}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(content)
    if password is not None:
        writer.encrypt(password)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def shifted_startxref(data):
    # Preserve every object and text byte; only the final cross-reference pointer differs.
    return re.sub(rb"(startxref\s+)(\d+)(\s+%%EOF)",
                  lambda match: match[1] + str(int(match[2]) + 1).encode() + match[3],
                  data, count=1)


def read_common(data):
    value = resource_text.read_portion(BytesIO(data), "pdf")
    assert value["next_offset"] is None and value["truncated"] is False
    return value["text"]


READERS = [pytest.param(read_common, id="resource"), pytest.param(code_pdf.extract, id="code")]


def test_recoverable_fixture_changes_structure_without_losing_text():
    original = pdf()
    recoverable = shifted_startxref(original)
    assert original != recoverable
    with pytest.raises(PdfReadError):
        PdfReader(BytesIO(recoverable), strict=True)
    assert PdfReader(BytesIO(recoverable), strict=False).pages[0].extract_text() == EVIDENCE


@pytest.mark.parametrize("read", READERS)
@pytest.mark.parametrize("recoverable", [False, True], ids=["valid", "recoverable-xref"])
def test_public_readers_preserve_text_for_valid_and_recoverable_pdf(read, recoverable):
    data = pdf()
    assert EVIDENCE in read(shifted_startxref(data) if recoverable else data)


def detail(read, data):
    with pytest.raises(HTTPException) as failure:
        read(data)
    assert failure.value.status_code == 422
    message = failure.value.detail
    assert isinstance(message, str) and message
    assert PRIVATE not in message and "Traceback" not in message
    return message


@pytest.mark.parametrize("read", READERS)
@pytest.mark.parametrize("password", ["synthetic-test-password", ""], ids=["password", "empty-password"])
def test_encrypted_pdf_is_explicitly_rejected_even_with_empty_password(read, password):
    assert detail(read, pdf(password=password)) == MESSAGES["encrypted"]


@pytest.mark.parametrize("read", READERS)
def test_empty_extraction_is_not_reported_as_document_damage_or_encryption(read):
    assert detail(read, pdf(text="")) == MESSAGES["no_text"]


@pytest.mark.parametrize("read", READERS)
def test_bad_pdf_reports_unknown_parser_cause_without_source_or_raw_exception(read):
    assert detail(read, b"%PDF-1.7\n" + PRIVATE.encode()) == MESSAGES["parser_error"]


@pytest.mark.parametrize("read", READERS)
@pytest.mark.parametrize("raw", [
    b"not JSON " + PRIVATE.encode(),
    json.dumps({"error": {"raw": PRIVATE}}).encode(),
    json.dumps([PRIVATE]).encode(),
    b"null",
    json.dumps({"error": PRIVATE}).encode(),
    json.dumps({"error": "parser_error", "raw": PRIVATE}).encode(),
    json.dumps({"error": PRIVATE * 20}).encode(),
], ids=["invalid-json", "object-code", "list", "null", "unknown-code", "extra-fields", "oversize-error"])
def test_untrusted_worker_error_output_never_escapes(read, raw, monkeypatch):
    def rejected(command, **kwargs):
        kwargs["stdout"].write(raw)
        return subprocess.CompletedProcess(command, 2)
    monkeypatch.setattr(subprocess, "run", rejected)
    assert detail(read, pdf()) == MESSAGES["parser_error"]


@pytest.mark.parametrize("value", [
    [PRIVATE], None, {},
    {"text": {"raw": PRIVATE}, "next_offset": None},
    {"text": PRIVATE, "next_offset": True},
], ids=["list", "null", "missing-fields", "object-text", "boolean-cursor"])
def test_malformed_resource_success_result_is_a_safe_error(value, monkeypatch):
    def malformed(command, **kwargs):
        kwargs["stdout"].write(json.dumps(value).encode())
        return subprocess.CompletedProcess(command, 0)
    monkeypatch.setattr(subprocess, "run", malformed)
    assert detail(read_common, pdf()) == MESSAGES["parser_error"]


@pytest.mark.parametrize("read", READERS)
@pytest.mark.parametrize("failure", ["wall", "cpu", "kill", "output-signal"], ids=["wall-timeout", "cpu-signal", "kill-signal", "output-signal"])
def test_worker_deadlines_and_budget_signals_report_neutral_aborted_processing(read, failure, monkeypatch):
    def interrupted(command, **kwargs):
        if failure == "wall":
            raise subprocess.TimeoutExpired(command, 8, stderr=PRIVATE)
        signum = {"cpu": signal.SIGXCPU, "kill": signal.SIGKILL, "output-signal": signal.SIGXFSZ}[failure]
        return subprocess.CompletedProcess(command, -signum)
    monkeypatch.setattr(subprocess, "run", interrupted)
    assert detail(read, pdf()) == MESSAGES["budget"]


@pytest.mark.parametrize("read", READERS)
def test_worker_spawn_failure_reports_unavailable_without_host_details(read, monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError(PRIVATE)
    monkeypatch.setattr(subprocess, "run", unavailable)
    assert detail(read, pdf()) == MESSAGES["unavailable"]


@pytest.mark.parametrize("read", READERS)
def test_pdf_child_keeps_isolated_environment_and_eight_second_wall_limit(read, monkeypatch):
    run = subprocess.run
    calls = []
    def inspect(command, **kwargs):
        calls.append(True)
        assert "-I" in command
        assert kwargs["env"] == {"LANG": "C.UTF-8"}
        assert kwargs["timeout"] == 8
        assert kwargs["stderr"] == subprocess.DEVNULL
        return run(command, **kwargs)
    monkeypatch.setattr(subprocess, "run", inspect)
    assert EVIDENCE in read(pdf())
    assert calls == [True]


def test_common_reader_remains_resumable_and_code_reader_keeps_its_text_limit():
    data = pdf(text="a" * 60001)
    first = resource_text.read_portion(BytesIO(data), "pdf")
    assert len(first["text"]) == 60000 and first["next_offset"] == 60000
    assert first["truncated"] is True
    second = resource_text.read_portion(BytesIO(data), "pdf", first["next_offset"])
    assert first["text"] + second["text"] == "Page 1\n" + "a" * 60001 + "\n"
    assert second["next_offset"] is None and second["truncated"] is False
    assert detail(code_pdf.extract, data) == MESSAGES["limit"]


def test_code_reader_keeps_its_file_size_limit():
    assert detail(code_pdf.extract, b"x" * (10 * 1024**2 + 1)) == MESSAGES["limit"]


def test_code_reader_keeps_its_page_count_limit():
    writer = PdfWriter()
    for _ in range(101):
        writer.add_blank_page(width=72, height=72)
    output = BytesIO()
    writer.write(output)
    assert detail(code_pdf.extract, output.getvalue()) == MESSAGES["limit"]


@pytest.mark.parametrize("read,maximum", [pytest.param(read_common, 300000, id="resource"), pytest.param(code_pdf.extract, 240000, id="code")])
def test_child_output_budget_still_rejects_overlong_output(read, maximum, monkeypatch):
    def too_much(command, **kwargs):
        kwargs["stdout"].write(b"x" * (maximum + 1))
        return subprocess.CompletedProcess(command, 0)
    monkeypatch.setattr(subprocess, "run", too_much)
    assert detail(read, pdf()) == MESSAGES["budget"]
