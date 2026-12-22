"""A test that is named after its content fails on every computer, not only on Linux."""

from types import SimpleNamespace

import pytest

from conftest import MAX_TEST_NAME, pytest_runtest_setup


def test_a_case_named_after_its_content_fails_and_says_what_to_do():
    with pytest.raises(pytest.fail.Exception, match="Name the case"):
        pytest_runtest_setup(SimpleNamespace(nodeid="src/test_x.py::test_it[" + "%PDF" * MAX_TEST_NAME + "]"))


def test_a_case_with_a_name_runs():
    pytest_runtest_setup(SimpleNamespace(nodeid="src/test_x.py::test_it[too many pages]"))
