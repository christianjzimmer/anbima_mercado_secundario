"""jenkins/provision_jobs.py against an in-process fake Jenkins (folders, crumb, createItem, config.xml)."""

import base64
import importlib.util
import json
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("provision_jobs", ROOT / "jenkins" / "provision_jobs.py")
provision_jobs = importlib.util.module_from_spec(spec)
sys.modules["provision_jobs"] = provision_jobs  # @dataclass looks its module up while loading
spec.loader.exec_module(provision_jobs)

FOLDER = "ROBOBANKER/MARKETDATA/scraper-debentures"
AUTH = "Basic " + base64.b64encode(b"bot:tok").decode()


class FakeJenkins(BaseHTTPRequestHandler):
    items: dict[str, str] = {}  # job path -> config.xml
    plugins: set[str] = set()
    credentials: dict[str, str] = {}  # id -> store path prefix ("" = global)
    posts: list[str] = []

    def log_message(self, *args):
        pass

    def _send(self, code, body=b"", cookie=None):
        self.send_response(code)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _job_path(self, url_path):
        parts = url_path.split("/job/")[1:]
        return "/".join(urllib.parse.unquote(p.split("/")[0]) for p in parts)

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if self.headers["Authorization"] != AUTH:
            return self._send(401, b"<html>nginx 401</html>")
        if path == "/whoAmI/api/json":
            return self._send(200, json.dumps({"name": "bot"}).encode())
        if path == "/crumbIssuer/api/json":
            crumb = {"crumbRequestField": "Jenkins-Crumb", "crumb": "c1"}
            return self._send(200, json.dumps(crumb).encode(), cookie="JSESSIONID=s1; Path=/")
        if path == "/pluginManager/api/json":
            plugins = [{"shortName": p, "active": True} for p in self.plugins]
            return self._send(200, json.dumps({"plugins": plugins}).encode())
        if "/credentials/store/" in path:
            credential = urllib.parse.unquote(path.rsplit("/credential/", 1)[1].split("/")[0])
            store = self._job_path(path.split("/credentials/")[0])
            return self._send(200 if self.credentials.get(credential) == store else 404)
        job = self._job_path(path)
        if job not in self.items:
            return self._send(404)
        if path.endswith("/config.xml"):
            return self._send(200, self.items[job].encode())
        return self._send(200, b"{}")

    def do_POST(self):
        if self.headers["Authorization"] != AUTH or self.headers.get("Jenkins-Crumb") != "c1":
            return self._send(403, b"No valid crumb")
        if "JSESSIONID=s1" not in (self.headers.get("Cookie") or ""):
            return self._send(403, b"crumb from another session")
        url = urllib.parse.urlsplit(self.path)
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        parent = self._job_path(url.path)
        if url.path.endswith("/createItem"):
            if parent and parent not in self.items:
                return self._send(404)
            name = urllib.parse.parse_qs(url.query)["name"][0]
            path = f"{parent}/{name}".strip("/")
            if path in self.items:
                return self._send(400, b"already exists")
            self.items[path] = body
        elif url.path.endswith("/config.xml") and parent in self.items:
            self.items[parent] = body
        else:
            return self._send(404)
        self.posts.append(url.path)
        self._send(200)


@pytest.fixture
def jenkins(monkeypatch):
    FakeJenkins.items = {"ROBOBANKER": "<folder/>", "ROBOBANKER/MARKETDATA": "<folder/>"}
    FakeJenkins.plugins = {
        "cloudbees-folder",
        "git",
        "git-parameter",
        "parameterized-trigger",
        "credentials-binding",
        "rundeck",
        "build-pipeline-plugin",
    }
    FakeJenkins.credentials = {
        "gitlab-marketdata-package-registry": "ROBOBANKER/MARKETDATA",
        "94d06a56-03bb-46a7-9730-5e792d081fb9": "",
    }
    FakeJenkins.posts = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeJenkins)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("JENKINS_USER", "bot")
    monkeypatch.setenv("JENKINS_TOKEN", "tok")
    monkeypatch.delenv("JENKINS_URL", raising=False)
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_creates_the_folder_and_the_chain_then_updates_it(jenkins, capsys):
    assert provision_jobs.main(["--url", jenkins]) == 0
    jobs = {p: x for p, x in FakeJenkins.items.items() if p.startswith(FOLDER + "/")}
    assert sorted(jobs) == [
        f"{FOLDER}/01-robobanker-scraper-debentures-build",
        f"{FOLDER}/03-robobanker-scraper-debentures-build-image",
        f"{FOLDER}/05-robobanker-scraper-debentures-snapshot",
        f"{FOLDER}/07-robobanker-scraper-debentures-to-testing",
        f"{FOLDER}/09-robobanker-scraper-debentures-to-sandbox",
    ]
    for path, xml in jobs.items():  # uploaded verbatim
        assert xml == (ROOT / "jenkins" / f"{path.rsplit('/', 1)[1]}.config.xml").read_text(encoding="utf-8")
    assert "cloudbees-folder" in FakeJenkins.items[FOLDER]
    out = capsys.readouterr().out
    assert f"folder  {FOLDER}: created" in out
    # each trigger target exists before the job that triggers it: 09, 07, 05, 03, 01
    steps = ["09-robobanker", "07-robobanker", "05-robobanker", "03-robobanker", "01-robobanker"]
    assert [out.index(s) for s in steps] == sorted(out.index(s) for s in steps)
    assert "WARNING" not in out

    FakeJenkins.posts.clear()
    assert provision_jobs.main(["--url", jenkins]) == 0  # second run: update in place
    assert all(p.endswith("/config.xml") for p in FakeJenkins.posts) and len(FakeJenkins.posts) == 5
    assert "created" not in capsys.readouterr().out


def test_dry_run_changes_nothing(jenkins, capsys):
    assert provision_jobs.main(["--url", jenkins, "--dry-run"]) == 0
    assert FakeJenkins.posts == []
    out = capsys.readouterr().out
    assert f"folder  {FOLDER}: would create" in out
    assert out.count(": would create") == 6  # the folder and five jobs


def test_warns_about_missing_plugins_and_credentials(jenkins, capsys):
    FakeJenkins.plugins.discard("git-parameter")
    del FakeJenkins.credentials["gitlab-marketdata-package-registry"]
    assert provision_jobs.main(["--url", jenkins, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "WARNING plugins not installed or not active: git-parameter" in out
    assert "WARNING credential 'gitlab-marketdata-package-registry' not found" in out
    assert "94d06a56" not in out  # the global one is found


def test_bad_credentials_stop_before_any_change(jenkins, monkeypatch, capsys):
    monkeypatch.setenv("JENKINS_TOKEN", "wrong")
    assert provision_jobs.main(["--url", jenkins]) == 1
    assert "nginx Basic auth" in capsys.readouterr().err
    assert FakeJenkins.posts == []


def test_offline_export(tmp_path, monkeypatch):
    monkeypatch.delenv("JENKINS_URL", raising=False)
    assert provision_jobs.main(["--out", str(tmp_path)]) == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(p.name for p in (ROOT / "jenkins").glob("*.config.xml"))


def test_requirements_come_from_the_job_files():
    plugins, credentials = provision_jobs.requirements(provision_jobs.load_jobs(ROOT / "jenkins"))
    assert plugins == {
        "cloudbees-folder",
        "git",
        "git-parameter",
        "parameterized-trigger",
        "credentials-binding",
        "rundeck",
        "build-pipeline-plugin",
    }
    assert credentials == {"94d06a56-03bb-46a7-9730-5e792d081fb9", "gitlab-marketdata-package-registry"}
