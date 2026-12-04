"""Two faults from one over-narrow deletion, both of which shipped.

Server ISO builds #127 (amd64) and #128 (arm64) both died 11 minutes in:

    SYSIBLE-VERIFY FATAL: sysible-refresh-firstboot no longer runs before the
    platform install -- the upgrade would restart docker under running
    containers and contend for the dpkg lock
    E: config/hooks/normal/9500-sysible-verify.hook.chroot failed

The message is not what happened. ea23089 ("Stop the installer asking which
Sysible apps to set up") retired sysible-apps-firstboot.service, and in the
verify hook it deleted ONE line of a four-line stanza:

    -grep -q '^Before=sysible-apps-firstboot.service' \\
         /usr/lib/systemd/system/sysible-refresh-firstboot.service \\
         || fail "sysible-refresh-firstboot no longer runs before ..."

What was left has no command in it. The shell tried to EXECUTE the .service
file, that failed, and `|| fail` fired every single time -- so the hook aborted
the build unconditionally, while printing a diagnosis of a condition it had
never tested. The whole suite was green: 441 tests, none of which run the hook.

The second fault is quieter and shipped in the same commit. Both surviving
first-boot units still name the retired one:

    sysible-refresh-firstboot.service:  Before=sysible-apps-firstboot.service
    sysible-tools-firstboot.service:    After=sysible-apps-firstboot.service

systemd ignores an ordering edge to a unit that does not exist. It does not
warn; it just drops it. Those two directives were the ONLY thing sequencing
these units, so on first boot they now start in parallel -- refresh-system
running a full apt upgrade beside install-selected-tools installing vendor
packages, both reaching for the dpkg lock. That is the exact race both units'
own comments say the ordering exists to prevent, and a test
(test_the_machine_updates_itself_on_first_boot) was asserting the stale
directive was present, which is how it stayed.

Losing the chain also dropped the login gate. refresh-firstboot never said
Before=systemd-user-sessions itself -- it inherited it through the apps unit,
and the inheritance is gone. "Windows and ubuntu do this" was the request; the
machine had quietly gone back to presenting a prompt mid-upgrade.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
UNITS = ROOT / "live-build/config/includes.chroot/usr/lib/systemd/system"
HOOK = ROOT / "live-build/config/hooks/normal/9500-sysible-verify.hook.chroot"

REFRESH = UNITS / "sysible-refresh-firstboot.service"
TOOLS = UNITS / "sysible-tools-firstboot.service"


def _logical_lines(text):
    """The hook's lines with backslash continuations joined, so a stanza spread
    over four source lines is examined as the one command it actually is."""
    out, buf = [], ""
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.endswith("\\"):
            buf += line[:-1].strip() + " "
            continue
        out.append((buf + line.strip()).strip())
        buf = ""
    if buf:
        out.append(buf.strip())
    return out


# Things that can legitimately stand to the left of `|| fail`. A bare path is
# not one of them: that is the shape of the bug.
_TEST_COMMANDS = {"grep", "[", "test", "command", "dpkg", "dpkg-query", "readlink",
                  "stat", "awk", "sed", "cmp", "diff", "python3", "sh", "bash",
                  "systemd-analyze", "file", "head", "tail", "cut", "tr", "jq",
                  "ls", "cat", "find", "id", "getent", "xargs", "env", "printf",
                  "echo", "true", "false", "mkdir", "install", "update-rc.d"}


def test_no_guard_in_the_verify_hook_has_lost_its_command():
    """THE BUILD BREAKER. Every `|| fail` must be guarding something that is
    actually run. An orphaned argument list reads as a careful check and is an
    unconditional abort."""
    broken = []
    for line in _logical_lines(HOOK.read_text(encoding="utf-8")):
        if "|| fail" not in line or line.lstrip().startswith("#"):
            continue
        lhs = line.split("||", 1)[0].strip()
        if lhs.startswith(("if ", "elif ", "while ")):
            continue
        head = lhs.split()[0] if lhs.split() else ""
        head = head.lstrip("!").strip()
        if head.startswith(("/", "./", "$")) or (head and head not in _TEST_COMMANDS
                                                 and "/" in head):
            broken.append(lhs[:140])
    assert not broken, (
        "guards in 9500-sysible-verify whose command is a bare path -- the shell "
        "tries to EXECUTE it, so `|| fail` fires on every build:\n  "
        + "\n  ".join(broken))


def _ordering_refs(unit_text):
    """sysible-* units named in this unit's ordering/dependency directives."""
    refs = set()
    for m in re.finditer(r"^(Before|After|Wants|Requires|BindsTo|PartOf)=(.+)$",
                         unit_text, re.M):
        for name in m.group(2).split():
            if name.startswith("sysible-"):
                refs.add(name)
    return refs


@pytest.mark.parametrize("unit", sorted(p.name for p in UNITS.glob("*.service"))
                         if UNITS.is_dir() else [])
def test_no_unit_orders_itself_around_a_unit_that_does_not_ship(unit):
    """THE SILENT HALF. systemd drops an ordering edge to a missing unit without
    a word, so a retired unit's name left behind in a Before=/After= does not
    fail anything -- it just stops sequencing what it used to sequence."""
    text = (UNITS / unit).read_text(encoding="utf-8")
    missing = sorted(r for r in _ordering_refs(text) if not (UNITS / r).exists())
    assert not missing, (
        f"{unit} orders itself around {missing}, which the ISO does not ship. "
        f"systemd ignores the edge silently, so whatever that ordering was "
        f"protecting is no longer protected")


def test_every_apt_job_on_first_boot_is_ordered_against_the_others():
    """ONE APT JOB AT A TIME, however many links the chain has.

    This checked a single edge, refresh -> tools, because those were the only
    two units that shipped. The apps unit is back -- the installer asks which
    Sysible apps to set up and clones them into /opt on first boot -- so the
    chain is three long again:

        refresh-firstboot   full apt upgrade
          -> apps-firstboot   install-sysible: git clone + docker compose
            -> tools-firstboot  vendor .debs from their own repos

    All three run apt or dpkg and all three are WantedBy=multi-user.target, so
    any PAIR left unordered starts together and fights for the lock. Checking
    adjacency rather than one hard-coded edge means a fourth unit cannot be
    slipped in unsequenced."""
    chain = ["sysible-refresh-firstboot.service",
             "sysible-apps-firstboot.service",
             "sysible-tools-firstboot.service"]
    for name in chain:
        assert (UNITS / name).exists(), f"{name} does not ship -- the chain is broken"
    for earlier, later in zip(chain, chain[1:]):
        a = (UNITS / earlier).read_text(encoding="utf-8")
        b = (UNITS / later).read_text(encoding="utf-8")
        ordered = (later in " ".join(re.findall(r"^Before=.*$", a, re.M))
                   or earlier in " ".join(re.findall(r"^After=.*$", b, re.M)))
        assert ordered, (
            f"nothing orders {later} against {earlier}: both run apt on first "
            f"boot and both are WantedBy=multi-user.target, so they would start "
            f"together and contend for the dpkg lock")


def test_the_machine_still_finishes_updating_before_the_login_prompt():
    """The request was "Windows and ubuntu do this". refresh-firstboot used to
    gate the prompt by being Before= the apps unit, which was itself
    Before=systemd-user-sessions. With the apps unit gone the gate has to be
    stated here or it does not exist."""
    before = " ".join(re.findall(r"^Before=.*$", REFRESH.read_text(), re.M))
    assert "systemd-user-sessions.service" in before, (
        "sysible-refresh-firstboot no longer gates systemd-user-sessions, so the "
        "login prompt appears while the machine is still upgrading itself")


def test_the_hook_still_checks_that_ordering():
    """And the build must keep verifying it, which is what the deleted stanza was
    for. Pin that a guard naming the real ordering exists, so retiring a unit
    cannot quietly take the check with it a second time."""
    text = HOOK.read_text(encoding="utf-8")
    joined = " ".join(_logical_lines(text))
    assert "systemd-user-sessions.service" in joined and "sysible-refresh-firstboot" in joined, (
        "9500-sysible-verify no longer checks that the first-boot upgrade is "
        "ordered before the login prompt")


# ------------------------------------------------- the guard must not go stale
def test_the_build_guard_checks_the_chain_that_actually_ships():
    """THE GAP THAT BIT TWICE IN ONE DAY.

    9500 is shell, the suite is python, and the suite does not run the hook. So
    a guard can be wrong in two ways that every test still passes through:

      * it loses its command and fires unconditionally (builds #127/#128), and
      * it keeps asserting an edge that no longer exists (build #130, which
        failed on a CORRECT image because the guard still named refresh -> tools
        after the apps unit was restored between them).

    Both were found by a 40-minute build. So the hook's own list is read here and
    checked against the units that ship: if someone inserts a unit, or reorders
    the chain, and does not update this hook, it fails in a second instead."""
    text = HOOK.read_text(encoding="utf-8")
    m = re.search(r"^for _u in ((?:sysible-[\w-]+\s*)+); do$", text, re.M)
    assert m, ("the first-boot chain loop is gone from 9500 -- if it was replaced, "
               "point this test at whatever replaced it rather than deleting it")
    chain = [f"{n}.service" for n in m.group(1).split()]
    assert len(chain) >= 2, f"the guard checks fewer than two units: {chain}"
    for name in chain:
        assert (UNITS / name).exists(), (
            f"9500 asserts an ordering for {name}, which the image does not ship "
            f"-- the guard would fail every build on a correct image")
    for earlier, later in zip(chain, chain[1:]):
        a = (UNITS / earlier).read_text(encoding="utf-8")
        b = (UNITS / later).read_text(encoding="utf-8")
        assert (later in " ".join(re.findall(r"^Before=.*$", a, re.M))
                or earlier in " ".join(re.findall(r"^After=.*$", b, re.M))), (
            f"9500 expects {later} ordered after {earlier}, and the units do not "
            f"say so -- the build will fail on an image that is otherwise fine")
