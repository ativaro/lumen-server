"""A reminder has one word, and it is not the one of the memory. German said "Erinnerung" for both: a reminder at a time
(Mitteilungen, a task, an event) and an entry of the Gedächtnis. The English dictionary has one value per German text, and the
bare word „Erinnerung“ said "Memory", so the card of a reminder on the page of Mitteilungen read "Memory" next to a chip that
said "Notifications". Now the bare word is the reminder everywhere ("Erinnerung" / "Reminder": card, chip under the message,
task, event), and what the Gedächtnis holds is a "Gedächtnis-Eintrag" ("Memory"; the app itself stays "Gedächtnis"). A
sentence says it whole where it needs the thing ("Gedächtnis-Einträge prüfen"); no text, no tool name shown to the person, no
sentence the model reads about it and no page of the documentation says "Erinnerung" for an entry of the memory."""
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BARE = re.compile(r"""(["'`])Erinnerung\1""")
# The pages that mean a reminder at a time when they say the bare word.
REMINDER_PAGES = {"calendar-proposal.tsx", "calendar-reminder.tsx", "chat-links.tsx", "notifications.tsx",
                  "project-notebook-tools.tsx", "project-tasks.tsx"}


def english():
    return json.loads((ROOT / "web/src/en.json").read_text(encoding="utf-8"))


def test_the_bare_word_is_the_reminder_and_the_memory_is_the_app():
    texts = english()
    assert texts["Erinnerung"] == "Reminder" and texts["Gedächtnis"] == "Memory"
    # No text says both: one German text is one thing in English.
    mixed = [key for key, value in texts.items() if re.search(r"(?i)erinner", key)
             and re.search(r"(?i)remind", value) and re.search(r"(?i)\bmemor", value)]
    assert not mixed, mixed
    # What a person reads about a reminder says reminder, never memory.
    for key in ("Erinnerung anlegen", "Erinnerung übernehmen", "Erinnerung für eine Aufgabe im Projekt setzen", "Erinnerungen aktiv",
                "Deine Terminerinnerung", "Terminerinnerungen", "Wiederholung & Erinnerung",
                "Aufgabentext gespeichert; Erinnerung konnte nicht gespeichert werden.", "Erinnerung inzwischen geändert. Bitte neu laden."):
        assert re.search(r"(?i)\breminders?\b", texts[key]) and not re.search(r"(?i)memor", texts[key]), (key, texts[key])


MEMORY = re.compile(r"(?i)\bmemor")
MEMORY_DOCS = ("docs/memory/README.md", "docs/memory/learning.md", "docs/memory/sync.md", "docs/memory/tools.md",
               "docs/native-memory.md", "docs/notes.md")
# The specification is internal: the public source leaves it out, so its check stays where it exists.
SPEC = ROOT / "SPEC-native-agent.md"


def test_no_german_text_that_means_an_entry_of_the_memory_says_erinnerung():
    """The texts the dictionary says "Memory"/"memories" for said „Erinnerung(en)“ in German: the headings, buttons and
    messages of the Memory app, of its review and the names of the tools that read and write it (their `label` is a key too)."""
    texts = english()
    said = [key for key, value in texts.items() if re.search(r"(?i)erinner", key) and MEMORY.search(value)]
    assert not said, said
    assert texts["Gedächtnis-Einträge prüfen"] == "Review memories" and texts["Gedächtnis-Eintrag speichern"] == "Save memory"
    # The plural of the bare word is the reminders (the delivery settings), not the memories.
    assert texts["Erinnerungen"] == "Reminders" and texts["Gedächtnis-Einträge"] == "Memories"


def test_what_the_model_and_the_downloads_say_follows_the_same_word():
    """The sentences of `limits` are what the model tells the person about Lumen: the way to the memories is the one the
    button has. The export of an entry of the memory is named after it."""
    about = json.loads((ROOT / "server/lumen_about.json").read_text(encoding="utf-8"))
    assert [text for text in about["limits"] if "Gedächtnis" in text and "Erinnerung" in text] == []
    assert "„Gedächtnis-Einträge prüfen“" in " ".join(about["limits"])
    assert '"Erinnerung-"' not in (ROOT / "rust/src/documents.rs").read_text(encoding="utf-8")


def test_the_pages_about_the_memory_do_not_call_its_entries_erinnerungen():
    for name in MEMORY_DOCS:
        assert not re.search(r"Erinnerung|(?i:\breminders?\b)", (ROOT / name).read_text(encoding="utf-8")), name
    # The messages of the program that handle an entry of the memory (the memory itself and the proposals to it).
    for path in sorted((ROOT / "rust/src").glob("memory_*.rs")) + sorted((ROOT / "rust/src").glob("proposal_*.rs")):
        assert "Erinnerung" not in path.read_text(encoding="utf-8"), path.name
    for path in [ROOT / "README.md", ROOT / "CAPABILITIES.md", *sorted((ROOT / "docs").rglob("*.md"))]:
        said = re.findall(r"(?i)(?:bestätigte[nr]?|gespeicherte[nr]?) Erinnerung\w*|(?:confirmed|saved|stored) reminders?", path.read_text(encoding="utf-8"))
        assert not said, (path.name, said)


@pytest.mark.skipif(not SPEC.exists(), reason="SPEC-native-agent.md is an internal specification, not part of the public source")
def test_the_specification_does_not_call_the_entries_of_the_memory_erinnerungen():
    assert "Erinnerung" not in SPEC.read_text(encoding="utf-8")


def test_only_the_pages_of_a_reminder_say_the_bare_word():
    found = {}
    for path in sorted((ROOT / "web/src").glob("*.tsx")):
        lines = [number for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if BARE.search(line)]
        if lines:
            found[path.name] = lines
    assert set(found) == REMINDER_PAGES, f"a place that means an entry of the memory says „Gedächtnis“, not „Erinnerung“: {found}"


def test_the_chip_under_a_message_and_the_card_say_the_same_word_for_a_reminder():
    links = (ROOT / "web/src/chat-links.tsx").read_text(encoding="utf-8")
    assert 'card.kind === "reminder" ? tr("Erinnerung")' in links
    # The card of a memory says Gedächtnis once (its app), not twice, and „Erinnerung“ is not its word.
    assert re.search(r'case "memory": return "";', links)
    assert '[tr(appOf(card.kind!).name), about(card)].filter(Boolean).join(" · ")' in links
    notifications = (ROOT / "web/src/notifications.tsx").read_text(encoding="utf-8")
    assert "reminder:{label:'Erinnerung'" in notifications
    # The browser tests read both on the page: web/tests/chat-made-cards.browser.js (chip and card, German and English).
    cards = (ROOT / "web/tests/chat-made-cards.browser.js").read_text(encoding="utf-8")
    assert "'Erinnerung: Angebot prüfen" in cards and "'Reminder: Angebot prüfen" in cards
