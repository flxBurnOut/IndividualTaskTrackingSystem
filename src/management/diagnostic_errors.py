"""Log call locations without serializing request values or credentials."""
import logging
import os
import sys
import threading
import time
import traceback


_last = {}
_lock = threading.Lock()


def log_failure(*, recovered=False):
    error = sys.exc_info()[1]
    frames = traceback.extract_tb(error.__traceback__)
    # File, line and function identify the fault. The exception text, locals
    # and source lines may contain private paths, prompts or configuration.
    locations = [f'{os.path.basename(f.filename)}:{f.lineno} in {f.name}' for f in frames]
    kind = type(error).__name__
    if recovered:
        caller = sys._getframe(1)
        site = (caller.f_code.co_filename, caller.f_lineno, kind)
        with _lock:
            stamp = time.monotonic()
            if stamp < _last.get(site, -float('inf')) + 60:
                return
            _last[site] = stamp
    logging.getLogger('management').log(logging.WARNING if recovered else logging.ERROR,
        '%s %s\n%s', 'Recovered from' if recovered else 'Internal error', kind, '\n'.join(locations))
