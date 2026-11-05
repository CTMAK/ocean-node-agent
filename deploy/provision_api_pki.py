"""Создать отдельный лабораторный CA на доверенном административном узле.

Никогда не запускать на worker: CA/controller private keys остаются у
администратора. На worker переносить только ca.crt, server.crt/server.key.
Storage Backend certificate этот PKI не содержит.
"""

import argparse
import ipaddress
import os
import subprocess
from pathlib import Path


def main():
    """Не перезаписывать существующие сертификаты и приватные ключи."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--worker-ip", default="192.168.1.92")
    args = parser.parse_args()
    ipaddress.ip_address(args.worker_ip)
    os.umask(0o077)
    args.out.mkdir(mode=0o700, parents=True)

    def openssl(*arguments):
        subprocess.run(["openssl", *arguments], cwd=args.out,
                       check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)

    openssl("req", "-x509", "-newkey", "ed25519", "-nodes", "-days", "30",
            "-subj", "/CN=ocean-node-api-test-ca", "-keyout", "ca.key",
            "-out", "ca.crt", "-addext", "basicConstraints=critical,CA:TRUE")
    for name, cn, usage in (
        ("server", "ocean-node-api", "serverAuth"),
        ("controller", "ocean-node-controller", "clientAuth"),
    ):
        openssl("req", "-new", "-newkey", "ed25519", "-nodes",
                "-subj", "/CN=" + cn, "-keyout", name + ".key",
                "-out", name + ".csr")
        extension = args.out / (name + ".ext")
        extension.write_text("basicConstraints=critical,CA:FALSE\n"
                             "keyUsage=critical,digitalSignature\n"
                             "extendedKeyUsage=" + usage + "\n"
                             + ("subjectAltName=IP:" + args.worker_ip + "\n"
                                if name == "server" else ""))
        openssl("x509", "-req", "-in", name + ".csr", "-CA", "ca.crt",
                "-CAkey", "ca.key", "-CAcreateserial", "-days", "30",
                "-extfile", name + ".ext", "-out", name + ".crt")
    print("PKI created; transfer only server.crt/server.key/ca.crt to worker")


if __name__ == "__main__":
    main()
