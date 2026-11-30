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


# --------------------------------------------------------------------------
# The question has to describe what now happens, not what used to.
#
# pkgsel/upgrade moved the apt work INTO the install, and the question's own
# wording was left behind: "Download and install updates on first boot?", and a
# body promising the login prompt would wait up to twenty minutes for it. So the
# feature was present and the text said it was not, to the one person reading it
# at the moment they had to decide. That is its own kind of missing feature, and
# it is roughly how "I was not prompted to install updates during the install"
# could be true of a machine whose log shows the question answered.
TEMPLATES = ROOT / "live-build/config/includes.binary/sysible-tools.templates"


def _updates_stanza():
    t = TEMPLATES.read_text()
    s = t[t.index("Template: sysible/updates"):]
    nxt = s.find("\nTemplate: ", 1)
    return s if nxt == -1 else s[:nxt]


def test_the_question_says_it_upgrades_during_the_install():
    q = _updates_stanza().lower()
    assert "during the install" in q, \
        "the question still offers something other than what pkgsel/upgrade does"


def test_the_question_does_not_promise_a_first_boot_apt_upgrade():
    """The apt upgrade is finished before the machine boots. Saying the login
    prompt waits for it describes a version of this that no longer exists."""
    q = _updates_stanza().lower()
    assert "on first boot?" not in q, "the title still says first boot"
    assert "twenty minutes" not in q, \
        "the login-wait promise belongs to the first-boot design that was replaced"


def test_the_question_still_accounts_for_what_is_not_an_apt_package():
    """The vendor CLIs and Sysible's own packages genuinely cannot be installed
    by d-i, so the text must not claim the install covers everything."""
    q = _updates_stanza()
    assert "repo.sysible.com" in q
    for tool in ("Terraform", "Vault"):
        assert tool in q, "the single-binary tools are not mentioned: %s" % tool


def test_the_question_names_the_distros_this_was_asked_for():
    """Asked for as "available in raspbian, ubuntu, and other distros"."""
    q = _updates_stanza().lower()
    assert "ubuntu" in q and "raspbian" in q
