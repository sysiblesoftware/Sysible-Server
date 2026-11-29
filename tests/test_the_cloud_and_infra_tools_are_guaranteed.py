"""The cloud and infrastructure tools must actually ship, not nearly ship.

"I want all the cloud and infrastructure tools to actually ship with the iso"
and "Also does kubectl ship installed on these isos? Helm too?"

Three separate mechanisms decide whether a tool reaches a built ISO, and they
had drifted apart:

  1. `debian/control` names it. build.sh then expands Depends, Recommends AND
     Suggests into ONE live-build package list, which apt installs as a hard
     set -- so on the ISO the field a package sits in changes nothing. What
     does change things is build.sh's VEND list, which is the only thing that
     keeps a non-Debian package (helm, sops, eza, gcloud) out of a list apt
     would otherwise fail to resolve.

     This is why `azure-cli, google-cloud-cli` sitting in **Suggests** was a
     real defect rather than a cosmetic one: Suggests is still flattened into
     the ISO's list, so every ISO had them -- while a machine that installed
     sysible-server from repo.sysible.com got neither, because apt does not
     install Suggests. One product name, two different toolsets.

  2. The vendor hook installs the non-Debian ones, or fails the build.

  3. 9500-sysible-verify asserts the program is on PATH in the finished image.
     This is the only one of the three that survives somebody editing the
     control file, and it is the reason an ISO can no longer be published
     while advertising a tool it does not carry.

The test that matters most here is the LAST one in this file: it runs build.sh's
own awk generator against the real control file, so it fails if VEND or the
control file changes in a way that would drop a promised package -- rather than
asserting that a name appears somewhere in a file.
"""
import pathlib
import re
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CONTROL = ROOT / "packages/sysible-meta/debian/control"
VERIFY = ROOT / "live-build/config/hooks/normal/9500-sysible-verify.hook.chroot"
BUILD = ROOT / "live-build/build.sh"

# The cloud/virtualization capability. Every one of these rested on something
# that nothing checked: az and gcloud on the vendor hook alone, age and gh on
# an unasserted list entry, virsh and qemu-img on a Recommends of a Recommends.
CLOUD = ["az", "gcloud", "virsh", "qemu-img", "age", "gh"]

# Newly promised in the metapackage, and the ones most likely to be quietly
# dropped again because they look like conveniences rather than dependencies.
# yq is the headline: the image shipped jq and not yq, while everything an
# operator edits on it -- compose files, Kubernetes manifests, playbooks, CI
# workflows -- is YAML.
HEADLINE = ["yq", "socat", "git-lfs", "shellcheck", "rclone", "wg"]


def _code(path):
    """Shell source with comment lines removed.

    Same reason as test_the_promised_tools_are_guaranteed.py: the comment
    block that EXPLAINS this loop names every tool in it, so a plain substring
    search over the file passes whether or not the loop checks anything.
    """
    return "\n".join(l for l in path.read_text().splitlines()
                     if not l.lstrip().startswith("#"))


def _verified_tools():
    """The tool names 9500-sysible-verify actually loops over."""
    code = _code(VERIFY)
    m = re.search(r"for _t in\s+(.*?);\s*do", code, re.S)
    assert m, "the verify hook no longer has a `for _t in ...; do` tool loop"
    return set(m.group(1).replace("\\", " ").split())


def _field(name):
    """The package names in one control field, comments stripped."""
    text = CONTROL.read_text()
    m = re.search(rf"^{name}:(.*?)^(?=[A-Z][A-Za-z-]*:)", text, re.S | re.M)
    assert m, f"no {name}: field in {CONTROL}"
    out = []
    for line in m.group(1).splitlines():
        if line.lstrip().startswith("#"):
            continue
        for part in line.split(","):
            part = part.strip()
            if re.fullmatch(r"[a-z0-9][a-z0-9.+-]+", part):
                out.append(part)
    return out


@pytest.mark.parametrize("tool", CLOUD)
def test_the_verify_hook_asserts_the_cloud_tool(tool):
    """An ISO cannot be published while missing one of these.

    The summary comment under this loop has claimed for some time that
    libvirt/QEMU is "installed above and checked by name". It was not checked
    by anything at all -- the loop went straight from `nft jq` to `sops eza
    pwsh`. A comment asserting a guarantee that does not exist is worse than
    no comment: it is what somebody reads before deciding not to add the check.
    """
    assert tool in _verified_tools(), (
        f"{tool} is not in the verify loop, so an ISO built while its install "
        f"silently failed would still be published as carrying it"
    )


@pytest.mark.parametrize("tool", HEADLINE)
def test_the_verify_hook_asserts_the_headline_tool(tool):
    assert tool in _verified_tools(), (
        f"{tool} is promised by the metapackage but nothing asserts it landed"
    )


def test_the_cloud_clis_are_not_in_suggests():
    """Suggests is the one field apt does NOT install.

    So this was the only field that could make an ISO and an apt-installed
    machine disagree -- and it did, because the ISO's list is built from all
    three fields while `apt install sysible-server` honours only two.
    """
    suggests = _field("Suggests")
    for pkg in ("azure-cli", "google-cloud-cli"):
        assert pkg not in suggests, (
            f"{pkg} is back in Suggests — the vendor hook installs it on every "
            f"ISO, so a machine installed from repo.sysible.com would get a "
            f"different toolset under the same product name"
        )


def test_the_cloud_clis_are_recommended():
    recommends = _field("Recommends")
    for pkg in ("azure-cli", "google-cloud-cli"):
        assert pkg in recommends, f"{pkg} is no longer recommended at all"


def test_virsh_has_a_package_that_provides_it():
    """libvirt-clients, named outright.

    virsh used to arrive only as a Recommends of libvirt-daemon-system (and on
    the Workstation, of virt-manager), so the single command that drives a
    hypervisor was two levels of "probably" deep -- while SLEP's hypervisor
    feature assumes it is there.
    """
    named = _field("Depends") + _field("Recommends")
    assert "libvirt-clients" in named, (
        "libvirt-clients is not named in the metapackage, so virsh is back to "
        "arriving only as somebody else's Recommends"
    )


def test_ltrace_is_not_promised_because_it_would_break_arm64():
    """A regression guard with a reason, so it is not "cleaned up" later.

    ltrace is in bookworm on amd64 and NOT on arm64. Because build.sh flattens
    every field into one hard package list, adding it in ANY field -- Depends,
    Recommends or Suggests -- makes the arm64 ISO build fail outright on "no
    installation candidate", the same way grub-efi-ia32 once did. It was on the
    shortlist of debugging tools to add for exactly that reason and left off.
    """
    named = _field("Depends") + _field("Recommends") + _field("Suggests")
    assert "ltrace" not in named, (
        "ltrace is amd64-only in bookworm; every field here is flattened into "
        "the ISO's hard package list, so this breaks the arm64 build"
    )


def _awk_program():
    """build.sh's real toolkit generator, lifted out of build.sh."""
    text = BUILD.read_text()
    m = re.search(r"\nawk '\n(.*?)\n' \"\$ROOT/packages/sysible-meta/debian/control\"",
                  text, re.S)
    assert m, "could not find build.sh's awk toolkit generator — did it move?"
    return m.group(1)


def test_the_real_generator_puts_the_new_tools_in_the_toolkit_list():
    """Run build.sh's own awk over the real control file.

    This is the check that actually holds: it exercises the generator and its
    VEND list rather than asserting a name appears in a file, so it fails if
    somebody adds a package to VEND (which silently removes it from the ISO's
    list and hands its install to a hook that may not do it) or edits it out of
    debian/control.
    """
    prog = _awk_program()
    r = subprocess.run(["awk", prog, str(CONTROL)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, f"the generator failed: {r.stderr}"
    produced = set(r.stdout.split())

    # The Debian-packaged half of what the metapackage now promises. The
    # non-Debian half (helm, sops, gcloud, ...) is deliberately NOT here: VEND
    # keeps it out of this list on purpose, and the vendor hook installs it.
    for pkg in ["yq", "yamllint", "shellcheck", "shfmt", "socat", "git-lfs",
                "rclone", "restic", "wireguard-tools", "dmidecode", "lshw",
                "pciutils", "usbutils", "nvme-cli", "ipmitool", "fio",
                "bpftrace", "tshark", "conntrack", "libvirt-clients",
                "python3-boto3", "python3-kubernetes", "direnv", "pre-commit"]:
        assert pkg in produced, (
            f"{pkg} is promised but build.sh's generator does not put it in the "
            f"ISO's package list — check whether it was added to VEND"
        )

    # ...and the vendor-installed ones must still be EXCLUDED, or apt would try
    # to resolve a package that is not in Debian and fail the build.
    for pkg in ["helm", "sops", "eza", "google-cloud-cli", "kubectl", "k9s",
                "opentofu", "azure-cli"]:
        assert pkg not in produced, (
            f"{pkg} reached the generated list; it is not in bookworm, so apt "
            f"would fail the ISO build with 'no installation candidate'"
        )


# ---- the image can BUILD a cluster, not only talk to one ------------------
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


VENDOR = _VendorSource(
    ROOT / "live-build/config/hooks/normal/8000-sysible-vendor-tools.hook.chroot",
    ROOT / "live-build/config/includes.chroot/usr/lib/sysible/install-vendor-tools",
)


def _logical_lines(path):
    """Comment-stripped shell from `path`, continuations joined."""
    out, buf = [], ""
    for line in path.read_text().splitlines():
        if line.lstrip().startswith("#"):
            continue
        buf += line.rstrip()
        if buf.endswith("\\"):
            buf = buf[:-1] + " "
            continue
        if buf.strip():
            out.append(" ".join(buf.split()))
        buf = ""
    if buf.strip():
        out.append(" ".join(buf.split()))
    return out


def _vendor_lines():
    """The hook's shell, comments dropped and backslash continuations joined.

    EVERY TEST BELOW WAS WRITTEN AS A SUBSTRING SCAN FIRST, AND EVERY ONE OF
    THEM PASSED ITS OWN MUTATION. Removing kubeadm from the apt invocation left
    the word in an `echo "kubeadm/kubelet/... installed"`. Replacing
    `systemctl disable kubelet` with `true # systemctl disable kubelet` left the
    string on a line whose `#` is not at the start. Pointing the CNI test at
    /opt/cni/BOGUS left the real path in the `fail "..."` message beside it.
    Three different ways for the same mistake: the file explains itself at
    length, so its prose contains every string its code does.

    Joining continuations is what makes the apt invocation checkable as one
    unit, since the package list spans several lines ending in `\\`.
    """
    out, buf = [], ""
    for line in VENDOR.read_text().splitlines():
        if line.lstrip().startswith("#"):
            continue
        buf += line.rstrip()
        if buf.endswith("\\"):
            buf = buf[:-1] + " "
            continue
        if buf.strip():
            out.append(" ".join(buf.split()))
        buf = ""
    if buf.strip():
        out.append(" ".join(buf.split()))
    return out


@pytest.mark.parametrize("pkg", ["kubeadm", "kubelet", "cri-tools", "kubernetes-cni"])
def test_the_node_bootstrap_packages_are_installed(pkg):
    """kubectl could talk to a cluster; nothing could build one.

    All four live in pkgs.k8s.io -- the repo kubectl already came from, already
    configured and signed by the same pinned key -- and `kubeadm init` needs
    all four: without kubelet it stops at "kubelet not found", without
    kubernetes-cni a node joins and never goes Ready, and crictl is the only
    way to see what the runtime is doing when it does not.

    Checked against the apt INVOCATION, not the file.
    """
    installs = [l for l in _vendor_lines()
                if re.search(r"\bapt-get\s+install\b", l)]
    assert installs, "nothing in the hook installs any package"
    assert any(re.search(rf"(?<![\w.-]){re.escape(pkg)}(?![\w.-])", l)
               for l in installs), (
        f"{pkg} is not in any apt-get install invocation, so this image cannot "
        f"bootstrap a Kubernetes node"
    )


def test_kubelet_ships_disabled():
    """Installed, because kubeadm needs it. Disabled, because Debian policy
    enables a unit on install and a kubelet with no cluster to join crash-loops
    forever -- on every machine, including the overwhelming majority that never
    build a cluster. kubeadm enables it itself when it is actually used."""
    disables = [l for l in _vendor_lines()
                if re.match(r"systemctl\s+disable\s+kubelet\b", l)]
    assert disables, (
        "no line disables kubelet, so every machine would boot a crash-looping "
        "kubelet it was never asked for"
    )
    # ...and the disable is a `|| true`, so its failure is silent unless the
    # EFFECT is checked.
    checks = [l for l in _logical_lines(VERIFY)
              if "multi-user.target.wants/kubelet.service" in l
              and ("fail" in l or "-L" in l)]
    assert checks, "nothing asserts kubelet ended up disabled"


def test_the_cni_plugins_are_asserted():
    """kubernetes-cni unpacks into /opt/cni/bin and installs no program on
    PATH, so the verify loop cannot see it. Without the plugins a node joins a
    cluster and never becomes Ready, which reads as a network fault.

    Matched on the TEST construct, because the failure message beside it names
    the same path.
    """
    tests = [l for l in _logical_lines(VERIFY)
             if re.search(r"\[\s*-d\s+/opt/cni/bin\s*\]", l)]
    assert tests, (
        "nothing tests for /opt/cni/bin, so an image whose kubernetes-cni did "
        "not unpack would ship and its nodes would never become Ready"
    )


@pytest.mark.parametrize("tool", ["kubeadm", "crictl"])
def test_the_verify_loop_covers_the_bootstrap_tools(tool):
    assert tool in _verified_tools(), f"{tool} is promised but never asserted"


# ---- supply chain: every downloaded binary is verified before it is installed
# The hook's own rule is that it "must never install a binary that was NOT
# verified". eza is the single exception, and only because upstream publishes no
# checksum at all to verify against (confirmed against the published asset
# list). Anything else appearing here is a regression.
# /dev/null is not an artifact: the hook curls to it to test reachability.
NOT_AN_ARTIFACT = {"/dev/null"}

# eza: upstream publishes NO checksum of any kind to verify against -- not a
#   SHA256SUMS, not a per-asset .sha256, not a signature (confirmed against the
#   published asset list, vendor-probe.yml run #1, v0.23.5). There is nothing
#   for verify_sha256 to read.
# powershell: NOT yet confirmed either way. Microsoft's PowerShell releases
#   were not in the probe's list, so whether a checksum ships beside the .deb is
#   unknown -- and an unknown is not a licence to write a URL and hope. It is
#   listed here, openly, rather than quietly passing: the entry is the record
#   that this one is still unverified and why.
# eza LEFT this list: upstream still publishes no checksum, but the hook now
# pins a version and a per-architecture sha256 checked in to this repository
# and computed from the real assets (vendor-dryrun run #5), so it is verified.
# powershell remains, and the reason is now established rather than unknown:
# its release publishes hashes.sha256, and that file covers the tarballs only
# -- not one entry mentions a .deb, which is what the hook installs.
# powershell LEFT this list too, and the set is now EMPTY -- every artifact this
# hook downloads is checked against a published checksum before it is installed.
#
# It left because the reason it was here turned out to be false. The hook
# downloaded Microsoft's .deb from a GitHub release and installed it unchecked,
# on the stated grounds that the Debian prod apt feed was amd64-only. That feed
# serves powershell for amd64 AND arm64, and its bookworm InRelease is signed by
# the fingerprint fetch-third-party-keyrings.sh already pins for microsoft.gpg,
# so the install moved to apt from a signed repository. apt verifies the
# repository signature -- strictly better than any hash this repo could check in,
# and the one guarantee a .deb sitting in /tmp could never be given.
#
# KEEP THIS EMPTY. An entry here is a binary installed on trust alone; adding one
# needs the same standard of proof that emptied it, not a comment.
UNVERIFIED_BY_NECESSITY: set = set()


def test_every_downloaded_artifact_is_verified_before_it_is_installed():
    """Artifact by artifact, not by proximity.

    THIS TEST'S FIRST VERSION LOOKED FOR A sha256 WITHIN 25 LINES OF EACH
    INSTALL, and that is how it missed a live one: sops was downloaded straight
    into /usr/local/bin with no checksum and no signature -- the secrets tool,
    in the file whose premise is fail-closed verification -- and the window
    picked up k9s's sha256sum a few lines earlier and cleared it.

    So the artifact is tracked instead: every path something is downloaded TO
    must appear in a verification for that same path.
    """
    lines = _vendor_lines()

    downloads = {}
    for l in lines:
        for m in re.finditer(r"-o\s+(/\S+)", l):
            # strip a trailing quote: the Workstation's reachability probe is
            # assigned as `_probe="curl ... -o /dev/null"`, so the capture
            # picked up the closing quote and /dev/null stopped matching the
            # not-an-artifact list.
            downloads.setdefault(m.group(1).rstrip('"\''), l)
    assert downloads, "no downloads found — the parse is broken"

    verified = set()
    for l in lines:
        if "verify_sha256" in l or "sha256sum" in l:
            for m in re.finditer(r"(/\S+)", l):
                verified.add(m.group(1))

    # Keyrings are not executables and are not checked against a checksum by
    # anybody -- they are checked against a pinned FINGERPRINT, which is a
    # different and stricter thing. They have their own test below; counting
    # them here would only let that test be deleted without anything noticing.
    downloads = {k: v for k, v in downloads.items()
                 if not k.startswith("/usr/share/keyrings/")}

    unverified = sorted(set(downloads) - verified
                        - UNVERIFIED_BY_NECESSITY - NOT_AN_ARTIFACT)
    assert not unverified, (
        "these artifacts are downloaded and never checked against a published "
        "checksum: %s. The hook's rule is that it must never install a binary "
        "it did not verify." % unverified
    )


# A fetched GPG key is not an executable, so it is not in the artifact check
# above -- but it is the thing that makes apt trust a whole repository, so it
# gets its own rule. The project's standard is
# packages/sysible-release/scripts/fetch-third-party-keyrings.sh, which pins a
# FINGERPRINT per vendor and fails closed; docker, kubernetes, microsoft,
# google-cloud, hashicorp and github-cli all go through it.
#
# VSCodium does not. Its key is fetched inline from gitlab.com and dearmored
# straight into /usr/share/keyrings with no fingerprint check, so whatever that
# URL serves becomes a trusted apt source for the image. It is listed here
# openly rather than passing silently; see the task tracking it.
KEYRINGS_NOT_PINNED = {"vscodium-archive-keyring.gpg"}


def test_no_new_apt_key_is_trusted_without_a_pinned_fingerprint():
    unpinned = set()
    for l in _vendor_lines():
        for m in re.finditer(r"-o\s+/usr/share/keyrings/(\S+)", l):
            unpinned.add(m.group(1).rstrip('"\''))
        if "gpg --dearmor" in l:
            for m in re.finditer(r"/usr/share/keyrings/(\S+)", l):
                unpinned.add(m.group(1).rstrip('"\''))
    extra = sorted(unpinned - KEYRINGS_NOT_PINNED)
    assert not extra, (
        "these apt signing keys are fetched and trusted without a pinned "
        "fingerprint: %s. The pinned provisioner "
        "(fetch-third-party-keyrings.sh) is what every other vendor key goes "
        "through, and it fails closed." % extra
    )


def test_nothing_is_downloaded_straight_into_the_image():
    """A download that lands directly on an executable path cannot be verified
    before it is live -- by the time you could check it, it is already the
    program. sops did exactly this (`-o /usr/local/bin/sops`), which is why the
    rule is now structural: download to /tmp, verify, then install."""
    offenders = [l for l in _vendor_lines()
                 if re.search(r"-o\s+/usr(/local)?/s?bin/", l)]
    assert not offenders, (
        "these download straight onto an executable path instead of to /tmp, "
        "so there is no point at which they could be verified: %s" % offenders
    )


# ---------------------------------------------------------------------------
# The signed Microsoft repo that replaced the unverified PowerShell .deb.
#
# These are wiring tests, deliberately. A .sources file can be correct, pinned
# and completely inert: github-cli.sources sat in this repo, properly signed,
# and debian/install never listed it, so it never reached an image and `gh` was
# simply absent. Prose in a hook comment is not an install either. So each link
# in the chain is asserted separately -- the file exists, the package installs
# it, the key it names is fingerprint-pinned, and the hook actually asks apt for
# the package.
# ---------------------------------------------------------------------------

_REL = "packages/sysible-release"
_MSPROD = _REL + "/apt/sources.list.d/microsoft-prod.sources"


def _read(rel):
    import pathlib
    f = pathlib.Path(__file__).resolve().parent.parent / rel
    assert f.is_file(), "missing: " + rel
    return f.read_text(encoding="utf-8")


def test_the_microsoft_prod_repo_is_configured_for_both_architectures():
    src = _read(_MSPROD)
    fields = {}
    for line in src.splitlines():
        if line.startswith("#") or ":" not in line:
            continue
        k, _, v = line.partition(":")
        fields[k.strip()] = v.strip()

    assert fields.get("URIs") == "https://packages.microsoft.com/debian/12/prod", \
        "the prod feed URI changed: %r" % fields.get("URIs")
    assert fields.get("Suites") == "bookworm", fields.get("Suites")
    assert fields.get("Signed-By") == "/usr/share/keyrings/microsoft.gpg", \
        "powershell's integrity rests on this keyring: %r" % fields.get("Signed-By")

    arches = (fields.get("Architectures") or "").split()
    for a in ("amd64", "arm64"):
        assert a in arches, (
            "%s is missing from Architectures. The whole reason this repo "
            "replaced the GitHub .deb is that it serves both." % a)


def test_the_microsoft_prod_repo_is_actually_installed_into_the_image():
    """github-cli.sources was present, pinned, and never installed."""
    install = _read(_REL + "/debian/install")
    rows = [r.split() for r in install.splitlines() if r.strip() and not r.startswith("#")]
    shipped = {r[0] for r in rows if len(r) >= 2}
    assert "apt/sources.list.d/microsoft-prod.sources" in shipped, (
        "microsoft-prod.sources is not in debian/install, so sysible-release "
        "does not ship it, so apt never sees the repo and powershell cannot "
        "install. Listed: %s" % sorted(s for s in shipped if ".sources" in s))


def test_the_microsoft_keyring_is_fingerprint_pinned():
    prov = _read(_REL + "/scripts/fetch-third-party-keyrings.sh")
    assert "microsoft.gpg" in prov, \
        "the provisioner does not place microsoft.gpg at all"
    import re as _re
    m = _re.search(r"microsoft\.gpg\)\s*echo\s+\"?([0-9A-Fa-f]{40})", prov)
    assert m, (
        "no 40-hex fingerprint is pinned for microsoft.gpg. Without a pin, "
        "whatever that URL serves becomes a trusted apt source, and powershell "
        "now comes from a Microsoft repo.")


def test_the_hook_asks_apt_for_powershell_and_checks_it_arrived():
    hook = _read("live-build/config/hooks/normal/"
                 "8000-sysible-vendor-tools.hook.chroot")

    # The install is an apt-get line now, not a download.
    assert "powershell" in hook.split("apt-get install -y --no-install-recommends")[1] \
        .split("\n\n")[0], "powershell is not in the apt install list"

    # And the old unverified path is really gone, not merely commented about.
    for gone in ("pwsh_url", "/tmp/powershell.deb", "pwsh_num"):
        code = [l for l in hook.splitlines()
                if gone in l and not l.lstrip().startswith("#")]
        assert not code, (
            "%s still appears in live code: %s. The .deb download was supposed "
            "to be replaced by the signed apt repo." % (gone, code))

    # An install moved into an apt line is exactly the kind that silently stops
    # happening, so the hook must still fail when pwsh is absent.
    assert "command -v pwsh" in hook, \
        "nothing checks that powershell actually installed"
