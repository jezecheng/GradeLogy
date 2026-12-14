# Versioned TeX Live image; run with --network=none --read-only and a writable
# data volume plus --tmpfs /tmp. Mount the package cache read-only.
# Compose inherits daemon seccomp; see latex-worker-host-security.md for the
# narrow Landlock allowance required by the fail-closed child sandbox.
# Island of TeX publishes the same versioned images on Docker Hub; use that
# public mirror because some deployment hosts reject anonymous GitLab registry pulls.
FROM texlive/texlive:TL2026-historic

ARG LATEX_WORKER_TEXLIVE_VERSION=2026

USER root
RUN test "$LATEX_WORKER_TEXLIVE_VERSION" = "2026" \
    && apt-get update \
    && apt-get install -y --no-install-recommends python3 poppler-utils \
    && rm -rf /var/lib/apt/lists/* \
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
