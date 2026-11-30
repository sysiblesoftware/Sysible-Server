"""The installer must upgrade the machine, not record a wish to upgrade it later.

Asked for as "There should be a way for the user to install and update all the
tools during installation and not have to do an apt update apt upgrade later.
Windows and ubuntu do this", then reported as "I was not prompted", then again:
"The update during install is available in raspbian, ubuntu, and other distros.
It should be available here."

What existed was a question that recorded a preference and a first-boot service
that acted on it. The reason given, in sysible-ask-tools' own comment, was that
d-i has no apt source but the ISO pool so there is nothing to upgrade from.

That was false for this ISO, and it is why the feature took the shape it did.
preseed.cfg configures a real mirror FOR THE INSTALL -- apt-setup/use_mirror,
mirror/http/hostname deb.debian.org, apt-setup/services-select security, updates
-- so d-i can upgrade during the install exactly like the distros named. The
knob for it, pkgsel/upgrade, was set nowhere in the entire preseed.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASKER = ROOT / "live-build/config/includes.binary/sysible-ask-tools"
PRESEED = ROOT / "live-build/config/includes.binary/preseed.cfg"


def _asker():
    return ASKER.read_text()


def test_the_installer_really_has_a_mirror_to_upgrade_from():
    """The premise the old design rested on. If this ever stops being true the
    rest of this file is wrong, so it is asserted rather than assumed."""
    t = PRESEED.read_text()
    assert re.search(r"apt-setup/use_mirror\s+boolean\s+true", t), \
        "no network mirror during the install — pkgsel/upgrade would have nothing to do"
    assert "mirror/http/hostname" in t


def test_yes_upgrades_during_the_install():
    t = _asker()
    assert "pkgsel/upgrade full-upgrade" in t, \
        "the answer is recorded but nothing tells d-i to upgrade"


def test_no_is_said_out_loud_rather_than_left_to_a_default():
    """d-i applies its own default for an unset pkgsel/upgrade. An operator who
    declined should get what they asked for, not whatever that default is."""
    assert "pkgsel/upgrade none" in _asker()


def test_it_is_set_in_the_branch_that_was_actually_answered():
    """The whole point of the notasked marker is that a skipped question is not
    consent. Setting pkgsel/upgrade from the not-shown branch would upgrade every
    package on a machine whose operator was never asked."""
    t = _asker()
    body = t[t.index('if [ "$_updates_shown" = yes ] && [ "${RET:-}" = true ]; then'):]
    not_shown = body[body.index("else"):]
    assert "pkgsel/upgrade" not in not_shown, \
        "a question that was never displayed sets d-i's upgrade behaviour"


def test_the_false_claim_is_not_left_standing():
    """It is the reason the feature was built the wrong way round, so leaving it
    as fact would have the next person rebuild it the same way.

    Quoting it in order to REJECT it is the right thing to do and must not fail
    this test -- so the check is that the claim is corrected where it appears,
    not that the words are absent. A bare "not in" assertion failed on the very
    comment that disproves it."""
    t = _asker()
    i = t.find("there is nothing to upgrade from")
    if i == -1:
        return
    near = t[max(0, i - 400):i + 400]
    assert "false" in near, \
        "the comment still states, as fact, that the install cannot upgrade"


def test_the_first_boot_handshake_still_happens():
    """refresh-system gates its ENTIRE run on updates.wanted, including the
    vendor-binary refresh. Removing that file to avoid a redundant apt run would
    silently stop the vendor tools being refreshed."""
    assert "/tmp/sysible-updates.wanted" in _asker(), \
        "nothing requests the first-boot refresh any more, so the vendor tools never update"
