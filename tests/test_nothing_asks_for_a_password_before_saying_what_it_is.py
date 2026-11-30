"""Clicking the installer must not open on a bare `[sudo] password for user:`.

Reported from a Workstation desktop: "Install Sysible Software" opened a
terminal showing nothing but a password prompt. The sudo re-exec was the first
thing the script did, so the window appeared with no indication of what was
asking, what it would do, or whether anything had already been changed.

The same move fixed a second thing. The re-exec sat ABOVE the argument parsing,
so `install-sysible --help` demanded a password to print usage -- against the
script's own comment, which says --help needs neither a container runtime nor a
network.
"""
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "packages/sysible-cli/install-sysible"


def _code():
    """The script with comments stripped, so prose describing the old behaviour
    cannot satisfy a test about the new one."""
    return "\n".join(l for l in CLI.read_text().splitlines()
                     if not l.lstrip().startswith("#"))


def _stubs(tmp_path, uid="1000"):
    """A PATH where `id -u` reports a normal user and `sudo` only announces
    itself, so the unprivileged branch can be exercised as root."""
    d = tmp_path / "bin"
    d.mkdir()
    (d / "id").write_text(f'#!/bin/sh\n[ "$1" = "-u" ] && {{ echo {uid}; exit 0; }}\nexec /usr/bin/id "$@"\n')
    (d / "sudo").write_text('#!/bin/sh\necho SUDO-WAS-CALLED\nexit 0\n')
    for f in ("id", "sudo"):
        (d / f).chmod(0o755)
    return d


def _run(tmp_path, *args, uid="1000"):
    env = dict(os.environ)
    env["PATH"] = f"{_stubs(tmp_path, uid)}:{env['PATH']}"
    env["SYSIBLE_INSTALLER_PAUSE"] = "0"
    return subprocess.run(["sh", str(CLI), *args],
                          capture_output=True, text=True, env=env, timeout=60)


# --- 1. the banner comes first ------------------------------------------------

def test_the_banner_is_printed_before_sudo_is_invoked(tmp_path):
    r = _run(tmp_path)
    out = r.stdout + r.stderr
    assert "SUDO-WAS-CALLED" in out, "it never escalated at all"
    banner = out.index("administrator rights")
    assert banner < out.index("SUDO-WAS-CALLED"), \
        "sudo ran before anything explained what was asking"


def test_the_banner_says_nothing_has_happened_yet(tmp_path):
    """The thing an operator staring at a password prompt most needs to know is
    whether the machine has already been changed."""
    out = _run(tmp_path).stdout
    assert "Nothing has been changed yet" in out, out[:400]


def test_the_banner_names_the_edition_and_the_job(tmp_path):
    out = _run(tmp_path).stdout
    # Not "Sysible <word>": _EDITION comes from the host's /etc/os-release, so on
    # a build machine it is that machine's name. What must hold is that an
    # edition was interpolated at all and the job is named next to it.
    assert re.search(r"\n  \S.* — Sysible software installer\n", out), out[:400]
    assert "containers on this machine" in out, out[:400]


def test_the_escalation_still_happens(tmp_path):
    """A banner that forgot to escalate would read as a fix and install nothing."""
    assert "SUDO-WAS-CALLED" in _run(tmp_path).stdout


def test_it_carries_the_pause_flag_through_sudo(tmp_path):
    """sudo resets the environment; without this a desktop run loses the setting
    that holds its window open long enough to read the error."""
    assert "SYSIBLE_INSTALLER_PAUSE" in _code().split("exec sudo")[1][:120]


# --- 2. --help must not cost a password ---------------------------------------

def test_help_never_escalates(tmp_path):
    r = _run(tmp_path, "--help")
    out = r.stdout + r.stderr
    assert "SUDO-WAS-CALLED" not in out, \
        "it asked for a password to print usage"
    assert "install-sysible" in out and "uninstall" in out, "usage did not print"


def test_an_unknown_option_is_rejected_without_a_password(tmp_path):
    r = _run(tmp_path, "--nonsense")
    out = r.stdout + r.stderr
    assert "SUDO-WAS-CALLED" not in out, \
        "it asked for a password before telling the operator the option was wrong"
    assert "unknown option" in out


def test_the_escalation_sits_after_the_argument_parsing(tmp_path):
    """Order in the file, not just behaviour: a later edit that moves the
    re-exec back above the parser would restore both faults at once."""
    code = _code()
    assert code.index("MODE=help") < code.index("exec sudo"), \
        "the re-exec is above the argument parser again"


def test_root_sees_no_banner_and_no_sudo(tmp_path):
    """`sudo install-sysible`, which is how Server is installed, must not print a
    banner about a password it is not going to ask for."""
    r = _run(tmp_path, "--help", uid="0")
    assert "administrator rights" not in r.stdout
    assert "SUDO-WAS-CALLED" not in r.stdout
