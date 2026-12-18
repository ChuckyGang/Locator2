"""Small file helpers that behave the same on Linux and Windows."""
import os
import time


def replace_file(tmp, dest, tries=50):
    """Move a finished temp file over dest in one step.

    On Windows this fails while another thread or process has dest open, for
    example the site sending the old board data to a browser. That lasts a
    moment, so try again for up to about five seconds before giving up."""
    for i in range(tries):
        try:
            os.replace(tmp, dest)
            return
        except PermissionError:
            if os.name != "nt" or i == tries - 1:
                raise
            time.sleep(0.1)
