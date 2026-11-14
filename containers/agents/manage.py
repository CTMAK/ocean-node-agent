#!/usr/bin/env python3
"""Build pinned standalone agent images and verify them with real Docker."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
from uuid import uuid4

ROOT = Path(__file__).resolve().parent
LOCK = json.loads((ROOT / 'versions.json').read_text())


def command(argv, *, capture=False, timeout=180):
    return subprocess.run(argv, check=True, text=True,
                          stdout=subprocess.PIPE if capture else None,
                          stderr=subprocess.PIPE if capture else None,
                          timeout=timeout).stdout


def sandbox(image, arguments, *, volume=None, shell=False):
    argv = ['docker', 'run', '--rm', '--pull', 'never', '--network', 'none',
            '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
            '--memory', '2g', '--memory-swap', '2g', '--cpus', '1', '--pids-limit', '256',
            '--log-driver', 'none', '--tmpfs', '/tmp:rw,exec,nosuid,nodev,size=268435456,mode=1777',
            '--tmpfs', '/workspace:rw,nosuid,nodev,size=16777216,uid=1000,gid=1000']
    if volume:
        argv += ['--mount', f'type=volume,src={volume},dst=/agent-state']
    else:
        argv += ['--tmpfs', '/agent-state:rw,nosuid,nodev,size=67108864,uid=1000,gid=1000']
    if shell:
        argv += ['--entrypoint', '/bin/sh']
    return command(argv + [image] + arguments, capture=True, timeout=90).strip()


def check(agent):
    spec = LOCK['agents'][agent]
    image = spec['image']
    inspected = json.loads(command(['docker', 'image', 'inspect', image], capture=True))[0]
    assert inspected['Config']['User'] == 'node', 'Expected non-root default image user'
    version = sandbox(image, ['--version'])
    assert spec['version'] in version, 'Unexpected CLI version'
    sandbox(image, ['--help'])
    sandbox(image, ['-ec', '''
        test "$(id -u)" = 1000
        test ! -e /var/run/docker.sock
        if touch /etc/ocean-write-probe 2>/dev/null; then exit 1; fi
        mkdir -p "$HOME"
        printf writable > /workspace/probe
        printf writable > "$HOME/probe"
        git --version
        python3 --version
        node --version
        tmux -V
        ps --version
    '''], shell=True)
    volumes = ['ocean-cli-check-' + uuid4().hex for _ in range(2)]
    try:
        for volume in volumes:
            command(['docker', 'volume', 'create', '--label', 'io.ocean.purpose=agent-image-check', volume], capture=True)
        sandbox(image, ['-ec', 'mkdir -p "$HOME"; printf persistent > "$HOME/marker"'], volume=volumes[0], shell=True)
        assert sandbox(image, ['-ec', 'cat "$HOME/marker"'], volume=volumes[0], shell=True) == 'persistent'
        sandbox(image, ['-ec', 'test ! -e "$HOME/marker"'], volume=volumes[1], shell=True)
    finally:
        for volume in volumes:
            command(['docker', 'volume', 'rm', volume], capture=True)
    return {'agent': agent, 'version': version, 'image': image, 'image_id': inspected['Id'],
            'image_size_bytes': inspected['Size'], 'cli_help': 'passed',
            'non_root_read_only_workspace': 'passed', 'state_persistence': 'passed',
            'state_isolation': 'passed', 'network': 'none', 'model_request': 'not run',
            'node_session_integration': 'not assessed by standalone image check'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--agent', action='append', choices=list(LOCK['agents']))
    parser.add_argument('--check-only', action='store_true')
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    report = {'timestamp_utc': datetime.now(timezone.utc).isoformat(), 'platform': LOCK['platform'],
              'base_image': LOCK['base_image'], 'agents': []}
    for agent in args.agent or LOCK['agents']:
        spec = LOCK['agents'][agent]
        if not args.check_only:
            command(['docker', 'build', '--platform', LOCK['platform'], '--target', agent,
                     '--build-arg', 'BASE_IMAGE=' + LOCK['base_image'], '-t', spec['image'], str(ROOT)], timeout=1800)
        try:
            result = check(agent)
            result['status'] = 'passed'
            print('PASS', agent, result['version'], flush=True)
        except subprocess.CalledProcessError as error:
            detail = error.stderr or ''
            result = {'agent': agent, 'image': spec['image'], 'status': 'blocked',
                      'reason': 'MissingSSE42' if 'SSE4.2' in detail else 'ContainerCheckFailed',
                      'exit_code': error.returncode, 'model_request': 'not run',
                      'node_session_integration': 'not assessed by standalone image check'}
            result['image_id'] = command(['docker', 'image', 'inspect', spec['image'],
                                          '--format', '{{.Id}}'], capture=True).strip()
            print('BLOCKED', agent, result['reason'], flush=True)
        report['agents'].append(result)
        if args.report:
            args.report.write_text(json.dumps(report, indent=2) + '\n')
    print('Image checks finished; no model inference or Backend lifecycle claimed.', flush=True)
    if any(item['status'] != 'passed' for item in report['agents']):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
