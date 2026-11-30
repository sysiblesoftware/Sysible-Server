"""The question the installer never asked, and the file that could not be parsed.

Reported twice: "Just booted server and the sysible apps didn't install. It
failed", then "I was not prompted to install updates during the install".

The sysible/apps stanza of sysible-tools.templates carried a six-line explanation
written as `#` comments. A debconf templates file is RFC822 and has NO comment
syntax, so those were not comments -- they were malformed header lines sitting in
the middle of a stanza.

cdebconf, which is what debian-installer uses, happens to survive them: its
template parser (template.c, template_load) is an if/else chain over known field
prefixes and silently drops any line matching none of them. Debian's perl debconf
does not survive them. Loading that exact file registers sysible/tools and then
stops: sysible/apps and sysible/updates do not exist afterwards, and db_get
returns 10 for both. Measured, both before and after, with the real loader.

Nothing on the installed system loads this file today, so the breakage was latent
rather than the cause of the missed prompt -- but it was an invalid file kept
working by one parser's leniency, and the next thing to read it would have been
the second one. This keeps the file actually valid.
"""
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "live-build/config/includes.binary/sysible-tools.templates"
ASKER = ROOT / "live-build/config/includes.binary/sysible-ask-tools"

# A field line in RFC822: a name, a colon, then the value. A continuation line
# starts with whitespace. A blank line ends the stanza. Nothing else is legal.
FIELD = re.compile(r"^[A-Za-z][A-Za-z0-9-]*:")


def test_no_line_is_a_shell_style_comment():
    offenders = [
        (n, line)
        for n, line in enumerate(TEMPLATES.read_text().splitlines(), 1)
        if line.startswith("#")
    ]
    assert not offenders, (
        "sysible-tools.templates has `#` lines, which RFC822 has no syntax for. "
        "cdebconf drops them silently; perl debconf stops parsing the file at the "
        "first one and every stanza from there on is lost. Put the explanation in "
        "sysible-ask-tools, which is a shell script and where `#` means something.\n"
        + "\n".join("  line %d: %s" % (n, l) for n, l in offenders)
    )


def test_every_line_is_a_field_a_continuation_or_blank():
    bad = []
    for n, line in enumerate(TEMPLATES.read_text().splitlines(), 1):
        if line == "" or line[:1].isspace() or FIELD.match(line):
            continue
        bad.append((n, line))
    assert not bad, "lines that are neither a field, a continuation, nor blank:\n" + "\n".join(
        "  line %d: %r" % (n, l) for n, l in bad
    )


def _declared():
    return set(re.findall(r"^Template:\s*(\S+)", TEMPLATES.read_text(), re.M))


def _asked():
    """Every sysible/* question the asker actually touches."""
    return set(
        re.findall(
            r"\bdb_(?:input|get|set|fset)\b[^\n]*?\b(sysible/[a-z][a-z0-9_-]*)",
            ASKER.read_text(),
        )
    )


def test_every_question_the_asker_uses_has_a_template():
    missing = _asked() - _declared()
    assert not missing, (
        "the asker asks for questions with no template, so db_input returns 10 and "
        "displays nothing: " + ", ".join(sorted(missing))
    )


def test_no_template_is_declared_and_never_asked():
    """A template nobody asks about is either a typo on one side or dead weight."""
    extra = _declared() - _asked()
    assert not extra, "templates nothing asks about: " + ", ".join(sorted(extra))


@pytest.mark.skipif(
    not Path("/usr/share/debconf/confmodule").exists(),
    reason="no debconf here to load the file with",
)
def test_a_real_debconf_registers_all_three(tmp_path):
    """The check that actually caught this. Python can agree with itself about
    RFC822 all day; this hands the file to a real debconf and asks it which
    questions exist afterwards."""
    probe = tmp_path / "probe"
    probe.write_text(
        textwrap.dedent(
            """\
            #!/bin/sh
            . /usr/share/debconf/confmodule
            db_x_loadtemplatefile "$1" sysible >/dev/null 2>&1
            for q in %s; do
              db_get "$q" 2>/dev/null && echo "OK $q" || echo "MISSING $q"
            done
            """
        )
        % " ".join(sorted(_asked()))
    )
    probe.chmod(0o755)
    out = subprocess.run(
        [str(probe), str(TEMPLATES)],
        capture_output=True,
        text=True,
        env={
            "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
            "DEBIAN_FRONTEND": "noninteractive",
            "DEBCONF_SYSTEMRC": str(tmp_path / "rc"),
            "HOME": str(tmp_path),
        },
    ).stdout
    missing = [l for l in out.splitlines() if l.startswith("MISSING")]
    assert not missing, (
        "a real debconf could not register every question after loading the file:\n"
        + out
    )
