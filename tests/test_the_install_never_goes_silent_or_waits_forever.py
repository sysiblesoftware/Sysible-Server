"""The installer must not depend on the network, and must not go dark.

REPORTED as: "sysible server won't install on a Dell OptiPlex 790. Installs
the system files then it's just a black screen" -- and, after the bootloader
work, "it never reaches finished installation reboot just like before".

That second sentence is the whole diagnosis. The failure is DURING the
install, not after it, so every bootloader fix so far was aimed at the wrong
phase. What runs in that window is preseed/late_command, and two things about
it were true:

  1. IT WAS SILENT BY CONSTRUCTION. The first thing the in-target script did
     was `exec >>"$L" 2>&1` -- every byte of the slowest step in the install
     went to a file on the target and nothing went to the screen. Working but
     slow and dead on its feet looked identical: a black rectangle.

  2. IT NEEDED THE NETWORK FOR THINGS IT ALREADY HAD. The preseed turns the CD
     off as an apt source (apt-setup/cdrom/set-first false, set-next false) and
     points apt at deb.debian.org, so the target's ONLY package source is the
     internet. late_command then ran `apt-get install` up to three times --
     unconditionally, with no timeout -- for grub modules that d-i's own
     grub-installer step had already put on the disk. On a machine with no
     cable in it, each one stalls on DNS and connect retries. Minutes of
     nothing, with the console silenced by (1), on a 2011 desktop whose screen
     blanks after ten.

In a VM with a fast network that phase takes seconds and nobody ever sees it,
which is exactly why it "worked everywhere else".

These tests run the REAL script out of the preseed against the same sandbox
the bootloader tests use. Reading the shell cannot tell you whether a guard
actually skips the download.
"""
import re
import pathlib

import pytest

# The sandbox that extracts and runs the real in-target script.
from test_every_firmware_gets_a_bootloader import bootloader  # noqa: F401

REPO = pathlib.Path(__file__).resolve().parents[1]
PRESEED = (REPO / "live-build" / "config" / "includes.binary"
           / "preseed.cfg").read_text(encoding="utf-8")
LATE = PRESEED[PRESEED.index("d-i preseed/late_command string"):]


# ---------------------------------------------------------------- the network
def test_grub_modules_already_on_disk_are_not_downloaded_again(bootloader):
    """d-i's own grub-installer step has already installed these. Asking apt
    for them again is a network round trip for a file that is right there, and
    on an offline machine it is a multi-minute stall for nothing."""
    (bootloader.root / "usr" / "lib" / "grub" / "x86_64-efi").mkdir(
        parents=True, exist_ok=True)
    out = bootloader.run(64)
    assert "apt-get" not in out, (
        "the install went to the network for grub modules it already had:\n" + out)
    assert "grub-install --target=x86_64-efi" in out, \
        "skipping the download also skipped the bootloader:\n" + out


def test_grub_modules_that_are_genuinely_missing_are_still_fetched(bootloader):
    """The guard above must not become 'never install anything'. With no
    modules on disk there is nothing to install FROM, so the fetch has to
    happen -- this is the other half, and it fails if the guard is inverted."""
    out = bootloader.run(64)          # fixture does not create x86_64-efi
    assert "apt-get" in out and "grub-efi-amd64-bin" in out, \
        "a host with no grub modules never tried to fetch them:\n" + out


def test_a_shim_already_installed_is_not_fetched_again(bootloader):
    out = bootloader.run(64, sb=True, shim=True)
    assert "shim-signed" not in out, \
        "secure-boot install re-downloaded a shim it already had:\n" + out


def test_a_missing_shim_is_still_fetched(bootloader):
    out = bootloader.run(64, sb=True, shim=False)
    assert "shim-signed" in out, \
        "secure boot is on, no shim on disk, and it never tried to get one:\n" + out


@pytest.mark.parametrize("call", re.findall(r"apt-get[^;|]*", LATE))
def test_no_apt_call_can_stall_the_install_forever(call):
    """An unbounded apt-get against an unreachable mirror is an install that
    never finishes. Every one of them must be under a timeout."""
    line_start = LATE.rindex("\n", 0, LATE.index(call))
    context = LATE[line_start - 400:LATE.index(call) + len(call)]
    assert "timeout " in context, (
        "this apt call has no timeout, so an unreachable mirror hangs the "
        "install:\n  " + " ".join(call.split()))


def test_apt_is_told_not_to_retry():
    """Acquire::Retries defaults to 3. With a dead mirror that is three full
    connect timeouts per package before it gives up."""
    for call in re.findall(r"apt-get[^;|]*", LATE):
        assert "Acquire::Retries=0" in call, \
            "apt will retry a dead mirror three times over:\n  " + " ".join(call.split())


# ------------------------------------------------------------------ the screen
def _console_goes_to(bootloader, target):
    """Point the script's console at something this test can read back.

    The first draft of this asserted on stderr and failed, which was the test
    being wrong rather than the script: inside a container /dev/console opens
    fine, so the lines went to the real console and the fallback never ran.
    Redirecting the console itself is the only way to see what an operator in
    front of the machine would see."""
    run = bootloader.root / "run.sh"
    run.write_text(run.read_text().replace("/dev/console", str(target)))


def test_the_slow_step_tells_the_operator_what_it_is_doing(bootloader):
    """The point is not the log file. The point is that somebody standing in
    front of the machine can tell the difference between working and hung."""
    console = bootloader.root / "console"
    console.write_text("")
    _console_goes_to(bootloader, console)
    bootloader.run(64)
    seen = console.read_text()
    assert "sysible:" in seen, (
        "the bootloader step produced nothing an operator could see; the "
        "screen stays exactly as dark as it was:\n" + repr(seen[-400:]))
    assert "grub" in seen, \
        "it spoke, but said nothing about what it was doing:\n" + seen


def test_an_unopenable_console_does_not_kill_the_install(bootloader):
    """A serial install, or any boot where /dev/console cannot be opened for
    writing, must still install. The fallback sends the same lines to stderr;
    what must NOT happen is the script dying on the redirect."""
    blocked = bootloader.root / "nowhere" / "console"   # parent does not exist
    _console_goes_to(bootloader, blocked)
    out = bootloader.run(64)
    assert bootloader.rc == 0, (
        "an unopenable console failed the whole install:\n" + bootloader.stderr)
    assert "grub-install" in out, "the bootloader never got installed:\n" + out
    assert "sysible:" in bootloader.stderr, (
        "console unopenable and nothing fell back to stderr -- the operator "
        "sees nothing at all:\n" + repr(bootloader.stderr[-400:]))


def test_progress_still_reaches_the_log_as_well(bootloader):
    """Saying it on screen must not stop it being recorded -- the log is what
    you read afterwards over SSH."""
    bootloader.run(64)
    assert "sysible:" in bootloader.log, \
        "progress went to the screen but not to the log:\n" + bootloader.log[-400:]


def test_the_console_blank_timer_is_turned_off_for_the_install():
    """A 2011 desktop blanks its VT after ten minutes of no console writes.
    The install's slowest, quietest step is longer than that on slow hardware,
    so the screen goes black on its own and the machine looks dead."""
    assert r"\033[9;0]" in LATE, (
        "nothing disables console blanking, so a long quiet step ends with a "
        "black screen that is indistinguishable from a hang")


def test_the_operator_is_told_the_step_may_take_a_while():
    assert "can take a few minutes" in LATE, \
        "the slow step starts with no warning that it is slow"
