"""A release that lost an asset must fail the build and name the file.

Server run 51058714190 (amd64, v1.0.11) built the ISO, split it, wrote both
checksum manifests and signed them, then died in `Publish release`: GitHub
answered the upload of `sysible-server-amd64.iso.00.part` (~1.9 GB) with its
generic 500 "Unicorn!" HTML page. Five of the seven amd64 assets were already
up. The job went red and the release -- already published three minutes earlier
by the arm64 run -- stayed PUBLIC, carrying `.01.part`, both manifests and both
signatures, and not `.00.part`. The amd64 image could not be reassembled by
anyone who downloaded it.

Nothing in the workflow noticed. A red build beside a release that looks
finished is not a signal that reaches anybody in time; this one was found by a
person, which is the same way the defective v1.0.12 Workstation release was
found.

So these tests drive the REAL script against a stub of the GitHub release API
that can be told to fail a specific upload, the same way the rest of this suite
drives the real shell helpers against a PATH of fakes. Three things have to hold
and none of them held in December:

  * a transient 5xx on one asset is RETRIED, and the release ends up complete;
  * an upload that keeps failing produces a NON-ZERO exit that NAMES the file;
  * a release is not published until the whole set is confirmed.

The stub returns an HTML body for its 500s on purpose. The real failure did,
and a verifier that assumes the error body is JSON falls over on the one case
it exists for.
"""
import importlib.util
import json
import pathlib
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "verify-release-assets.py"

UNICORN = (b"<html><body><h1>Unicorn!</h1>"
           b"<p>Something went wrong.</p></body></html>")


def _load_script():
    assert SCRIPT.is_file(), "%s is missing -- the publish path has no verifier" % SCRIPT
    spec = importlib.util.spec_from_file_location("verify_release_assets", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


verifier = _load_script()


class FakeHub:
    """Just enough of the release API, with a switch for making uploads fail."""

    def __init__(self, draft=False, assets=()):
        self.release = {
            "id": 7001,
            "tag_name": "v1.0.11",
            "draft": draft,
            "prerelease": False,
            "html_url": "https://example.invalid/releases/v1.0.11",
        }
        self.assets = {}
        self._next_id = 9000
        for name, size, state in assets:
            self.add_asset(name, size, state)
        # name -> how many more uploads of it to fail. None means "always".
        self.fail_uploads = {}
        self.upload_log = []
        self.deleted = []
        self.patches = []

    def add_asset(self, name, size, state="uploaded"):
        self._next_id += 1
        self.assets[name] = {"id": self._next_id, "name": name,
                             "size": size, "state": state}
        return self.assets[name]

    def should_fail(self, name):
        if name not in self.fail_uploads:
            return False
        remaining = self.fail_uploads[name]
        if remaining is None:
            return True
        if remaining <= 0:
            return False
        self.fail_uploads[name] = remaining - 1
        return True


class _Handler(BaseHTTPRequestHandler):
    hub = None                      # set per-server below

    def log_message(self, *a):      # keep pytest output readable
        pass

    # -- helpers ------------------------------------------------------
    def _send(self, code, payload=None, raw=None, ctype="application/json"):
        body = raw if raw is not None else json.dumps(payload or {}).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _release_json(self):
        rel = dict(self.hub.release)
        rel["upload_url"] = ("http://%s/uploads/repos/acme/widget/releases/7001/assets"
                             "{?name,label}" % self.headers.get("Host"))
        rel["assets"] = list(self.hub.assets.values())
        return rel

    # -- routes -------------------------------------------------------
    def do_GET(self):
        path = urlparse(self.path).path
        if path.startswith("/repos/acme/widget/releases/tags/"):
            tag = path.rsplit("/", 1)[1]
            # A draft has no git tag, so GitHub really does 404 here.
            if self.hub.release["draft"] or self.hub.release["tag_name"] != tag:
                return self._send(404, {"message": "Not Found"})
            return self._send(200, self._release_json())
        if path == "/repos/acme/widget/releases":
            page = int(parse_qs(urlparse(self.path).query).get("page", ["1"])[0])
            return self._send(200, [self._release_json()] if page == 1 else [])
        if path == "/repos/acme/widget/releases/7001":
            return self._send(200, self._release_json())
        if path == "/repos/acme/widget/releases/7001/assets":
            page = int(parse_qs(urlparse(self.path).query).get("page", ["1"])[0])
            listed = list(self.hub.assets.values()) if page == 1 else []
            return self._send(200, listed)
        return self._send(404, {"message": "no route %s" % path})

    def do_POST(self):
        parsed = urlparse(self.path)
        if not parsed.path.endswith("/releases/7001/assets"):
            return self._send(404, {"message": "no route"})
        name = parse_qs(parsed.query)["name"][0]
        size = int(self.headers.get("Content-Length") or 0)
        # Read the body off the wire whatever happens, so a failing upload
        # costs what a real one does and the connection stays usable.
        remaining = size
        while remaining > 0:
            remaining -= len(self.rfile.read(min(65536, remaining)) or b"")
        self.hub.upload_log.append(name)
        if self.hub.should_fail(name):
            # HTML, not JSON -- exactly what the real 500 served.
            return self._send(500, raw=UNICORN, ctype="text/html")
        if name in self.hub.assets:
            return self._send(422, {"errors": [{"code": "already_exists"}]})
        return self._send(201, self.hub.add_asset(name, size))

    def do_DELETE(self):
        path = urlparse(self.path).path
        prefix = "/repos/acme/widget/releases/assets/"
        if not path.startswith(prefix):
            return self._send(404, {"message": "no route"})
        asset_id = int(path[len(prefix):])
        for name, asset in list(self.hub.assets.items()):
            if asset["id"] == asset_id:
                del self.hub.assets[name]
                self.hub.deleted.append(name)
                return self._send(204, raw=b"")
        return self._send(404, {"message": "no such asset"})

    def do_PATCH(self):
        path = urlparse(self.path).path
        if path != "/repos/acme/widget/releases/7001":
            return self._send(404, {"message": "no route"})
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.hub.patches.append(body)
        self.hub.release.update(body)
        return self._send(200, self._release_json())


@pytest.fixture
def hub():
    return FakeHub()


@pytest.fixture
def serve(monkeypatch):
    """Run a FakeHub on localhost; yields a function returning its api base."""
    servers = []

    def _serve(hub_obj):
        handler = type("_H", (_Handler,), {"hub": hub_obj})
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        servers.append(srv)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return "http://127.0.0.1:%d" % srv.server_address[1]

    # No real waiting: the point under test is that it retries, not how long
    # it sleeps between tries. BACKOFF itself is asserted on separately.
    monkeypatch.setattr(verifier, "BACKOFF", (0, 0, 0, 0, 0))
    monkeypatch.setenv("GITHUB_TOKEN", "stub-token")
    yield _serve
    for srv in servers:
        srv.shutdown()


# The seven amd64 assets of a Server release, at believable sizes.
PARTS = {
    "sysible-server-amd64.iso.00.part": 4096,
    "sysible-server-amd64.iso.01.part": 2048,
    "SHA256SUMS.amd64": 91,
    "SHA256SUMS.amd64.gpg": 228,
    "SHA256SUMS.amd64.parts": 198,
    "SHA256SUMS.amd64.parts.gpg": 228,
    "REASSEMBLE.amd64.md": 1064,
}


@pytest.fixture
def release_dir(tmp_path):
    d = tmp_path / "release"
    d.mkdir()
    for name, size in PARTS.items():
        (d / name).write_bytes(b"x" * size)
    return d


def run(api, release_dir, *extra):
    return verifier.main(["--repo", "acme/widget", "--tag", "v1.0.11",
                          "--dir", str(release_dir), "--api-base", api,
                          *extra])


def test_a_complete_release_passes(serve, hub, release_dir, capsys):
    """The green case, and the one that proves the rest is not passing by
    accident: every expected asset listed, complete, state=uploaded."""
    for name, size in PARTS.items():
        hub.add_asset(name, size)
    rc = run(serve(hub), release_dir)
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "all 7 assets present, complete and state=uploaded" in out
    # Nothing was re-uploaded: a verifier that re-pushes 3.4 GB on every green
    # run is not one anybody will keep.
    assert hub.upload_log == [], hub.upload_log


def test_the_whole_expected_list_is_asserted_for_this_architecture(
        serve, hub, release_dir, capsys):
    """Every file in release/ is named in the output, and release/ for this job
    holds exactly this arch's set -- so a green run has stated what it checked
    rather than only that it checked something."""
    for name, size in PARTS.items():
        hub.add_asset(name, size)
    assert run(serve(hub), release_dir) == 0
    out = capsys.readouterr().out
    for name in PARTS:
        assert name in out, "%s was never mentioned, so nothing asserted it" % name


def test_the_500_that_lost_v1_0_11_is_retried(serve, hub, release_dir, capsys):
    """THE BUG. One transient 500 on the big part, exactly as in run
    51058714190: five assets up, that one not. It must be re-uploaded, not
    lost."""
    for name, size in PARTS.items():
        if name != "sysible-server-amd64.iso.00.part":
            hub.add_asset(name, size)
    hub.fail_uploads["sysible-server-amd64.iso.00.part"] = 1   # fails once
    rc = run(serve(hub), release_dir)
    out = capsys.readouterr().out
    assert rc == 0, out
    assert hub.upload_log.count("sysible-server-amd64.iso.00.part") == 2, (
        "the upload was tried %d time(s); one transient 500 still loses the "
        "release:\n%s" % (hub.upload_log.count("sysible-server-amd64.iso.00.part"), out))
    assert hub.assets["sysible-server-amd64.iso.00.part"]["size"] == 4096


def test_an_upload_that_keeps_failing_names_the_missing_asset(
        serve, hub, release_dir, capsys):
    """THE OTHER HALF. When retrying does not save it, the job must go red and
    say WHICH file is not there -- the thing nobody could read off run
    51058714190 without opening the release page."""
    for name, size in PARTS.items():
        if name != "sysible-server-amd64.iso.00.part":
            hub.add_asset(name, size)
    hub.fail_uploads["sysible-server-amd64.iso.00.part"] = None   # always fails
    rc = run(serve(hub), release_dir, "--attempts", "2")
    out = capsys.readouterr().out
    assert rc == 1, out
    assert "FAILED" in out
    assert "sysible-server-amd64.iso.00.part" in out
    assert "1 of 7 assets are missing or incomplete" in out, out
    # And the assets that DID land are not reported as missing.
    assert "sysible-server-amd64.iso.01.part    absent" not in out


def test_a_truncated_asset_counts_as_missing(serve, hub, release_dir, capsys):
    """An interrupted upload can leave a short asset behind. It is listed, it
    is downloadable, and `sha256sum -c` fails on the user's machine -- so size
    is part of the check, not just presence."""
    for name, size in PARTS.items():
        hub.add_asset(name, size)
    hub.assets["sysible-server-amd64.iso.00.part"]["size"] = 1234
    rc = run(serve(hub), release_dir, "--no-repair")
    out = capsys.readouterr().out
    assert rc == 1, out
    assert "truncated" in out
    assert "sysible-server-amd64.iso.00.part" in out


def test_an_asset_stuck_in_starter_counts_as_missing(serve, hub, release_dir, capsys):
    """GitHub leaves a failed upload behind in state `starter`: present in the
    list, not downloadable, and it blocks re-uploading the same name. Presence
    alone would call this release complete."""
    for name, size in PARTS.items():
        hub.add_asset(name, size)
    hub.assets["SHA256SUMS.amd64.gpg"]["state"] = "starter"
    assert run(serve(hub), release_dir, "--no-repair") == 1
    out = capsys.readouterr().out
    assert "state=starter" in out and "SHA256SUMS.amd64.gpg" in out


def test_the_stub_is_deleted_before_the_asset_is_re_uploaded(
        serve, hub, release_dir, capsys):
    """Repair has to clear the dead asset first, or the re-upload gets a 422
    `already_exists` and the release stays broken."""
    for name, size in PARTS.items():
        hub.add_asset(name, size)
    hub.assets["sysible-server-amd64.iso.00.part"]["state"] = "starter"
    rc = run(serve(hub), release_dir)
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "sysible-server-amd64.iso.00.part" in hub.deleted, out
    assert hub.assets["sysible-server-amd64.iso.00.part"]["state"] == "uploaded"


def test_an_incomplete_draft_is_never_published(serve, release_dir, capsys):
    """The point of holding it as a draft: an incomplete set is not publicly
    downloadable, because it was never published."""
    hub = FakeHub(draft=True)
    for name, size in PARTS.items():
        if name != "SHA256SUMS.amd64.parts":
            hub.add_asset(name, size)
    hub.fail_uploads["SHA256SUMS.amd64.parts"] = None
    rc = run(serve(hub), release_dir, "--attempts", "2", "--publish-when-complete")
    out = capsys.readouterr().out
    assert rc == 1, out
    assert hub.patches == [], "a release missing an asset was published anyway"
    assert hub.release["draft"] is True
    assert "still a DRAFT" in out


def test_a_complete_draft_is_published(serve, release_dir, capsys):
    """And the other side of it -- holding it as a draft is only acceptable if
    a good run actually publishes it."""
    hub = FakeHub(draft=True)
    for name, size in PARTS.items():
        hub.add_asset(name, size)
    rc = run(serve(hub), release_dir, "--publish-when-complete")
    out = capsys.readouterr().out
    assert rc == 0, out
    assert hub.patches == [{"draft": False}], out
    assert hub.release["draft"] is False


def test_a_draft_is_found_even_though_it_has_no_tag(serve, release_dir, capsys):
    """A draft release has no git tag, so /releases/tags/<tag> 404s for one.
    Resolving only that way would report 'no release' for a release that is
    sitting right there."""
    hub = FakeHub(draft=True)
    for name, size in PARTS.items():
        hub.add_asset(name, size)
    assert run(serve(hub), release_dir) == 0
    assert "release id=7001  draft=True" in capsys.readouterr().out


def test_a_published_but_incomplete_release_says_so_loudly(
        serve, hub, release_dir, capsys):
    """Two arches share one tag, so the second run always finds the release
    already published -- v1.0.11's exact situation. The message has to say the
    broken set is live, because draft-holding cannot help there."""
    for name, size in PARTS.items():
        if name != "sysible-server-amd64.iso.00.part":
            hub.add_asset(name, size)
    assert run(serve(hub), release_dir, "--no-repair") == 1
    out = capsys.readouterr().out
    assert "PUBLISHED and INCOMPLETE" in out
    assert "cannot be reassembled" in out


def test_a_missing_release_is_a_failure_not_a_pass(serve, hub, release_dir, capsys):
    """If the publish step died before creating anything, there is no release
    and none of the files exist anywhere. Reporting that as fine is how a
    verifier becomes decoration."""
    hub.release["tag_name"] = "v9.9.9"          # nothing matches v1.0.11
    assert run(serve(hub), release_dir) == 1
    assert "no release found for tag v1.0.11" in capsys.readouterr().out


def test_an_empty_release_directory_cannot_pass(serve, hub, tmp_path, capsys):
    """A check with nothing to check must not report success -- the same
    failure mode as a scan whose regex stopped matching."""
    empty = tmp_path / "release"
    empty.mkdir()
    for name, size in PARTS.items():
        hub.add_asset(name, size)
    with pytest.raises(SystemExit) as exc:
        run(serve(hub), empty)
    assert "holds no files" in str(exc.value)


def test_a_whole_class_of_file_going_missing_is_caught(serve, hub, tmp_path):
    """The expected set is built from release/, so it cannot by itself notice
    that release/ has no parts in it at all -- it would simply expect none.
    That used to be the action's fail_on_unmatched_files, which no longer fails
    the job, so --require carries it."""
    d = tmp_path / "release"
    d.mkdir()
    for name in ("SHA256SUMS.amd64", "SHA256SUMS.amd64.gpg", "REASSEMBLE.amd64.md"):
        (d / name).write_bytes(b"x" * 64)
        hub.add_asset(name, 64)
    api = serve(hub)
    # Every file present and complete -- and no ISO at all.
    assert verifier.main(["--repo", "acme/widget", "--tag", "v1.0.11",
                          "--dir", str(d), "--api-base", api]) == 0
    with pytest.raises(SystemExit) as exc:
        verifier.main(["--repo", "acme/widget", "--tag", "v1.0.11", "--dir", str(d),
                       "--api-base", api, "--require", "*.part"])
    assert "*.part matches nothing" in str(exc.value)


def test_a_satisfied_require_glob_does_not_complain(serve, hub, release_dir):
    for name, size in PARTS.items():
        hub.add_asset(name, size)
    assert run(serve(hub), release_dir, "--require", "*.part",
               "--require", "SHA256SUMS.*", "--require", "REASSEMBLE.*.md") == 0


def test_a_bad_token_fails_immediately_instead_of_retrying(
        serve, hub, release_dir, capsys, monkeypatch):
    """A deliberately bad token is the forced-failure drill in the brief. 401
    is not transient: it must name the asset and stop, not spend four attempts
    re-sending 1.9 GB to prove the credentials are still wrong."""
    for name, size in PARTS.items():
        if name != "REASSEMBLE.amd64.md":
            hub.add_asset(name, size)

    api = serve(hub)
    real_request = verifier._request

    def unauthorized(method, url, token, **kw):
        if method == "POST":
            raise verifier.ApiError(401, '{"message":"Bad credentials"}', url)
        return real_request(method, url, token, **kw)

    monkeypatch.setattr(verifier, "_request", unauthorized)
    rc = run(api, release_dir)
    out = capsys.readouterr().out
    assert rc == 1, out
    assert "REASSEMBLE.amd64.md" in out
    assert "not a transient failure" in out
    assert out.count("attempt 1/4") == 1 and "attempt 2/4" not in out, out


def test_no_token_is_refused(serve, hub, release_dir, monkeypatch):
    """Running tokenless would list no assets and could be mistaken for a
    pass."""
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    with pytest.raises(SystemExit) as exc:
        run(serve(hub), release_dir)
    assert "no GITHUB_TOKEN" in str(exc.value)


def test_the_backoff_is_long_enough_to_be_worth_having():
    """Retrying a multi-gigabyte upload one second after a 500 is not a retry,
    it is a second failure. (The tests above zero this out deliberately; it is
    asserted here so zeroing it cannot hide a bad default.)"""
    assert verifier.BACKOFF[0] >= 10, verifier.BACKOFF
    assert sum(verifier.BACKOFF[:3]) >= 120, verifier.BACKOFF


def test_retryable_and_fatal_statuses_are_not_confused():
    assert verifier.ApiError(500, "", "u").retryable
    assert verifier.ApiError(502, "", "u").retryable
    assert verifier.ApiError(429, "", "u").retryable
    assert not verifier.ApiError(401, "", "u").retryable
    assert not verifier.ApiError(403, "", "u").retryable
    assert not verifier.ApiError(404, "", "u").retryable
    assert not verifier.ApiError(422, "", "u").retryable


def test_an_html_error_body_does_not_break_the_verifier(serve, hub, release_dir):
    """The 500 that caused all this served an HTML page. A verifier that
    assumes JSON errors crashes on the single case it was written for, and a
    crash in this step is indistinguishable from the bug."""
    for name, size in PARTS.items():
        if name != "SHA256SUMS.amd64":
            hub.add_asset(name, size)
    hub.fail_uploads["SHA256SUMS.amd64"] = None
    rc = run(serve(hub), release_dir, "--attempts", "2")
    assert rc == 1          # a clean failure, not a traceback


def test_the_script_exits_non_zero_from_the_shell(serve, hub, release_dir, tmp_path):
    """The workflow runs this as a command, and a step only goes red on the
    exit status. Everything above calls main() directly, which would not catch
    a script that returns 1 and then exits 0."""
    for name, size in PARTS.items():
        if name != "sysible-server-amd64.iso.01.part":
            hub.add_asset(name, size)
    hub.fail_uploads["sysible-server-amd64.iso.01.part"] = None
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", "acme/widget", "--tag", "v1.0.11",
         "--dir", str(release_dir), "--api-base", serve(hub), "--attempts", "1"],
        capture_output=True, text=True, env={**__import__("os").environ,
                                             "GITHUB_TOKEN": "stub-token"})
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "sysible-server-amd64.iso.01.part" in proc.stdout


# ---------------------------------------------------------------------------
# The workflow has to actually CALL the thing above. The script passing its own
# tests while nothing invokes it is how a guard becomes documentation -- which
# this suite has been bitten by before (tests/ existed and CI ran none of them).
# ---------------------------------------------------------------------------

yaml = pytest.importorskip("yaml")

ISO = ROOT / ".github" / "workflows" / "iso.yml"


def _iso_steps():
    d = yaml.safe_load(ISO.read_text(encoding="utf-8"))
    return d["jobs"]["iso"]["steps"]


def _step(name_fragment):
    for s in _iso_steps():
        if name_fragment.lower() in (s.get("name") or "").lower():
            return s
    raise AssertionError("no step in iso.yml matching %r; found: %s"
                         % (name_fragment, [s.get("name") for s in _iso_steps()]))


def test_the_publish_step_is_followed_by_the_verifier():
    """Order matters: verifying before the upload would check nothing, and
    telling the website about a release nobody verified is the old behaviour."""
    names = [(s.get("name") or s.get("uses") or "") for s in _iso_steps()]
    pub = next(i for i, n in enumerate(names) if n == "Publish release")
    chk = next(i for i, n in enumerate(names) if "actually landed" in n)
    assert pub < chk, names
    website = [i for i, n in enumerate(names) if "Notify website" in n]
    assert not website or chk < website[0], (
        "the website is told about the release before anything verified it")


def test_the_verifier_runs_even_when_the_publish_step_failed():
    """THE WHOLE POINT. A 500 fails the publish step; without this the verify
    step is skipped and the release is left exactly as broken as v1.0.11."""
    cond = _step("actually landed")["if"]
    assert "cancelled()" in cond, (
        "the verify step has no !cancelled() guard, so a failed publish step "
        "skips it and nothing repairs or reports the release: %r" % cond)
    assert "steps.publish" in cond, cond


def test_the_publish_step_can_be_referred_to_at_all():
    assert _step("Publish release").get("id") == "publish"


def test_the_verifier_is_the_step_that_decides():
    """The action soft-fails on purpose; if it ever hard-fails again, the job
    dies before the repair runs and publish-apt is skipped with it."""
    assert _step("Publish release").get("continue-on-error") is True, (
        "the publish step hard-fails again, so one transient 5xx still skips "
        "the repair AND the apt publish")
    assert _step("actually landed").get("continue-on-error") in (None, False), (
        "the verify step cannot be allowed to soft-fail -- it is the gate")


def test_the_release_is_created_as_a_draft():
    """So the first arch to cut a tag can never expose an incomplete set."""
    assert _step("Publish release")["with"].get("draft") is True


def test_the_verifier_is_told_what_a_release_looks_like():
    """fail_on_unmatched_files can no longer fail the job, so the globs it
    stood for are declared to the verifier instead. Without them the expected
    set is derived from the same directory it is checking, and a split that
    produced no parts would pass."""
    run = _step("actually landed")["run"]
    assert "verify-release-assets.py" in run, run
    for glob in ("'*.part'", "'SHA256SUMS.*'", "'REASSEMBLE.*.md'"):
        assert "--require %s" % glob in run, (
            "%s is not required, so a release missing that whole class of file "
            "would verify clean:\n%s" % (glob, run))
    assert "--publish-when-complete" in run, run


def test_the_verifier_gets_a_token():
    env = _step("actually landed").get("env") or {}
    assert any("GITHUB_TOKEN" == k for k in env), env
    assert "RELEASE_TAG" in env, (
        "the verify step resolves no tag, so it cannot find the release the "
        "publish step was working on: %s" % env)


def test_the_verifier_ships_with_the_repo():
    assert SCRIPT.is_file()
    assert "release" in SCRIPT.read_text(encoding="utf-8")


def test_a_500_on_reading_the_asset_list_is_retried_too(monkeypatch, serve, hub,
                                                        release_dir, capsys):
    """Being strict about transient failures on the upload and brittle about
    them on the GET would be daft: a 500 on 'list the assets' would crash the
    one step whose job is not falling over when GitHub hiccups."""
    for name, size in PARTS.items():
        hub.add_asset(name, size)
    api = serve(hub)
    real = verifier._request
    calls = {"n": 0}

    def flaky(method, url, token, **kw):
        if method == "GET" and "/assets" in url:
            calls["n"] += 1
            if calls["n"] == 1:
                raise verifier.ApiError(502, "<html>Unicorn!</html>", url)
        return real(method, url, token, **kw)

    monkeypatch.setattr(verifier, "_request", flaky)
    monkeypatch.setattr(verifier.time, "sleep", lambda *_: None)
    rc = run(api, release_dir)
    out = capsys.readouterr().out
    assert rc == 0, out
    assert calls["n"] >= 2, "the failed GET was never retried"


def test_a_read_that_keeps_failing_is_not_silently_swallowed(monkeypatch, serve,
                                                             hub, release_dir):
    """Retrying a GET must not become ignoring one -- an unreadable asset list
    is not an empty asset list."""
    for name, size in PARTS.items():
        hub.add_asset(name, size)
    api = serve(hub)
    real = verifier._request

    def always_502(method, url, token, **kw):
        if method == "GET" and "/assets" in url:
            raise verifier.ApiError(502, "<html>Unicorn!</html>", url)
        return real(method, url, token, **kw)

    monkeypatch.setattr(verifier, "_request", always_502)
    monkeypatch.setattr(verifier.time, "sleep", lambda *_: None)
    with pytest.raises(verifier.ApiError):
        run(api, release_dir)
