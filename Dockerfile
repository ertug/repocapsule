FROM python:3.13-slim-trixie AS base

RUN apt-get update \
    && apt-get install -y --no-install-recommends git gpg gpg-agent \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt


# Runs the tests and the linter on a checkout mounted at /src (see .github/CONTRIBUTING.md).
FROM base AS test

COPY requirements-dev.txt .
RUN pip install --no-cache-dir -r requirements-dev.txt

# The checkout is mounted read-only, so pytest and Ruff must not write their caches into it.
# Not root, for whom the tests that rely on folder permissions are skipped.
WORKDIR /src
ENV PYTEST_ADDOPTS="-p no:cacheprovider" \
    RUFF_NO_CACHE=true
USER 1000
CMD ["pytest", "-q"]


FROM base

# Set modes explicitly: the server may run as any uid, and the checkout's modes depend on
# the host's umask (e.g. 600 files would be unreadable to anyone but root). Copy the package's
# files, not its folder, into a folder made first: --chmod would make either unenterable.
COPY --chmod=644 LICENSE gunicorn.conf.py ./
RUN mkdir -m 755 repocapsule
COPY --chmod=644 repocapsule/*.py repocapsule/
COPY --chmod=755 entrypoint.sh ./

ENV REPOCAPSULE_DIR=/srv/repocapsule \
    PYTHONUNBUFFERED=1
VOLUME /srv/repocapsule
EXPOSE 8248

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["gunicorn", "--bind", "0.0.0.0:8248"]
