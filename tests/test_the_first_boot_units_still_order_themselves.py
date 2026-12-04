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


def test_the_upgrade_and_the_tool_install_never_run_at_once():
    """ONE APT JOB AT A TIME. Both units run apt/dpkg; both are
    WantedBy=multi-user.target and After=network-online.target, so without an
    edge between them systemd starts them together and they fight for the lock
    on the machine's first boot."""
    refresh, tools = REFRESH.read_text(), TOOLS.read_text()
    ordered = ("sysible-tools-firstboot.service" in "".join(
                   re.findall(r"^Before=.*$", refresh, re.M))
               or "sysible-refresh-firstboot.service" in "".join(
                   re.findall(r"^After=.*$", tools, re.M)))
    assert ordered, (
        "nothing orders sysible-tools-firstboot against sysible-refresh-firstboot: "
        "a full apt upgrade and a vendor-package install would run concurrently on "
        "first boot and contend for the dpkg lock")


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
