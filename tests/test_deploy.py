"""Dockerfile, Jenkins 01 -> 03 -> 05, GitLab trigger and Kestra flow stay consistent."""

import fnmatch
import re
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

import robobanker_scraper_debentures

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
CI = (ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
FLOW = (ROOT / "deploy" / "kestra" / "scraper-debentures.yml").read_text(encoding="utf-8")
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
NAME = PROJECT["name"]
JOBS = sorted((ROOT / "jenkins").glob("*.config.xml"))
IGNORE = [
    line.strip()
    for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    if line.strip() and not line.startswith("#")
]


def job(path: Path) -> tuple[str, ET.Element]:
    text = path.read_text(encoding="utf-8")
    return re.search(r"<!--\s*Job:\s*(\S+)", text).group(1), ET.fromstring(text)


def test_versions_agree():
    assert robobanker_scraper_debentures.__version__ == PROJECT["version"]
    assert f"snapshot-v{PROJECT['version']}'" in FLOW  # the flow's default image


def test_image_python_matches_ci():
    ci_image = re.search(r"^default:\n(?:\s+.*\n)*?\s+image: (\S+)", CI, re.MULTILINE).group(1)
    image = re.search(r"^ARG PYTHON_IMAGE=(\S+)", DOCKERFILE, re.MULTILINE).group(1)
    assert image == ci_image  # the wheel is tested on the Python it runs on


def test_build_installs_offline_and_never_sees_a_credential():
    instructions = [ln for ln in DOCKERFILE.splitlines() if not ln.lstrip().startswith("#")]
    assert not re.search(r"TOKEN|PASSWORD|index-url", "\n".join(instructions))
    assert "--no-index --find-links wheelhouse" in DOCKERFILE
    assert f"--find-links wheelhouse \\\n        {NAME}" in DOCKERFILE
    assert re.search(r'^CMD \["scraper-debentures", "--help"\]', DOCKERFILE, re.MULTILINE)


def test_dockerignore_admits_exactly_what_the_dockerfile_copies():
    assert IGNORE == ["*", "!wheelhouse/"]
    copies = [ln.split()[1:-1] for ln in DOCKERFILE.splitlines() if ln.startswith("COPY ") and "--from=" not in ln]
    assert copies == [["wheelhouse"]]
    assert fnmatch.fnmatch("wheelhouse", IGNORE[1][1:].rstrip("/"))


def test_jenkins_chain_lives_in_one_folder_and_triggers_in_order():
    (build_path, build), (image_path, image), (snap_path, snap) = (job(p) for p in JOBS)
    folders = {p.rsplit("/", 1)[0] for p in (build_path, image_path, snap_path)}
    assert folders == {"ROBOBANKER/MARKETDATA/scraper-debentures"}
    assert [p.rsplit("/", 1)[1] for p in (build_path, image_path, snap_path)] == [
        p.name.removesuffix(".config.xml") for p in JOBS
    ]
    assert build.find(".//publishers//projects").text == image_path.rsplit("/", 1)[1]
    assert image.find(".//publishers//projects").text == snap_path.rsplit("/", 1)[1]
    assert {root.find("customWorkspace").text for root in (build, image, snap)} == {f"workspace/{NAME}"}
    for root in (build, image, snap):
        defaults = {
            p.find("name").text: getattr(p.find("defaultValue"), "text", None)
            for p in root.findall(".//parameterDefinitions/*")
        }
        assert defaults["PROJECT_NAME"] == NAME
    assert build.find(".//userRemoteConfigs//url").text.endswith(f"/robobanker-marketdata/{NAME}.git")
    assert build.find(".//branches//name").text == "refs/tags/${TAG_NAME}"


def test_image_job_installs_the_published_wheel_and_smoke_tests_it():
    command = job(JOBS[1])[1].find(".//command").text
    assert command.startswith("#!/bin/bash") and "\nset -x" not in command
    assert 'PKG="${PROJECT_NAME}==${VERSION}"' in command
    assert 'IMAGE="nexus.robobanker.com.br/internal/${PROJECT_NAME}:snapshot-${TAG_NAME}"' in command
    assert "scraper-debentures --version" in command
    assert "md-analyzer" not in command and "8501" not in command


def test_gitlab_triggers_the_first_jenkins_job_on_tags():
    build_path = job(JOBS[0])[0]
    folder, name = build_path.rsplit("/", 1)
    jenkins_path = "/job/".join(folder.split("/")) + f"/job/{name}"
    assert f'JENKINS_SCRAPER_DEBENTURES_BUILD_JOB: "{jenkins_path}"' in CI
    trigger = CI.split("trigger-jenkins-build:")[1]
    assert "- if: '$CI_COMMIT_TAG'" in trigger.split("script:")[0]


def test_kestra_flow_runs_the_cli_with_a_validated_input():
    assert "scraper-debentures --json-out report.json {{ inputs.dates }}" in FLOW
    assert 'validator: "^(\\\\d{4}-\\\\d{2}-\\\\d{2}( \\\\d{4}-\\\\d{2}-\\\\d{2})*)?$"' in FLOW
    assert "secret('PMS_SYSTEM_KEY')" in FLOW and "RB_PMS_URL" in FLOW
