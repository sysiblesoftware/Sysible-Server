"""One apt suite, so every package name in it has to mean one thing.

Sysible Server and Sysible Workstation both publish into sysible-stable, from
the same aptly database, and both built packages called sysible-cli,
sysible-artwork, sysible-branding and sysible-release -- with DIFFERENT contents
in each edition. apt serves the highest version of a name, so whichever edition
tagged a release last won for both. Workstation's artwork (0.1.8) and branding
(0.1.3) outranked Server's (0.1.4, 0.1.1), which means a Server host running
`apt upgrade` was being handed Workstation's wallpapers and branding.

It also made the CLI unshippable. install-sysible's fix for a SLOP install also
standing up three separate stacks (4015eaf) never bumped debian/changelog, and
there was no version to bump it to that did not hand one edition's CLI to the
other.

The meta packages already showed the way out: one source, sysible-meta, building
sysible-server here and sysible-workstation there. The four others now follow
it. Each Provides the old generic name, so anything still asking for it resolves,
and Conflicts against that virtual name -- which, by policy, conflicts with every
provider of it -- so the two editions' copies can never be co-installed.

These checks are per-repository, because a test can only see its own tree. Each
edition asserting that it owns its own names is enough: if both do, no name is
shared.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ROOT / "packages"
EDITION = "server"

# The names that used to be published by BOTH editions with different payloads.
FORMERLY_SHARED = {"sysible-cli", "sysible-artwork", "sysible-branding", "sysible-release"}


def _control(pkgdir):
    return (pkgdir / "debian" / "control").read_text(encoding="utf-8")


def _binaries(pkgdir):
    return re.findall(r"^Package: (\S+)$", _control(pkgdir), re.M)


def _field(pkgdir, name):
    m = re.search(rf"^{name}: (.+)$", _control(pkgdir), re.M)
    return m.group(1).strip() if m else None


def _pkgdirs():
    return sorted(d for d in PACKAGES.iterdir() if (d / "debian" / "control").exists())


def test_there_are_packages_to_check():
    assert _pkgdirs(), f"no packages with debian/control under {PACKAGES}"


@pytest.mark.parametrize("pkgdir", _pkgdirs(), ids=lambda d: d.name)
def test_no_package_publishes_a_formerly_shared_name(pkgdir):
    for b in _binaries(pkgdir):
        assert b not in FORMERLY_SHARED, (
            f"{pkgdir.name} publishes {b!r}, a name the other edition also publishes "
            "with different contents into the same sysible-stable suite. apt serves "
            "the highest version of a name, so one edition's package would be "
            f"installed on the other's hosts. Name it sysible-{EDITION}-* and have it "
            f"Provide/Conflict/Replace {b!r}."
        )


@pytest.mark.parametrize("pkgdir", _pkgdirs(), ids=lambda d: d.name)
def test_a_renamed_package_still_satisfies_and_displaces_the_old_name(pkgdir):
    """Provides keeps old dependencies resolvable; Replaces lets the new package
    take the old one's files; Conflicts (against the virtual name, so against
    every provider of it) stops the two editions co-installing."""
    bins = _binaries(pkgdir)
    renamed = [b for b in bins if b.startswith(f"sysible-{EDITION}-")]
    if not renamed:
        pytest.skip(f"{pkgdir.name} publishes {bins}, none of them edition-renamed")
    old = "sysible-" + renamed[0].split(f"sysible-{EDITION}-", 1)[1]
    for field in ("Provides", "Conflicts", "Replaces"):
        val = _field(pkgdir, field)
        assert val and old in val, (
            f"{pkgdir.name} ({renamed[0]}) has {field}={val!r}; it must list {old!r}. "
            "Without Provides, anything still depending on the old name breaks; "
            "without Replaces, dpkg refuses to overwrite the old package's files; "
            "without Conflicts, both editions' copies can be installed at once."
        )


@pytest.mark.parametrize("pkgdir", _pkgdirs(), ids=lambda d: d.name)
def test_the_changelog_and_control_agree_on_the_source_name(pkgdir):
    """dpkg-buildpackage reads the source name from the changelog and the binary
    names from control. If a rename touches one and not the other the build
    fails at `dpkg-source --before-build`, which is a confusing place to find out."""
    src = _field(pkgdir, "Source")
    head = (pkgdir / "debian" / "changelog").read_text(encoding="utf-8").splitlines()[0]
    assert head.split(" ", 1)[0] == src, (
        f"{pkgdir.name}: changelog says {head.split(' ', 1)[0]!r}, control says "
        f"Source: {src!r}"
    )


def test_the_meta_package_depends_on_the_edition_named_packages():
    """This is what actually moves an installed host across. Depending on the old
    shared name would resolve to whichever edition's build is in the suite, which
    is the bug."""
    meta = PACKAGES / "sysible-meta"
    deps = _field(meta, "Depends") or ""
    # Depends is a continued field; read the whole block.
    txt = _control(meta)
    block = re.search(r"^Depends:(.*?)(?=^\S+:)", txt, re.M | re.S)
    body = block.group(1) if block else deps
    listed = {t.strip().split()[0] for t in body.replace("\n", " ").split(",") if t.strip()
              and not t.strip().startswith("#")}
    for shared in FORMERLY_SHARED:
        assert shared not in listed, (
            f"the meta package still depends on {shared!r}. On a host with both "
            "editions' builds in the suite that resolves to whichever version is "
            f"higher. Depend on sysible-{EDITION}-{shared.split('sysible-')[1]} instead."
        )


def test_the_installer_fix_got_a_version_that_apt_can_deliver():
    """4015eaf fixed install-sysible and left the version at 0.3.2 -- the version
    already published -- so dpkg had no reason to replace it and every installed
    machine kept the broken installer. The fix is only shipped once the version
    moves."""
    head = (PACKAGES / "sysible-cli" / "debian" / "changelog").read_text(
        encoding="utf-8").splitlines()[0]
    ver = re.search(r"\(([^)]+)\)", head).group(1)
    assert ver != "0.3.2", (
        "the CLI is still at 0.3.2, the version in sysible-stable. apt will not "
        "replace a package with the same version, so the install-sysible fix "
        "cannot reach an installed host."
    )
