# Jenkins: tag → Docker image in Nexus

The same Freestyle chain as robobanker-marketdata and robobanker-marketdata-analyzer:

```text
GitLab tag vX.Y.Z → lint, typecheck, test → build + publish wheel X.Y.Z → trigger-jenkins-build
  → 01-robobanker-scraper-debentures-build        checks out refs/tags/vX.Y.Z (needs the Dockerfile)
  → 03-robobanker-scraper-debentures-build-image  pip wheel robobanker-scraper-debentures==X.Y.Z,
                                                  docker build, --help / --version smoke test
  → 05-robobanker-scraper-debentures-snapshot     docker push to Nexus
  → 07-robobanker-scraper-debentures-to-testing   Rundeck: pull the image on the testing Kestra host
  ⇢ 09-robobanker-scraper-debentures-to-sandbox   Rundeck: pull it on the sandbox Kestra host
                                                  (promoted by hand from 07, Build Pipeline view)
image: nexus.robobanker.com.br/internal/robobanker-scraper-debentures:snapshot-vX.Y.Z
```

Kestra runs the image (flow `deploy/kestra/scraper-debentures.yml`). `:snapshot-latest` is
pushed too, but the Nexus repository `internal` disallows redeploy, so only its first push
succeeds; reference `:snapshot-<tag>`.

Kestra has no Nexus credentials and never pulls an image itself: it runs what is already in the
Docker of the host it uses. Like marketdata (`07-robobanker-market-to-testing`, maintained by the
backend team), 07 and 09 put the image there through a Rundeck job ("Rundeck RoboBanker",
option `VERSION=${TAG_NAME}`), in the Rundeck project `robobanker-scraper-debentures`:

| Jenkins | Rundeck job | UUID |
|---|---|---|
| 07 | `upgrade-testing` | `8136f979-e3e4-4809-bf10-60188bbe12fe` |
| 09 | `upgrade-sandbox` | `c5cafbb7-4710-44e6-8358-020d003e0978` |
| (none yet) | `upgrade-production` | `0f47c71b-4ac1-4e69-b104-35619b179850` |

Each pulls `…/robobanker-scraper-debentures:snapshot-${VERSION}` on the Docker host that runs the
flow (the Kestra host itself, since the flow sets no `host:`) and retags it `:snapshot-latest`.
A test keeps a placeholder `<jobId>` from ever being enabled.

Jenkins does not read these files from Git. `provision_jobs.py` (standard library only) uploads
them: it creates the `ROBOBANKER/MARKETDATA/scraper-debentures` folder if missing, creates or
updates the five jobs (09, 07, 05, 03, then 01, so every trigger target exists), and warns when
a plugin or credential the jobs use is missing. Run it again after changing a `*.config.xml`.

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
6. The Rundeck jobs for 07 and 09 (see above) exist; `provision_jobs.py` must run again after
   any change to their `<jobId>` or `<disabled>`, since Jenkins does not read these files from Git.
