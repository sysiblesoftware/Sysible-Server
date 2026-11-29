"""The build and refresh-system must install vendor tools with the SAME code.

helm, tofu, k9s, eza, sops, the twelve Tier B tools, kubectx, kubens and uv are
binaries in /usr/local/bin. apt does not own them, so `apt full-upgrade` on a
running machine cannot move any of them: without a shared installer they stay
at the version the ISO shipped until somebody installs a new ISO.

refresh-system used to say exactly that and stop, and the comment explaining
why was honest about the real reason -- updating them meant a SECOND copy of
the verify-and-fail-closed logic, and that logic is the part this project has
already got wrong twice. k9s once shipped an UNVERIFIED binary whenever its
checksum file could not be fetched, beneath a comment promising it would not.

So the logic now lives in exactly one file, which both callers execute. These
tests guard that arrangement, because it is the kind that decays by someone
adding "just one" download back into the hook.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
LB = ROOT / "live-build"
INSTALLER = LB / "config/includes.chroot/usr/lib/sysible/install-vendor-tools"
HOOK = LB / "config/hooks/normal/8000-sysible-vendor-tools.hook.chroot"
VERIFY = LB / "config/hooks/normal/9500-sysible-verify.hook.chroot"
REFRESH = LB / "config/includes.chroot/usr/lib/sysible/refresh-system"


def _code(path):
    """Shell with comments dropped and continuations joined.

    Both matter. This file explains itself at length, so its prose contains
    every string its code does -- a substring scan over the raw text passes
    against code that has been commented out. And a guard written across a `\\`
    continuation is invisible to anything reading physical lines.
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


def test_the_shared_installer_is_shipped_and_executable():
    assert INSTALLER.is_file(), (
        "%s does not exist. Both the build and refresh-system execute it by "
        "absolute path; without it the build fails closed and a running "
        "machine can never update its vendor binaries." % INSTALLER)
    mode = INSTALLER.stat().st_mode & 0o777
    assert mode & 0o111, (
        "%s is not executable (mode %o). live-build preserves the mode from "
        "includes.chroot, so it would land in the image unrunnable." % (INSTALLER, mode))


def test_there_is_exactly_one_definition_of_the_verifier():
    """THE INVARIANT THIS WHOLE ARRANGEMENT EXISTS FOR.

    Two copies of verify_sha256 is the failure mode, not a style problem: the
    copies drift, and the one that drifts is the one that stops failing closed.
    """
    defs = []
    for f in sorted(LB.rglob("*")):
        if not f.is_file():
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for m in re.finditer(r"^verify_sha256\s*\(\)\s*\{", text, re.M):
            defs.append(str(f.relative_to(ROOT)))
    assert defs == [str(INSTALLER.relative_to(ROOT))], (
        "verify_sha256 must be defined in exactly one place, the shared "
        "installer. Found it in: %s" % (defs or "nowhere at all"))


def test_the_build_hook_calls_the_shared_installer():
    code = _code(HOOK)

    # MENTIONING THE PATH IS NOT CALLING IT, and the first version of this test
    # could not tell the difference. Replacing the invocation line with
    # `: # removed` left the path in the VENDOR_INSTALLER= assignment and in the
    # `[ ! -x ... ]` guard, so a substring scan still found it and this test
    # still passed -- against a hook that installs no vendor tools at all, which
    # is the worst single failure it is here to catch.
    #
    # So: look for a line whose COMMAND is the installer.
    invocations = [
        l for l in code.splitlines()
        if re.match(r'\s*(sh\s+)?"?\$?\{?'
                    r'(VENDOR_INSTALLER|/usr/lib/sysible/install-vendor-tools)'
                    r'\}?"?(\s+\S.*)?\s*$', l)
    ]
    assert invocations, (
        "the build hook never EXECUTES the shared installer (the path may still "
        "appear in an assignment or an -x check). The image would ship with no "
        "helm, tofu, sops, trivy, stern, kustomize, argocd, flux or the rest.\n"
        "Lines mentioning it: %s"
        % [l for l in code.splitlines() if "install-vendor-tools" in l or "VENDOR_INSTALLER" in l])

    # And fail closed on a missing installer rather than silently skipping
    # twenty tools.
    assert re.search(r"-x\s+\"?\$?\{?VENDOR_INSTALLER"
                     r"|-x\s+/usr/lib/sysible/install-vendor-tools", code), (
        "the hook does not check the installer is executable before running it")
    assert "exit 1" in code, "the hook has no failure path at all"


def test_the_build_hook_no_longer_downloads_tools_itself():
    """A download back in the hook is how the two paths diverge again."""
    code = _code(HOOK)
    offenders = [l for l in code.splitlines()
                 if re.search(r"-o\s+/tmp/|-o\s+/usr/local/bin/", l)]
    assert not offenders, (
        "the build hook downloads artifacts again: %s. Those belong in the "
        "shared installer, or refresh-system will not update them." % offenders)


def test_refresh_system_runs_the_same_installer():
    code = _code(REFRESH)
    assert "/usr/lib/sysible/install-vendor-tools" in code, (
        "refresh-system does not run the shared installer, so a full-upgrade "
        "still leaves every vendor binary at the shipped version")


def test_a_failed_refresh_cannot_break_a_first_boot():
    """refresh-system runs from a first-boot unit. The installer is fail-closed,
    so the worst case is 'some tools not updated' -- which must not escalate
    into a failed boot or a machine with no platform."""
    code = _code(REFRESH)
    block = code[code.index("install-vendor-tools"):]
    head = block[:400]
    assert ("if /usr/lib/sysible/install-vendor-tools" in code
            or "else" in head), (
        "refresh-system does not handle a non-zero exit from the installer; on "
        "a flaky network the first boot would fail instead of carrying on")


def test_the_verify_hook_requires_the_installer_in_the_image():
    code = _code(VERIFY)
    assert "install-vendor-tools" in code, (
        "9500 does not assert the shared installer is in the image. It is only "
        "needed after install, by refresh-system, so nothing else would notice "
        "it missing -- the tools would simply be frozen forever.")


def test_the_installer_does_not_depend_on_apt():
    """It runs on a live machine while refresh-system holds the dpkg lock."""
    code = _code(INSTALLER)
    # Match apt as a COMMAND, not the word. The first version used \bapt\b and
    # flagged an echo that says "binaries with no apt repo" -- the same mistake
    # as every substring scan in this suite: this project's prose contains every
    # string its code does.
    bad = [l for l in code.splitlines()
           if re.search(r"(^|[;&|]\s*|\|\|\s*|&&\s*)\s*(apt-get|apt|aptitude|dpkg)\s+\S", l)]
    assert not bad, (
        "the shared installer calls apt: %s. refresh-system runs it right "
        "after its own apt full-upgrade, and a second apt would contend for "
        "the dpkg lock." % bad)


def test_the_installer_can_be_pointed_at_either_architecture():
    """One runner must be able to check both. Asset names differ per project
    (trivy Linux-64bit, act x86_64, gitleaks x64), so an arm64-only naming
    error otherwise surfaces 21 minutes into a build."""
    code = _code(INSTALLER)
    assert "SYSIBLE_VENDOR_ARCH" in code, (
        "the installer cannot be pointed at another architecture, so the "
        "dry-run can only ever check the runner's own")
    assert re.search(r"ARCH=\$\{SYSIBLE_VENDOR_ARCH:-\$\(dpkg --print-architecture\)\}", code), (
        "the override must DEFAULT to the machine's architecture, or the build "
        "chroot and refresh-system would depend on an env var being set")


def test_every_path_the_dryrun_greps_actually_exists():
    """A hardcoded path that has moved makes a check pass while checking nothing.

    This is not hypothetical and it is not rare. The dry-run's eza step read
    eza_ver and the per-architecture sha256 out of the build hook. eza moved
    into the shared installer with every other download, so the grep returned
    nothing, the version was empty, and the step failed on a malformed URL
    (run #9) -- the lucky outcome. Had it been a grep whose EMPTY result still
    satisfied an `if`, the pin would simply have stopped being checked, and
    nothing anywhere would have said so.

    So: every live-build path the workflow names must exist.
    """
    wf = ROOT / ".github/workflows/vendor-dryrun.yml"
    assert wf.is_file(), "the dry-run workflow is gone"
    text = wf.read_text(encoding="utf-8")

    missing = []
    for m in re.finditer(r"live-build/[A-Za-z0-9._/-]+", text):
        rel = m.group(0).rstrip(".,'\"")
        if not (ROOT / rel).exists():
            missing.append(rel)
    assert not missing, (
        "the dry-run references live-build paths that do not exist: %s. A grep "
        "against a moved file returns nothing and checks nothing."
        % sorted(set(missing)))


def test_the_dryrun_reruns_the_installer_to_prove_it_is_idempotent():
    """refresh-system runs it on every first boot, and an operator can run it
    by hand. A one-shot installer would make the update path a single use."""
    wf = (ROOT / ".github/workflows/vendor-dryrun.yml").read_text(encoding="utf-8")
    runs = re.findall(r'sh -eu "\$INST"', wf)
    assert len(runs) >= 2, (
        "the dry-run executes the installer %d time(s). It must run it twice, "
        "because refresh-system re-runs it on a machine that already has every "
        "tool installed." % len(runs))
