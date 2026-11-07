"""Create or update this repo's Jenkins jobs from the *.config.xml files next to this script.

    export JENKINS_URL=https://jenkins.robobanker.com.br JENKINS_USER=... JENKINS_TOKEN=...

    # preview: what would be created or updated, plus the plugin and credential checks
    python jenkins/provision_jobs.py --dry-run

    # create the folder and the 01/03/05/07/09 jobs (idempotent: existing jobs are updated in place)
    python jenkins/provision_jobs.py

    # offline: write the configs to inspect them
    python jenkins/provision_jobs.py --out build/jenkins-jobs

Each config.xml is uploaded verbatim; its job path is its leading `<!-- Job: ... -->` comment.
Same behaviour as robobanker-marketdata's jenkins/provision_jobs.py, so either can upload these
files. JENKINS_TOKEN is a Jenkins API token (user menu > Security > API Token); the same
user:token must also pass the nginx Basic auth in front of Jenkins.

Standard library only; Jenkins needs the Folders plugin.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
JOB_COMMENT = re.compile(r"<!--\s*Job:\s*(\S+)")
PLUGIN_ATTR = re.compile(r'plugin="([A-Za-z0-9_.-]+?)(?:@[^"]*)?"')
CREDENTIAL = re.compile(r"<credentialsId>([^<]+)</credentialsId>")

FOLDER_XML = """<?xml version='1.1' encoding='UTF-8'?>
<com.cloudbees.hudson.plugins.folder.Folder plugin="cloudbees-folder">
  <properties/>
  <folderViews class="com.cloudbees.hudson.plugins.folder.views.DefaultFolderViewHolder">
    <views><hudson.model.AllView>
      <owner class="com.cloudbees.hudson.plugins.folder.Folder" reference="../../../.."/>
      <name>All</name><filterExecutors>false</filterExecutors><filterQueue>false</filterQueue>
      <properties class="hudson.model.View$PropertyList"/>
    </hudson.model.AllView></views>
    <tabBar class="hudson.views.DefaultViewsTabBar"/>
  </folderViews>
  <healthMetrics/>
  <icon class="com.cloudbees.hudson.plugins.folder.icons.StockFolderIcon"/>
</com.cloudbees.hudson.plugins.folder.Folder>
"""


@dataclass
class Job:
    path: str  # ROBOBANKER/MARKETDATA/scraper-debentures/01-robobanker-scraper-debentures-build
    source: str  # the config.xml, uploaded verbatim

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    @property
    def folder(self) -> str:
        return self.path.rsplit("/", 1)[0] if "/" in self.path else ""


class ProvisionError(RuntimeError):
    pass


def load_jobs(jobs_dir: Path) -> list[Job]:
    jobs = []
    for config in sorted(jobs_dir.glob("*.config.xml")):
        source = config.read_text(encoding="utf-8")
        match = JOB_COMMENT.search(source)
        if not match:
            raise ProvisionError(f"{config}: missing the '<!-- Job: <path>' comment")
        try:
            ET.fromstring(source)
        except ET.ParseError as exc:
            raise ProvisionError(f"{config}: not valid XML: {exc}") from None
        jobs.append(Job(path=match.group(1).strip("/"), source=source))
    if not jobs:
        raise ProvisionError(f"no *.config.xml in {jobs_dir}")
    return jobs


def requirements(jobs: list[Job]) -> tuple[set[str], set[str]]:
    """Plugins and credential ids the jobs reference."""
    plugins = {"cloudbees-folder"}
    credentials: set[str] = set()
    for job in jobs:
        plugins |= set(PLUGIN_ATTR.findall(job.source))
        credentials |= set(CREDENTIAL.findall(job.source))
    return plugins, credentials


class Jenkins:
    def __init__(self, url: str, user: str, token: str):
        self.url = url.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
        self.auth = "Basic " + base64.b64encode(f"{user}:{token}".encode()).decode()
        self.crumb: tuple[str, str] | None = None
        self.planned: set[str] = set()  # folders created or, on a dry run, to be created
        code, body = self.request("GET", "/whoAmI/api/json")
        if code != 200:
            hint = (
                "rejected by the reverse proxy (nginx Basic auth), not by Jenkins: the same user:token "
                "must pass both; use the pair stored in the GitLab CI variables JENKINS_USER / JENKINS_TOKEN."
                if b"nginx" in body
                else "Jenkins rejected JENKINS_USER / JENKINS_TOKEN (API token or password)."
            )
            raise ProvisionError(f"{self.url}/whoAmI -> HTTP {code}: {hint}")
        self.user = json.loads(body).get("name", user)
        code, body = self.request("GET", "/crumbIssuer/api/json")  # session-bound: same cookie jar
        if code == 200:
            crumb = json.loads(body)
            self.crumb = (crumb["crumbRequestField"], crumb["crumb"])

    def request(self, method: str, path: str, data: bytes | None = None) -> tuple[int, bytes]:
        req = urllib.request.Request(self.url + path, data=data, method=method)
        req.add_header("Authorization", self.auth)
        if data is not None:
            req.add_header("Content-Type", "application/xml; charset=utf-8")
        if self.crumb:
            req.add_header(*self.crumb)
        try:
            with self.opener.open(req, timeout=60) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read()

    @staticmethod
    def job_url(path: str) -> str:
        return "".join(f"/job/{urllib.parse.quote(part)}" for part in path.split("/") if part)

    def exists(self, path: str) -> bool:
        return self.request("GET", self.job_url(path) + "/api/json?tree=name")[0] == 200

    def root_tag(self, path: str) -> str | None:
        code, body = self.request("GET", self.job_url(path) + "/config.xml")
        return ET.fromstring(body).tag if code == 200 else None

    def upsert(self, path: str, xml: str, *, dry_run: bool = False) -> str:
        exists = self.exists(path)
        if exists and self.root_tag(path) not in (None, ET.fromstring(xml).tag):
            # Jenkins cannot change an item's type through config.xml (HTTP 500); never delete here.
            raise ProvisionError(f"{path}: exists with another job type; delete it in Jenkins first")
        if dry_run:
            return "would update" if exists else "would create"
        if exists:
            code, body = self.request("POST", self.job_url(path) + "/config.xml", xml.encode())
        else:
            parent, _, name = path.rpartition("/")
            query = urllib.parse.urlencode({"name": name})
            code, body = self.request("POST", self.job_url(parent) + f"/createItem?{query}", xml.encode())
        if code not in (200, 201):
            raise ProvisionError(f"{path}: HTTP {code}\n{body[:800].decode(errors='replace')}")
        return "updated" if exists else "created"

    def ensure_folders(self, folder: str, *, dry_run: bool = False) -> list[str]:
        report = []
        parts = [part for part in folder.split("/") if part]
        for i in range(1, len(parts) + 1):
            prefix = "/".join(parts[:i])
            if prefix not in self.planned and not self.exists(prefix):
                report.append(f"folder  {prefix}: {self.upsert(prefix, FOLDER_XML, dry_run=dry_run)}")
                self.planned.add(prefix)  # a dry run creates nothing, so remember it
        return report

    def missing_plugins(self, plugins: set[str]) -> set[str] | None:
        """Plugins not installed and active; None when this user may not list plugins."""
        code, body = self.request("GET", "/pluginManager/api/json?tree=plugins[shortName,active]")
        if code != 200:
            return None
        active = {p["shortName"] for p in json.loads(body).get("plugins", []) if p.get("active")}
        return plugins - active

    def credential_visible(self, credential: str, folder: str) -> bool:
        """Found in the store of the jobs' folder, one of its parents, or the global store."""
        parts = [part for part in folder.split("/") if part]
        stores = [self.job_url("/".join(parts[:i])) + "/credentials/store/folder" for i in range(len(parts), 0, -1)]
        stores.append("/credentials/store/system")
        quoted = urllib.parse.quote(credential)
        return any(self.request("GET", f"{store}/domain/_/credential/{quoted}/api/json")[0] == 200 for store in stores)


def check_requirements(jenkins: Jenkins, jobs: list[Job]) -> list[str]:
    """Warnings for missing plugins or credentials (they do not stop the upload)."""
    plugins, credentials = requirements(jobs)
    warnings = []
    missing = jenkins.missing_plugins(plugins)
    if missing is None:
        warnings.append(f"could not list plugins as {jenkins.user}; check by hand: {', '.join(sorted(plugins))}")
    elif missing:
        warnings.append(f"plugins not installed or not active: {', '.join(sorted(missing))}")
    folder = jobs[0].folder
    for credential in sorted(credentials):
        if not jenkins.credential_visible(credential, folder):
            warnings.append(
                f"credential {credential!r} not found from {folder} (or not visible to {jenkins.user}); "
                "see jenkins/README.md"
            )
    return warnings


def provision(jenkins: Jenkins, jobs: list[Job], *, dry_run: bool = False) -> list[str]:
    report = []
    # 09, 07, 05, 03, 01: each job's trigger target already exists when the job is saved
    for job in sorted(jobs, key=lambda j: j.path, reverse=True):
        report += jenkins.ensure_folders(job.folder, dry_run=dry_run)
        report.append(f"job     {job.path}: {jenkins.upsert(job.path, job.source, dry_run=dry_run)}")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default=os.environ.get("JENKINS_URL"), help="Jenkins base URL (env JENKINS_URL)")
    parser.add_argument("--dry-run", action="store_true", help="only report what would change, and check requirements")
    parser.add_argument("--out", type=Path, help="also write the job configs into this directory")
    parser.add_argument("--jobs-dir", type=Path, default=HERE, help="folder with the *.config.xml files")
    args = parser.parse_args(argv)
    if not args.url and not args.out:
        parser.error("give --url (or JENKINS_URL) and/or --out")

    try:
        jobs = load_jobs(args.jobs_dir)
        if args.out:
            args.out.mkdir(parents=True, exist_ok=True)
            for job in jobs:
                dest = args.out / f"{job.name}.config.xml"
                dest.write_text(job.source, encoding="utf-8")
                print(f"wrote   {dest}  ({job.path})")
        if not args.url:
            return 0
        user, token = os.environ.get("JENKINS_USER"), os.environ.get("JENKINS_TOKEN")
        if not (user and token):
            raise ProvisionError("set JENKINS_USER and JENKINS_TOKEN (a Jenkins API token) in the environment")
        jenkins = Jenkins(args.url, user, token)
        print(f"jenkins {jenkins.url} as {jenkins.user}{' (dry run)' if args.dry_run else ''}")
        for line in provision(jenkins, jobs, dry_run=args.dry_run):
            print(line)
        warnings = check_requirements(jenkins, jobs)
        for warning in warnings:
            print(f"WARNING {warning}")
    except ProvisionError as exc:
        print(f"ERROR   {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
