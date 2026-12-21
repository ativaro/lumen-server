"""The start page app and its entries have one word each, in each language: German "Lesezeichen" for the app and for one entry
("1 Lesezeichen", "{0} Lesezeichen"), English "Bookmarks" for the app and "bookmark" / "bookmarks" for the entries. The entries
were called "Kachel" / "tile" and the app "Bookmarks" in German texts, while Lumen said "Lesezeichen" in the chat.
These are the places of the visible texts (web, server messages, the app list, the docs that quote them, the two descriptions the
model reads) that used the old words; the old wording must not come back exactly there. It is no ban of the words: the grid
view of Drive, the tiling patterns of PDF, the photo grids, the brand and the bookmark icons of the PDF reader keep theirs."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

OLD = {
    "web/src/bookmarks.tsx": ["Kachel hinzufügen", "Kachel ändern", "Kacheln suchen", "1 Kachel", "{0} Kacheln", "Noch keine Kacheln",
                              "Keine Kachel passt", "Warum antwortet die Kachel", "Zur Kachel", "in Bookmarks", 'title="Bookmarks"',
                              "legt die Kacheln an", "eine Kachel an"],
    "web/src/chat-make.tsx": ["deine Kachel in Bookmarks", 'tr("Kachel")', 'app = "Bookmarks"'],
    "web/src/chat-links.tsx": ['name: "Bookmarks"', "Bookmarks kann man heute"],
    "server/tool_contract.json": ["Bookmarks lesen", "Bookmarks speichern"],
    "web/src/acts.tsx": ['bookmark: "Kachel"', 'tiles: "Kacheln"'],
    "web/tests/acts.browser.js": ["Bookmarks speichern", "Kacheln:"],
    "web/tests/app-return.browser.js": ["label:'Bookmarks'", "marker:'Kachel'", "weg-Kachel", "|Kachel|"],
    "web/scripts/english-exempt.json": ['"Bookmarks"'],
    "rust/src/bookmarks.rs": ["Eine Kachel braucht", "Diese Kachel gibt es nicht", "Diese Kachel hat kein Logo", "auf Kacheln nur Sätze",
                              "start page of tiles", "a tile's address"],
    "rust/src/acts.rs": ["a tile, but a tile with an address"],
    "rust/src/tool.rs": ["a tile's address"],
    "server/lumen_about.json": ['"name": "Bookmarks"', "Hauptnavigation → Bookmarks", "Kacheln zu eigenen Diensten", "Bookmarks fragt die Adresse",
                                "einer Kachel", "die Kacheln liest", "keine Kacheln an", "auf eine Kachel", "an einer Kachel", "eine Kachel nur",
                                "den Satz einer Kachel"],
    # The two descriptions of the model's tools; every other line of the contract (names, the field `tiles`, schemas) stays.
    "server/tool_contract.json": ["her own start page of tiles", "each tile's id", "Save up to 50 tiles", "A tile without an id", "a tile without a logo",
                                  "the tile's own", "tiles on the person's"],
    "docs/apps.md": ["## Bookmarks", "Kacheln mit Adresse", "Bookmarks misst nichts selbst", "wenn Lumen die Kacheln liest", "einer Kachel",
                     "Kachel; nur die Person", "Kacheln gehören nur", "bleibt die Kachel", "vorhandene Kacheln"],
    "docs/assistant-tools.md": ["a tile without a logo", "up to 50 tiles", "names the Infrastructure system a tile", "(apps.md#bookmarks)"],
    "tests/test_bookmarks.py": ["the person's tiles"],
}

# The old German texts of the app and their English words: not a key of en.json any more, and no English value of one of the
# new keys says "tile".
OLD_KEYS = [
    "Bookmarks", "Bookmarks lesen", "Bookmarks speichern", "Bookmarks kann man heute nicht einzeln teilen.", "Hauptnavigation → Bookmarks",
    "Kachel", "Kacheln", "Kachel hinzufügen", "Kachel ändern", "Kacheln suchen", "Kacheln suchen (Taste /)", "1 Kachel", "{0} Kacheln",
    "Noch keine Kacheln", "Keine Kachel passt zu deiner Suche.", "Eine Kachel braucht eine Adresse mit http oder https, ohne Benutzername und Kennwort.",
    "Diese Kachel gibt es nicht.", "Diese Kachel hat kein Logo.", "Warum antwortet die Kachel „{0}“ in Bookmarks nicht?",
    "Zur Kachel „{0}“ in Bookmarks:", "Entsteht als deine Kachel in Bookmarks für {0}.",
    "Deine Startseite: Kacheln zu eigenen Diensten, mit Zustand und einem Satz von Lumen.",
]
NEW = {
    "Lesezeichen": "Bookmarks",  # the app, and the list in a held step (one key, one English word)
    "1 Lesezeichen": "1 bookmark",
    "{0} Lesezeichen": "{0} bookmarks",
    "Lesezeichen lesen": "Read bookmarks",
    "Lesezeichen speichern": "Save bookmarks",
    "Hauptnavigation → Lesezeichen": "Main navigation → Bookmarks",
    # The one entry on its own (the choice in Chat & Meet, the kind of a project link): the key of the app would say "Bookmarks".
    "Lesezeichen auf der Startseite": "Bookmark on the start page",
}


def test_the_start_page_app_and_its_entries_are_not_called_bookmarks_and_kacheln_where_they_were():
    back = [f"{name}: {text}" for name, texts in OLD.items() for text in texts
            if text in re.sub(r"\s+", " ", (ROOT / name).read_text(encoding="utf-8"))]
    assert not back, "The app is „Lesezeichen“ (English Bookmarks), its entry „Lesezeichen“ (English bookmark), not:\n" + "\n".join(back)


def test_the_english_texts_say_bookmark_and_bookmarks_never_tile_for_this_app():
    english = json.loads((ROOT / "web/src/en.json").read_text(encoding="utf-8"))
    assert not [key for key in OLD_KEYS if key in english], [key for key in OLD_KEYS if key in english]
    assert {key: english.get(key) for key in NEW} == NEW
    said = [f"{key} → {value}" for key, value in english.items() if "Lesezeichen" in key and re.search(r"\b[Tt]iles?\b", value)]
    assert not said, said
    # A text that names an entry has an English value that says bookmark(s), whatever its wording.
    assert all(re.search(r"(?i)bookmark", value) for key, value in english.items() if "Lesezeichen" in key), \
        [key for key, value in english.items() if "Lesezeichen" in key and not re.search(r"(?i)bookmark", value)]


def test_the_app_list_names_the_app_lesezeichen_and_the_new_entry_of_the_news_says_so():
    about = json.loads((ROOT / "server/lumen_about.json").read_text(encoding="utf-8"))
    app, = [app for app in about["apps"] if app["id"] == "bookmarks"]
    assert app["name"] == "Lesezeichen" and app["way"] == "Hauptnavigation → Lesezeichen" and "Lesezeichen" in app["text"]
    entry, = [entry for entry in about["news"] if entry["stage"] == "lesezeichen-20261218"]
    assert "Lesezeichen" in entry["text"] and "bookmark" in entry["text"] and "Bookmarks" in entry["text"]
    # The history of the earlier entries stays as it was announced then.
    assert any("tile" in other["text"] for other in about["news"] if other["stage"] != "lesezeichen-20261218")


def test_the_contract_changes_only_the_two_descriptions_of_the_start_page_tools():
    contract = json.loads((ROOT / "server/tool_contract.json").read_text(encoding="utf-8"))["tools"]
    for name in ("lumen_bookmarks_read", "lumen_bookmarks_save"):
        assert not re.search(r"\btiles?\b", contract[name]["description"]), name
        assert "bookmark" in contract[name]["description"], name
    # The field of the call and of the answer keeps its name.
    assert "tiles" in contract["lumen_bookmarks_save"]["inputSchema"]["properties"]
