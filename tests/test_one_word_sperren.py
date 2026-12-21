"""Taking an address back has one word in English. German says "sperren" (the opposite of "erlauben") for an address of a
provider, a destination of a service and a mail server, and the questions said "Block", but the buttons next to them said
"Lock", because the bare button text „Sperren“ is also the lock of the vault, of a system and of an account, where "Lock" is
right. Now the buttons of the three addresses have texts of their own („Adresse sperren“, „Ziel sperren“, „Mailserver sperren“),
and all of it says "Block"."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def english():
    return json.loads((ROOT / "web/src/en.json").read_text(encoding="utf-8"))


def test_an_address_is_blocked_and_never_locked():
    texts = english()
    assert (texts["Adresse sperren"], texts["Ziel sperren"], texts["Mailserver sperren"]) == ("Block address", "Block destination", "Block mail server")
    assert texts["Diese Anbieteradresse sperren? Zugehörige Modellanfragen werden beendet."].startswith("Block this provider address?")
    assert texts["Dieses Ziel für weitere Aufrufe sperren?"].startswith("Block ")
    assert texts["Diesen Mailserver für alle Konten sperren?"].startswith("Block ")
    assert texts["Der Anbieter-Server wurde von der Administration gesperrt."] == "The administrator has blocked the provider server."
    # What is about an address, a destination or a mail server never says lock.
    said = [(key, value) for key, value in texts.items()
            if re.search(r"(?i)\block(ed|s|ing)?\b", value) and re.search(r"(?i)provider|mail server|destination|address", value)]
    assert not said, said
    # The lock of the vault, of a system and of an account stays "Lock".
    assert texts["Sperren"] == "Lock" and texts["Entsperren"] == "Unlock" and texts["Person sperren"] == "Lock account"


def test_the_buttons_of_the_three_addresses_say_so():
    for page, word in (("provider-setup.tsx", "Adresse sperren"), ("services.tsx", "Ziel sperren"), ("inbox-accounts.tsx", "Mailserver sperren")):
        source = (ROOT / "web/src" / page).read_text(encoding="utf-8")
        assert f'tr("{word}")' in source and '"Sperren"' not in source, page
    # The pages of a lock keep the bare word.
    for page in ("vault.tsx", "infrastructure.tsx", "people.tsx"):
        assert '"Sperren"' in (ROOT / "web/src" / page).read_text(encoding="utf-8"), page
