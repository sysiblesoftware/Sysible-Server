"""The first real boot of a Server ISO installed nothing. These are the reasons.

Everything in this file is pinned against evidence from
/var/log/sysible-apps-firstboot.log on an installed machine, not from reasoning
about the code. Four separate defects stacked up, and only the least important
of them produced a failed unit:

  1. THE HOST RESOLVED DOCKER HUB AND THE DAEMON DID NOT. install-sysible's
     precheck uses curl, from the host, and printed "online." Every image build
     then died on `lookup auth.docker.io on 172.16.100.2:53: no such host`.
     caddy:2-alpine pulled fine minutes later in the same run, so DNS was
     settling while the builds were being abandoned -- a race, not a broken
     network.

  2. TimeoutStartSec=150 was sized when the ISO baked the finished images in and
     a local loader unit untarred them. Once the images came out of the ISO
     (37a7620) the work became: clone four repositories, build nine images from
     base images on Docker Hub, and install 225 MB of HashiCorp tools. The
     number was never revisited. systemd killed it at exactly 02:30, mid-vault.

  3. IT WOULD HAVE REPORTED SUCCESS. SLOP's install.sh printed "Finished WITH
     PROBLEMS -- these did not come up: slop-gateway" and exited 0;
     install-sysible tests only that exit code, so the next line of the same log
     said "SLOP gateway is up." Only the timeout in (2) stopped
     install-selected-apps recording a clean install of nothing.

  4. THE OPERATOR WAS NEVER ASKED ABOUT UPDATES, and the code wrote an EMPTY
     /etc/sysible/updates.wanted when a question was skipped -- making "never
     asked" byte-identical to "asked and declined" on the installed system.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
LB = ROOT / "live-build/config"
APPS = LB / "includes.chroot/usr/lib/sysible/install-selected-apps"
UNIT = LB / "includes.chroot/usr/lib/systemd/system/sysible-apps-firstboot.service"
HINT = LB / "includes.chroot/usr/local/bin/sysible-hint"
ASK = LB / "includes.binary/sysible-ask-tools"
PRESEED = LB / "includes.binary/preseed.cfg"
CLI = ROOT / "packages/sysible-cli/install-sysible"


def _code(path):
    """Shell with comments dropped and continuations joined.

    Both halves matter here. These files explain themselves at length, so their
    prose contains every string their logic does -- and the preseed writes its
    late_command as one long backslash-continued line, which a scan reading
    physical lines cannot see as a single command.
    """
    out, buf = [], ""
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("#"):
            continue
        buf += line
        if buf.rstrip().endswith("\\"):
            buf = buf.rstrip()[:-1]
            continue
        out.append(buf)
        buf = ""
    if buf:
        out.append(buf)
    return "\n".join(out)



_CMD = r"^\s*(?:if\s+|then\s+|else\s+|elif\s+|&&\s*|\|\|\s*|;\s*)*%s\b"


def _runs(code, cmd):
    """Lines where `cmd` is in COMMAND position, not merely present.

    Both of this file's first two failures were this mistake. The check for
    "install-sysible must not restart docker" matched
    `sudo systemctl restart docker` inside the offline ADVICE string -- the text
    that tells a human to do it -- and the check that the first boot does
    restart it missed `if systemctl restart docker; then`, because it demanded
    start-of-line. Prose that quotes a command is not the command, and a command
    guarded by `if` is still the command.
    """
    return [l for l in code.splitlines()
            if re.search(_CMD % re.escape(cmd), l)]


# --- 1. the daemon's resolver -------------------------------------------------

def test_the_first_boot_restarts_docker_before_building():
    code = _code(APPS)
    assert _runs(code, "systemctl restart docker"), (
        "install-selected-apps does not restart docker before running the "
        "install. docker.service starts before DHCP and the resolver have "
        "settled and keeps the resolv.conf state it saw, so the daemon fails "
        "every build on 'no such host' while the host itself resolves fine. "
        "That is what installed nothing on the first real boot.")


def test_it_waits_for_docker_to_answer_after_the_restart():
    """`systemctl restart` returns before the daemon serves again."""
    code = _code(APPS)
    assert "docker info" in code, (
        "nothing waits for the daemon to come back after the restart, so a "
        "build started in that window fails for a second, unrelated reason")


def test_the_restart_happens_before_install_sysible_is_called():
    code = _code(APPS)
    r = code.find("systemctl restart docker")
    i = code.find("install-sysible -y")
    assert r != -1 and i != -1 and r < i, (
        "docker is restarted at or after the install runs (restart at %d, "
        "install at %d) — the builds would already have failed" % (r, i))


def test_install_sysible_itself_does_not_restart_docker():
    """A person running it on a working machine would not expect that.

    The restart belongs to the first boot, where no Sysible container exists
    yet and the restart costs nothing. install-sysible is also run by hand,
    long after containers are serving traffic.
    """
    offenders = (_runs(_code(CLI), "systemctl restart docker")
                 + _runs(_code(CLI), "systemctl try-restart docker"))
    assert not offenders, (
        "install-sysible restarts docker: %s. Run by hand on a live machine "
        "that bounces the operator's running containers." % offenders)


# --- 2. the budget, and the login ordering that must survive it ---------------

def test_the_apps_unit_has_a_budget_sized_for_the_work_it_does():
    m = re.search(r"^TimeoutStartSec=(\d+)", UNIT.read_text(encoding="utf-8"), re.M)
    assert m, "the apps unit has no TimeoutStartSec at all"
    secs = int(m.group(1))
    assert secs >= 900, (
        "TimeoutStartSec=%d. The unit clones four repositories, builds nine "
        "container images from base images pulled over the network, and "
        "installs 225 MB of optional tools. 150 killed it at 02:30 mid-vault "
        "on the first real boot, and being killed part-way is worse than slow: "
        "the request survives and the next boot starts the clone again from "
        "nothing." % secs)


def test_the_apps_unit_does_not_gate_the_login_prompt():
    """REVERSED, and this test used to assert the opposite.

    I wrote it this morning to stop a later edit removing
    Before=systemd-user-sessions.service to make a timeout look better. The
    ordering was added in 0844d96 for a real reported fault, so protecting it
    was right -- on the premise that bring-up was quick because the ISO carried
    the finished images.

    37a7620 had already removed that premise. A first boot now clones four
    repositories and builds nine images over the network, so holding logins
    until it finishes locks the operator out for as long as their connection
    takes. An existing bound of 300s on this unit's timeout is what surfaced the
    contradiction: the work cannot fit in 300s, and anything longer must not
    gate a login.

    The fault the ordering was protecting against -- output over a live shell --
    is fixed at its source now: journal-only logging, and `quiet` restored to
    Server's kernel command line.
    """
    text = UNIT.read_text(encoding="utf-8")
    code = "\n".join(l for l in text.splitlines()
                     if not l.lstrip().startswith("#"))
    assert "Before=systemd-user-sessions.service" not in code, (
        "the apps unit gates the login prompt again. It clones and builds the "
        "whole platform, so that locks the operator out of their own machine "
        "for the length of the install.")


# --- 3. the exit code, which is the part callers read ------------------------

def test_install_sysible_exits_non_zero_when_something_did_not_come_up():
    code = _code(CLI)
    assert re.search(r'if \[ -n "\$FAILED" \]; then\s*\n\s*exit 1', code), (
        "install-sysible can still print 'Finished WITH PROBLEMS' and exit 0. "
        "install-selected-apps reads the exit code: on 0 it writes "
        "/etc/sysible/apps-installed and deletes the request, so a boot that "
        "installed nothing is recorded as a clean success.")


def test_the_gateway_is_not_called_up_on_an_exit_code_alone():
    """The claim 'SLOP gateway is up.' has to be worth something.

    It is printed when `sysiblectl slop <verb>` returns 0, and SLOP's install.sh
    returned 0 while reporting its own failure. The exit code is fixed in the
    SLOP repository; this asserts the branch here still distinguishes the two
    cases at all, so a future edit cannot collapse them.
    """
    code = _code(CLI)
    assert "the SLOP gateway did not come up" in code, (
        "the gateway bring-up no longer has a failure branch, so it cannot "
        "report anything but success")


# --- 4. never asked is not the same as declined ------------------------------

def test_a_skipped_question_does_not_write_an_empty_request_file():
    code = _code(ASK)
    assert not re.search(r":\s*>\s*/tmp/sysible-updates\.wanted", code), (
        "a skipped question writes an EMPTY /tmp/sysible-updates.wanted again. "
        "refresh-system gates on [ -s ], so empty behaves as 'do not' — and "
        "becomes indistinguishable from a deliberate no. That is precisely why "
        "the first real boot ran no upgrade with nothing to show why.")


def test_a_question_that_was_never_shown_leaves_a_marker():
    code = _code(ASK)
    assert "/tmp/sysible-updates.notasked" in code, (
        "nothing records that the update question was skipped, so the case is "
        "silent on the installed machine")


def test_the_marker_reaches_the_installed_system():
    """A marker the installer writes to /tmp and never copies is no marker.

    github-cli.sources was in this repository, correctly signed, and absent
    from debian/install — so `gh` simply was not there. Same failure shape.
    """
    assert "updates.notasked /target/etc/sysible/updates.notasked" in _code(PRESEED), (
        "preseed.cfg does not copy the never-asked marker into /target, so it "
        "dies with the installer's ramdisk")


def test_the_operator_is_told_at_login_that_they_were_never_asked():
    code = _code(HINT)
    assert "updates.notasked" in code, (
        "sysible-hint says nothing about the update question having been "
        "skipped. The consequence is otherwise invisible: no first-boot "
        "upgrade runs and the machine looks exactly like one whose operator "
        "declined.")
    assert "sysible-refresh" in code, (
        "the notice does not tell the operator how to run the update now")


# --- 5. nothing writes over a logged-in shell --------------------------------

UNITDIR = LB / "includes.chroot/usr/lib/systemd/system"
GRUBCFG = LB / "includes.chroot/etc/default/grub.d/20_sysible-theme.cfg"


def test_no_first_boot_unit_writes_to_the_console():
    """Reported from a live machine: output scrolling over a shell in use.

        root@sysible-server:/opt# ls
        containerd  sysible-src
        root@sysible-server:/opt#   Starting sysstat-collect.service ...
        [  OK  ] Finished sysible-tools-firstboot.service ...

    The console IS the tty somebody is logged into once a getty is up, so
    StandardOutput=journal+console means container builds and apt output land on
    top of whatever they are typing. The journal keeps everything, and each
    first-boot script writes its own /var/log/sysible-*.log that sysible-hint
    names at login, so nothing is lost by dropping +console.
    """
    noisy = []
    for f in sorted(UNITDIR.glob("*.service")):
        for l in f.read_text(encoding="utf-8").splitlines():
            if re.match(r"^Standard(Output|Error)=.*console", l):
                noisy.append("  %s: %s" % (f.name, l))
    assert not noisy, (
        "these units write to the console, which is a logged-in operator's "
        "terminal:\n%s" % "\n".join(noisy))


def test_the_installed_system_boots_quietly_like_every_other_distro():
    """`quiet` is Debian's default and this drop-in dropped it.

    GRUB_CMDLINE_LINUX_DEFAULT is set, not appended to, in a file sourced after
    /etc/default/grub — so assigning it here REPLACED Debian's "quiet". Without
    it systemd prints its own status lines to /dev/console for the whole boot,
    and any unit still starting after a getty is up writes over a live shell.
    Sysible's first-boot setup runs long by design, so it needs `quiet` more
    than a distro whose boot is over before anyone logs in, not less.

    The Workstation edition does this correctly — it APPENDS to the variable and
    so keeps `quiet` — which is how we know Server's was an accident.
    """
    m = re.search(r'^GRUB_CMDLINE_LINUX_DEFAULT="([^"]*)"',
                  GRUBCFG.read_text(encoding="utf-8"), re.M)
    assert m, "the installed system's kernel command line is no longer set here"
    cmdline = m.group(1)
    assert "quiet" in cmdline.split() or "$GRUB_CMDLINE_LINUX_DEFAULT" in cmdline, (
        'GRUB_CMDLINE_LINUX_DEFAULT is "%s" — it neither contains `quiet` nor '
        "carries forward the existing value, so Debian's default is discarded "
        "and systemd status lines print over a logged-in shell." % cmdline)


# --- the apps installer does not install third-party licensed software -------

def _cli_code():
    p = ROOT / "packages/sysible-cli/install-sysible"
    out, buf = [], ""
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("#"):
            continue
        buf += line
        if buf.rstrip().endswith("\\"):
            buf = buf.rstrip()[:-1]
            continue
        out.append(buf)
        buf = ""
    return "\n".join(out)


def test_install_sysible_does_not_install_the_optional_tools():
    """It installs the Sysible apps. The tools have their own question and unit.

    /etc/sysible/tools.wanted records what the operator picked during the
    install, and sysible-tools-firstboot.service installs exactly that, ordered
    After=sysible-apps-firstboot. Doing it again from here was a second decision
    nobody asked for -- and it ran inside the apps unit's budget: on the first
    real Server boot it pulled 37.7 MB of terraform and was 188 MB into vault
    when systemd killed the unit, so the duplicate consumed the window the apps
    needed and the apps did not install. The dedicated unit installed all seven
    afterwards regardless, which is how the operator came to run sysible-install
    by hand and be told "already installed" seven times.
    """
    code = _cli_code()
    import re as _re
    calls = [l for l in code.splitlines()
             if _re.search(r"\bsysible-tools\s+install\b", l)]
    assert not calls, (
        "install-sysible installs the optional tools again: %s. That is "
        "sysible-tools-firstboot.service's job." % calls)


def test_it_does_not_accept_a_commercial_licence_on_the_operators_behalf():
    """SYSIBLE_TOOLS_ASSUME_YES=1 auto-accepted BUSL-1.1.

    HashiCorp's Business Source License is not open source. Accepting it
    silently, as a side effect of installing unrelated container apps, is not a
    decision this script gets to make -- whatever "SLOP is the everything
    install" was meant to mean. sysible-tools asks properly when a person runs
    it, and the installer's own question asks before that.
    """
    code = _cli_code()
    assert "SYSIBLE_TOOLS_ASSUME_YES" not in code, (
        "install-sysible sets SYSIBLE_TOOLS_ASSUME_YES, which accepts BUSL-1.1 "
        "without asking the operator")


def test_it_still_tells_the_operator_where_the_tools_live():
    """Removing the behaviour must not remove the signpost."""
    body = (ROOT / "packages/sysible-cli/install-sysible").read_text(encoding="utf-8")
    assert "sysible-tools" in body, (
        "nothing points the operator at sysible-tools any more, so optional "
        "software becomes undiscoverable")
