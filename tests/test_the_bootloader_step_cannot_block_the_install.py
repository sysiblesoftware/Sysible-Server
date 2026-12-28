"""The installer's own bootloader step must never be able to stop the install.

THE INCIDENT. A Dell booted the v1.0.12 ISO in legacy/BIOS mode, ran the whole
install, and died at a black screen "during grub install". The machine was not
hung and the disk was not broken: the target root was fully populated, but
/etc/sysible was absent -- preseed/late_command's very first statement creates
it -- and there was no /var/log/sysible-bootloader.log and no
/boot/grub/i386-pc/core.img. late_command had never run.

WHY. d-i runs its OWN grub-installer step before preseed/late_command. On a
BIOS target that step does `apt-install grub-pc`, and grub-pc is deliberately
absent from this image and its offline pool (it conflicts with the
grub-efi-amd64 a UEFI install needs; both cannot be installed at once). So the
apt-install fails by design and grub-installer raises
grub-installer/apt-install-failed, which Debian declares as `Type: error` -- a
MODAL dialog. The obvious boot entry is the graphical installer, where that
dialog is not on the screen the operator sees. The install blocks forever.

WHAT THIS FILE IS FOR. The bootloader logic in late_command enumerates the
firmware, the EFI bitness and the Secure Boot state and installs the right grub
from modules already in the image. It is good code. It was unreachable. Every
other bootloader test in this repo reads late_command and takes d-i's earlier
step for granted -- the exact assumption that cost this install. So these tests
assert the step BEFORE late_command cannot halt it.
"""
import pathlib
import re

REPO = pathlib.Path(__file__).resolve().parents[1]
PRESEED = (REPO / "live-build" / "config" / "includes.binary"
           / "preseed.cfg").read_text(encoding="utf-8")
# Everything before late_command: the d-i question answers.
HEAD = PRESEED[:PRESEED.index("d-i preseed/late_command string")]
LATE = PRESEED[PRESEED.index("d-i preseed/late_command string"):]
BUILD = (REPO / "live-build" / "build.sh").read_text(encoding="utf-8")


def _answered(question):
    """True if the preseed names this debconf question at all. Naming it is what
    marks it seen, which is what stops d-i displaying it."""
    return re.search(r"(?m)^d-i\s+%s\s+\S" % re.escape(question), PRESEED) is not None


# ------------------------------------------------- d-i's step cannot run at all
def test_d_i_s_own_grub_installer_is_skipped():
    """The single fix for the black screen. While this step runs it can fail,
    and when it fails it blocks on a dialog the graphical installer never shows."""
    assert re.search(r"(?m)^d-i\s+grub-installer/skip\s+boolean\s+true\s*$", HEAD), (
        "d-i's own grub-installer step is enabled again. On a BIOS target it "
        "will try to apt-install grub-pc, which is deliberately not in this "
        "image, raise a modal error dialog the graphical installer does not "
        "display, and stop the install before late_command ever runs")


def test_the_handoff_note_cannot_block_either():
    """Skipping grub-installer hands to the nobootloader component, whose
    'No boot loader installed' note blocks exactly the same way."""
    assert _answered("nobootloader/confirmation_common"), (
        "nobootloader/confirmation_common is unanswered -- skipping "
        "grub-installer would trade one blocking dialog for another")


def test_every_grub_installer_failure_dialog_is_answered():
    """Belt and braces for the day somebody un-skips the step above. All three
    are Type: error in Debian's templates, so all three are modal."""
    for q in ("grub-installer/apt-install-failed",
              "grub-installer/grub-install-failed",
              "grub-installer/update-grub-failed"):
        assert _answered(q), (
            "%s is unanswered. Debian declares it Type: error, which is modal: "
            "if the step is ever un-skipped this dialog stops the install dead "
            "on a screen the operator cannot see" % q)


# --------------------------------------- late_command can really do it unaided
def test_late_command_installs_the_bios_bootloader_itself():
    """With d-i's step skipped, this is the only thing that writes an MBR."""
    assert "grub-install --target=i386-pc" in LATE, \
        "nothing writes the MBR now that d-i's grub-installer is skipped"
    assert "update-grub" in LATE, \
        "the MBR would be written with no /boot/grub/grub.cfg to load"


def test_late_command_installs_the_uefi_bootloader_itself():
    assert "--removable" in LATE, (
        "nothing writes the removable-media EFI path now that d-i is skipped -- "
        "grub-installer/force-efi-extra-removable is inert while it is")
    assert "shimx64.efi.signed" in LATE or "SHIM=" in LATE, \
        "nothing lays down the signed shim, so a Secure Boot machine will not boot"


def test_the_bootloader_modules_ship_so_no_network_is_needed():
    """The reason late_command can take this over: everything it calls
    grub-install with is already in the image. If these leave build.sh's list,
    an offline install has nothing to install from and no d-i step to fall back
    on."""
    for pkg in ("grub-pc-bin", "grub-efi-amd64-bin", "grub-common"):
        assert pkg in BUILD, (
            "%s is no longer installed into the chroot -- late_command is now "
            "the ONLY thing that makes a target bootable, and it would have no "
            "modules to do it with on a machine with no network" % pkg)


def test_the_bios_path_does_not_need_the_grub_pc_metapackage():
    """grub-pc is what d-i asked for and could not get. late_command must never
    acquire the same dependency: grub-pc conflicts with grub-efi-amd64, so it
    can never be in this image."""
    assert not re.search(r"install[^\n]*\bgrub-pc\b(?!-bin)", LATE), (
        "late_command asks for the grub-pc metapackage, which conflicts with "
        "grub-efi-amd64 and therefore can never be in this image or its pool -- "
        "this is the exact failure that killed the install")
