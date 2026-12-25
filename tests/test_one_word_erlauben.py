"""The person's yes to one single action is called "erlauben" ("Einmal erlauben", "wartet auf deine Erlaubnis"). "Freigabe" and
"freigeben" stay for what lasts: folders on the computer, shared files, rights for others, a Dauerfreigabe, an approved task.
The level of an area or a system that waits for it is called „mit Erlaubnis ändern“ (short „mit Erlaubnis“, English "change with
permission"), nowhere „mit Ja ändern“. These are the places of the server's visible texts (web, server messages, rule text for the model, the docs that quote them)
that called the single yes something else; the old wording must not come back exactly there. Only the files whose whole
subject is the single yes (the infrastructure app, the acts, their orders, skills and docs: NO_JA, NO_YES) may not use the
word „Ja“ or „yes“ at all; everywhere else the check names the exact old phrases. It is no ban of the words."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

OLD = {
    "web/src/calendar-invitations.tsx": ["Übernahme erst nach deiner Bestätigung", "mit Senden freigeben"],
    "web/src/calendar-proposal.tsx": ["Freigabe erforderlich"],
    "web/src/services.tsx": ["Freigabe erforderlich", "Änderungen warten auf deine Freigabe", "Änderungen benötigen deine Bestätigung",
                             "Schreibaktionen benötigen weiterhin eine einzelne Bestätigung"],
    "web/src/code-block-editor.tsx": ["Wartet auf Bestätigung", "Durchlauf freigeben", "Bestätigen & fortsetzen", "Freigeben & starten"],
    "web/src/code-chat.tsx": ["Wartet auf deine Freigabe"],
    "web/src/code-diff-view.tsx": ["bevor du Änderungen bestätigst"],
    "web/src/code-library.tsx": ["Wartet auf Bestätigung"],
    "web/src/code-sentence-plan.ts": ["Auf Bestätigung warten"],
    "server/code_capabilities.json": ["Auf Bestätigung warten"],
    "rust/src/code_block_runs.rs": ["Auf Bestätigung warten"],
    "web/src/desktop-send.tsx": ["Bestätige das Öffnen"],
    "web/src/device-diagnostics.tsx": ["ohne erneute Bestätigung am Desktop"],
    "web/src/devices.tsx": ["Am Server bestätigen", "Systemabfragen ohne Bestätigung am Gerät", "Freigegebene Änderungen bestätigst du"],
    "web/src/infrastructure.tsx": ["Dein Ja gibt"],
    "web/src/native-apps.tsx": ["Der App-Start wird am Desktop bestätigt", "Bestätige den App-Start", "Bestätige die Statusvorschau"],
    "web/src/project-tasks.tsx": ["Schritt freigeben", "Schritt prüfen und freigeben"],
    "web/src/routine-wakes.tsx": ["jedem zustimmen musstest"],
    "rust/src/code_flow.rs": ["braucht deine Bestätigung", "Ausdrücklich bestätigt"],
    "rust/src/code_tools.rs": ["Bestätigungen werden im angezeigten Durchlauf erteilt"],
    "rust/src/code_v3.rs": ["Keine Bestätigung angefordert", "\"Bestätigt\""],
    "rust/src/notifications.rs": ["konkrete Anfrage bestätigen oder ablehnen"],
    "rust/src/service_calls.rs": ["Browserbestätigung"],
    "rust/src/task_approvals.rs": ["Eine Bestätigung gilt nur mit dem Schlüssel"],
    "rust/src/taskexec.rs": ["ausdrückliche Bestätigung erlaubt die Ausführung", "wartet auf deine Freigabe", "ohne dein Ja wird nichts gesendet",
                             "ohne dein Ja startet dort nichts", "wartet auf dein Ja"],
    "rust/src/infrastructure_changes.rs": ["Zugestimmt:", "Only the user can say yes"],
    "docs/infrastructure.md": ["Zugestimmt:", "Agreed to:", "browser confirmation"],
    "docs/service-access.md": ["browser confirmation"],
    "docs/acts.md": ["A confirmation is valid only with the key"],
    "docs/agent-continuity.md": ["wartet auf deine Freigabe"],
    "server/skills/lumen-memory/SKILL.md": ["the user approves"],
    "server/skills/lumen-inbox/SKILL.md": ["exact Inbox approval", "approve your own proposal"],
    "server/skills/lumen-overview/SKILL.md": ["approved only in the Infrastruktur app"],
    "server/skills/lumen-project-tasks/SKILL.md": ["Code approvals", "repeated confirmation"],
    # The unlock of a vault view on the iPhone, the use of a login for one flow: the person allows it.
    "web/src/vault-remote.tsx": ["Auf dem iPhone bestätigen", "Mit Face ID freigeben", "Die Freigabe gilt nur für diese Tresoransicht",
                                 "Die Freigabe ist abgelaufen", "Die Freigabe ist nicht mehr gültig", "Freigabeanfragen konnten",
                                 "Lumen Vault Freigabe", "diese Anfrage freigeben"],
    "web/src/vault-request-prompt.tsx": ["bis zu deiner konkreten Freigabe"],
    "web/src/mobile-vault.tsx": ["bis zu deiner konkreten Freigabe"],
    "web/src/vault-assistant.tsx": ["Ein Ablauf · eine Freigabe", "bestätigst du danach separat", "Du prüfst und bestätigst",
                                    "Für die Bestätigung den Tresor", "das HTTP-Risiko ausdrücklich bestätigen"],
    "web/src/vault-entry.tsx": ["einzeln zu bestätigen"],
    "rust/src/push_background.rs": ["wartet auf Freigabe"],
    "rust/src/vault_use.rs": ["Wartezeiten in der aktuellen Vorschau bestätigen"],
    "rust/src/infrastructure.rs": ["was du gefunden hast und was auf meine Freigabe wartet", "du nicht fertig wurdest und was auf meine Freigabe wartet"],
    "rust/src/infrastructure_wishes.rs": ["It is never a yes"],
    "server/skills/lumen-acts/SKILL.md": ["person's yes", "without a yes", "for the yes", "her yes", "wait for the yes"],
    "server/skills/lumen-infrastructure/SKILL.md": ["says yes", "can say yes", "that one yes", "the user's yes", "without the user's yes", "to give a yes"],
    "server/skills/lumen-overview/SKILL.md": ["person's yes", "a step with yes", "wait for their yes"],
    "server/skills/lumen-chat/SKILL.md": ["person's yes", "without a yes", "wait for her yes", "wait for their yes"],
    # Where the single yes is named in one or two places only: the exact old phrases.
    "web/src/chat.tsx": ["Lumen sendet erst nach deinem Ja"],
    "web/src/chat-lumen.tsx": ["Wartet auf dein Ja"],
    "web/src/chat-made.tsx": ["Wartet auf dein Ja"],
    "web/src/task-steps.tsx": ["Wartet auf dein Ja"],
    "web/src/note-discuss.tsx": ["Lumen ändert nichts ohne dein Ja"],
    "web/src/device-pairing.tsx": ["Dein Ja zu einem Vorschlag", "geben dieses Ja nicht für dich ab"],
    "web/src/tool-approval.tsx": ["Mit deinem Ja steht genau dieser Text", "Dein Ja gilt für alle weiteren Befehle"],
    "rust/src/mcp_tasks.rs": ["braucht das Ja der Person"],
    "rust/src/wake.rs": ["auf ein Ja wartet"],
    "rust/outpost/src/lib.rs": ["zu dem jemand Ja gesagt hat"],
    "rust/outpost/README.md": ["only with a yes to exactly this plan", "someone said yes to"],
    "CAPABILITIES.md": ["confirmed changes to appointments", "respective approval", "necessary confirmations", "action confirmation"],
    "docs/engine-isolation.md": ["competing confirmation", "concurrent confirmation"],
    "deploy/code-execution.md": ["after their yes", "The yes applies to all further commands"],
    "deploy/code-execution.de.md": ["nach ihrem Ja ruft das Modell", "Das Ja gilt für alle weiteren Befehle"],
    "server/skills/lumen-project-tasks/SKILL.md": ["The person's yes to a Code step"],
    "rust/src/service_tool.rs": ["and only a yes sends it"],
}

# The files that speak of the person's yes to one action. „Ja“ stays only as what is said in these exceptions: the quoted
# decision „Ja, so bauen“. The yes to a plan, a step, a message is „erlauben“.
NO_JA = [
    "web/src/infrastructure.tsx", "web/src/acts.tsx",
    "rust/src/acts.rs", "rust/src/infrastructure.rs", "rust/src/infrastructure_changes.rs", "rust/src/infrastructure_guides.rs",
    "rust/src/infrastructure_incidents.rs", "rust/src/infrastructure_metrics.rs", "rust/src/infrastructure_settings.rs",
    "rust/src/infrastructure_shares.rs", "rust/src/infrastructure_standing.rs", "rust/src/infrastructure_wishes.rs",
    "rust/src/tool_approval.rs",
    "server/infrastructure_orders.json", "server/lumen_about.json",
    "server/skills/lumen-acts/SKILL.md", "server/skills/lumen-infrastructure/SKILL.md",
    "docs/infrastructure.md", "docs/acts.md", "docs/code-automation.md", "docs/apps.md", "docs/service-access.md",
]
# The sentence a notification body stored before the change still ends in: the program strips it from those bodies, so it has
# to know both wordings.
LEVEL = re.compile(r"Ja, so bauen|\(\?:deinem Ja\|deiner Erlaubnis\)")
# English text the model reads: the person allows, she does not "say yes". The one `yes` left in the tool descriptions is the
# stored kind of an entry of an incident's Zeitleiste (a value of `infrastructure_incident_events.kind`, not a word of the text).
NO_YES = ["server/skills/lumen-acts/SKILL.md", "server/skills/lumen-infrastructure/SKILL.md",
          "server/skills/lumen-overview/SKILL.md", "server/skills/lumen-project-tasks/SKILL.md", "server/skills/lumen-chat/SKILL.md",
          "server/tool_contract.json"]
STORED_KIND = "limits, changes, yes, check, notice"

# The name of the level, in every text the person or the model reads (whitespace ignored: the name wraps in the docs). Left
# out: the migrations that quote it as the comment of the day they were written (they stay as they are), the dated release
# news (what was announced then), and the old German texts in `web/src/en.json`, which keep their English for what the server
# stored before (their English says the new name).
OLD_LEVEL = re.compile(r"\b[Mm]it Ja\b(?!/Nein)|changes? with (?:a )?[\"“]?[Yy]es")
LEVEL_ROOTS = ["web/src", "web/tests", "web/scripts", "rust/src", "rust/outpost", "rust/shared", "server", "docs", "deploy", "tests",
               "scripts", "lumen", "desktop"]
LEVEL_SUFFIXES = {".rs", ".ts", ".tsx", ".js", ".cjs", ".mjs", ".json", ".md", ".py", ".sh", ".yaml", ".yml", ".toml", ".txt"}
LEVEL_LEFT_OUT = {"web/src/en.json", "server/lumen_about.json", "tests/test_one_word_erlauben.py"}


def test_the_yes_to_one_single_action_is_called_erlauben_where_it_was_called_something_else():
    back = [f"{name}: {text}" for name, texts in OLD.items() for text in texts
            if text in re.sub(r"\s+", " ", (ROOT / name).read_text(encoding="utf-8"))]
    assert not back, "The yes to one action is „erlauben“, not:\n" + "\n".join(back)


def test_the_yes_to_one_single_action_is_not_called_ja_in_the_files_that_speak_of_it():
    left = []
    for name in NO_JA:
        text = re.sub(r"\s+", " ", (ROOT / name).read_text(encoding="utf-8"))
        text = LEVEL.sub("", text)
        left += [f"{name}: …{text[max(0, hit.start() - 50):hit.end() + 40]}…" for hit in re.finditer(r"\bJa\b", text)]
    assert not left, "The yes to one action is „erlauben“ (Erlaubnis), not „Ja“:\n" + "\n".join(left[:60])
    # The English documents among these files: no "yes" either. Code (`StrictHostKeyChecking=yes`) and "yes or no" are no permission.
    for name in NO_JA:
        if name.startswith("docs/"):
            text = re.sub(r"```.*?```|`[^`]*`|\b[Yy]es or no\b", " ", (ROOT / name).read_text(encoding="utf-8"), flags=re.S)
            assert not re.search(r"\b[Yy]es\b", text), f"{name}: a person allows, she does not say yes"


def test_the_skills_the_model_reads_say_permission_not_yes():
    left = []
    for name in NO_YES:
        text = re.sub(r"\s+", " ", (ROOT / name).read_text(encoding="utf-8")).replace(STORED_KIND, "")
        left += [f"{name}: …{text[max(0, hit.start() - 50):hit.end() + 40]}…" for hit in re.finditer(r"\b[Yy]es\b", text)]
    assert not left, "The person allows a step or a plan, she does not say yes:\n" + "\n".join(left[:40])


def test_the_level_is_called_mit_erlaubnis_aendern_and_never_mit_ja_aendern():
    files = [path for folder in LEVEL_ROOTS if (ROOT / folder).is_dir() for path in (ROOT / folder).rglob("*")
             if path.suffix in LEVEL_SUFFIXES and path.is_file() and "migrations" not in path.parts
             and "node_modules" not in path.parts and "target" not in path.parts]
    files += [path for path in ROOT.glob("*.md")]
    left = []
    for path in sorted(files):
        name = str(path.relative_to(ROOT))
        if name in LEVEL_LEFT_OUT:
            continue
        text = re.sub(r"\s+", " ", path.read_text(encoding="utf-8", errors="replace"))
        left += [f"{name}: …{text[max(0, hit.start() - 40):hit.end() + 30]}…" for hit in OLD_LEVEL.finditer(text)]
    english = json.loads((ROOT / "web/src/en.json").read_text(encoding="utf-8"))
    left += [f"web/src/en.json: …{value[:80]}…" for value in english.values() if re.search(r"[Cc]hanges? with (?:a )?[\"“]?[Yy]es|^with yes$", value)]
    assert not left, "The level is „mit Erlaubnis ändern“ (English: change with permission), not:\n" + "\n".join(left[:60])
    assert STORED_KIND in (ROOT / "server/tool_contract.json").read_text(encoding="utf-8"), "the stored kind `yes` of the Zeitleiste is a value, it stays"
