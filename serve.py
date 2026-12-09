# /// script
# requires-python = ">=3.12"
# dependencies = ["gunicorn==27.0.1"]
# ///
"""Runs the server without a container, on the given folder of capsules:

    uv run serve.py <folder> [gunicorn options]

It works from any folder: gunicorn reads its settings from the gunicorn.conf.py next to this file.
"""

import os
import sys

from gunicorn.app.wsgiapp import run

if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
    sys.exit("usage: uv run serve.py <folder> [gunicorn options]")
os.environ["REPOCAPSULE_DIR"] = os.path.abspath(sys.argv[1])
config = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gunicorn.conf.py")
sys.argv = ["gunicorn", "--config", config, *sys.argv[2:]]
run()
