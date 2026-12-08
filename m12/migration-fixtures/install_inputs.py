"""Input checks shared by the shipped compiler installer and release review tooling."""

import os
import re
import stat


def _private_directory(metadata):
    if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.geteuid()
            or metadata.st_mode & 0o077):
        raise ValueError("expected a private release directory owned by the staging user")


def _pin(value):
    if type(value) is not str or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("expected a lowercase SHA-256 digest")
    return value
