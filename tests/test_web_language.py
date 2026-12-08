"""German is the source text of the web pages; the English texts are fetched only by those who read English."""
import re
from pathlib import Path


def test_english_texts_are_fetched_when_needed_and_before_the_first_draw():
    sources = {path.name: path.read_text() for path in (Path(__file__).resolve().parents[1] / "web/src").glob("*.ts*")}
    # A static import would put every English text back into the start of every page.
    assert [name for name, text in sources.items() if re.search(r"""^\s*import\b[^\n(]*["']\./en\.json["']""", text, re.M)] == []
    # A page that draws without waiting shows German first. recovery.tsx has German texts only.
    drawing = [name for name, text in sources.items() if "createRoot(" in text and name != "recovery.tsx"]
    assert drawing and [name for name in drawing if "textsReady.then(" not in sources[name]] == []
