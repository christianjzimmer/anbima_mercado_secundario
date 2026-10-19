# Keeps data.sqlite in this GitLab project's generic package registry, so the
# scheduled pipeline can carry the database from one run to the next.
#
#   python3 ci/package_registry.py pull   # download the newest snapshot, if any
#   python3 ci/package_registry.py push   # upload data.sqlite as a new snapshot
#
# Every push is a new version of the "anbima-debentures" package; versions
# beyond the newest SNAPSHOTS_TO_KEEP (default 10) are deleted. It runs inside
# GitLab CI and authenticates with the job token, so it needs no extra secrets.

import datetime
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request

PACKAGE = "anbima-debentures"
DATABASE = "data.sqlite"
KEEP = int(os.environ.get("SNAPSHOTS_TO_KEEP", "10"))


class DropTokenOnRedirect(urllib.request.HTTPRedirectHandler):
    """Don't send the job token on when GitLab redirects to another host (file storage)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        host = urllib.parse.urlparse(req.full_url).netloc
        if new is not None and urllib.parse.urlparse(newurl).netloc != host:
            new.remove_header("Job-token")
        return new


OPENER = urllib.request.build_opener(DropTokenOnRedirect)


def request(method, path, data=None):
    url = "{}/projects/{}{}".format(
        os.environ["CI_API_V4_URL"], os.environ["CI_PROJECT_ID"], path)
    headers = {"JOB-TOKEN": os.environ["CI_JOB_TOKEN"]}
    if data is not None:
        headers["Content-Type"] = "application/octet-stream"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with OPENER.open(req, timeout=600) as response:
        return response.read()


def snapshots():
    """Versions of PACKAGE in the registry, newest first."""
    query = urllib.parse.urlencode({
        "package_type": "generic", "package_name": PACKAGE,
        "order_by": "created_at", "sort": "desc", "per_page": 100})
    packages = json.loads(request("GET", "/packages?" + query).decode("utf-8"))
    return [package for package in packages
            if package["name"] == PACKAGE and package.get("status") != "pending_destruction"]


def file_path(version):
    return "/packages/generic/{}/{}/{}".format(PACKAGE, version, DATABASE)


def count_rows():
    connection = sqlite3.connect(DATABASE)
    try:
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise SystemExit("{} failed the SQLite integrity check".format(DATABASE))
        return connection.execute("SELECT COUNT(*) FROM data").fetchone()[0]
    finally:
        connection.close()


def pull():
    found = snapshots()
    if not found:
        print("No {} snapshot in the package registry yet: starting a new database.".format(DATABASE))
        return
    version = found[0]["version"]
    content = request("GET", file_path(version))
    with open(DATABASE, "wb") as output:
        output.write(content)
    print("Downloaded {} snapshot {} ({} rows).".format(DATABASE, version, count_rows()))


def push():
    rows = count_rows()
    if not rows:
        raise SystemExit("{} has no rows; not uploading it.".format(DATABASE))
    # Date plus the CI job ID, so every run gets its own version.
    now = datetime.datetime.now(datetime.timezone.utc)
    version = "{:%Y.%m%d}.{}".format(now, os.environ.get("CI_JOB_ID") or "{:%H%M%S}".format(now))
    with open(DATABASE, "rb") as source:
        request("PUT", file_path(version), source.read())
    print("Uploaded {} snapshot {} ({} rows).".format(DATABASE, version, rows))

    for package in snapshots()[KEEP:]:
        try:
            request("DELETE", "/packages/{}".format(package["id"]))
            print("Deleted old snapshot {}.".format(package["version"]))
        except urllib.error.HTTPError as error:
            print("Could not delete old snapshot {}: {}".format(package["version"], error),
                  file=sys.stderr)


if __name__ == "__main__":
    commands = {"pull": pull, "push": push}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit("usage: {} pull|push".format(sys.argv[0]))
    commands[sys.argv[1]]()
