"""`sysible <verb>` reaches sysiblectl's verbs.

    root@sysibleworkstation:~# sysible update all
    usage: sysible [-h] [-V] {verify} ...
    sysible: error: argument command: invalid choice: 'update' (choose from 'verify')

On a host where the platform is installed and running. The hand-off between the
two names had been built in ONE direction: sysiblectl's `verify` verb execs
`sysible verify`, and nothing did the reverse. So the shorter name answered an
ordinary verb by listing the single verb it owns, without so much as naming the
command that does own `update`.

Reported as "You were supposed to combine this with sysiblectl".

A verb this CLI does not own is sysiblectl's verb, and is exec'd there. The
sentinel mirrors sysiblectl's own SYSIBLE_CTL_HANDOFF: one hand-off per process
chain, so two shims that can see each other cannot bounce a verb between them.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parents[1] / "packages" / "sysible-cli"
CLI = PKG / "sysible_cli" / "cli.py"


@pytest.fixture
def fake_ctl(tmp_path):
    """A sysiblectl on PATH that reports the argv it was given."""
    p = tmp_path / "sysiblectl"
    p.write_text('#!/bin/sh\necho "CTL:$*"\n')
    p.chmod(0o755)
    return tmp_path


def _run(args, path=None, env_extra=None):
    """PATH is REPLACED here, never inherited, and that is the point.

    These tests ask whether sysiblectl is reachable, so the answer has to come
    from the directories the test names. Inheriting os.environ's PATH made the
    "no sysiblectl on PATH" case order-dependent: conftest's Sandbox calls
    os.environ.update(...) and so puts its own bin directory -- which holds a
    sysiblectl -- on the REAL process environment. The test then passed when its
    file ran alone and failed as soon as another file ran first, which is the
    test lying about the code either way.
    """
    env = dict(os.environ)
    env["PATH"] = ":".join(([path] if path else []) + ["/usr/bin", "/bin"])
    env.pop("SYSIBLE_CLI_HANDOFF", None)
    env.update(env_extra or {})
    code = ("import sys; sys.path.insert(0, %r)\n"
            "from sysible_cli import cli\n"
            "sys.exit(cli.main(%r))\n" % (str(PKG), args))
    return subprocess.run([sys.executable, "-c", code],
                          capture_output=True, text=True, env=env)


def test_an_unowned_verb_goes_to_sysiblectl(fake_ctl):
    r = _run(["update", "all"], path=str(fake_ctl))
    assert "CTL:update all" in r.stdout, (r.stdout, r.stderr)


@pytest.mark.parametrize("verb", ["update", "status", "restart", "logs", "first-run"])
def test_every_sysiblectl_verb_reaches_it(fake_ctl, verb):
    r = _run([verb, "all"], path=str(fake_ctl))
    assert f"CTL:{verb} all" in r.stdout, (verb, r.stdout, r.stderr)


def test_verify_is_still_handled_here(fake_ctl):
    """The one verb this CLI owns must NOT be handed off, or `sysiblectl verify`
    (which execs `sysible verify`) would bounce straight back."""
    r = _run(["verify", "--json"], path=str(fake_ctl))
    assert "CTL:" not in r.stdout, "verify was handed off: " + r.stdout


@pytest.mark.parametrize("flag", ["--version", "-V", "--help", "-h"])
def test_flags_are_not_mistaken_for_verbs(fake_ctl, flag):
    r = _run([flag], path=str(fake_ctl))
    assert "CTL:" not in r.stdout, (flag, r.stdout)


def test_a_missing_sysiblectl_says_where_the_verb_lives(tmp_path):
    """Better than argparse's "choose from 'verify'", which names neither the verb's
    owner nor what to do about it."""
    r = _run(["update", "all"], path=str(tmp_path))   # empty dir, no ctl
    out = r.stdout + r.stderr
    assert "sysiblectl" in out, out
    assert "choose from" not in out, "still falling through to argparse: " + out
    assert r.returncode == 2, r.returncode


def test_the_hand_off_cannot_loop(fake_ctl):
    """With the sentinel set a hand-off has already happened in this chain, so this
    CLI must handle (or refuse) the verb itself rather than exec again."""
    r = _run(["update", "all"], path=str(fake_ctl),
             env_extra={"SYSIBLE_CLI_HANDOFF": "1"})
    assert "CTL:" not in r.stdout, "handed off twice: " + r.stdout


def test_the_sentinel_matches_the_one_sysiblectl_uses():
    """Two different sentinel names would each allow one hop, and two hops is the
    loop. sysiblectl's shim sets SYSIBLE_CTL_HANDOFF; this one sets its own and
    both must be respected by their own side."""
    src = CLI.read_text(encoding="utf-8")
    assert "SYSIBLE_CLI_HANDOFF" in src
    shim = (PKG / "sysiblectl").read_text(encoding="utf-8")
    assert "SYSIBLE_CTL_HANDOFF" in shim, "the other side's sentinel changed name"


def test_no_verb_at_all_still_prints_help(fake_ctl):
    r = _run([], path=str(fake_ctl))
    assert "CTL:" not in r.stdout
    assert "usage:" in (r.stdout + r.stderr).lower()
