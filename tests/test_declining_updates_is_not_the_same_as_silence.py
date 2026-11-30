"""Answering "no" to the updates question must not look like never being asked.

"I was not prompted to install updates during the install."

/var/log/sysible-ask-tools.log from that machine says otherwise, and it is worth
quoting because it is what redirected this whole diagnosis:

    templates: loaded /sysible-tools.templates
    tools: answer=[terraform, vault, consul, nomad, packer, boundary, aws-cli]
    apps: answer=[slop]
    updates: answer=[false]
    updates: recorded nothing (shown=yes answer=[false])

So the templates loaded, the frontend was gtk, all three questions were
displayed, and the first two carry deliberate answers. There was no db_input 10
and no db_input 30. The question WAS asked; the recorded answer was no.

Both accounts are true from where each sits. cdebconf's gtk frontend draws a
boolean as a radio pair built No-first (handlers.c, handle_boolean_radio) and
merely preselects Yes from the template default, so from a keyboard No is one
arrow key away.

And then nothing said so. The declined branch deleted both markers and wrote one
line to a log in /var/log, on the reasoning that a deliberate answer needs no
explaining. The result is a machine that is not updating, with no statement
anywhere of why and no route forward -- which is precisely the failure the
notasked marker was added to prevent, on the other branch of the same question.

These tests EXECUTE the asker's decision block rather than reading it, because
what matters is which files exist afterwards.
"""
import subprocess
from pathlib import Path

import pytest

from conftest import BIN

ROOT = Path(__file__).resolve().parents[1]
ASKER = ROOT / "live-build/config/includes.binary/sysible-ask-tools"
PRESEED = ROOT / "live-build/config/includes.binary/preseed.cfg"


def _run_decision(tmp_path, shown, answer):
    """Run the real branch block with db_* stubbed and /tmp redirected."""
    src = ASKER.read_text()
    start = src.index('if [ "$_updates_shown" = yes ] && [ "${RET:-}" = true ]; then')
    end = src.index("\nexit 0", start)
    block = src[start:end].replace("/tmp/sysible-updates.", f"{tmp_path}/sysible-updates.")
    script = f"""\
_log() {{ printf '%s\\n' "$*" >> "{tmp_path}/ask.log"; }}
db_set() {{ printf 'db_set %s\\n' "$*" >> "{tmp_path}/calls"; }}
db_fset() {{ printf 'db_fset %s\\n' "$*" >> "{tmp_path}/calls"; }}
_rc_meaning() {{ printf 'meaning-of-%s' "${{1:-}}"; }}
ASKLOG="{tmp_path}/asklog"
_dc_frontend=gtk
_dc_priority=high
_updates_shown={shown}
_rc={0 if shown == "yes" else 30}
RET={answer}
{block}
"""
    p = subprocess.run(["/bin/sh", "-c", script], capture_output=True, text=True, timeout=20)
    assert p.returncode == 0, p.stderr
    present = {
        n: (tmp_path / f"sysible-updates.{n}").exists()
        for n in ("wanted", "notasked", "declined")
    }
    calls = (tmp_path / "calls").read_text() if (tmp_path / "calls").exists() else ""
    return present, calls


def test_declining_leaves_a_marker(tmp_path):
    present, _ = _run_decision(tmp_path, "yes", "false")
    assert present["declined"], \
        "answered no and left nothing behind — indistinguishable from never asked"
    assert not present["wanted"], "no must not request an upgrade"
    assert not present["notasked"], "it WAS asked; that marker would be a lie"


def test_the_declined_marker_says_the_machine_was_asked(tmp_path):
    _run_decision(tmp_path, "yes", "false")
    said = (tmp_path / "sysible-updates.declined").read_text()
    assert "asked" in said and "no" in said, said
    assert "never" not in said, "the declined marker must not claim it was not asked"


def test_accepting_leaves_no_marker_and_upgrades_during_the_install(tmp_path):
    present, calls = _run_decision(tmp_path, "yes", "true")
    assert present["wanted"]
    assert not present["declined"], "yes must not leave a declined marker"
    assert not present["notasked"]
    assert "pkgsel/upgrade full-upgrade" in calls


def test_never_shown_is_still_its_own_marker(tmp_path):
    present, calls = _run_decision(tmp_path, "no", "true")
    assert present["notasked"], "a question that never appeared must say so"
    assert not present["declined"], \
        "never shown is not a declined answer — that is the whole distinction"
    assert not present["wanted"], "the template default is not consent"
    assert "pkgsel/upgrade" not in calls, \
        "a question nobody saw must not set d-i's upgrade behaviour"


def test_a_stale_marker_from_one_branch_cannot_survive_another(tmp_path):
    """The markers go to /etc and are read at every login, so a leftover from an
    earlier run of the asker would keep asserting something untrue."""
    for n in ("notasked", "declined", "wanted"):
        (tmp_path / f"sysible-updates.{n}").write_text("stale\n")
    present, _ = _run_decision(tmp_path, "yes", "true")
    assert present["wanted"] and not present["notasked"] and not present["declined"]

    for n in ("notasked", "declined", "wanted"):
        (tmp_path / f"sysible-updates.{n}").write_text("stale\n")
    present, _ = _run_decision(tmp_path, "yes", "false")
    assert present["declined"] and not present["wanted"] and not present["notasked"]


def test_the_marker_reaches_the_installed_system(tmp_path):
    assert "updates.declined /target/etc/sysible/updates.declined" in PRESEED.read_text(), \
        "the marker never leaves the installer ramdisk, so no login ever sees it"


class TestTheLoginNotice:
    def _hint(self, tmp_path, **files):
        etc = tmp_path / "etc"
        etc.mkdir(parents=True, exist_ok=True)
        for name, body in files.items():
            (etc / name).write_text(body)
        for d in ("src", "state", "home"):
            (tmp_path / d).mkdir(parents=True, exist_ok=True)
        return subprocess.run(
            ["/bin/sh", str(BIN / "sysible-hint")],
            capture_output=True, text=True, timeout=20,
            env={"PATH": "/usr/bin:/bin", "TERM": "dumb",
                 "HOME": str(tmp_path / "home"),
                 "SYSIBLE_SRC_DIR": str(tmp_path / "src"),
                 "SYSIBLE_STATE_DIR": str(tmp_path / "state"),
                 "SYSIBLE_ETC_DIR": str(etc)},
        ).stdout

    def test_it_reports_a_declined_answer(self, tmp_path):
        out = self._hint(tmp_path, **{"updates.declined": "the installer asked and this machine answered no\n"})
        assert "answer was no" in out, out
        assert "sysible-refresh" in out, "nothing tells the operator how to update now"

    def test_it_does_not_claim_the_machine_was_never_asked(self, tmp_path):
        out = self._hint(tmp_path, **{"updates.declined": "the installer asked and this machine answered no\n"})
        assert "never asked" not in out, \
            "a declined answer reported as 'never asked' is the original bug mirrored"

    def test_the_two_answers_read_differently(self, tmp_path):
        declined = self._hint(tmp_path / "a", **{"updates.declined": "asked, answered no\n"})
        notasked = self._hint(tmp_path / "b", **{"updates.notasked": "db_input status 30: skipped\n"})
        assert declined.strip() and notasked.strip()
        assert declined != notasked, \
            "the same words for both answers is the silence this was meant to end"
        assert "never asked" in notasked

    def test_an_empty_marker_says_nothing(self, tmp_path):
        """Every marker here is tested with [ -s ]; a 0-byte file is how the
        original updates.wanted bug hid, so it must stay silent, not shout."""
        out = self._hint(tmp_path, **{"updates.declined": ""})
        assert "answer was no" not in out
