"""When the question does not appear, the machine must say WHY -- correctly.

"I was not prompted to install updates during the install."

The asker already noticed that case and left a marker, which sysible-hint prints
at login. The marker read:

    db_input returned %s (30 = skipped by debconf, never displayed)

The number was whatever db_input returned. The explanation after it was a fixed
string. So an install where db_input returned 10 was told, in its own log and on
its own console, that it returned 30 -- and those have nothing to do with each
other:

    0   shown and answered
    10  the question does not exist: no template was registered
    30  debconf declined to display it: noninteractive frontend, or marked seen

Each measured against a real debconf rather than recalled. 10 is a templates
problem, 30 is a frontend-or-seen problem, and being told the wrong one is how
this ended up chasing the frontend while the templates went unexamined.

These tests EXECUTE the mapping out of the shipped script rather than restating
it in Python, because a Python copy of a shell rule is a second thing to keep in
step and the shell one is the one that runs.
"""
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASKER = ROOT / "live-build/config/includes.binary/sysible-ask-tools"


def _asker():
    return ASKER.read_text()


def _rc_meaning(rc):
    """Run the real _rc_meaning() out of the shipped asker."""
    src = _asker()
    start = src.index("_rc_meaning() {")
    end = src.index("\n}\n", start) + len("\n}\n")
    fn = src[start:end]
    out = subprocess.run(
        ["sh", "-c", fn + '\n_rc_meaning "$1"\n', "sh", str(rc)],
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0, out.stderr
    return out.stdout


def test_ten_is_reported_as_a_missing_template():
    said = _rc_meaning(10).lower()
    assert "template" in said, "10 must name the templates as the cause: %r" % said
    assert "30" not in said
    assert "seen" not in said, "10 has nothing to do with the seen flag: %r" % said


def test_thirty_is_reported_as_a_frontend_or_seen_question():
    said = _rc_meaning(30).lower()
    assert "skip" in said
    assert "noninteractive" in said or "seen" in said, said
    assert "template" not in said, "30 is not a templates problem: %r" % said


def test_zero_says_it_was_shown():
    assert "shown" in _rc_meaning(0).lower()


def test_an_unknown_status_is_not_dressed_up_as_a_known_one():
    """The original bug in one line: an unrecognised number must not be handed
    some other number's explanation."""
    said = _rc_meaning(7).lower()
    assert "unexpected" in said, said
    # It may well NAME the statuses it knows about -- that is useful. What it must
    # not do is assert one of their causes as though it were this status's cause.
    for cause in ("noninteractive", "template not registered", "marked seen"):
        assert cause not in said, "status 7 given a known status's cause: %r" % said


def test_an_absent_status_is_not_dressed_up_either():
    assert "no exit status" in _rc_meaning("").lower()


def test_the_marker_is_built_from_the_mapping_not_from_a_fixed_string():
    """The marker is the only place the cause is ever stated to the operator."""
    t = _asker()
    # Anchor on the printf that WRITES the marker. "sysible-updates.notasked" also
    # appears in the branches that REMOVE it, and anchoring on the first mention
    # reads the wrong block -- which is how the first draft of this test failed.
    marker = t[t.index("printf 'db_input status") :]
    marker = marker[: marker.index("> /tmp/sysible-updates.notasked")]
    assert "_rc_meaning" in marker, \
        "the marker does not consult the mapping, so it can only be guessing"
    # COMMENT LINES ARE EXCLUDED on purpose. The script's own comments quote the
    # old wording to explain what went wrong, and an earlier draft of this test
    # matched that quotation and "failed" on a correct script. Only what the shell
    # actually runs can print the wrong thing to an operator.
    code = "\n".join(
        l for l in t.splitlines() if not l.lstrip().startswith("#")
    )
    assert not re.search(r"\(30\s*=", code), \
        "a hard-coded '(30 = ...)' is still being printed for any status"


def test_the_marker_records_where_the_templates_came_from():
    """10 versus 30 narrows it to templates or frontend; this says which file was
    loaded, so one install is enough to finish the diagnosis."""
    t = _asker()
    assert "_templates_note" in t
    marker = t[t.index('printf \'db_input status') : ]
    marker = marker[: marker.index("\n  _log")]
    for want in ("_rc_meaning", "_templates_note", "_dc_frontend"):
        assert want in marker, "the marker omits %s: %r" % (want, marker)


def test_the_frontend_actually_in_force_is_recorded_not_just_the_environment():
    """DEBIAN_FRONTEND is normally unset inside d-i -- S60frontend exports it for
    its own children, and the value debconf uses lives in debconf/frontend. The
    log used to print only the environment, so it read "frontend=<unset>", which
    looks like noninteractive and is not what it means."""
    t = _asker()
    assert "db_get debconf/frontend" in t, \
        "nothing records which frontend debconf is really using"
    assert "db_get debconf/priority" in t
