"""A chatty container must not be able to fill the server's disk.

Reported from a Sysible Server console:

    systemd-journald[380]: Failed to create new system journal: No space left
    on device

JOURNALD WAS THE VICTIM, NOT THE CAUSE, and that distinction is the whole
reason this file exists -- the obvious reading is "cap the journal", and it
would have fixed nothing. journald is already bounded: SystemMaxUse defaults to
10% of the filesystem, capped at 4G, and journald.conf(5) says that when the
disk fills it stops writing rather than growing. It is simply the loudest
process on a full disk.

Docker's json-file driver is the thing with no bound. From its own source:

    var capval int64 = -1
    if capacity, ok := info.Config["max-size"]; ok {

-- a cap exists only if one is configured, and this image configured none. No
/etc/docker/daemon.json shipped at all, and no `logging:` block in any compose
file, so every container on every Sysible Server wrote log files that grew
until the disk ran out.

These tests read the file that actually ships. A malformed daemon.json does not
degrade anything gracefully: dockerd refuses to start, and a server whose whole
job is running containers does not come up. The image has no python3 or jq to
check it at build time, so it is checked here, where there is one.
"""
import json
import pathlib

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]
DAEMON_JSON = (REPO / "live-build" / "config" / "includes.chroot"
               / "etc" / "docker" / "daemon.json")

_UNITS = {"b": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}


def _to_bytes(size: str) -> int:
    """Docker sizes: a number and an optional unit suffix."""
    s = size.strip().lower()
    if s and s[-1] in _UNITS:
        return int(float(s[:-1]) * _UNITS[s[-1]])
    return int(float(s))


def test_the_image_ships_a_docker_daemon_config_at_all():
    assert DAEMON_JSON.is_file(), (
        f"{DAEMON_JSON.relative_to(REPO)} is not in the image, so dockerd runs "
        "on its defaults and container logs grow without limit")


def test_it_is_valid_json_or_docker_will_not_start():
    """Not a style check. dockerd exits on an unparseable daemon.json, and a
    Sysible Server that cannot start Docker has nothing left to do."""
    try:
        json.loads(DAEMON_JSON.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        pytest.fail(f"daemon.json does not parse ({e}); dockerd would refuse "
                    "to start and the server would come up with no apps")


def test_container_logs_are_capped():
    cfg = json.loads(DAEMON_JSON.read_text(encoding="utf-8"))
    opts = cfg.get("log-opts") or {}
    assert "max-size" in opts, (
        "no max-size, so json-file keeps capval at -1 and a single chatty "
        "container can fill the disk -- the reported failure")
    assert _to_bytes(opts["max-size"]) > 0


def test_the_number_of_log_files_is_capped_too():
    """max-size alone bounds one FILE. Without max-file the rotated ones
    accumulate, which bounds nothing."""
    opts = json.loads(DAEMON_JSON.read_text(encoding="utf-8")).get("log-opts") or {}
    assert "max-file" in opts, "max-size without max-file bounds nothing"
    assert int(opts["max-file"]) >= 2, \
        "max-file below 2 disables rotation entirely (rotate() returns early)"


def test_the_ceiling_per_container_is_a_sane_size():
    """max-file counts the ACTIVE file: moby's rotate() names its oldest
    `.{maxFiles-1}`, so N means N files in total. The ceiling per container is
    therefore max-size * max-file, and on a server running a dozen containers
    that number is multiplied by a dozen."""
    opts = json.loads(DAEMON_JSON.read_text(encoding="utf-8"))["log-opts"]
    ceiling = _to_bytes(opts["max-size"]) * int(opts["max-file"])
    assert ceiling <= 256 * 1024 ** 2, (
        f"{ceiling / 1024 ** 2:.0f} MB per container; across a full SLOP stack "
        "that is enough to refill the disk this was meant to protect")
    assert ceiling >= 16 * 1024 ** 2, (
        f"only {ceiling / 1024 ** 2:.0f} MB per container -- too little history "
        "to debug a crash with")


def test_the_driver_is_the_one_being_configured():
    """log-opts are per-driver. Setting json-file options while some other
    driver is in force configures nothing."""
    cfg = json.loads(DAEMON_JSON.read_text(encoding="utf-8"))
    assert cfg.get("log-driver") == "json-file", (
        f"log-driver is {cfg.get('log-driver')!r} but the options set are "
        "json-file's; they would be ignored")


def test_no_compose_file_quietly_overrides_the_cap():
    """A `logging:` block on a service beats the daemon default, so one of
    these could put a container back to unlimited without touching daemon.json
    -- and nothing else here would notice."""
    offenders = []
    for path in list(REPO.rglob("*.yml")) + list(REPO.rglob("*.yaml")):
        if ".git" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if "logging:" in text and "max-size" not in text:
            offenders.append(str(path.relative_to(REPO)))
    assert not offenders, (
        "these set a logging driver without a size cap, overriding the "
        f"daemon default back to unlimited: {offenders}")
