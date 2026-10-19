# Jenkins: tag → Docker image in Nexus

The same Freestyle chain as robobanker-marketdata and robobanker-marketdata-analyzer:

```text
GitLab tag vX.Y.Z → lint, typecheck, test → build + publish wheel X.Y.Z → trigger-jenkins-build
  → 01-robobanker-scraper-debentures-build        checks out refs/tags/vX.Y.Z (needs the Dockerfile)
  → 03-robobanker-scraper-debentures-build-image  pip wheel robobanker-scraper-debentures==X.Y.Z,
                                                  docker build, --help / --version smoke test
  → 05-robobanker-scraper-debentures-snapshot     docker push to Nexus
image: nexus.robobanker.com.br/internal/robobanker-scraper-debentures:snapshot-vX.Y.Z
```

Kestra runs the image (flow `deploy/kestra/scraper-debentures.yml`). `:snapshot-latest` is
pushed too, but the Nexus repository `internal` disallows redeploy, so only its first push
succeeds; reference `:snapshot-<tag>`.

Jenkins does not read these files from Git. `provision_jobs.py` (standard library only) uploads
them: it creates the `ROBOBANKER/MARKETDATA/scraper-debentures` folder if missing, creates or
updates the three jobs (05, 03, then 01, so every trigger target exists), and warns when a
plugin or credential the jobs use is missing. Run it again after changing a `*.config.xml`.

```bash
export JENKINS_URL=https://jenkins.robobanker.com.br
export JENKINS_USER=<user> JENKINS_TOKEN=<API token>   # the pair in the GitLab CI variables

python jenkins/provision_jobs.py --dry-run   # what would change, plus the checks
python jenkins/provision_jobs.py             # create / update
python jenkins/provision_jobs.py --out build/jenkins-jobs   # offline copy of the configs
```

The API token comes from Jenkins: user menu > Security > API Token. The same user:token must
pass the nginx Basic auth in front of Jenkins; the script checks it before uploading anything.
Exit status is 1 on any error. marketdata's `jenkins/provision_jobs.py --jobs-dir` uploads these
files the same way.

Before the first tag:

1. Provision the jobs as above; fix any WARNING it prints.
2. Enable the "SSH GitLab" deploy key (`94d06a56-...`, used by 01) on this repo:
   Settings > Repository > Deploy keys > "Privately accessible deploy keys".
3. Credential `gitlab-marketdata-package-registry` (robobanker group deploy token) on the
   `ROBOBANKER/MARKETDATA` folder: the marketdata jobs already use it, this folder inherits it.
4. `docker` on the node that runs 03/05, logged in to `nexus.robobanker.com.br` (the same node
   as the marketdata chain).
5. GitLab CI/CD variables `JENKINS_URL`, `JENKINS_USER` + `JENKINS_TOKEN` (or
   `JENKINS_REMOTE_TOKEN`), protected, and `v*` tags protected.
