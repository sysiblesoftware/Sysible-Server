"""A freshly installed machine must not be handed over already behind.

"There should be a way for the user to install and update all the tools during
installation and not have to do an apt update apt upgrade later. Windows and
ubuntu do this."

WHY IT IS A FIRST-BOOT JOB AND NOT A late_command, which is what "during
installation" would literally mean. The Debian installer has nothing to upgrade
FROM: its only apt source while it runs is the ISO's own pool, which contains
exactly the packages being installed. preseed.cfg now points the INSTALLED
system at deb.debian.org plus the security and updates suites -- which nothing
did before, so whether a machine could update AT ALL depended on what the
operator clicked, while unattended-upgrades sat installed with no source to
read. That gap is asserted here too, because the update is worthless without it.

EVERY TEST THAT CAN BE BEHAVIOURAL IS. The script is RUN against a throwaway
directory tree with stub apt/dpkg/curl on PATH, and the stubs record their own
argv, so these assert what it DOES. That is not a style preference: the reboot
notice in the first version of this script fired on any machine that merely had
a second kernel on disk, which is most of them -- and it reads perfectly. Only
running it with and without a kernel change tells the two apart.
"""
import os
import pathlib
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CHROOT = ROOT / "live-build/config/includes.chroot"
SCRIPT = CHROOT / "usr/lib/sysible/refresh-system"
UNIT = CHROOT / "usr/lib/systemd/system/sysible-refresh-firstboot.service"
ONDEMAND = CHROOT / "usr/local/bin/sysible-refresh"
ENABLE = ROOT / "live-build/config/hooks/normal/9600-sysible-firstboot.hook.chroot"
VERIFY = ROOT / "live-build/config/hooks/normal/9500-sysible-verify.hook.chroot"
PRESEED = ROOT / "live-build/config/includes.binary/preseed.cfg"
TEMPLATES = ROOT / "live-build/config/includes.binary/sysible-tools.templates"
ASK = ROOT / "live-build/config/includes.binary/sysible-ask-tools"

HAS_INSTALLER = PRESEED.is_file()      # Server asks; the Workstation ships the answer


def _machine(tmp_path, *, want="yes\n", online=True, update_ok=True,
             upgrade_ok=True, installs_kernel=False, attempts=3):
    """A fake machine: stub binaries on PATH, throwaway roots, recorded calls."""
    etc = tmp_path / "etc/sysible"; etc.mkdir(parents=True)
    state = tmp_path / "var/lib/sysible"; state.mkdir(parents=True)
    log = tmp_path / "var/log"; log.mkdir(parents=True)
    run = tmp_path / "var/run"; run.mkdir(parents=True)
    boot = tmp_path / "boot"; boot.mkdir(parents=True)
    # The kernel this fake machine is running, so the before/after compare has
    # something real to look at.
    (boot / f"vmlinuz-{os.uname().release}").write_text("x")

    if want is not None:
        (etc / "updates.wanted").write_text(want)

    bins = tmp_path / "bin"; bins.mkdir()
    calls = tmp_path / "calls.log"
    calls.write_text("")

    def stub(name, body):
        p = bins / name
        p.write_text("#!/bin/sh\n"
                     f'printf "%s %s\\n" "{name}" "$*" >> "{calls}"\n' + body)
        p.chmod(0o755)

    stub("dpkg", "exit 0\n")
    stub("curl", "exit 0\n" if online else "exit 6\n")
    stub("getent", "exit 0\n" if online else "exit 2\n")
    # dpkg-query answers for the running kernel so _kbefore is non-empty.
    stub("dpkg-query", 'echo "1.0"\nexit 0\n')
    newk = boot / "vmlinuz-9.9.9-sysible"
    stub("apt-get", (
        'case "$*" in\n'
        f'  *update*) exit {0 if update_ok else 100} ;;\n'
        '  *full-upgrade*)\n'
        + (f'      : > "{newk}"\n' if installs_kernel else "")
        + f'      exit {0 if upgrade_ok else 100} ;;\n'
        'esac\n'
        'exit 0\n'
    ))

    env = dict(os.environ)
    env.update({
        "PATH": f"{bins}:{env.get('PATH','')}",
        "SYSIBLE_ETC_DIR": str(etc),
        "SYSIBLE_STATE_DIR": str(state),
        "SYSIBLE_LOG_DIR": str(log),
        "SYSIBLE_RUN_DIR": str(run),
        "SYSIBLE_BOOT_DIR": str(boot),
        "SYSIBLE_REFRESH_ATTEMPTS": str(attempts),
    })
    env.pop("SYSIBLE_REFRESH_FORCE", None)
    return {"env": env, "etc": etc, "state": state, "log": log, "run": run,
            "boot": boot, "calls": calls}


def _run(m, extra_env=None):
    env = dict(m["env"])
    if extra_env:
        env.update(extra_env)
    r = subprocess.run(["sh", str(SCRIPT)], env=env, capture_output=True,
                       text=True, timeout=120)
    m["recorded"] = m["calls"].read_text()
    logs = list(m["log"].glob("*.log"))
    m["logtext"] = logs[0].read_text() if logs else ""
    return r


# ---- it does the job ------------------------------------------------------
def test_it_updates_and_upgrades_when_asked(tmp_path):
    m = _machine(tmp_path)
    r = _run(m)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "apt-get update" in m["recorded"], (
        f"nothing refreshed the package lists:\n{m['recorded']}\n{m['logtext']}")
    assert "full-upgrade" in m["recorded"], "nothing upgraded anything"


def test_it_uses_full_upgrade_not_plain_upgrade(tmp_path):
    """A plain `upgrade` will not pull in a package needed to satisfy a changed
    dependency, which is exactly how a renamed or transitional package gets
    left behind on a machine that reports itself up to date."""
    m = _machine(tmp_path)
    _run(m)
    apt = [l for l in m["recorded"].splitlines() if l.startswith("apt-get ")]
    upgrades = [l for l in apt if "upgrade" in l]
    assert upgrades, f"nothing upgraded: {apt}"
    for line in upgrades:
        assert "full-upgrade" in line, f"plain upgrade used: {line!r}"


def test_it_never_asks_a_question_nobody_is_there_to_answer(tmp_path):
    """A changed conffile on an unattended first boot stops and waits forever
    without these, and the login prompt is ordered behind it."""
    m = _machine(tmp_path)
    _run(m)
    line = next(l for l in m["recorded"].splitlines() if "full-upgrade" in l)
    assert "--force-confold" in line, line
    assert "--force-confdef" in line, line
    assert " -y" in line, line


def test_it_recovers_a_dpkg_left_half_configured(tmp_path):
    """systemd BOUNDS this unit, so a previous attempt can have been killed
    mid-transaction. apt then refuses everything with "dpkg was interrupted"
    and every later attempt fails for a reason that has nothing to do with the
    network -- so the recovery has to come FIRST, before apt is called."""
    m = _machine(tmp_path)
    _run(m)
    lines = [l for l in m["recorded"].splitlines()
             if l.startswith("dpkg ") or l.startswith("apt-get ")]
    assert lines, m["recorded"]
    assert "--configure -a" in lines[0], (
        f"dpkg --configure -a is not the first thing run: {lines[:3]}")


def test_it_does_not_autoremove(tmp_path):
    """Several tools here are vendor binaries in /usr/local/bin and the
    platform's packages come from repo.sysible.com; an unattended autoremove on
    a first boot is a way to delete something nothing asked it to touch."""
    m = _machine(tmp_path)
    _run(m)
    assert "autoremove" not in m["recorded"], m["recorded"]


def test_it_consumes_the_request_so_it_runs_once(tmp_path):
    m = _machine(tmp_path)
    _run(m)
    assert not (m["etc"] / "updates.wanted").exists(), (
        "the request survived a successful run, so every boot would upgrade again")


# ---- it does nothing when it was not asked -------------------------------
def test_no_request_means_no_upgrade(tmp_path):
    """The absence of the request is "do not", not "go ahead".

    The installer records an answer only when the question was actually SHOWN
    -- the same rule sysible-ask-tools applies to the tools and apps questions.
    Upgrading every package on a machine and holding its login prompt while
    doing it is not something to do because a file happened to be missing.
    """
    m = _machine(tmp_path, want=None)
    r = _run(m)
    assert r.returncode == 0
    assert "apt-get" not in m["recorded"], (
        f"it upgraded a machine that never asked:\n{m['recorded']}")


def test_an_empty_request_means_the_operator_declined(tmp_path):
    """sysible-ask-tools writes an EMPTY file when the answer was no, and
    late_command copies it, so empty must be distinguishable from present."""
    m = _machine(tmp_path, want="")
    r = _run(m)
    assert r.returncode == 0
    assert "apt-get" not in m["recorded"], m["recorded"]


def test_the_on_demand_command_works_on_a_machine_that_declined(tmp_path):
    """...which is the whole reason sysible-refresh exists: the first-boot run
    is one-shot and conditional, so there has to be a way to ask later."""
    m = _machine(tmp_path, want=None)
    r = _run(m, {"SYSIBLE_REFRESH_FORCE": "1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "full-upgrade" in m["recorded"], (
        "SYSIBLE_REFRESH_FORCE did not override the missing request, so "
        "sysible-refresh would silently do nothing")


# ---- offline and failing hosts -------------------------------------------
def test_an_offline_first_boot_keeps_the_request_for_the_next_one(tmp_path):
    """A machine whose first boot had no network must still update when it gets
    one, so the request survives and nothing is claimed to have happened."""
    m = _machine(tmp_path, online=False)
    r = _run(m)
    assert r.returncode == 0
    assert "apt-get" not in m["recorded"], "it ran apt with no route out"
    assert (m["etc"] / "updates.wanted").exists(), (
        "the request was consumed by a boot that did nothing, so the machine "
        "would never update")


def test_it_stops_asking_after_the_attempt_limit(tmp_path):
    """Giving up is allowed; giving up quietly is not, and retrying forever on
    every boot is its own bug."""
    m = _machine(tmp_path, online=False, attempts=2)
    _run(m)
    assert (m["etc"] / "updates.wanted").exists(), "gave up on the first try"
    _run(m)
    assert not (m["etc"] / "updates.wanted").exists(), "never gave up"
    assert (m["etc"] / "updates-failed").is_file(), (
        "it gave up without leaving anything that says so")


def test_a_failed_update_is_not_reported_as_success(tmp_path):
    m = _machine(tmp_path, update_ok=False)
    r = _run(m)
    assert r.returncode == 0          # must not fail the boot
    assert "full-upgrade" not in m["recorded"], (
        "it went on to upgrade from package lists that failed to refresh")
    assert (m["etc"] / "updates.wanted").exists(), "the request was consumed"


def test_a_failed_upgrade_keeps_the_request(tmp_path):
    m = _machine(tmp_path, upgrade_ok=False)
    _run(m)
    assert (m["etc"] / "updates.wanted").exists()


# ---- the reboot notice, which is where the first version was wrong --------
def test_a_new_kernel_asks_for_a_reboot(tmp_path):
    m = _machine(tmp_path, installs_kernel=True)
    _run(m)
    assert (m["run"] / "reboot-required").is_file(), (
        "a kernel was installed and nothing says a reboot is needed — "
        f"needrestart is not on this image either:\n{m['logtext']}")


def test_an_ordinary_upgrade_does_not_ask_for_a_reboot(tmp_path):
    """THE BUG THIS CAUGHT. The first version compared the kernels on disk
    against `uname -r` rather than against a before-snapshot, so any machine
    with a second kernel lying beside the running one -- which is most Debian
    installs -- was told to reboot after every single run."""
    m = _machine(tmp_path, installs_kernel=False)
    # a second, older kernel on disk: present BEFORE and AFTER, so not a change
    (m["boot"] / "vmlinuz-1.0.0-old").write_text("x")
    _run(m)
    assert not (m["run"] / "reboot-required").exists(), (
        "it asked for a reboot when nothing changed, only because another "
        f"kernel was lying on disk:\n{m['logtext']}")


# ---- the wiring ----------------------------------------------------------
def test_the_update_runs_before_anything_else_touches_apt():
    """Run it the other way round and two apt/dpkg jobs race for the lock on the
    machine's very first boot.

    THIS TEST USED TO PIN THE BUG. It asserted
    Before=sysible-apps-firstboot.service, and went on passing after that unit
    was retired -- the directive was still in the file, naming a unit that no
    longer shipped. systemd drops such an edge in silence, so the ordering was
    gone while the test reported it present. Assert against a unit the ISO
    actually installs, and the next retirement cannot hide the same way."""
    text = UNIT.read_text()
    assert "Before=sysible-tools-firstboot.service" in text, \
        "the upgrade is not ordered before the vendor-tool install"
    assert "Before=systemd-user-sessions.service" in text, \
        "the upgrade no longer gates the login prompt"
    units = UNIT.parent
    for ref in ("sysible-tools-firstboot.service",):
        assert (units / ref).exists(), \
            f"{ref} is not shipped, so ordering against it does nothing"


def test_the_live_session_does_not_upgrade_itself():
    """It would download the lot into a tmpfs overlay that is discarded at
    shutdown, and on a small-memory machine fill it. auto/config puts boot=live
    on the live command line and on nothing else."""
    assert "ConditionKernelCommandLine=!boot=live" in UNIT.read_text()
    autocfg = (ROOT / "live-build/auto/config").read_text()
    assert "boot=live" in autocfg and "bootappend-live" in autocfg, (
        "the condition keys on boot=live but auto/config no longer sets it")


def test_the_unit_is_bounded_because_it_gates_the_login_prompt():
    """An unbounded upgrade on a bad network would lock the operator out of
    their own machine with no way back."""
    text = UNIT.read_text()
    line = next((l for l in text.splitlines()
                 if l.startswith("TimeoutStartSec=")), None)
    assert line, "the unit is unbounded"
    assert int(line.split("=")[1]) > 0


def test_the_unit_is_enabled_and_the_enable_is_verified():
    """`systemctl enable ... || true` in a chroot means a failure is SILENT, so
    the hook that enables it must also check the symlink it created."""
    e = ENABLE.read_text()
    assert "sysible-refresh-firstboot.service" in e, "nothing enables the unit"
    assert "multi-user.target.wants/$_u.service" in e or \
           "multi-user.target.wants/sysible-refresh-firstboot.service" in e, (
        "the enable is not verified, so a silent failure would ship")


def test_the_build_refuses_an_image_without_the_updater():
    v = VERIFY.read_text()
    assert "refresh-system" in v and "sysible-refresh" in v


# ---- the installer half (Server only) ------------------------------------
@pytest.mark.skipif(not HAS_INSTALLER, reason="this edition is installed by Calamares")
def test_the_installer_asks():
    t = TEMPLATES.read_text()
    assert "Template: sysible/updates" in t, "nothing asks the operator"
    stanza = t.split("Template: sysible/updates", 1)[1]
    assert "Type: boolean" in stanza.split("Template:")[0]


@pytest.mark.skipif(not HAS_INSTALLER, reason="this edition is installed by Calamares")
def test_a_question_that_was_never_shown_is_not_consent():
    """The template default is `true`, and db_get hands that back for a question
    debconf SKIPPED. Treating it as consent would make every mostly-preseeded
    install upgrade every package and hold its login prompt doing it."""
    a = ASK.read_text()
    assert "_updates_shown" in a, "nothing distinguishes asked from skipped"
    assert '[ "$_updates_shown" = yes ]' in a, (
        "the answer is recorded without checking the question was shown")


@pytest.mark.skipif(not HAS_INSTALLER, reason="this edition is installed by Calamares")
def test_the_answer_reaches_the_installed_system():
    assert "sysible-updates.wanted" in PRESEED.read_text(), (
        "the installer's answer is never copied into the target, so the "
        "first-boot unit would find nothing and do nothing")


@pytest.mark.skipif(not HAS_INSTALLER, reason="this edition is installed by Calamares")
def test_the_installed_system_has_somewhere_to_update_from():
    """Without this the whole feature is theatre -- and so is the operator's own
    `apt upgrade`, and so is the unattended-upgrades that ships installed."""
    p = PRESEED.read_text()
    assert "apt-setup/use_mirror boolean true" in p
    assert "deb.debian.org" in p
    assert "security" in p and "updates" in p


@pytest.mark.skipif(not HAS_INSTALLER, reason="this edition is installed by Calamares")
def test_the_installation_media_is_not_left_as_an_apt_source():
    """A frozen snapshot that shadows the mirror, and makes apt stop and ask
    for a disc nobody kept, on a server, years later."""
    assert "apt-setup/cdrom/set-first boolean false" in PRESEED.read_text()


# ---- the Calamares half (Workstation only) -------------------------------
@pytest.mark.skipif(HAS_INSTALLER, reason="this edition asks during the install")
def test_the_answer_ships_in_the_image_when_there_is_nothing_to_ask_with():
    """Calamares has no debconf boolean, and adding a custom installer page for
    one checkbox is not worth risking a working installer. So the request ships
    in the image as a PRODUCT DECISION -- which is a different thing from an
    unanswered question, and is why refresh-system's "absence means do not"
    rule does not strand this edition doing nothing forever."""
    want = CHROOT / "etc/sysible/updates.wanted"
    assert want.is_file(), (
        "nothing answers the update question on an edition that cannot ask it, "
        "so the unit would run and do nothing on every Workstation")
    assert want.read_text().strip(), "the shipped answer is empty, which reads as 'no'"
    assert want.stat().st_size > 0
