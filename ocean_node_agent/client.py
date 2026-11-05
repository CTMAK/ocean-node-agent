"""Административный клиент Node API; credentials остаются вне контейнеров."""

import argparse
import json
import ssl
import urllib.error
import urllib.request
from pathlib import Path


class Client:
    """Использовать проверку server identity и TLS 1.3 с client cert."""

    def __init__(self, url, ca, cert, key):
        if not url.startswith("https://"):
            raise ValueError("HTTPS required")
        self.url = url.rstrip("/")
        self.context = ssl.create_default_context(cafile=ca)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_3
        self.context.load_cert_chain(cert, key)

    def call(self, request=None, path="/v1/rpc"):
        """Повторять mutation только с тем же заранее сохранённым envelope."""
        body = json.dumps(request).encode() if request is not None else None
        rpc = urllib.request.Request(self.url + path, body,
                                     {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(rpc, context=self.context,
                                        timeout=240) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            return json.load(error)


def main():
    """Читать приватный envelope из файла; не печатать grant token."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--request")
    parser.add_argument("--path", default="/v1/rpc")
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text())
    request = None
    if args.request:
        request = json.loads(Path(args.request).read_text())
    result = Client(**config).call(request, args.path)
    print(json.dumps(result, indent=2))
    if "error" in result:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
