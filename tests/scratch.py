"""Temporary folders that are removed when the test run ends."""
import atexit
import shutil
import tempfile


def folder(prefix=None):
    path = tempfile.mkdtemp(prefix=prefix)
    atexit.register(shutil.rmtree, path, ignore_errors=True)
    return path
