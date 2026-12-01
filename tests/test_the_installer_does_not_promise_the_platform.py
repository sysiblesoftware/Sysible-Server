"""The installer installs the OS; `install-sysible` installs the platform.

Server's installer asked which Sysible apps to set up (debconf question
sysible/apps), recorded the answer at /etc/sysible/apps.wanted, and
sysible-apps-firstboot.service ran install-selected-apps on the first networked
boot.

Unlike Workstation's equivalent, Server's unit was not broken: it was bounded at
1800s and did not gate the login prompt. It is removed for a different reason --
the question itself does not make sense:

    "It makes no sense to ask the user if they want slop installed then have to
    run a command to install it anyway. It's not a true install. If it was
    installed I should have been able to run sysiblectl start all and everything
    starts."

So both editions now answer the same way, with one mechanism the operator drives
and can watch. These tests stop the question growing back.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BINARY = ROOT / "live-build/config/includes.binary"
TEMPLATES = BINARY / "sysible-tools.templates"
ASK = BINARY / "sysible-ask-tools"
CHROOT = ROOT / "live-build/config/includes.chroot"


def test_the_templates_file_has_no_apps_question():
    stanzas = re.findall(r"^Template: (\S+)$", TEMPLATES.read_text(encoding="utf-8"), re.M)
    assert "sysible/apps" not in stanzas, (
        "the installer asks which Sysible apps to set up again. Answering it does "
        "not install anything -- the platform is installed by `sudo install-sysible`."
    )
    assert stanzas, "the templates file declares no questions at all"


def test_the_installer_script_does_not_ask_it():
    body = ASK.read_text(encoding="utf-8")
    code = "\n".join(l for l in body.splitlines() if not l.lstrip().startswith("#"))
    assert "sysible/apps" not in code, "sysible-ask-tools asks the apps question again"
    assert "apps.wanted" not in code, "sysible-ask-tools writes an apps request file again"


def test_the_first_boot_machinery_is_gone():
    for rel in ("usr/lib/sysible/install-selected-apps",
                "usr/lib/systemd/system/sysible-apps-firstboot.service"):
        assert not (CHROOT / rel).exists(), (
            f"{rel} is back. A boot-time platform install is what this moved away "
            "from -- it cannot show progress and the operator cannot drive it."
        )


def test_nothing_still_enables_the_removed_unit():
    """A systemctl enable of a unit that is not shipped fails silently, so the
    hook would look correct while doing nothing."""
    hooks = list((ROOT / "live-build/config/hooks/normal").glob("*.hook.chroot"))
    assert hooks, "no chroot hooks found"
    for h in hooks:
        body = h.read_text(encoding="utf-8")
        code = "\n".join(l for l in body.splitlines() if not l.lstrip().startswith("#"))
        assert "sysible-apps-firstboot" not in code, \
            f"{h.name} still references sysible-apps-firstboot"
        assert "install-selected-apps" not in code, \
            f"{h.name} still references install-selected-apps"


def test_the_installer_still_asks_what_it_can_deliver():
    """Removing the apps question must not take the other two with it: the
    optional tools and the during-install system update are both things this
    installer can actually finish."""
    stanzas = re.findall(r"^Template: (\S+)$", TEMPLATES.read_text(encoding="utf-8"), re.M)
    for q in ("sysible/tools", "sysible/updates"):
        assert q in stanzas, f"{q} is gone; only the apps question was meant to go"


def test_the_login_hint_does_not_report_a_selection_nobody_made():
    """sysible-hint told the operator their chosen apps were still setting up.
    With nothing writing apps.wanted, that branch could only ever mislead."""
    hint = (CHROOT / "usr/local/bin/sysible-hint").read_text(encoding="utf-8")
    code = "\n".join(l for l in hint.splitlines() if not l.lstrip().startswith("#"))
    assert "apps.wanted" not in code and "apps-failed" not in code, \
        "sysible-hint still reads the installer's apps selection"
    assert "install-sysible" in code, \
        "sysible-hint no longer tells the operator how to install the platform"
