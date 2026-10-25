"""Shared Files recipes, independently reopened PDF bytes, no original changes."""

import hashlib
import sys
from uuid import uuid4

import pytest
import pypdfium2 as pdfium
from pydantic import ValidationError

from server.compose_pdf_process import run
from server.document_export import ExportPlan
from test_compose_pdf_core import document


@pytest.fixture(autouse=True)
def qt_runtime(monkeypatch):
    monkeypatch.setattr(sys, "executable", "/usr/bin/python3")


def text(raw):
    with pdfium.PdfDocument(raw) as pdf:
        return "\n".join(pdf[i].get_textpage().get_text_range() for i in range(len(pdf)))


def test_merge_extract_reorder_rotation_and_no_original_mutation(tmp_path):
    first, second = tmp_path / "one.pdf", tmp_path / "two.pdf"
    document(first, text=b"FIRST", pages=2)
    document(second, text=b"SECOND", pages=1)
    hashes = [hashlib.sha256(p.read_bytes()).hexdigest() for p in (first, second)]
    result = run(
        "export",
        [first, second],
        tmp_path,
        lambda: None,
        pages=[dict(source=s, page=p, rotation=r, boxes=[]) for s, p, r in [(1, 1, 90), (0, 2, 0)]],
    )
    assert result["report"]["pages"] == 2
    assert text(result["pdf"]).index("SECOND") < text(result["pdf"]).index("FIRST")
    with pdfium.PdfDocument(result["pdf"]) as pdf:
        assert len(pdf) == 2 and pdf[0].get_rotation() == 90
    assert [hashlib.sha256(p.read_bytes()).hexdigest() for p in (first, second)] == hashes


def test_redaction_rebuilds_every_page_without_hidden_original_objects(tmp_path):
    original = tmp_path / "secret.pdf"
    document(original, text=b"SUPERSECRET42", pages=2)
    result = run(
        "export",
        [original],
        tmp_path,
        lambda: None,
        timeout=10,
        pages=[dict(source=0, page=i, rotation=0, boxes=[[0, 0, 1, 1]] if i == 1 else []) for i in (1, 2)],
    )
    assert result["report"]["redacted"]
    assert text(result["pdf"]).strip() == ""
    assert b"SUPERSECRET42" not in result["pdf"] and b"example.invalid" not in result["pdf"]
    from server.compose_pdf_core.lumen_pdf import Document

    doc = Document(result["pdf"])
    assert not doc.catalog.get("Names") and not doc.catalog.get("Metadata")
    assert all(not p.get("Annots") for p in doc.pages)
    # One unredacted output page may still visually show the text; no original text objects survive.
    assert "SUPERSECRET42" in text(original.read_bytes())


def test_local_searchable_ocr_on_sanitized_export(tmp_path):
    original = tmp_path / "scan.pdf"
    document(original, text=b"Invoice ALPINE 12345", pages=1)
    result = run(
        "export",
        [original],
        tmp_path,
        lambda: None,
        ocr=True,
        pages=[dict(source=0, page=1, rotation=0, boxes=[[0, 0.8, 0.02, 0.9]])],
    )
    assert result["report"]["ocr"] and result["report"]["redacted"]
    assert "ALPINE" in text(result["pdf"])


def test_recipe_rejects_unbound_source_and_invalid_boxes():
    base = dict(name="Result.pdf", sources=[dict(id=uuid4(), revision=1)])
    for item in [
        dict(source=1, page=1),
        dict(source=0, page=0),
        dict(source=0, page=1, rotation=13),
        dict(source=0, page=1, boxes=[[0.5, 0, 0.1, 1]]),
        dict(source=0, page=1, boxes=[[0, 0, float("nan"), 1]]),
    ]:
        with pytest.raises(ValidationError):
            ExportPlan(**base, pages=[item])
