# robobanker-scraper-debentures runtime image. Jenkins 03-robobanker-scraper-debentures-build-image
# builds it from the tag that 01-robobanker-scraper-debentures-build checked out; 05 pushes it to
#   nexus.robobanker.com.br/internal/robobanker-scraper-debentures:snapshot-<tag>
# and Kestra (flow deploy/kestra/scraper-debentures.yml) runs it once per weekday with
#   scraper-debentures --json-out report.json
# the RB_* settings as environment variables and the archive folder mounted.
#
# No credentials ever enter the build: job 03 first downloads the wheel the GitLab tag pipeline
# published into wheelhouse/ (it holds the registry login), then the image installs offline:
#   pip wheel  (job 03 runs it in a container of PYTHON_IMAGE) --wheel-dir wheelhouse \
#       --index-url <robobanker index> robobanker-scraper-debentures==0.1.0
#   docker build --build-arg VERSION=v0.1.0 \
#       -t nexus.robobanker.com.br/internal/robobanker-scraper-debentures:snapshot-v0.1.0 .

ARG PYTHON_IMAGE=python:3.12-slim

# -----------------------------------------------------------------------------
# Stage 1: build the environment (standard library only, so just the scraper wheel)
# -----------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS build
WORKDIR /src

COPY wheelhouse ./wheelhouse

RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir --no-index --find-links wheelhouse \
        robobanker-scraper-debentures \
 && /opt/venv/bin/scraper-debentures --version

# -----------------------------------------------------------------------------
# Stage 2: runtime image with only the environment
# -----------------------------------------------------------------------------
FROM ${PYTHON_IMAGE}
ARG VERSION=dev
LABEL org.opencontainers.image.title="robobanker-scraper-debentures" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.source="https://gitlab.com/robobanker/robobanker-marketdata/robobanker-scraper-debentures"

COPY --from=build /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1

# Runs as root like the other Kestra batch tasks: it writes the archive into a host folder
# mounted from /opt/robobanker. Kestra passes the command; this default only prints the help.
WORKDIR /opt/robobanker
CMD ["scraper-debentures", "--help"]
