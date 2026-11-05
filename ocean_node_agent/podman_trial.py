"""Отдельная точка запуска trial, без смены default Docker backend."""

import argparse
import os

from .podman_runtime import PodmanRuntime
from .server import load_config, serve


def main():
    """Runtime user выбирает администратор, а не клиент сессии."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--runtime-user", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    config = load_config(args.config)
    serve(config, PodmanRuntime(config, args.runtime_user))


if __name__ == "__main__":
    main()
