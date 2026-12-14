# Versioned TeX Live image; run with --network=none --read-only and a writable
# data volume plus --tmpfs /tmp. Mount the package cache read-only.
# Compose inherits daemon seccomp; see latex-worker-host-security.md for the
# narrow Landlock allowance required by the fail-closed child sandbox.
# Docker Hub mirror of the versioned Island of TeX 2026 image. Some hosts deny
# anonymous pulls from the upstream GitLab Container Registry.
FROM danteev/texlive:2026-E

ARG LATEX_WORKER_TEXLIVE_VERSION=2026

USER root
# The upstream image already includes Python 3 and poppler-utils; avoid a second
# package-index/network step during the large first-time image pull.
RUN test "$LATEX_WORKER_TEXLIVE_VERSION" = "2026" \
    && (getent group 1000 >/dev/null || groupadd --gid 1000 latexworker) \
    && (getent passwd 1000 >/dev/null || useradd --uid 1000 --gid 1000 \
        --no-create-home --shell /usr/sbin/nologin latexworker)

WORKDIR /app
COPY services/latex_worker /app/services/latex_worker
COPY utilities/__init__.py /app/utilities/__init__.py
COPY utilities/student_latex_compile_contracts.py /app/utilities/student_latex_compile_contracts.py
RUN chown -R root:root /app && chmod -R a-w /app

ENV DATA_DIR=/data \
    PYTHONPATH=/app \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    TMPDIR=/tmp

USER 1000:1000
ENTRYPOINT ["python3", "-m", "services.latex_worker.runtime"]
