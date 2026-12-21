"""The minutes of a meeting: the page makes an ordinary routine on `meeting.ended` whose text only names the skill
`lumen-chat`; how the minutes are written stands in that skill, not in the page. The text the page carried before
(parts and times in the sentence, the reply to the note) must not come back to the page."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = (ROOT / "server/skills/lumen-chat/SKILL.md").read_text(encoding="utf-8")


def test_the_routine_the_page_makes_names_the_skill_and_carries_no_format():
    prompt = re.search(r'prompt: tr\("([^"]+)"\)', (ROOT / "web/src/meeting.tsx").read_text(encoding="utf-8"))[1]
    assert "lumen-chat" in prompt and len(prompt) < 100, prompt
    assert not [word for word in ("Entschieden", "Offen", "Aufgaben", "mm:ss", "Besprechungsnotiz") if word in prompt], prompt
    english = json.loads((ROOT / "web/src/en.json").read_text(encoding="utf-8"))
    assert "lumen-chat" in english[prompt] and "mm:ss" not in english[prompt], english[prompt]


def test_the_skill_carries_what_the_sentence_of_the_page_said_and_is_a_shared_skill():
    head = SKILL.split("---")[1]
    assert re.search(r"^name: lumen-chat$", head, re.M) and re.search(r"^description: .+", head, re.M)
    # The parts, the times and the answer to the note, in both languages of the headings.
    for part in ("Entschieden", "Offen", "Aufgaben je Name", "[mm:ss]", "Decided", "Open", "Tasks per name",
                 "answers_number", "lumen_chat_read", "lumen_chat_write", "spoken: true", 'event: "meeting"', "`before`"):
        assert part in SKILL, part
    assert "lumen-chat" in json.loads((ROOT / "server/native_skills.json").read_text())["normal"]


def test_a_time_of_the_minutes_is_the_at_of_the_spoken_line():
    """Lumen takes `[mm:ss]` from the field `at` of the line (`rust/src/chat_tool.rs`); it works nothing out from `time`."""
    assert "`at` (`mm:ss` from the" in SKILL and "the `at` of that line (`[04:12]`)" in SKILL and "[75:30]" in SKILL
    assert "worked out" not in SKILL and "from their `time`" not in SKILL
