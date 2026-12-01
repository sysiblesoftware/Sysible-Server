"""Stamp (or check) the sync-sha256 header on files shipped in more than one repo.

`install-sysible` ships byte-identical on Sysible Workstation and Sysible Server.
They used to be two copies and they drifted — silently, for long enough that
"install the Sysible software" meant something different on each edition. The
header line is the guard: each repo's tests recompute it, so editing one copy
without restamping fails in that repo alone, immediately, with no need for the
other repo to be checked out. And since the hash covers everything else in the
file, two copies can only carry the same stamp by being the same file.

    python tests/stamp_sync.py            # rewrite the header in place
    python tests/stamp_sync.py --check    # verify it (what the tests do)
"""
import hashlib
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PLACEHOLDER = "0" * 64
HEADER = "# sync-sha256: "

# Files that must stay identical across the edition repos.
SHARED = [
    # The script that assembles the published apt suite. Identical in both
    # editions BY ACCIDENT until now: it was never guarded, and the two share one
    # aptly database, so a change made here and not there would have one edition's
    # publish undoing the other's. The retirement list for the old cross-edition
    # package names lives in it, which is exactly the kind of change that lands in
    # one repo and is forgotten in the other.
    "scripts/publish-repo.sh",
    "packages/sysible-cli/install-sysible",
    # The shim the OS ships so `sysiblectl` is a command before the platform
    # exists. It was NOT guarded, and it drifted: a fallback added to one
    # edition left the other still answering "the platform is not installed
    # on this host" for a verb it could have served. Guarded now.
    "packages/sysible-cli/sysiblectl",
    # The two alias names, shipped from the package for the same reason as the
    # installer itself. `sysible-install` is how Sysible Server is installed, so
    # it is the name an operator is most likely to type.
    "packages/sysible-cli/sysible-install",
    "packages/sysible-cli/install-sysible-controller",
    "live-build/config/includes.chroot/usr/local/bin/sysible-hint",
    "live-build/config/includes.chroot/usr/local/bin/sysible-release-check",
    # Both DNS hooks. They are byte-identical in the two editions and were
    # unguarded, which is the drift this mechanism exists to stop: the enter
    # hook decides the resolver ORDER and the exit hook decides when that order
    # is overridden, so a fix landing in one edition alone would leave the other
    # resolving differently for reasons nobody could see from either tree.
    "live-build/config/includes.chroot/etc/dhcp/dhclient-enter-hooks.d/sysible-dns",
    "live-build/config/includes.chroot/etc/dhcp/dhclient-exit-hooks.d/sysible-dns-edns0",
    "live-build/config/includes.chroot/usr/lib/sysible/sysible-dns-guard",
    "live-build/config/includes.chroot/etc/NetworkManager/dispatcher.d/90-sysible-dns-edns0",
]


def digest(text: str) -> str:
    """Hash the file with its own stamp blanked, so the stamp can live inside it."""
    out = []
    for line in text.splitlines(keepends=True):
        if line.startswith(HEADER):
            line = HEADER + PLACEHOLDER + "\n"
        out.append(line)
    return hashlib.sha256("".join(out).encode()).hexdigest()


def stamped(text: str) -> str | None:
    for line in text.splitlines():
        if line.startswith(HEADER):
            return line[len(HEADER):].strip()
    return None


def restamp(text: str) -> str:
    want = digest(text)
    out = []
    for line in text.splitlines(keepends=True):
        if line.startswith(HEADER):
            line = HEADER + want + "\n"
        out.append(line)
    return "".join(out)


def main(argv):
    check = "--check" in argv
    bad = 0
    for rel in SHARED:
        p = REPO / rel
        text = p.read_text()
        if stamped(text) is None:
            print(f"{rel}: no '{HEADER.strip()}' line", file=sys.stderr)
            bad = 1
            continue
        want = digest(text)
        if stamped(text) == want:
            print(f"{rel}: ok ({want[:12]}…)")
            continue
        if check:
            print(f"{rel}: stamp is {stamped(text)[:12]}…, content hashes to "
                  f"{want[:12]}… — run: python tests/stamp_sync.py", file=sys.stderr)
            bad = 1
        else:
            p.write_text(restamp(text))
            print(f"{rel}: stamped {want[:12]}…")
    return bad


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
