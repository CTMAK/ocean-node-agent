"""SSH stdio bridge административного теста; запускать только на Storage VM.

Не является сетевой службой или Backend. Не журналирует запросы/ответы,
содержащие grant token. Вызывающий runner обязан поглощать stdout приватно.
"""

import json
import sys
from pathlib import Path

from ocean_node_agent.client import Client as NodeClient
from ocean_zfs.client import Client as StorageClient


def main():
    """Один локальный admin RPC с фиксированными credential paths."""
    request = json.load(sys.stdin)
    if request["target"] == "storage":
        config = json.loads(Path("/etc/ocean-zfs/clients/backend.json").read_text())
        result = StorageClient(**config).call(request["operation"],
                                              **request["data"])
    elif request["target"] in ("node", "node-trial"):
        filename = ("podman-trial.json" if request["target"] == "node-trial"
                    else "controller.json")
        config = json.loads(Path(
            "/etc/ocean-node-controller", filename).read_text())
        result = NodeClient(**config).call(request.get("request"),
                                          request.get("path", "/v1/rpc"))
    else:
        raise ValueError("Unknown target")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
