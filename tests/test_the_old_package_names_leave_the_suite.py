"""The old cross-edition package names must leave the published suite.

The CLI, artwork, branding and release packages once shipped under one generic
name from BOTH editions, so whichever published last owned the name and an
upgrade on a Workstation could pull Server's artwork over it. They were renamed
to sysible-<edition>-*, each declaring Provides/Conflicts/Replaces for the old
name -- which repairs every machine that UPGRADES and does nothing at all for a
fresh install.

The reason is in scripts/aptly-state.sh: the aptly database is RESTORED from the
bucket on every publish and `aptly repo add` adds to it, so the last
cross-edition build of each old name sits in the index for ever. `apt install
sysible-cli` on a new machine still resolved to it.

THE QUERY FORM IS THE WHOLE TEST. `aptly repo remove <suite> sysible-cli` matches
every package that PROVIDES that name, which is now both editions' real CLI.
Measured against aptly 1.5.0, three packages in a scratch repo:

    aptly repo remove r sysible-cli             -> 3 removed, archive emptied
    aptly repo remove r 'Name (= sysible-cli)'  -> 1 removed, the old one

So the obvious spelling deletes the package every machine installs, from a live
archive, and reports success doing it.
"""
import re
from pathlib import Path

import pytest

SCRIPT = (Path(__file__).resolve().parents[1] / "scripts" / "publish-repo.sh").read_text(
    encoding="utf-8")
RETIRED = ("sysible-cli", "sysible-artwork", "sysible-branding", "sysible-release")


def _code():
    """The script without its comments -- which quote the dangerous spelling."""
    return "\n".join(l for l in SCRIPT.split("\n") if not l.lstrip().startswith("#"))


def test_the_retired_names_are_listed():
    m = re.search(r'^RETIRED_PACKAGES="([^"]*)"', SCRIPT, re.M)
    assert m, "nothing names the packages being retired"
    assert set(m.group(1).split()) == set(RETIRED), m.group(1)


def test_the_removal_matches_the_name_and_not_what_provides_it():
    code = _code()
    assert 'aptly repo remove "$SUITE" "Name (= $_pkg)"' in code, (
        "the removal does not use the Name (= ...) form. A bare package name "
        "matches everything that Provides it, which is both editions' real "
        "packages -- it empties the archive and reports success")
    bare = re.search(r'aptly repo remove "\$SUITE" "\$_pkg"', code)
    assert not bare, "the removal uses the bare name, which is the destructive form"


def test_it_runs_before_the_packages_are_added():
    code = _code()
    assert "retire_old_names || return 1" in code, "nothing calls the retirement"
    assert code.index("retire_old_names || return 1") < code.index("aptly repo add"), (
        "the retirement runs after the add, so a name re-added this run is removed "
        "again and the suite loses the package it just published")


def test_a_failed_removal_is_not_swallowed():
    """`|| true` here would turn a half-retired archive into a silent success,
    which is the failure mode this whole file exists to prevent."""
    fn = SCRIPT.split("retire_old_names() {", 1)[1].split("\n}", 1)[0]
    assert "|| true" not in fn, f"the removal ignores its own failure:\n{fn}"
    assert "|| return 1" in fn, "a failed removal does not stop the publish"


@pytest.mark.parametrize("pkg", RETIRED)
def test_nothing_in_this_tree_still_builds_the_retired_name(pkg):
    """If a rename were reverted, retiring the name would delete the package this
    edition actually ships rather than an obsolete one.

    Read from debian/control, not from the directory name: the directories kept
    their original names (packages/sysible-cli/ still holds the CLI) and only the
    Package: field was renamed, which is what apt resolves."""
    root = Path(__file__).resolve().parents[1]
    built = []
    for control in sorted((root / "packages").glob("*/debian/control")):
        m = re.search(r"^Package:\s*(\S+)", control.read_text(encoding="utf-8"), re.M)
        if m:
            built.append(m.group(1))
    assert built, "no packages/*/debian/control files found"
    assert pkg not in built, (
        f"{pkg} is still built by this tree, so retiring it from the suite would "
        f"remove a current package. Built here: {built}")


@pytest.mark.parametrize("pkg", RETIRED)
def test_a_renamed_package_still_takes_over_from_it(pkg):
    """The retirement only removes the old build; Replaces/Provides is what makes
    an upgrade land. Both halves have to be true or a machine is left stranded."""
    root = Path(__file__).resolve().parents[1]
    texts = [c.read_text(encoding="utf-8")
             for c in sorted((root / "packages").glob("*/debian/control"))]
    assert any(re.search(rf"^Replaces:.*\b{re.escape(pkg)}\b", t, re.M) for t in texts), (
        f"nothing declares Replaces: {pkg}, so an installed machine keeps the old "
        f"package after it leaves the suite")
    assert any(re.search(rf"^Provides:.*\b{re.escape(pkg)}\b", t, re.M) for t in texts), (
        f"nothing Provides: {pkg}, so anything depending on that name breaks")
