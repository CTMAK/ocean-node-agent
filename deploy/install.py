"""Повторяемая установка без генерации/копирования Backend credentials."""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path


def main():
    """Проверить зависимости и приватный конфиг до установки службы."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("Run as root on the worker")
    os.umask(0o077)
    source = args.source.resolve()
    sys.path[:0] = [str(source), "/opt/ocean-zfs"]
    from ocean_node_agent.server import load_config
    from ocean_node_agent.runtime import Runtime
    from ocean_zfs.client import Client
    config = load_config(args.config)
    if config.get('hide_host_metrics'):
        subprocess.run([sys.executable,str(source/'deploy/resource-view.py')],check=True)
    forbidden = ("backend.json", "backend.crt", "backend.key")
    client_root = Path(config["storage"]["cert"]).parent
    if any((client_root / name).exists() for name in forbidden):
        raise SystemExit("Remove temporary Backend credentials from worker")
    pki_root = Path(config["tls"]["cert"]).parent
    controller_keys = ("ca.key", "controller.key")
    if any((pki_root / name).exists() for name in controller_keys):
        raise SystemExit("API CA/controller private keys must stay off worker")
    Runtime(config).ready()
    # Проверяет CA/cert/key; не вызывает admin API.
    Client(**config["storage"])
    for command in ("docker", "fusermount3"):
        if not shutil.which(command):
            raise SystemExit("Missing dependency: " + command)
    try:
        import fusepy  # noqa: F401
    except ImportError:
        import fuse  # noqa: F401
    destination = Path("/opt/ocean-node-agent")
    if (Path("/etc/systemd/system") / "ocean-node-agent.service").exists():
        subprocess.run(["systemctl", "stop", "ocean-node-agent"], check=True)
    destination.mkdir(mode=0o755, exist_ok=True)
    shutil.copytree(
        source / "ocean_node_agent", destination / "ocean_node_agent",
        dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"),
    )
    private = Path("/etc/ocean-node-agent")
    private.mkdir(mode=0o700, exist_ok=True)
    target = private / "agent.json"
    if args.config.resolve() != target:
        shutil.copyfile(args.config, target)
    target.chmod(0o600)
    subprocess.run(["install", "-m", "0644",
                    str(source / "deploy/ocean-node-agent.service"),
                    "/etc/systemd/system/ocean-node-agent.service"],
                   check=True)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "--now", "ocean-node-agent"],
                   check=True)
    subprocess.run(["systemctl", "is-active", "ocean-node-agent"], check=True)


if __name__ == "__main__":
    main()
