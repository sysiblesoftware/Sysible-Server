"""THE RULE: the ISO ships no app software, only the command that clones it.

Stated by the operator, twice, the second time in capitals:

    "There should not be ANY APPS associated with ISOs."
    "TELL ME YOU UNDERSTAND THAT THERE SHOULD NOT BE ANY APP CONTAINER IMAGES OR
     APP SOFTWARE EXCEPT COMMANDS TO GIT CLONE WHATEVER APP IS SELECTED DURING
     THE INSTALLATION."

and the reason, in their words:

    "This is so the ISOs don't get stale during updates."

Which is exactly right. A baked-in app is wrong the moment that app changes: a
one-line fix would mean a forty-minute rebuild, and every ISO ever handed out
would install something old. Cloning at install time means the apps are current
on the day you install, not the day the image was cut.

WHY THIS FILE EXISTS BESIDE THE CI STEP. The build-time guard is the thing that
actually stops a release, but it runs in CI, forty minutes in, and only on a
build. This runs in the suite, in milliseconds, and checks the same rule -- so a
payload is caught by whoever adds it rather than by the operator noticing a
release note.

It also pins the guard's REACH. The CI step used to check two hard-coded paths,
usr/share/sysible/app-images and opt/sysible-src, which enforces where a payload
last appeared rather than the rule itself: the next one under a different name
would have sailed through.
"""
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "live-build/config"
OVERLAYS = [CONFIG / "includes.chroot", CONFIG / "includes.binary"]

# The shape of app software, under any name.
PAYLOAD_GLOBS = ("*.tar", "*.tar.gz", "*.tgz", "docker-compose*.yml", "compose*.yaml",
                 "Dockerfile*", "package.json", "package-lock.json",
                 "requirements*.txt", "*.whl")


def test_no_app_payload_ships_in_the_image():
    found = []
    for base in OVERLAYS:
        if not base.is_dir():
            continue
        for pat in PAYLOAD_GLOBS:
            found += [str(p.relative_to(ROOT)) for p in base.rglob(pat) if p.is_file()]
        for name in ("opt/sysible-src", "usr/share/sysible/app-images"):
            if (base / name).exists():
                found.append(str((base / name).relative_to(ROOT)))
    assert not found, (
        "app software is being baked into the ISO:\n  " + "\n  ".join(sorted(found))
        + "\nThe ISO ships the OS and its dependencies; install-sysible clones the "
          "apps selected during installation.")


def test_what_app_related_things_DO_ship_are_only_commands():
    """The permitted exception, pinned so it stays an exception: the installer's
    question, and the scripts that act on the answer. These are commands. None
    of them is an app."""
    allowed = {
        "usr/lib/sysible/install-selected-apps": "runs install-sysible on the selection",
        "usr/local/bin/sysible-hint": "tells you at login how the clone went",
        "sysible-ask-tools": "asks which apps to set up",
        "sysible-tools.templates": "the debconf text for that question",
    }
    referring = set()
    for base in OVERLAYS:
        if not base.is_dir():
            continue
        for p in base.rglob("*"):
            if not p.is_file():
                continue
            try:
                body = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if "install-sysible" in body or "git clone" in body:
                referring.add(str(p.relative_to(base)))
    unexpected = {r for r in referring
                  if not any(r.endswith(a) for a in allowed)}
    assert not unexpected, (
        "something new in the image refers to cloning or installing an app:\n  "
        + "\n  ".join(sorted(unexpected))
        + "\nIf that is a legitimate command, add it to `allowed` with a reason. "
          "If it is app software, it does not belong in the ISO.")


def test_the_build_guard_enforces_the_rule_and_not_two_paths():
    """The CI step is what stops a release, so it must still be the broad check
    and not quietly narrow back to the two paths a payload happened to use."""
    wf = yaml.safe_load((ROOT / ".github/workflows/iso.yml").read_text(encoding="utf-8"))
    steps = wf["jobs"]["iso"]["steps"]
    guard = next((s for s in steps if "no app payload" in (s.get("name") or "")), None)
    assert guard is not None, (
        "the no-app-payload step is gone from the ISO workflow -- nothing stops a "
        "release that bakes an app in")
    run = guard["run"]
    assert "find" in run, \
        "the guard no longer searches the tree, so a payload under a new name would pass"
    for pat in ("*.tar", "Dockerfile", "docker-compose"):
        assert pat in run, f"the guard no longer looks for {pat}"
    assert "exit 1" in run, "the guard no longer fails the build"


def test_the_installer_still_offers_to_clone_something():
    """The other half of the rule. 'No apps in the ISO' is only right because the
    installer asks and then clones; without the question this would just be an
    ISO that installs nothing."""
    ask = (CONFIG / "includes.binary/sysible-ask-tools").read_text(encoding="utf-8")
    assert "db_input critical sysible/apps" in ask, \
        "the installer no longer asks which apps to set up"
    runner = (CONFIG / "includes.chroot/usr/lib/sysible/install-selected-apps").read_text(encoding="utf-8")
    assert "install-sysible" in runner, \
        "nothing hands the selection to the installer that does the cloning"


# ---------------------------------------------- and the dependencies ship too
def test_the_image_already_has_everything_install_sysible_would_otherwise_fetch():
    """THE OTHER HALF OF THE RULE:

        "install-sysible should only git clone sysible applications, not their
         dependencies. Their dependencies should already be on the ISOs"

    install-sysible is published through apt as well, so it can land on a
    machine that is not a Sysible one -- and there it HAS to be able to apt-get
    a container runtime, or it cannot do anything at all. Those paths are a
    fallback for that case and must never fire here.

    They do not fire here only because the image already carries what they would
    install. That is a guarantee worth checking rather than a coincidence worth
    assuming: drop docker-compose-plugin from the image and the fallback quietly
    becomes live, the install starts reaching the network for a dependency, and
    nothing says so.

    The package names are read out of install-sysible itself, so adding a
    dependency there without adding it to the image fails here."""
    installer = (ROOT / "packages/sysible-cli/install-sysible").read_text(encoding="utf-8")
    wanted = set()
    for m in re.finditer(r"^\s*(?:if\s+)?_apt ([a-z0-9.\-_ ]+?)(?:;|\s*\|\||\s*$)",
                         installer, re.M):
        wanted |= {w for w in m.group(1).split() if w}
    assert wanted, "no _apt calls found in install-sysible — re-derive this guard"

    # What the image installs, from the vendor-tool hook and the package list.
    ships = (CONFIG / "hooks/normal/8000-sysible-vendor-tools.hook.chroot").read_text(encoding="utf-8")
    ships += (CONFIG / "package-lists/sysible.list.chroot").read_text(encoding="utf-8")

    # podman/docker-compose are the SECOND fallback, for a host with no docker
    # repo at all; the image ships the docker-ce line, so those never apply.
    alternatives = {"podman", "podman-docker", "docker-compose", "containerd.io"}
    missing = sorted(p for p in wanted
                     if p not in alternatives and not re.search(rf"\b{re.escape(p)}\b", ships))
    assert not missing, (
        "install-sysible can apt-get these, and the ISO does not ship them:\n  "
        + "\n  ".join(missing)
        + "\nOn a Sysible machine that turns a clone-only install into one that "
          "fetches dependencies over the network.")


def test_the_build_refuses_an_image_without_a_container_runtime():
    """And the verify hook already fails the build if the runtime or compose is
    missing, so the test above cannot be satisfied by a package list that lies."""
    hook = (CONFIG / "hooks/normal/9500-sysible-verify.hook.chroot").read_text(encoding="utf-8")
    assert "no compose implementation in the image" in hook, \
        "the build no longer fails when the image has no compose"
    assert "docker-compose-plugin is not installed" in hook, \
        "the build no longer checks the compose plugin is really installed"
