"""Настоящий mTLS negative test на доверенной Storage VM."""

import ssl
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path


def main():
    """CA trust не заменяет проверку точного Backend service CN."""
    with tempfile.TemporaryDirectory(prefix="ocean-api-denied-") as temporary:
        root = Path(temporary)
        extension = root / "client.ext"
        extension.write_text("basicConstraints=critical,CA:FALSE\n"
                             "keyUsage=critical,digitalSignature\n"
                             "extendedKeyUsage=clientAuth\n")
        commands = [
            ["openssl", "req", "-new", "-newkey", "ed25519", "-nodes",
             "-subj", "/CN=ocean-node-denied-client", "-keyout", str(root / "key"),
             "-out", str(root / "request")],
            ["openssl", "x509", "-req", "-in", str(root / "request"),
             "-CA", "/etc/ocean-node-api-pki/ca.crt", "-CAkey",
             "/etc/ocean-node-api-pki/ca.key", "-set_serial", "10001", "-days", "1",
             "-extfile", str(extension), "-out", str(root / "cert")],
        ]
        for command in commands:
            subprocess.run(command, check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
        context = ssl.create_default_context(cafile="/etc/ocean-node-api-pki/ca.crt")
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.load_cert_chain(root / "cert", root / "key")
        try:
            urllib.request.urlopen("https://192.168.1.92:9443/v1/live",
                                   context=context, timeout=5)
        except urllib.error.HTTPError as error:
            assert error.code == 403
            error.close()
            print("PASS valid CA certificate with wrong service CN rejected HTTP 403")
        else:
            raise AssertionError("Wrong service identity accepted")
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.maximum_version = ssl.TLSVersion.TLSv1_2
        try:
            urllib.request.urlopen("https://192.168.1.92:9443/v1/live",
                                   context=context, timeout=5)
        except urllib.error.URLError as error:
            assert isinstance(error.reason, ssl.SSLError)
            print("PASS TLS 1.2 refused")
        else:
            raise AssertionError("TLS 1.2 accepted")


if __name__ == "__main__":
    main()
