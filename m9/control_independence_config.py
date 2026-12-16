"""Ephemeral private loopback configuration for both CC-SEC-01 procedures."""
from contextlib import contextmanager
from pathlib import Path
import ssl
import subprocess
import tempfile
from types import SimpleNamespace


@contextmanager
def gateway_config(source):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        config = SimpleNamespace(port=0, cert=root/"cert", key=root/"key", issuer="cc-sec-01",
                                 generation="trial", identity_db=root/"identity", issuer_db=root/"issuer",
                                 management_db=root/"management", management=root/"unused",
                                 credentials=root, assets=source/"m9/ui_assets")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-out", config.cert, "-keyout", config.key],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        tls = ssl.create_default_context(cafile=config.cert)
        yield config, tls
