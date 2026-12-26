"""CI guard: if the process does not exit after the tests, print every thread's stack and fail."""

import faulthandler
import os
import sys


def pytest_unconfigure(config):
    if os.environ.get("CI"):
        faulthandler.dump_traceback_later(120, exit=True, file=sys.__stderr__)
