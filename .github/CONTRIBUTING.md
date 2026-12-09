# Contributing

## Testing

The tests in `tests/` start the app under gunicorn against a temporary capsule directory and drive it with the `git` CLI and plain HTTP requests. They need Python 3.12+, `git`, `gpg`, and the packages in `requirements-dev.txt`, installed into a virtual environment:

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest
```

The same file installs [Ruff](https://docs.astral.sh/ruff/), which lints the code with the rules in `pyproject.toml`:

```sh
ruff check
```

Or run both in a container, which needs neither Python, `git`, nor `gpg` on your machine: the Dockerfile's `test` stage has them and the packages in `requirements-dev.txt`. The checkout is mounted into the container, so rebuild the image only when the requirements change:

```sh
docker build --target test -t repocapsule-test .
docker run --rm --user "$(id -u)" -v "$PWD:/src:ro" repocapsule-test
docker run --rm --user "$(id -u)" -v "$PWD:/src:ro" repocapsule-test ruff check
```

The tests run as your own user rather than root, since as root those that rely on folder permissions are skipped.
