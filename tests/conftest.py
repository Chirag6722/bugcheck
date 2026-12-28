import signal

import pytest


@pytest.fixture(autouse=True)
def signals():
    """bugcheck ignores Ctrl+C at its end. Here it runs inside pytest, so this puts everything back."""
    before = {each: signal.getsignal(each) for each in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    yield
    for each, do in before.items():
        signal.signal(each, do)
