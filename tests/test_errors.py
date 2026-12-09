import pytest

from repocapsule import errors


def test_an_error_must_set_its_status_and_summary():
    with pytest.raises(TypeError, match="Incomplete must set status and summary"):
        class Incomplete(errors.StorageError):
            pass


def test_a_message_stands_out_among_gits_output():
    url = "http://localhost:8248/" + "a" * 80 + ".git"
    lines = errors.frame("cannot push", "word " * 40 + "\n  " + url).splitlines()
    assert lines[0] == lines[-1] == errors.RULE
    assert lines[1:3] == ["error: cannot push", ""]
    assert all(len(line) <= errors.WIDTH for line in lines[3:-2])
    assert lines[-2] == "  " + url


def test_a_long_url_is_not_broken():
    url = "http://localhost:8248/" + "a-b" * 30 + ".git"
    assert url in errors.frame("x", f"It is at {url}").splitlines()
