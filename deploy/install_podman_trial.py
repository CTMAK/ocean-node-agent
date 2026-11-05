"""Повторяемая установка отдельного rootless trial без рестарта Docker."""

import argparse
import json
import os
import pwd
import shutil
import subprocess
from pathlib import Path


def run(*argv):
    """Все команды установщика фиксированы и не используют shell."""
    subprocess.run(argv, check=True)


def main():
    """Создать отдельные user manager, код, registry и API port 9444."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("Run on worker as root")
    os.umask(0o077)
    source = args.source.resolve()
    username = "ocean-runtime"
    try:
        account = pwd.getpwnam(username)
    except KeyError:
        run("useradd", "--create-home", "--home-dir", "/var/lib/ocean-runtime",
            "--shell", "/usr/sbin/nologin", username)
        account = pwd.getpwnam(username)
    if account.pw_uid == 0 or account.pw_dir != "/var/lib/ocean-runtime":
        raise SystemExit("Unexpected runtime account")
    for filename in ("/etc/subuid", "/etc/subgid"):
        rows = [line.split(":") for line in Path(filename).read_text().splitlines()
                if line.startswith(username + ":")]
        if not rows or int(rows[0][2]) < 65536:
            raise SystemExit("Missing subordinate UID/GID range")
    run("loginctl", "enable-linger", username)
    run("systemctl", "start", f"user@{account.pw_uid}.service")
    # Не перезапускать user manager поверх активных trial-контейнеров.
    current = subprocess.check_output([
        "runuser", "--user", username, "--", "env",
        "HOME=" + account.pw_dir,
        f"XDG_RUNTIME_DIR=/run/user/{account.pw_uid}",
        "podman", "ps", "-q",
    ], text=True, cwd="/").strip()
    if current:
        raise SystemExit("Finish trial containers before installation")
    delegation = Path(f"/etc/systemd/system/user@{account.pw_uid}.service.d")
    delegation.mkdir(mode=0o755, parents=True, exist_ok=True)
    (delegation / "ocean-delegate.conf").write_text(
        "[Service]\nDelegate=cpu cpuset io memory pids\n")
    run("systemctl", "daemon-reload")
    # При первом создании manager уже запущен loginctl. Нужна активация
    # обновлённой delegation до первого trial container; Docker не затрагивается.
    run("systemctl", "restart", f"user@{account.pw_uid}.service")
    destination = Path("/opt/ocean-node-agent-podman-trial")
    unit = Path("/etc/systemd/system/ocean-node-agent-podman-trial.service")
    if unit.exists():
        run("systemctl", "stop", unit.name)
    destination.mkdir(mode=0o755, exist_ok=True)
    destination.chmod(0o755)
    shutil.copytree(source / "ocean_node_agent", destination / "ocean_node_agent",
                    dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    config = json.loads(Path("/etc/ocean-node-agent/agent.json").read_text())
    config.update(port=9444,
                  state_root="/var/lib/ocean-node-agent-podman-trial",
                  image="docker.io/library/python@sha256:"
                        "b18b261e1b4974b4f321451ad5251ded85abb22c2b8b262da527dda1d031ab30")
    private = Path("/etc/ocean-node-agent-podman-trial")
    private.mkdir(mode=0o700, exist_ok=True)
    (private / "agent.json").write_text(json.dumps(config, indent=2))
    (private / "agent.json").chmod(0o600)
    unit.write_text(
        "[Unit]\nDescription=Ocean Node Agent rootless Podman trial\n"
        f"Requires=user@{account.pw_uid}.service\n"
        f"After=user@{account.pw_uid}.service network-online.target\n"
        "[Service]\nType=simple\nUser=root\nGroup=root\n"
        f"WorkingDirectory={destination}\n"
        f"Environment=PYTHONPATH={destination}:/opt/ocean-zfs\n"
        "Environment=PYTHONDONTWRITEBYTECODE=1\n"
        "ExecStart=/usr/bin/python3 -m ocean_node_agent.podman_trial "
        "--config /etc/ocean-node-agent-podman-trial/agent.json "
        "--runtime-user ocean-runtime\n"
        "Restart=on-failure\nRestartSec=3\nUMask=0077\n"
        "KillMode=control-group\nTimeoutStopSec=240\n"
        "MemoryMax=768M\nTasksMax=256\nPrivateMounts=no\n"
        "# newuidmap/newgidmap helpers нужны rootless launcher.\n"
        "# В КОНТЕЙНЕРЕ no-new-privileges остаётся обязательным.\n"
        "NoNewPrivileges=no\n[Install]\nWantedBy=multi-user.target\n")
    unit.chmod(0o644)
    run("systemctl", "daemon-reload")
    run("systemd-analyze", "verify", str(unit))
    run("systemctl", "enable", "--now", unit.name)
    run("systemctl", "is-active", unit.name)


if __name__ == "__main__":
    main()
