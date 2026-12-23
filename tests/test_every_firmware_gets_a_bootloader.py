"""Three firmware modes, three grub flavours, one offline pool.

    "The 'grub-efi-ia32' package failed to install into /target/. Without the
     GRUB boot loader, the installed system will not boot."

d-i's grub-installer apt-installs a flavour METApackage chosen by the firmware:
grub-pc for BIOS, grub-efi-ia32 for 32-bit UEFI, grub-efi-amd64 for 64-bit. The
pool held only the last of the three, so 64-bit UEFI was the only firmware this
image could actually finish an install on -- which is also why the earlier
BIOS attempt died at the same step with a different package name.

And the safety net that exists to catch exactly that chose its target from
`uname -m`, so on an amd64 CPU behind 32-bit firmware it would have asked for
a 64-bit grub that 32-bit firmware cannot load, and failed one step later.

SECURE BOOT is the same class of gap seen from the other side: Workstation
ships shim-signed + grub-efi-<arch>-signed and boots on a stock Secure-Boot
machine; Server, from the same build system, shipped neither and was simply
rejected by the firmware.
"""
import os
import pathlib
import re
import shutil
import subprocess

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]
BUILD = (REPO / "live-build" / "build.sh").read_text(encoding="utf-8")
PRESEED = (REPO / "live-build" / "config" / "includes.binary" / "preseed.cfg").read_text(encoding="utf-8")
SH = shutil.which("sh")


def _amd64_pool():
    """The package list this build writes for amd64.

    COMMENTS ARE STRIPPED FIRST. The first version of this did not, and the
    comments above the list name grub-efi-ia32-bin several times explaining why
    it is there -- so deleting it from the actual printf still "passed". A guard
    satisfied by its own explanation, which is the same trap as one tripped by
    it. Found by mutation.
    """
    blk = BUILD[BUILD.index('if [ "$ARCH" = "arm64" ]'):]
    blk = blk[blk.index("else"):blk.index("> config/package-lists/sysible-grub.list.chroot", blk.index("else"))]
    code = "\n".join(l for l in blk.split("\n") if not l.strip().startswith("#"))
    return set(re.findall(r"[a-z0-9][a-z0-9.+-]*", code.replace("printf", " ").replace("%s", " ")))


# ---- the pool has a flavour for every firmware ------------------------------
@pytest.mark.parametrize("pkg,why", [
    ("grub-efi-amd64-bin", "64-bit UEFI"),
    ("grub-efi-ia32-bin", "32-bit UEFI — the reported failure"),
    ("grub-pc-bin", "legacy BIOS"),
])
def test_the_offline_pool_can_boot_each_firmware(pkg, why):
    assert pkg in _amd64_pool(), f"nothing in the pool can install GRUB for {why}"


def test_the_metapackages_are_still_kept_out():
    """grub-pc and grub-efi-ia32 CONFLICT with grub-efi-amd64; only one can be
    installed in the chroot, which is why the -bin packages are used."""
    pool = _amd64_pool()
    for meta in ("grub-pc", "grub-efi-ia32"):
        assert meta not in pool, \
            f"{meta} conflicts with grub-efi-amd64 and would break the build"


def test_the_image_can_boot_a_secure_boot_machine():
    """Workstation has shipped this for some time; Server had neither package,
    so its ISO was rejected until someone turned Secure Boot off."""
    pool = _amd64_pool()
    assert "shim-signed" in pool, \
        "no Microsoft-signed shim: Secure Boot firmware rejects the ISO outright"
    assert "grub-efi-amd64-signed" in pool, \
        "shim has no Debian-signed grub to chainload"


# ---- and the net actually installs it, per firmware -------------------------
@pytest.fixture()
def bootloader(tmp_path):
    """Extract the real in-target script from the preseed and run it against
    fake firmware. Reading the shell cannot tell you which branch it takes.

    The fakes CREATE WHAT THEY CLAIM TO: grub-install writes the files a real
    one would, so the script's own "did a bootloader actually land" check is
    exercised rather than stubbed past. Set GRUB_FAILS=1 and it writes nothing,
    which is the silent failure this whole file exists for.
    """
    joined = PRESEED[PRESEED.index("d-i preseed/late_command string"):]
    joined = joined.replace("\\\n", "")
    m = re.search(r"in-target sh -c '(.*?)'; \\?\s*BL=\$\?", joined, re.S)
    assert m, "could not find the in-target bootloader script"
    script = m.group(1).replace("\\\\", "\\")

    (tmp_path / "bin").mkdir()
    (tmp_path / "boot" / "efi" / "EFI" / "debian").mkdir(parents=True)
    (tmp_path / "boot" / "grub" / "i386-pc").mkdir(parents=True)
    (tmp_path / "var" / "log").mkdir(parents=True)
    (tmp_path / "usr" / "lib" / "shim").mkdir(parents=True)
    for d in ("x86_64-efi-signed", "i386-efi-signed", "arm64-efi-signed"):
        (tmp_path / "usr" / "lib" / "grub" / d).mkdir(parents=True)
    calls = tmp_path / "calls"
    efi_root = tmp_path / "boot" / "efi"

    (tmp_path / "bin" / "apt-get").write_text(
        '#!/bin/sh\necho "apt-get $*" >> "$CALLS"\nexit 0\n')
    (tmp_path / "bin" / "update-grub").write_text(
        '#!/bin/sh\necho "update-grub $*" >> "$CALLS"\nexit 0\n')
    # Writes what a real grub-install writes, so the verification step is real.
    (tmp_path / "bin" / "grub-install").write_text(f"""#!/bin/sh
echo "grub-install $*" >> "$CALLS"
[ -n "$GRUB_FAILS" ] && exit 1
for a in "$@"; do
  case "$a" in
    --target=i386-pc) mkdir -p {tmp_path}/boot/grub/i386-pc
                      echo core > {tmp_path}/boot/grub/i386-pc/core.img ;;
    --target=x86_64-efi) mkdir -p {efi_root}/EFI/debian
                         echo unsigned-grub > {efi_root}/EFI/debian/grubx64.efi ;;
    --target=i386-efi)   mkdir -p {efi_root}/EFI/debian
                         echo unsigned-grub > {efi_root}/EFI/debian/grubia32.efi ;;
    --target=arm64-efi)  mkdir -p {efi_root}/EFI/debian
                         echo unsigned-grub > {efi_root}/EFI/debian/grubaa64.efi ;;
  esac
done
exit 0
""")
    (tmp_path / "bin" / "grub-probe").write_text(
        '#!/bin/sh\necho "grub-probe $*" >> "$CALLS"\n'
        '[ -n "$PROBE_FAILS" ] && exit 1\necho "${PROBE_DISK:-/dev/sda}"\n')
    (tmp_path / "bin" / "mokutil").write_text(
        '#!/bin/sh\necho "mokutil $*" >> "$CALLS"\n'
        '[ -z "$MOKUTIL_SAYS" ] && exit 1\necho "SecureBoot $MOKUTIL_SAYS"\n')
    for t in ("apt-get", "update-grub", "grub-install", "grub-probe", "mokutil"):
        (tmp_path / "bin" / t).chmod(0o755)

    efi = tmp_path / "sys" / "firmware" / "efi"
    sbvar = efi / "efivars" / "SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"
    script = (script
              .replace("/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c",
                       str(sbvar))
              .replace("/sys/firmware/efi/fw_platform_size", str(efi / "fw_platform_size"))
              .replace("-d /sys/firmware/efi", f"-d {efi}")
              .replace("/usr/lib/shim", str(tmp_path / "usr" / "lib" / "shim"))
              .replace("/usr/lib/grub", str(tmp_path / "usr" / "lib" / "grub"))
              .replace("/boot/efi", str(efi_root))
              .replace("/boot/grub", str(tmp_path / "boot" / "grub"))
              .replace("mkdir -p /opt && chown root:root /opt && chmod 0755 /opt; ls -ld /opt",
                       "true")
              .replace("L=/var/log/sysible-bootloader.log", f"L={tmp_path}/var/log/bl.log"))
    run = tmp_path / "run.sh"
    run.write_text(script)

    class R:
        root = tmp_path
        efi = efi_root

        def fallback(self, name="BOOTX64.EFI"):
            p = efi_root / "EFI" / "BOOT" / name
            return p.read_text().strip() if p.exists() else None

        def run(self, firmware, sb=None, shim=True, signed=True, **env):
            shutil.rmtree(efi, ignore_errors=True)
            shutil.rmtree(efi_root / "EFI" / "BOOT", ignore_errors=True)
            for p in (efi_root / "EFI" / "debian",):
                shutil.rmtree(p, ignore_errors=True)
                p.mkdir(parents=True, exist_ok=True)
            (tmp_path / "boot" / "grub" / "i386-pc" / "core.img").unlink(missing_ok=True)
            # shim-signed / grub-*-signed as dpkg lays them down
            for n, on in (("shimx64.efi.signed", shim), ("shimia32.efi.signed", shim),
                          ("shimaa64.efi.signed", shim)):
                f = tmp_path / "usr" / "lib" / "shim" / n
                f.write_text("SHIM") if on else f.unlink(missing_ok=True)
            for d, n, on in (("x86_64-efi-signed", "grubx64.efi.signed", signed),
                             ("i386-efi-signed", "grubia32.efi.signed", signed),
                             ("arm64-efi-signed", "grubaa64.efi.signed", signed)):
                f = tmp_path / "usr" / "lib" / "grub" / d / n
                f.write_text("SIGNED-GRUB") if on else f.unlink(missing_ok=True)
            if firmware is not None:
                efi.mkdir(parents=True, exist_ok=True)
                (efi / "fw_platform_size").write_text(f"{firmware}\n")
                if sb is not None:
                    sbvar.parent.mkdir(parents=True, exist_ok=True)
                    # 4 attribute bytes then the state byte, as the firmware
                    # exposes it.
                    sbvar.write_bytes(bytes([6, 0, 0, 0, 1 if sb else 0]))
            calls.write_text("")
            p = subprocess.run([SH, str(run)], timeout=60, capture_output=True, text=True,
                               env={**os.environ,
                                    "PATH": f"{tmp_path}/bin:{os.environ['PATH']}",
                                    "CALLS": str(calls), **{k: str(v) for k, v in env.items()}})
            self.rc = p.returncode
            self.stderr = p.stderr
            self.log = (tmp_path / "var" / "log" / "bl.log").read_text()
            self.calls = calls.read_text()
            return self.calls
    return R()


pytestmark = pytest.mark.skipif(not SH, reason="no sh on this machine")


@pytest.mark.parametrize("firmware,target,pkg", [
    (64, "x86_64-efi", "grub-efi-amd64-bin"),
    (32, "i386-efi", "grub-efi-ia32-bin"),
])
def test_uefi_follows_the_firmware_not_the_cpu(bootloader, firmware, target, pkg):
    """`uname -m` says amd64 in both cases. A 64-bit grub cannot be loaded by
    32-bit firmware at all, so choosing by CPU is choosing wrong."""
    out = bootloader.run(firmware)
    assert f"grub-install --target={target}" in out, \
        f"{firmware}-bit firmware got the wrong grub target:\n{out}"
    assert pkg in out, f"{firmware}-bit firmware did not fetch {pkg}"


def test_bios_still_writes_the_mbr(bootloader):
    out = bootloader.run(None)
    assert "grub-install --target=i386-pc" in out, out
    # Match the TARGET, not the string "grub-efi": `--target=x86_64-efi`
    # contains no "grub-efi", so the first version of this missed exactly the
    # mistake it was written for.
    assert "-efi" not in out, f"it tried an EFI install on a BIOS machine:\n{out}"


def test_a_32_bit_install_lands_at_the_path_the_firmware_looks_for(bootloader):
    """The removable-media fallback is per-architecture: BOOTIA32.EFI, not
    BOOTX64.EFI, or 32-bit firmware finds nothing."""
    joined = PRESEED.replace("\\\n", "")
    assert "BOOTIA32.EFI" in joined, "the 32-bit fallback path is never written"


# ---- secure boot: the fallback path belongs to shim -------------------------
#
# Reported as "sysible server won't install on a Dell OptiPlex 790 — installs
# the system files then it's just a black screen", with "I feel like secure
# boot was an issue then". It was, and the fix for it was undone by a fix that
# predated it.
#
# c243ba5d (Nov) put shim-signed and grub-efi-<arch>-signed in the image so a
# Secure-Boot machine could boot the ISO and the installed system. fd8a7756
# (Aug) had already added a belt-and-braces net that runs `grub-install
# --removable` and copies /EFI/debian/grubx64.efi over /EFI/BOOT/BOOTX64.EFI --
# both of which write UNSIGNED grub into the exact path shim has to occupy.
#
# So on a Secure-Boot machine the ISO booted (shim), the install finished, and
# the last thing the installer did was replace the signed bootloader with one
# the firmware refuses. Install, reboot, black screen. The preseed did not
# contain the word "shim" anywhere.

def test_secure_boot_gets_the_shim_at_the_fallback_not_grub(bootloader):
    """THE DEFECT. EFI/BOOT/BOOTX64.EFI is what Secure Boot firmware loads, and
    it has to be the Microsoft-signed shim."""
    bootloader.run(64, sb=True)
    assert bootloader.fallback() == "SHIM", (
        f"the fallback holds {bootloader.fallback()!r}, not the signed shim — "
        "Secure Boot firmware refuses it and the disk does not boot")


def test_secure_boot_never_runs_the_removable_install(bootloader):
    """`grub-install --removable` IS the clobber: it writes unsigned grub to
    the fallback path. Not a thing to do and then undo — a thing not to do."""
    out = bootloader.run(64, sb=True)
    assert "--removable" not in out, f"it clobbered shim with unsigned grub:\n{out}"


def test_secure_boot_leaves_the_signed_grub_for_shim_to_chainload(bootloader):
    """shim alone boots nothing. It loads grubx64.efi next to it, which must be
    the Debian-signed one."""
    bootloader.run(64, sb=True)
    assert bootloader.fallback("grubx64.efi") == "SIGNED-GRUB", \
        "shim has no signed grub to chainload"


def test_secure_boot_off_still_gets_an_unsigned_grub(bootloader):
    """The other half, and the one an OptiPlex 790 needs: firmware old enough
    to have no Secure Boot at all wants plain grub at the fallback. Fixing the
    signed case by always writing shim would break every machine that predates
    it."""
    out = bootloader.run(64, sb=False)
    assert "--removable" in out, "the unsigned path stopped installing anything"
    assert bootloader.fallback() == "unsigned-grub", bootloader.fallback()


def test_firmware_with_no_secure_boot_variable_is_not_treated_as_on(bootloader):
    """A pre-Secure-Boot UEFI machine exposes no SecureBoot variable. Guessing
    "on" there would lay down a shim chain the firmware has no reason to want."""
    out = bootloader.run(64, sb=None)
    assert "secure boot: unknown" in bootloader.log, bootloader.log
    assert bootloader.fallback() == "unsigned-grub", bootloader.fallback()


def test_mokutil_answers_when_the_efi_variable_cannot_be_read(bootloader):
    """efivars is not always readable. mokutil is in the image for exactly this
    and is the second opinion, not the only one."""
    bootloader.run(64, sb=None, MOKUTIL_SAYS="enabled")
    assert "secure boot: on" in bootloader.log, bootloader.log
    assert bootloader.fallback() == "SHIM", bootloader.fallback()


# ---- and it stops calling a failed install a successful one -----------------
#
# "I shouldn't have to pull logs." Every step here used to end in `|| true`, so
# a grub-install that wrote nothing still reported a finished install and the
# operator found out by rebooting into a black screen. The log fd8a7756 added
# recorded the failure and nothing read it.

def test_a_bios_install_that_writes_no_mbr_fails_the_step(bootloader):
    """The OptiPlex symptom, from the BIOS side: grub-install fails, the MBR is
    empty, and the installer used to say it was done."""
    bootloader.run(None, GRUB_FAILS="1")
    assert bootloader.rc != 0, "a disk with no bootloader was reported as installed"
    assert "core.img" in bootloader.log, bootloader.log
    assert "BOOTLOADER FAILED" in bootloader.stderr, bootloader.stderr


def test_a_bios_install_that_cannot_find_the_disk_fails_the_step(bootloader):
    bootloader.run(None, PROBE_FAILS="1")
    assert bootloader.rc != 0
    assert "which disk" in bootloader.log, bootloader.log


def test_a_uefi_install_with_an_empty_fallback_fails_the_step(bootloader):
    bootloader.run(64, sb=False, GRUB_FAILS="1")
    assert bootloader.rc != 0, "a UEFI disk with no bootloader was called installed"
    assert "will not boot" in bootloader.log, bootloader.log


def test_secure_boot_with_no_shim_on_the_target_fails_the_step(bootloader):
    """Rather than quietly falling back to an unsigned grub the firmware will
    refuse — which is the failure this whole file is about, re-created."""
    bootloader.run(64, sb=True, shim=False)
    assert bootloader.rc != 0, "it shipped a Secure Boot machine an unbootable disk"


@pytest.mark.parametrize("firmware,sb", [(None, None), (64, True), (64, False), (32, False)])
def test_an_install_that_worked_is_not_reported_as_broken(bootloader, firmware, sb):
    """The other direction, and the one that would hurt most: a check this
    aggressive must not fail an install that is fine."""
    bootloader.run(firmware, sb=sb)
    assert bootloader.rc == 0, (bootloader.log, bootloader.stderr)
