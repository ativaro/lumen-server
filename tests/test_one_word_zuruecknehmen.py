"""Taking back a change has one word: German "Zurücknehmen" (the button and the verb), "Zurückgenommen" (the state), "Das lässt
sich nicht zurücknehmen." (what cannot be done); English "Take back" / "Taken back" / "cannot be taken back". It was also
called "Rückgängig" / "rückgängig machen" (English "Undo" / "Undone") next to it, on the cards, the lines under a message, the
proposals, the memory, the projects and the calendar, so one screen said both.

The old word must not come back in a visible text. The one place that keeps it is the text editor's own Undo (Strg+Z, with
"Wiederholen" next to it) in the note editor and the mail editor: that steps back through typing, it takes no change of Lumen
back. Machine states (`undone` in the database and the API) and the history of the news entries stay as they were announced."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OLD = re.compile(r"(?i)rückgängig")
SCANNED = ("web/src", "rust/src", "server/skills", "docs", "web/tests", "tests")
SELF = "tests/test_one_word_zuruecknehmen.py"

# Where "Rückgängig" stays, with the reason: the editors' own Undo.
ALLOWED = {
    "web/src/note-editor.tsx": ['button("Rückgängig", <Undo2'],
    "web/src/mail-text.tsx": ["button('Rückgängig',<Undo2"],
}
# The English words of the places that name this one thing.
EDITORS_UNDO = {"Rückgängig": "Undo"}
MASK_UNDO = {"Letzte Markierung zurücknehmen", "Schwärzung zurücknehmen"}  # the step back in the photo and PDF masks, like an editor's


def files():
    for base in SCANNED:
        for path in sorted((ROOT / base).rglob("*")):
            if path.is_file() and path.suffix in {".tsx", ".ts", ".rs", ".md", ".js", ".py", ".json"} and path.name != "en.json" \
                    and "node_modules" not in path.parts and path.relative_to(ROOT).as_posix() != SELF:
                yield path
    yield ROOT / "server/lumen_about.json"


def test_no_visible_text_says_rueckgaengig_for_taking_a_change_back():
    found = []
    for path in files():
        name = path.relative_to(ROOT).as_posix()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if OLD.search(line) and not any(part in line for part in ALLOWED.get(name, [])):
                found.append(f"{name}:{number}: {line.strip()[:120]}")
    assert not found, "Taking back is „Zurücknehmen“ (English Take back), not „Rückgängig“:\n" + "\n".join(found)


# The documents are English: "take back", not "undo". "Undo" stays for the editors and the masks, which step back through what
# was just typed or marked; names in code (`undo`, `/undo`) are machine names.
EDITORS_DOCS = {"docs/inbox.md": "undo and redo", "docs/notes-rich-web.md": "undo", "docs/pictus-integration/editing.md": "undo"}


def test_no_document_says_undo_for_taking_a_change_back():
    found = []
    for path in sorted((ROOT / "docs").rglob("*.md")):
        name = path.relative_to(ROOT).as_posix()
        text = re.sub(r"```.*?```|`[^`]*`", " ", path.read_text(encoding="utf-8"), flags=re.S)
        found += [f"{name}: {line.strip()[:120]}" for line in text.splitlines()
                  if re.search(r"(?i)\bundo(es|ne|ing)?\b", line) and not (name in EDITORS_DOCS and EDITORS_DOCS[name] in line.lower())]
    assert not found, "Taking back is “take back”, not “undo”:\n" + "\n".join(found)


def test_the_english_texts_say_take_back_where_the_german_says_zuruecknehmen():
    english = json.loads((ROOT / "web/src/en.json").read_text(encoding="utf-8"))
    assert [key for key in english if OLD.search(key)] == list(EDITORS_UNDO), [key for key in english if OLD.search(key)]
    assert {key: english[key] for key in EDITORS_UNDO} == EDITORS_UNDO
    assert english["Zurücknehmen"] == "Take back" and english["Zurückgenommen"] == "Taken back"
    assert english["Das lässt sich nicht zurücknehmen."] == "This cannot be taken back."
    assert english["Änderung zurücknehmen"] == "Take back change"
    said = [f"{key} → {value}" for key, value in english.items()
            if re.search(r"(?i)zurücknehm|zurückgenommen", key) and key not in MASK_UNDO and re.search(r"(?i)\bundo(ne)?\b", value)]
    assert not said, "A text that takes a change back says „take back“ in English, not „undo“:\n" + "\n".join(said)


def test_the_newest_news_entry_does_not_mix_the_two_words():
    about = json.loads((ROOT / "server/lumen_about.json").read_text(encoding="utf-8"))
    # The newest entry never says Undo, but it need not speak of taking back (a later stage may be about something else);
    # the entry that announced the one word, haus-20261219b, says "taken back" and not Undo.
    newest = about["news"][0]["text"]
    announced, = [entry["text"] for entry in about["news"] if entry["stage"] == "haus-20261219b"]
    assert not re.search(r"(?i)\bundo(ne)?\b", newest), newest
    assert "taken back" in announced and not re.search(r"(?i)\bundo(ne)?\b", announced), announced
