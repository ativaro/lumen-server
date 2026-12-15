"""The English web interface shows no German text of the program: every text the page, the server or a description file
can show has an English one (web/scripts/check-english.mjs)."""
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def check(root):
    node = shutil.which("node")
    assert node and (ROOT / "web/node_modules/rolldown").is_dir(), "needs node and the web packages: npm ci --prefix web --ignore-scripts"
    return subprocess.run([node, str(ROOT / "web/scripts/check-english.mjs"), str(root)], capture_output=True, text=True, timeout=300)


def test_every_text_of_the_program_has_an_english_one():
    run = check(ROOT)
    assert run.returncode == 0, run.stdout[-8000:] + run.stderr[-2000:]


def test_the_check_turns_red_for_a_new_text_without_english(tmp_path):
    for folder in ("web/src", "web/scripts", "rust/src", "rust/shared", "rust/outpost/src", "rust/isolate/src",
                   "rust/photo-ai/src", "rust/code-agent/src", "updater/src", "server"):
        (tmp_path / folder).mkdir(parents=True, exist_ok=True)
    for name in ("web/src/en.json", "web/src/code-library-help.json", "web/src/code-creation-ideas.json",
                 "web/scripts/english-exempt.json", "server/lumen_about.json", "server/code_capabilities.json",
                 "server/inbox_templates.json", "server/audio_orders.json", "server/infrastructure_orders.json"):
        shutil.copy(ROOT / name, tmp_path / name)
    assert check(tmp_path).returncode == 0
    (tmp_path / "web/src/new.tsx").write_text(
        'import { tr } from "./i18n";\n'
        'export const A = () => <p title="Nagelneu">{tr("Diesen Satz kennt noch niemand.")}</p>;\n'
        'export const labels = { done: "Völlig unbekannt" };\n'
        'export const when = (d: Date) => d.toLocaleString();\n')
    (tmp_path / "rust/src/new.rs").write_text(
        'fn f() -> String { format!("Die Datei „{}“ ist spurlos verschwunden.", 1) }\n'
        '#[cfg(test)]\nmod tests { const IGNORED: &str = "Nur für den Test gedacht."; }\n')
    run = check(tmp_path)
    assert run.returncode == 1, run.stdout + run.stderr
    for found in ("shown without tr()", "Nagelneu", "Diesen Satz kennt noch niemand.", "Völlig unbekannt", "pass locale()",
                  "Die Datei „{0}“ ist spurlos verschwunden."):
        assert found in run.stdout, found + "\n" + run.stdout
    assert "Nur für den Test gedacht." not in run.stdout


def test_settings_groups_have_consistent_english_names():
    import json

    settings = json.loads((ROOT / "server/lumen_about.json").read_text())["settings"]
    english = json.loads((ROOT / "web/src/en.json").read_text())
    assert [(group["title"], english[group["title"]]) for group in settings["groups"]] == [
        ("Ich", "Me"), ("Lumen", "Lumen"), ("Verbindungen und Geräte", "Connections and devices"),
        ("Daten und Sicherung", "Data and backup"), ("Verwaltung", "Administration"),
    ]
    assert "scopes" not in settings


def test_invitation_page_has_its_own_english_title():
    import json

    english = json.loads((ROOT / "web/src/en.json").read_text())
    assert english["Einladungen und System"] == "Invitations and system"


def test_settings_links_and_titles_are_translated():
    import json

    settings = json.loads((ROOT / "server/lumen_about.json").read_text())["settings"]
    english = json.loads((ROOT / "web/src/en.json").read_text())
    titles = {item["id"]: english.get(item["title"]) for item in settings["sections"]}
    assert titles["general"] == "Account and appearance"
    assert titles["notifications"] == "Notifications and quiet hours"
    assert titles["updates"] == "Server updates"
    assert [english[link["title"]] for link in settings["links"]] == [
        "Mail and calendar", "Inbox settings", "Device backups",
    ]
