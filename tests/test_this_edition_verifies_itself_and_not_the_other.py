"""Each edition's hooks must check ITS OWN image, and demand only what it installs.

WHY THIS EXISTS. Sysible Server and Sysible Workstation share most of their
build, so porting a change means editing two nearly-identical hooks. Doing that
by copying one edition's file over the other's destroyed 448 lines of
Workstation-specific verification -- its GNOME theme and greeter branding, its
shell-extension checks, the Calamares polkit rule, the live-installer sudo
fallback, the avatar unit, the arm64 bootloader split -- and replaced them with
Server's. The build then failed on:

    SYSIBLE-VERIFY FATAL: the GRUB boot menu would read 'Sysible Workstation',
    not 'Sysible Server'

...because the Workstation image was being checked against Server's expected
product name. The whole test suite passed on that tree: nothing compared the
hook to the edition it belongs to.

The second half is worse and would have failed the build a step later. The copy
also deleted the VSCodium install, while LEAVING `codium` in the verify loop --
so the image demanded a tool nothing installed. That shape ("promised but not
installed") is the exact failure this project has fixed twice already, and it
arrived here through a file copy rather than a dropped install.
"""
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
VERIFY = ROOT / "live-build/config/hooks/normal/9500-sysible-verify.hook.chroot"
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
CONTROL = ROOT / "packages/sysible-meta/debian/control"
PKGLIST = ROOT / "live-build/config/package-lists"

# Which edition this repository builds, taken from the metapackage rather than
# hardcoded, so the test cannot disagree with the thing it is checking.
EDITION = "Sysible Workstation" if "sysible-workstation" in CONTROL.read_text() \
          else "Sysible Server"
OTHER = "Sysible Server" if EDITION == "Sysible Workstation" else "Sysible Workstation"


def _code(path):
    return "\n".join(l for l in path.read_text().splitlines()
                     if not l.lstrip().startswith("#"))


# WHAT MAKES EACH EDITION'S HOOK ITS OWN, measured from the two files rather
# than assumed. The editions do NOT check the same things and should not:
# Server pins the GRUB product name and asserts the image is headless;
# the Workstation checks the GNOME shell theme, the Calamares installer and its
# polkit rule, and the avatar unit. Neither set appears in the other's hook.
MARKERS = {
    "Sysible Server": ["GRUB_DISTRIBUTOR", "headless"],
    "Sysible Workstation": ["gnome-shell", "calamares", "polkit.addRule",
                            "sysible-avatar"],
}


@pytest.mark.parametrize("marker", MARKERS[EDITION])
def test_this_editions_own_checks_are_still_here(marker):
    """Half of the clobber: the other edition's file replacing this one's
    deletes every check that was unique to this edition. On the Workstation
    that was 448 lines -- the GNOME theme and greeter branding, the shell
    extensions, the Calamares polkit rule, the live-installer sudo fallback,
    the avatar unit, the arm64 bootloader split."""
    assert marker in _code(VERIFY), (
        f"{marker!r} is gone from this edition's verify hook. It is one of the "
        f"checks only {EDITION} has, so the other edition's hook has probably "
        f"been copied over this one"
    )


@pytest.mark.parametrize("marker", MARKERS[OTHER])
def test_the_other_editions_checks_are_not_here(marker):
    """The other half, and the one that actually failed the build.

    A Workstation image checked against Server's expectations dies on

        SYSIBLE-VERIFY FATAL: the GRUB boot menu would read
        'Sysible Workstation', not 'Sysible Server'

    -- 21 minutes into the build, for a correct image. The whole suite passed
    on that tree, because nothing compared the hook with the edition it is in.
    """
    assert marker not in _code(VERIFY), (
        f"{marker!r} belongs to {OTHER}'s verify hook, not this one. Its hook "
        f"has been copied over this edition's -- which also means this "
        f"edition's own checks are gone"
    )


def test_no_hook_asserts_the_other_editions_units():
    """Server has first-boot units for the apps and the optional tools; the
    Workstation has neither. A hook that asserts the other edition's units
    fails the build on an image that is correct."""
    code = _code(VERIFY)
    foreign = ["sysible-apps-firstboot", "sysible-tools-firstboot"] \
        if EDITION == "Sysible Workstation" else []
    present = [u for u in foreign if u in code]
    assert not present, (
        f"this edition ships no {present} unit, but its verify hook requires "
        f"it -- Server's hook has been copied over this one"
    )


# Where each program in the verify loop comes from. A tool may only be demanded
# if something installs it, and this map is how the test knows which "something"
# to look for -- so adding a tool to the loop without saying where it comes from
# fails here rather than in a 45-minute build.
PROVIDES = {
    "docker": "docker-ce", "kubectl": "kubectl", "helm": "helm", "k9s": "k9s",
    "tofu": "opentofu", "ansible": "ansible", "ansible-playbook": "ansible",
    "podman": "podman", "git": "git", "curl": "curl", "openssl": "openssl",
    "nft": "nftables", "jq": "jq", "sops": "sops", "eza": "eza",
    "pwsh": "powershell", "codium": "codium",
    # aws comes from Debian's awscli (arch:all, v2) -- the binary and the
    # package are not the same word, which is the whole reason this map exists.
    "aws": "awscli",
    "az": "azure-cli", "gcloud": "google-cloud-cli", "virsh": "libvirt-clients",
    "qemu-img": "qemu-utils", "age": "age", "gh": "gh",
    "yq": "yq", "socat": "socat", "git-lfs": "git-lfs",
    "shellcheck": "shellcheck", "rclone": "rclone", "wg": "wireguard-tools",
    "kubeadm": "kubeadm", "crictl": "cri-tools",
    # Tier B: each is fetched by name in the vendor hook's table.
    "stern": "stern",
    "kustomize": "kustomize",
    "argocd": "argocd",
    "flux": "flux",
    "gitleaks": "gitleaks",
    "terragrunt": "terragrunt",
    "tflint": "tflint",
    "k6": "k6",
    "dive": "dive",
    "act": "act",
    "trivy": "trivy",
    "syft": "syft",
    "kubectx": "kubectx",
    "kubens": "kubens",
    "uv": "uv",
    "uvx": "uv",
}


def _loop_tools():
    m = re.search(r"for _t in\s+(.*?);\s*do", _code(VERIFY), re.S)
    assert m, "the verify hook no longer has a `for _t in ...; do` tool loop"
    return [t for t in m.group(1).replace("\\", " ").split() if t]


BUILD = ROOT / "live-build/build.sh"


def _vend():
    """build.sh's VEND set: the packages EXCLUDED from the generated toolkit
    list because they are not in Debian. For these, the metapackage's control
    file is NOT evidence of an install -- the vendor hook is the only thing
    that puts them in the image.

    This distinction is the whole reason this helper exists. The first version
    treated a name in debian/control as proof, and so it did NOT catch deleting
    the vscodium install block while leaving `codium` in the verify loop:
    codium sits in the Workstation metapackage's Recommends, which reads like
    an install and installs nothing, because VEND keeps it out of the list.
    """
    text = BUILD.read_text()
    i = text.index('split("docker-ce')
    return set(text[i + 7:text.index('"', i + 7)].split())


def _installed_names(pkg):
    """Where `pkg` could legitimately come from, as one blob of text."""
    names = _code(VENDOR)                      # always evidence
    if pkg not in _vend():                     # Debian-sourced: the list counts
        names += "\n" + CONTROL.read_text()
        for f in sorted(PKGLIST.glob("*.list.chroot")):
            names += "\n" + f.read_text()
    return names


def test_the_loop_is_not_empty():
    assert len(_loop_tools()) > 5, "the parse is broken, so everything below passes"


@pytest.mark.parametrize("tool", _loop_tools())
def test_every_demanded_tool_is_actually_installed(tool):
    """THE ONE THAT WOULD HAVE CAUGHT THE VSCODIUM DELETION.

    The copy that broke the Workstation build deleted the whole vscodium
    install block and left `codium` in this loop. The image then demanded a
    program nothing installed -- a guaranteed build failure, one step after the
    GRUB check that happened to fail first.
    """
    assert tool in PROVIDES, (
        f"{tool} is demanded by the verify loop but this test does not know "
        f"what installs it. Add it to PROVIDES, pointing at the package or "
        f"binary that does -- a tool nothing installs fails the build."
    )
    pkg = PROVIDES[tool]
    assert re.search(rf"(?<![\w.-]){re.escape(pkg)}(?![\w.-])", _installed_names(pkg)), (
        f"the verify loop demands {tool}, which comes from {pkg}, and nothing "
        f"in this repository installs {pkg} -- the build would fail on "
        f"'{tool} is NOT in the image'"
    )
