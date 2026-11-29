"""Every tool fetched via api.github.com needs a pinned fallback.

Workstation ISO run #86 died nine minutes in:

    == GitHub-release binaries ==
    k9s ok (sha256 verified)
    eza ok
    curl: (22) The requested URL returned error: 403
    ERROR: no published sops release for linux.amd64.
    E: config/hooks/normal/8000-sysible-vendor-tools.hook.chroot failed

api.github.com allows 60 unauthenticated requests an hour PER IP, and GitHub
Actions runners share addresses — so a 403 there is routine, not exceptional.
The same 403 appears twice more in that log, against helm and against opentofu,
and neither stopped the build: each pins a known-good version and falls back to
it. powershell does too. sops was the only one of the four that did not.

So the bug was never sops being unavailable. sops was fine; the API in front of
it was rate-limited, and one of four call sites had no answer for that. The
pattern existed and one place did not follow it — which is the same shape as
almost everything else this QA sweep turned up.

This test is the guard that makes the pattern enforceable rather than
remembered. It reads the hook, finds every api.github.com fetch, and requires
each to have a fallback on the very next lines. A fifth tool added later fails
here until it has one.
"""
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
class _VendorSource:
    """The vendor install is TWO files now, and every scan here wants both.

    The download-and-verify logic moved out of the build hook into
    live-build/config/includes.chroot/usr/lib/sysible/install-vendor-tools, so
    that refresh-system can run the SAME installer on a live machine rather than
    carry a second copy of fail-closed verification -- the copy this project has
    already got wrong twice.

    The text did not change, it just lives in two places. That matters here
    because a scan still reading only the hook would find no downloads at all,
    and several of these tests would then check nothing while still passing.
    (The artifact test asserts its parse is non-empty for exactly this reason.)
    """

    def __init__(self, *paths):
        self._paths = paths

    def read_text(self, *a, **k):
        return "\n".join(p.read_text(*a, **k) for p in self._paths)

    def exists(self):
        return all(p.exists() for p in self._paths)

    def is_file(self):
        return all(p.is_file() for p in self._paths)

    def __fspath__(self):
        return str(self._paths[0])

    def __str__(self):
        return " + ".join(str(p) for p in self._paths)


HOOK = _VendorSource(
    ROOT / "live-build/config/hooks/normal/8000-sysible-vendor-tools.hook.chroot",
    ROOT / "live-build/config/includes.chroot/usr/lib/sysible/install-vendor-tools",
)


def _api_fetches():
    """[(lineno, varname, following_lines)] for each api.github.com fetch."""
    lines = HOOK.read_text(encoding="utf-8").splitlines()
    out = []
    for i, line in enumerate(lines):
        if "api.github.com/repos/" not in line:
            continue
        m = re.match(r"\s*([A-Za-z_][A-Za-z_0-9]*)=\$\(", line)
        if not m:
            continue                       # not a capture — nothing to fall back to
        out.append((i + 1, m.group(1), lines[i:i + 30]))
    return out


def _fallback_guards(following):
    """{var: line} for every `[ -n "$var" ] || var=...` in these lines."""
    out = {}
    for l in following:
        m = re.search(r'\[\s*-n\s+"\$([A-Za-z_][A-Za-z_0-9]*)"\s*\]\s*\|\|\s*'
                      r'([A-Za-z_][A-Za-z_0-9]*)=(\S+)', l)
        if m and m.group(1) == m.group(2) and m.group(3):
            out[m.group(1)] = l.strip()
    return out


def _derived_from(var, following):
    """Vars assigned from $var in these lines -- the Tier B shape.

    Tier B does not guard its tag directly. It derives a version from it and
    guards THAT against the table's own pin:

        _tb_tag=$($CURL ".../releases/latest" ...)
        V=$(printf '%s' "${_tb_tag:-}" | grep -oE '[0-9]+\.[0-9]+...')
        [ -n "$V" ] || V="$_tb_pin"

    That is a correct fallback -- a 403 lands on the pinned version in the
    table -- so the check has to follow the data, not insist on one spelling.
    """
    out = set()
    for l in following:
        m = re.match(r"\s*([A-Za-z_][A-Za-z_0-9]*)=", l)
        if m and ("$" + var) in l or (m and ("${" + var) in l):
            if m.group(1) != var:
                out.add(m.group(1))
    return out


# pwsh_ver USED TO BE HERE and is deliberately gone. PowerShell no longer asks
# api.github.com anything: it is installed by apt from Microsoft's signed prod
# repo, so there is no tag to resolve and nothing to fall back to. An entry for
# it would now fail for the right reason, which is why the list below is
# discovered rather than written down.
ALWAYS_PRESENT = {"helm_ver", "tofu_ver", "sops_ver"}


def test_the_hook_still_fetches_through_that_api():
    """Guards the rest: if nothing matches, the test below proves nothing."""
    fetches = _api_fetches()
    assert len(fetches) >= 4, (
        "only %d api.github.com fetches found — the scan has stopped working, "
        "not the hook stopped using the API" % len(fetches))
    names = {v for _, v, _ in fetches}
    assert ALWAYS_PRESENT <= names, (
        "these resolve their version through the API and must still be found: "
        "%s. Found: %s" % (sorted(ALWAYS_PRESENT - names), sorted(names)))


@pytest.mark.parametrize(
    "lineno,var", [(l, v) for l, v, _ in _api_fetches()],
    ids=[v for _, v, _ in _api_fetches()])
def test_every_api_fetch_has_a_pinned_fallback(lineno, var):
    """A 403 must pick a known-good version, not kill the build.

    DISCOVERED, NOT LISTED. This was parametrized over four hardcoded names,
    and that is precisely how three uncovered fetches got in: _tb_tag, _kx_tag
    and _uv_tag were all added later, none of them appeared in the list, and
    the test went on passing while saying nothing about them. (All three do in
    fact have fallbacks -- but nothing here was checking.) Parametrizing over
    what the scan finds means a fetch added tomorrow is covered the moment it
    exists.
    """
    following = None
    for ln, v, f in _api_fetches():
        if ln == lineno and v == var:
            following = f
            break
    assert following is not None, "scan no longer finds %s at line %d" % (var, lineno)

    guards = _fallback_guards(following)
    if var in guards:
        return

    for d in _derived_from(var, following):
        if d in guards:
            return

    pytest.fail(
        "%s (line %d) has no pinned fallback, directly or on anything derived "
        "from it. api.github.com is rate-limited per IP and Actions runners "
        "share addresses, so this WILL return 403 and the build will fail on a "
        "tool that was perfectly available.\n\n"
        "Either guard it directly:\n"
        '    [ -n "$%s" ] || %s=<known-good>\n'
        "or guard what you derive from it, as the Tier B table does:\n"
        '    [ -n "$V" ] || V="$_tb_pin"\n\n'
        "Guards found nearby: %s\nBlock was:\n%s"
        % (var, lineno, var, var, sorted(guards), "\n".join(following)[:600]))


def test_the_sops_fallback_points_at_a_real_asset():
    """The fallback is only worth having if it resolves to something real.

    RESTRUCTURED WITH THE CODE IT CHECKS. This used to look for a whole pinned
    URL in a single `sops_url="..."` assignment, because that is how the hook
    was written: it scraped a download URL out of the API response and
    installed it with no verification at all. The install now resolves a
    VERSION the way helm, opentofu and powershell already did, and builds the
    asset URL and the checksums URL from it -- so the thing to check is that
    the pinned version and the asset name are built from the same tag.

    Confirmed upstream rather than assumed: v3.13.3 publishes
    sops-v3.13.3.linux.amd64, sops-v3.13.3.linux.arm64 and
    sops-v3.13.3.checksums.txt (vendor-probe.yml run #1).
    """
    src = HOOK.read_text(encoding="utf-8")
    m = re.search(r'\[\s*-n\s+"\$sops_ver"\s*\]\s*\|\|\s*sops_ver=(v[0-9.]+)', src)
    assert m, "no pinned sops version found"
    tag = m.group(1)

    base = re.search(r'sops_base="([^"]+)"', src)
    asset = re.search(r'sops_asset="([^"]+)"', src)
    assert base and asset, "the sops URL is no longer built from a base and an asset"
    assert "getsops/sops/releases/download" in base.group(1), base.group(1)
    assert "${sops_ver}" in base.group(1), (
        "the base URL does not follow the resolved version, so the API's answer "
        "and the download would disagree: %s" % base.group(1))
    assert "${sops_ver}" in asset.group(1) and "${ARCH}" in asset.group(1), (
        "the asset name hardcodes a version or an architecture instead of "
        "following the resolved ones: %s" % asset.group(1))
    assert asset.group(1).startswith("sops-"), asset.group(1)


def test_the_sops_download_is_verified_before_it_is_installed():
    """The reason the block above was restructured at all.

    sops was downloaded straight into /usr/local/bin with no checksum and no
    signature -- the SECRETS tool, in the one file whose stated rule is that it
    "must never install a binary that was NOT verified", while every other
    binary in it fails closed. Upstream publishes a checksums file beside the
    release, so there was never a reason for the exception.
    """
    src = HOOK.read_text(encoding="utf-8")
    code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
    assert "-o /usr/local/bin/sops" not in code, (
        "sops is downloaded straight onto its executable path again, so there "
        "is no point at which it could be verified")
    assert re.search(r"verify_sha256\s+/tmp/sops\s+\S*checksums", code), (
        "the sops download is not checked against upstream's checksums file")


def test_the_api_is_still_tried_first():
    """The pin is a fallback, not a replacement: pinning outright would quietly
    freeze these tools at whatever version somebody last edited in."""
    src = HOOK.read_text(encoding="utf-8")
    # Scoped to the SOPS block. The first version indexed the whole file for
    # "releases/download/v", which finds opentofu's download URL a few dozen
    # lines earlier — so it compared two unrelated positions and failed on
    # correct code.
    api_at = src.index("api.github.com/repos/getsops/sops")
    # The pin is a VERSION now, not a whole URL, so that is what to locate.
    pin_at = re.search(r'\[\s*-n\s+"\$sops_ver"\s*\]\s*\|\|\s*sops_ver=', src).start()
    assert api_at < pin_at, "the pinned version is used before the API is consulted"


def test_the_comment_does_not_still_call_them_best_effort():
    """k9s, eza and sops are REQUIRED — a build failure when missing. A comment
    saying the opposite is what somebody reads before deciding a red build is
    harmless."""
    src = HOOK.read_text(encoding="utf-8")
    # The whole file, not a window anchored on "# GitHub-release binaries".
    # There are TWO such comments — one at the top of the hook describing the
    # file, and the one above these three tools — and the first version
    # anchored on the top one, so its 700-character window never reached the
    # text it was checking. It passed against a hook that still said the
    # opposite. A window has to be anchored on something unique or not used.
    assert "stay best-effort" not in src, (
        "a comment still calls these best-effort, which has not been true since "
        "they were made required:\n%s"
        % src[max(0, src.index("stay best-effort") - 300):][:600])
