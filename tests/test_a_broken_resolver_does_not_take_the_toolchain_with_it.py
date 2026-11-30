"""A nameserver that mishandles EDNS0 must not silently break every Go tool.

Found on a VMware Fusion guest using the default "Share with my Mac" adapter.
The NAT gateway handed out as the only resolver answers a query carrying an
EDNS0 OPT with NOERROR, a CNAME, and NO address -- it echoes the client's OPT
back into the ANSWER section in place of the A record. Asked WITHOUT EDNS0 the
same server answers perfectly.

glibc never sends EDNS0, so ping, curl, apt and git all worked and the network
looked healthy. Go sends it unconditionally and has no option to stop, and
reads an answer with no address as "no such host". Almost the entire Sysible
toolkit is Go, so on that network none of it could resolve a name. It showed up
as `lookup auth.docker.io on 172.16.100.2:53: no such host` during the first
boot's image builds, while `getent hosts auth.docker.io` succeeded at the same
moment.

Adding a second nameserver cannot help: a fallback is consulted only when the
first FAILS, and this one succeeds. A local forwarder cannot help either --
dnsmasq with --edns-packet-max=512 still sent an OPT upstream and relayed the
broken answer unchanged. So the server itself has to be moved, which is what
this hook does and what these tests pin.
"""
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "live-build/config/includes.chroot/etc/dhcp/dhclient-exit-hooks.d/sysible-dns-edns0"

LEASE = "domain localdomain\nsearch localdomain\nnameserver 172.16.100.2\nnameserver 8.8.8.8\n"


def _dig(tmp_path, kind, counter=None):
    """A stand-in for dig. 'broken' answers only when asked without EDNS0 --
    the exact signature measured on the real server."""
    p = tmp_path / ("dig-" + kind)
    tally = 'printf x >> "%s"\n' % counter if counter else ""
    body = {
        "ok": "echo 10.1.2.3\n",
        "broken": 'for a in "$@"; do [ "$a" = "+noedns" ] && { echo 10.1.2.3; exit 0; }; done\nexit 0\n',
        "dead": "exit 0\n",
    }[kind]
    p.write_text("#!/bin/sh\n" + tally + body)
    p.chmod(0o755)
    return p


def _run(tmp_path, dig, resolv_text=LEASE, reason="BOUND", state=None, resolv=None):
    resolv = resolv or (tmp_path / "resolv.conf")
    resolv.write_text(resolv_text)
    state = state or (tmp_path / "state")
    script = (
        f'reason={reason}\n'
        f'SYSIBLE_DNS_DIG="{dig}"\n'
        f'SYSIBLE_DNS_RESOLV="{resolv}"\n'
        f'SYSIBLE_DNS_STATE="{state}"\n'
        f'. "{HOOK}"\n'
        f'printf "rc=%s" "$?"\n'
    )
    r = subprocess.run(["sh", "-c", script], capture_output=True, text=True)
    return r, resolv.read_text(), Path(state)


def _servers(text):
    return [l.split()[1] for l in text.splitlines() if l.startswith("nameserver")]


# --- 1. it has to be runnable by dhclient-script at all -----------------------

def test_the_hook_ships():
    assert HOOK.is_file(), "nothing detects a resolver that mishandles EDNS0"


def test_it_is_executable():
    assert HOOK.stat().st_mode & 0o111, "run-parts lists it but hygiene says +x"


def test_run_parts_will_actually_run_the_filename():
    """run_hookdir selects with `run-parts --list`, which silently skips any
    name outside [a-zA-Z0-9_-] -- a dot in the filename makes the hook vanish
    with no error anywhere."""
    assert re.fullmatch(r"[a-zA-Z0-9_-]+", HOOK.name), HOOK.name


def test_it_is_valid_posix_sh():
    r = subprocess.run(["sh", "-n", str(HOOK)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_it_never_calls_exit():
    """dhclient-script SOURCES hooks (`. $script` in run_hook), so a bare exit
    terminates dhclient-script itself and the lease is never finished."""
    offenders = [l for l in HOOK.read_text().splitlines()
                 if re.match(r"\s*exit(\s|$)", l)]
    assert not offenders, f"a sourced hook must return, not exit: {offenders}"


def test_it_only_acts_on_the_reasons_that_rewrote_resolv_conf(tmp_path):
    _, after, _ = _run(tmp_path, _dig(tmp_path, "broken"), reason="EXPIRE")
    assert after == LEASE, "it rewrote resolv.conf on a reason that never wrote one"


# --- 2. the verdict ----------------------------------------------------------

def test_a_healthy_resolver_is_left_exactly_alone(tmp_path):
    r, after, state = _run(tmp_path, _dig(tmp_path, "ok"))
    assert "rc=0" in r.stdout, r.stderr
    assert after == LEASE, "it reordered a resolver that answers EDNS0 correctly"
    assert not (state / "demoted").exists()


def test_a_broken_resolver_is_demoted_and_not_removed(tmp_path):
    r, after, state = _run(tmp_path, _dig(tmp_path, "broken"))
    assert "rc=0" in r.stdout, r.stderr
    assert _servers(after) == ["8.8.8.8", "172.16.100.2"], _servers(after)
    assert (state / "demoted").read_text().strip() == "172.16.100.2", \
        "nothing records which server was moved, so nothing can explain it at login"


def test_an_unreachable_resolver_is_not_mistaken_for_a_broken_one(tmp_path):
    """Both probes failing means the network is not up, not that the server is
    broken. Reordering on that would fire on every boot of an offline host."""
    _, after, state = _run(tmp_path, _dig(tmp_path, "dead"))
    assert after == LEASE
    assert not (state / "demoted").exists()


def test_it_does_nothing_at_all_without_dig(tmp_path):
    _, after, _ = _run(tmp_path, tmp_path / "no-such-dig")
    assert after == LEASE, "it changed the resolver order with no way to test it"


# --- 3. the rewrite must not damage the file ---------------------------------

def test_every_other_line_survives_the_rewrite(tmp_path):
    text = ("# written by dhclient\ndomain localdomain\nsearch a.example b.example\n"
            "nameserver 172.16.100.2\noptions ndots:2 timeout:1\nnameserver 8.8.8.8\n")
    _, after, _ = _run(tmp_path, _dig(tmp_path, "broken"), resolv_text=text)
    for line in ("# written by dhclient", "domain localdomain",
                 "search a.example b.example", "options ndots:2 timeout:1"):
        assert line in after, f"the rewrite dropped: {line}"


def test_the_other_servers_keep_their_order_behind_the_fallback(tmp_path):
    text = ("nameserver 172.16.100.2\nnameserver 10.0.0.53\nnameserver 8.8.8.8\n")
    _, after, _ = _run(tmp_path, _dig(tmp_path, "broken"), resolv_text=text)
    assert _servers(after) == ["8.8.8.8", "172.16.100.2", "10.0.0.53"], _servers(after)


def test_the_fallback_is_not_duplicated(tmp_path):
    _, after, _ = _run(tmp_path, _dig(tmp_path, "broken"))
    assert _servers(after).count("8.8.8.8") == 1, _servers(after)


def test_a_second_run_is_idempotent(tmp_path):
    dig = _dig(tmp_path, "broken")
    state = tmp_path / "state"
    resolv = tmp_path / "resolv.conf"
    _run(tmp_path, dig, state=state, resolv=resolv)
    first = resolv.read_text()
    r = subprocess.run(["sh", "-c",
        f'reason=RENEW\nSYSIBLE_DNS_DIG="{dig}"\nSYSIBLE_DNS_RESOLV="{resolv}"\n'
        f'SYSIBLE_DNS_STATE="{state}"\n. "{HOOK}"\n'], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert resolv.read_text() == first, "a renewal kept reshuffling the file"


# --- 4. the probe must not run on every renewal ------------------------------

def test_the_verdict_is_cached_across_leases(tmp_path):
    counter = tmp_path / "calls"
    dig = _dig(tmp_path, "broken", counter=counter)
    state = tmp_path / "state"
    _run(tmp_path, dig, state=state)
    first = counter.read_text()
    _run(tmp_path, dig, state=state)
    assert counter.read_text() == first, \
        "it probed again on renewal; a lease renews for the life of the host"


def test_an_inconclusive_probe_is_never_cached(tmp_path):
    """Caching 'unknown' would freeze an offline-at-boot host into never
    detecting the fault once the network came up."""
    counter = tmp_path / "calls"
    dig = _dig(tmp_path, "dead", counter=counter)
    state = tmp_path / "state"
    _run(tmp_path, dig, state=state)
    first = len(counter.read_text())
    _run(tmp_path, dig, state=state)
    assert len(counter.read_text()) > first, "it remembered a verdict it never reached"


def test_a_healthy_verdict_clears_a_stale_marker(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "demoted").write_text("172.16.100.2\n")
    _run(tmp_path, _dig(tmp_path, "ok"), state=state)
    assert not (state / "demoted").exists(), \
        "the login notice would keep claiming a demotion that no longer applies"


# --- 5. the build must refuse to ship a fix that cannot fire -----------------

VERIFY = ROOT / "live-build/config/hooks/normal/9500-sysible-verify.hook.chroot"


def test_the_build_verifier_requires_the_hook():
    """Shipping the hook and shipping a WORKING hook are different claims. This
    one is checked in the chroot at build time, where a missing file is still
    cheap to fix."""
    t = VERIFY.read_text()
    assert "dhclient-exit-hooks.d/sysible-dns-edns0" in t, \
        "the build would happily produce an ISO without the resolver fix"


def test_the_build_verifier_requires_dig():
    """The hook FAILS OPEN without dig: no verdict, no reordering, no message.
    An image with the hook and without dnsutils carries a fix that can never run
    and says nothing about it."""
    t = VERIFY.read_text()
    assert re.search(r"command -v dig\b", t), \
        "nothing at build time checks that the hook's only tool is present"
