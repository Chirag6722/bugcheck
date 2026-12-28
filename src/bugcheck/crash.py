"""An exit code for a crash of bugcheck itself. Python gives 1, but for bugcheck that means "the tests missed a break"."""

import contextlib
import functools
import sys
import traceback

CRASHED = 3


def own_exit_code(main):
    """Shows any error that a command does not expect, and returns CRASHED."""
    @functools.wraps(main)
    def guarded(argv=None):
        try:
            return main(argv)
        except Exception:
            with contextlib.suppress(OSError):  # nobody can read it, but the exit code must still be right
                traceback.print_exc()
                print("bugcheck itself failed, see the error above. This says nothing about your tests.",
                      file=sys.stderr, flush=True)
            return CRASHED
    return guarded
