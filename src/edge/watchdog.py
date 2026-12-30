"""Ends the process when a driver call hangs, so that a service can restart it."""

import faulthandler
import logging
import os
import sys
import threading
from contextlib import contextmanager

log = logging.getLogger(__name__)

BACKUP_DELAY_S = 5


@contextmanager
def time_limit(seconds: float, what: str, exit_code: int):
    """Logs, dumps all stacks and exits with exit_code if the block takes longer. Do not nest."""

    def expire():
        try:
            log.critical("%s did not finish within %s s, forcing exit", what, seconds)
            faulthandler.dump_traceback(sys.__stderr__)
        finally:
            os._exit(exit_code)

    timer = threading.Timer(seconds, expire)
    timer.daemon = True
    # Backup for a call that hangs while holding the GIL, when no Python thread can
    # run. It can only exit with code 1. faulthandler needs a real file, and sys.stderr
    # may have been replaced.
    faulthandler.dump_traceback_later(seconds + BACKUP_DELAY_S, exit=True, file=sys.__stderr__)
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        faulthandler.cancel_dump_traceback_later()
