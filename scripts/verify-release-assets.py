#!/usr/bin/env python3
"""Make sure a release really carries every file it was supposed to.

WHY THIS EXISTS
---------------
Server run 51058714190 (amd64, v1.0.11) built the ISO, split it, checksummed it
and signed the manifests, then died in `Publish release`: GitHub answered one of
the seven asset uploads with its generic 500 "Unicorn!" HTML page, part way
through `sysible-server-amd64.iso.00.part` (~1.9 GB). Five assets were already
up. The job went red -- and the release stayed PUBLIC with six of seven files.

v1.0.11 therefore shipped `sysible-server-amd64.iso.01.part`, both checksum
manifests and both signatures, but not `.00.part`. Nothing could reassemble the
amd64 image. Nothing in the workflow noticed; a red build next to a public
release that looks finished is not a signal anybody reads in time. It was found
the way the defective v1.0.12 Workstation release was found -- by a person.

Two separate holes, and this script closes both:

1. NO RETRY. softprops/action-gh-release has no retry input and none internally
   for this case: `upload_to_release` retries exactly one thing, a 422
   `already_exists` race, and rethrows everything else. A 500 from GitHub --
   routine, transient, nothing to do with us -- loses the release. Worse, it
   uploads the files with `Promise.all`, so one rejected upload abandons the
   rest mid-flight.

2. NOTHING CHECKED AFTERWARDS. The action reports what it *tried*, not what is
   *there*. The only thing standing between a half-published release and a user
   running `sha256sum -c` was that somebody read the Actions list.

WHAT IT DOES, in order:

  * RESOLVE  the release for a tag -- drafts included (a draft has no git tag,
             so /releases/tags/<tag> does NOT find one; drafts have to be found
             by listing). Deliberately does not depend on the publish step's
             outputs, so this still works when that step FAILED -- which is the
             whole case it was written for.
  * REPAIR   every expected file that is missing, truncated or still in state
             `starter`, by deleting the stub and re-uploading with backoff.
             Retries transport errors, 5xx and 429 -- never a 401/403/404,
             which mean the credentials or the path are wrong and waiting will
             not help.
  * VERIFY   re-reads the asset list from the API and asserts that every file
             in the directory is present, non-empty, byte-for-byte the local
             size, and state == "uploaded". Exits non-zero NAMING the files
             that are not, so a half-published release is an obvious red build.
  * PUBLISH  (only with --publish-when-complete, and only once VERIFY passed)
             flips a draft to public. An incomplete set is then never publicly
             downloadable, because it was never published at all.

The error body is NOT assumed to be JSON. The failure this was written for
returned an HTML page.

Usage (see iso.yml):

    python3 scripts/verify-release-assets.py \
        --repo "$GITHUB_REPOSITORY" --tag v1.0.11 --dir release \
        --publish-when-complete
"""

import argparse
import fnmatch
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# A 1.9 GB part takes minutes; this is a per-socket-operation timeout, not a
# budget for the whole transfer.
SOCKET_TIMEOUT = 1800

# Backoff between attempts, in seconds. Deliberately not 1-2-4: the thing being
# retried is a multi-minute multi-gigabyte upload against an API that just
# returned a 500, and hammering it a second later helps nobody.
BACKOFF = (15, 45, 120, 120, 120)

RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504, 507, 509}


class ApiError(Exception):
    """An HTTP error from the API, with the bit of the body worth printing."""

    def __init__(self, status, body, url):
        self.status = status
        self.body = body
        self.url = url
        super().__init__("HTTP %s from %s: %s" % (status, url, body[:400]))

    @property
    def retryable(self):
        return self.status in RETRYABLE_STATUS


def _token():
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        tok = os.environ.get(name)
        if tok:
            return tok
    sys.exit("verify-release-assets: no GITHUB_TOKEN in the environment. "
             "The publish path must be able to read and write release assets; "
             "running without a token would 'pass' by checking nothing.")


def _request(method, url, token, data=None, headers=None, length=None):
    """One API call. Returns parsed JSON, or None for 204/empty."""
    hdrs = {
        "Authorization": "Bearer %s" % token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "sysible-release-verifier",
    }
    hdrs.update(headers or {})
    if length is not None:
        # Explicit, so urllib streams a file object instead of buffering it or
        # falling back to chunked encoding (which the upload endpoint rejects).
        hdrs["Content-Length"] = str(length)
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=SOCKET_TIMEOUT) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:                       # pragma: no cover - defensive
            pass
        raise ApiError(exc.code, body, url) from exc
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError:
        # Not JSON. The 500 that caused all this served an HTML page.
        raise ApiError(200, raw.decode("utf-8", "replace"), url)


def _get(url, token, attempts=4, sleep=time.sleep):
    """A GET that survives the same 5xx the uploads have to survive.

    Reads were left unguarded in the first version of this script, which is a
    daft place to be strict about transient failures: a 500 on "list the assets"
    would have crashed the step whose whole job is to be the thing that does
    not fall over when GitHub hiccups. GET is idempotent, so this just retries.
    """
    for attempt in range(1, attempts + 1):
        try:
            return _request("GET", url, token)
        except ApiError as exc:
            if not exc.retryable or attempt == attempts:
                raise
            print("    GET %s: HTTP %d, retrying" % (url.split("/")[-1], exc.status))
        except (urllib.error.URLError, OSError) as exc:
            if attempt == attempts:
                raise
            print("    GET %s: %s, retrying" % (url.split("/")[-1], exc))
        sleep(min(5 * attempt, 30))


def _paginate(url, token):
    """Every page of a list endpoint, by explicit page= -- `Link` following and
    --paginate have both been seen to stop after the first page."""
    out = []
    page = 1
    while True:
        sep = "&" if "?" in url else "?"
        chunk = _get("%s%sper_page=100&page=%d" % (url, sep, page), token) or []
        out.extend(chunk)
        if len(chunk) < 100:
            return out
        page += 1
        if page > 50:                           # pragma: no cover - defensive
            return out


def resolve_release(api, repo, tag, token, release_id=None):
    """The release for `tag`, whether it is published or still a draft.

    A draft release has no git tag, so GET /releases/tags/<tag> returns 404 for
    one. Drafts are only reachable by listing. Doing both, in this order, means
    this works no matter how the publish step ended -- including not at all.
    """
    if release_id:
        return _get("%s/repos/%s/releases/%s" % (api, repo, release_id), token)
    try:
        return _get("%s/repos/%s/releases/tags/%s"
                    % (api, repo, urllib.parse.quote(tag, safe="")), token)
    except ApiError as exc:
        if exc.status != 404:
            raise
    for rel in _paginate("%s/repos/%s/releases" % (api, repo), token):
        if rel.get("tag_name") == tag:
            return rel
    return None


def list_assets(api, repo, release, token):
    """{name: asset} straight from the API -- what is THERE, not what was tried."""
    assets = _paginate("%s/repos/%s/releases/%d/assets"
                       % (api, repo, release["id"]), token)
    return {a["name"]: a for a in assets}


def _upload_url(api, repo, release, name):
    """Where to PUT an asset. Prefer the release's own upload_url template so a
    GitHub Enterprise host (whose uploads live elsewhere) is honoured."""
    tmpl = release.get("upload_url") or ""
    base = tmpl.split("{", 1)[0]
    if not base:
        base = "%s/repos/%s/releases/%d/assets" % (
            api.replace("://api.", "://uploads.", 1), repo, release["id"])
    return "%s?name=%s" % (base, urllib.parse.quote(name, safe=""))


def is_complete(asset, size):
    """A usable asset: fully uploaded, non-empty, and the size we produced.

    `state` matters as much as presence -- an upload that dies part way leaves
    an asset behind in state `starter`, which is listed, is not downloadable,
    and blocks a re-upload of the same name. Size matters because a truncated
    part passes every "is it there?" check and then fails sha256sum -c on a
    user's machine, which is exactly the outcome being designed out.
    """
    return (asset is not None
            and asset.get("state") == "uploaded"
            and asset.get("size", 0) > 0
            and asset.get("size") == size)


def _describe(asset, size):
    if asset is None:
        return "absent"
    if asset.get("state") != "uploaded":
        return "state=%s (upload never completed)" % asset.get("state")
    if not asset.get("size"):
        return "zero bytes"
    if asset.get("size") != size:
        return "%d bytes on the release, %d locally (truncated)" % (asset["size"], size)
    return "ok"


def upload_asset(api, repo, release, path, token, attempts, sleep=time.sleep):
    """Upload one file, retrying what is worth retrying.

    Deletes any stub left by a previous attempt first: GitHub keeps the partial
    asset after a failed upload, and a second POST of the same name then gets a
    422 instead of succeeding.
    """
    name = path.name
    size = path.stat().st_size
    url = _upload_url(api, repo, release, name)
    last = None
    for attempt in range(1, attempts + 1):
        existing = list_assets(api, repo, release, token).get(name)
        if is_complete(existing, size):
            print("    already complete on the release, nothing to re-upload")
            return True
        if existing is not None:
            print("    removing incomplete asset %s (%s)"
                  % (name, _describe(existing, size)))
            try:
                _request("DELETE", "%s/repos/%s/releases/assets/%d"
                         % (api, repo, existing["id"]), token)
            except ApiError as exc:
                print("    could not delete it: %s" % exc)
        print("    attempt %d/%d: uploading %s (%d bytes)"
              % (attempt, attempts, name, size))
        try:
            with path.open("rb") as fh:
                _request("POST", url, token, data=fh,
                         headers={"Content-Type": "application/octet-stream"},
                         length=size)
            print("    uploaded %s" % name)
            return True
        except ApiError as exc:
            last = exc
            if not exc.retryable:
                print("    FATAL: HTTP %d -- not a transient failure, so "
                      "retrying would only waste the runner.\n    %s"
                      % (exc.status, exc.body[:400]))
                return False
            print("    HTTP %d (transient)" % exc.status)
        except (urllib.error.URLError, OSError) as exc:
            last = exc
            print("    transport failure: %s" % exc)
        if attempt < attempts:
            pause = BACKOFF[min(attempt - 1, len(BACKOFF) - 1)]
            print("    retrying in %ds" % pause)
            sleep(pause)
    print("    GAVE UP on %s after %d attempts: %s" % (name, attempts, last))
    return False


def expected_files(directory, require=()):
    """The files that must be on the release: everything in `directory`.

    `require` globs are the job's own statement of what a release of this
    product looks like -- at least one `*.part`, the manifests, the signatures.
    Without them this function is circular: it would derive the expected set
    from the same directory it is checking, so a split that produced no parts
    at all would leave an expected set with no parts in it and pass. That check
    used to be the action's `fail_on_unmatched_files`, which no longer fails
    the job, so it is stated here instead of lost.
    """
    files = sorted((p for p in directory.iterdir() if p.is_file()),
                   key=lambda p: p.name)
    if not files:
        # The same lesson as the vendor-tools guard: a check that silently has
        # nothing to check is worse than no check, because it reports success.
        sys.exit("verify-release-assets: %s holds no files. Either the split "
                 "step did not run or it wrote somewhere else -- either way "
                 "there is nothing to verify and this must not pass." % directory)
    unmatched = [g for g in require
                 if not any(fnmatch.fnmatch(p.name, g) for p in files)]
    if unmatched:
        sys.exit("verify-release-assets: %s matches nothing in %s, so this "
                 "release is missing a whole class of file and the asset list "
                 "built from that directory would not know it. Found: %s"
                 % (", ".join(unmatched), directory, [p.name for p in files]))
    return files


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True, help="owner/name")
    ap.add_argument("--tag", help="release tag (drafts resolved by listing)")
    ap.add_argument("--release-id", help="skip tag resolution and use this id")
    ap.add_argument("--dir", default="release", type=pathlib.Path,
                    help="directory whose files must all be on the release")
    ap.add_argument("--api-base", default=os.environ.get("GITHUB_API_URL",
                                                         "https://api.github.com"))
    ap.add_argument("--attempts", type=int, default=4,
                    help="upload attempts per asset (default 4)")
    ap.add_argument("--require", action="append", default=[], metavar="GLOB",
                    help="a glob that must match at least one file in --dir; "
                         "repeatable. Replaces the action's "
                         "fail_on_unmatched_files, which no longer fails the job.")
    ap.add_argument("--no-repair", action="store_true",
                    help="verify only; do not re-upload anything")
    ap.add_argument("--publish-when-complete", action="store_true",
                    help="flip a draft release to public once VERIFY passes")
    args = ap.parse_args(argv)

    if not args.tag and not args.release_id:
        ap.error("one of --tag or --release-id is required")
    if not args.dir.is_dir():
        sys.exit("verify-release-assets: %s is not a directory" % args.dir)

    token = _token()
    api = args.api_base.rstrip("/")
    files = expected_files(args.dir, args.require)

    print("== the %d files %s must carry ==" % (len(files), args.tag or args.release_id))
    for p in files:
        print("   %-36s %d bytes" % (p.name, p.stat().st_size))

    release = resolve_release(api, args.repo, args.tag, token, args.release_id)
    if release is None:
        print("\nFAILED: no release found for tag %s, published or draft. The "
              "publish step did not get as far as creating one, so none of "
              "these files are anywhere." % args.tag)
        return 1
    print("\nrelease id=%d  draft=%s  prerelease=%s  %s"
          % (release["id"], release.get("draft"), release.get("prerelease"),
             release.get("html_url", "")))

    # ---- REPAIR ---------------------------------------------------------
    assets = list_assets(api, args.repo, release, token)
    broken = [p for p in files if not is_complete(assets.get(p.name), p.stat().st_size)]
    if broken and args.no_repair:
        print("\n%d asset(s) are not on the release; --no-repair, so not "
              "uploading them" % len(broken))
    elif broken:
        print("\n== %d of %d assets did not land -- repairing =="
              % (len(broken), len(files)))
        for p in broken:
            print("  %s: %s" % (p.name, _describe(assets.get(p.name), p.stat().st_size)))
            upload_asset(api, args.repo, release, p, token, args.attempts)
    else:
        print("\nevery expected asset was already complete")

    # ---- VERIFY ---------------------------------------------------------
    # Re-read from the API. Not from what the uploads above believe they did:
    # the point of this script is to assert what is THERE.
    assets = list_assets(api, args.repo, release, token)
    missing = []
    print("\n== what the release actually carries ==")
    for p in files:
        size = p.stat().st_size
        asset = assets.get(p.name)
        state = _describe(asset, size)
        print("   %-36s %s" % (p.name, state))
        if not is_complete(asset, size):
            missing.append((p.name, state))

    if missing:
        print("\n" + "=" * 72)
        print("FAILED: %d of %d assets are missing or incomplete on %s:"
              % (len(missing), len(files), args.tag or release["id"]))
        for name, state in missing:
            print("    %-36s %s" % (name, state))
        print()
        if release.get("draft"):
            print("The release is still a DRAFT, so nobody can download the "
                  "incomplete set. Re-run this job; it uploads only what is "
                  "missing.")
        else:
            print("The release is PUBLISHED and INCOMPLETE -- it is publicly "
                  "downloadable right now and cannot be reassembled. Re-run "
                  "this job to upload the files above, or retire the release.")
        print("=" * 72)
        return 1

    print("\nall %d assets present, complete and state=uploaded" % len(files))

    # ---- PUBLISH --------------------------------------------------------
    if args.publish_when_complete and release.get("draft"):
        print("\npublishing the draft now that the set is complete...")
        updated = _request("PATCH", "%s/repos/%s/releases/%d" % (api, args.repo, release["id"]),
                           token, data=json.dumps({"draft": False}).encode(),
                           headers={"Content-Type": "application/json"})
        print("release is public: %s" % (updated or {}).get("html_url", ""))
    elif args.publish_when_complete:
        print("\nrelease was already public; left as it is")

    return 0


if __name__ == "__main__":
    sys.exit(main())
