"""Validate a local Control Center configuration and emit a redacted JSON result."""

import argparse
import os
from pathlib import Path
import stat

from install_fixture import canonical
from operations_fixture import ConfigError, MAX_CONFIG_BYTES, validate_config

CONTRACT = "writ-m9-config-check-fixture/1"


def check_config(path):
    """Read one bounded regular file on the Linux offline profile."""
    diagnostic = None
    try:
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        descriptor = os.open(path, flags)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise ConfigError("config-not-regular-file")
            with os.fdopen(descriptor, "rb", closefd=False) as config:
                validate_config(config.read(MAX_CONFIG_BYTES + 1))
        finally:
            os.close(descriptor)
    except ConfigError as error:
        diagnostic = str(error)
    except OSError:
        diagnostic = "config-unreadable"

    return {
        "contract": CONTRACT,
        "status": "verified" if diagnostic is None else "unavailable",
        "diagnostic": diagnostic,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    result = check_config(parser.parse_args().path)
    print(canonical(result).decode("ascii"), end="")
    return 0 if result["status"] == "verified" else 1


if __name__ == "__main__":
    raise SystemExit(main())
