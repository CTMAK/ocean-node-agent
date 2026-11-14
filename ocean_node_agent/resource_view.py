"""Container resource view and a narrowly scoped OCI runc policy."""
import json
import os
from pathlib import Path
import tempfile

ROOT = Path('/var/lib/ocean-node-agent/resource-view')
LXCFS = Path('/var/lib/lxcfs')
SECCOMP = Path('/etc/ocean-node-agent/resource-seccomp.json')
RUNTIME = 'ocean-resource'
PROC_FILES = ('meminfo', 'stat', 'loadavg', 'uptime', 'swaps', 'diskstats')
MASKED = ('/proc/pressure', '/proc/vmstat', '/proc/zoneinfo', '/proc/buddyinfo',
          '/proc/pagetypeinfo', '/proc/slabinfo', '/proc/partitions', '/proc/interrupts',
          '/proc/softirqs', '/proc/schedstat', '/proc/modules', '/sys/kernel',
          '/sys/block', '/sys/class/block', '/sys/class/dmi')


def ready():
    if not os.path.ismount(LXCFS):
        raise RuntimeError('ResourceIsolationUnavailable')
    for path in [SECCOMP, ROOT/'cpuinfo', ROOT/'system/cpu/online', *[LXCFS/'proc'/name for name in PROC_FILES]]:
        if not path.is_file():
            raise RuntimeError('ResourceIsolationUnavailable')
    for path in (SECCOMP, ROOT/'cpuinfo', ROOT/'system/cpu/online'):
        stat = path.stat()
        if stat.st_uid != 0 or stat.st_mode & 0o022:
            raise RuntimeError('UnsafeResourceIsolationFiles')


def docker_args(record):
    ready()
    cpus = sorted(os.sched_getaffinity(0))
    cpu = cpus[int(record['session_id'].replace('-',''),16) % len(cpus)]
    args = ['--runtime',RUNTIME,'--cgroupns','private','--cpuset-cpus',str(cpu),
            '--security-opt','seccomp='+str(SECCOMP)]
    mounts = [(ROOT/'cpuinfo','/proc/cpuinfo'), (ROOT/'system','/sys/devices/system')]
    mounts += [(LXCFS/'proc'/name,'/proc/'+name) for name in PROC_FILES]
    for source,target in mounts:
        args += ['--mount',f'type=bind,src={source},dst={target},readonly,bind-propagation=rprivate']
    return args


def apply_policy(spec):
    """Add masks while preserving Docker namespaces, capabilities and seccomp."""
    process = spec.get('process',{})
    linux = spec.get('linux',{})
    seccomp = linux.get('seccomp',{})
    if (process.get('user',{}).get('uid') != 1000 or not spec.get('root',{}).get('readonly')
            or not process.get('noNewPrivileges')
            or process.get('capabilities',{}).get('bounding')
            or seccomp.get('defaultAction') != 'SCMP_ACT_ERRNO'
            or any('sysinfo' in rule.get('names',[]) and rule.get('action')=='SCMP_ACT_ALLOW'
                   for rule in seccomp.get('syscalls',[]))):
        raise RuntimeError('UnsafeResourceRuntimePolicy')
    linux['maskedPaths'] = list(dict.fromkeys([*linux.get('maskedPaths',[]),*MASKED]))
    return spec


def run_runc():
    """Called by containerd via a dedicated runtime alias, never by agent stdin."""
    import sys
    args = sys.argv[1:]
    try:
        if 'create' in args or 'run' in args:
            bundle = None
            for index,value in enumerate(args):
                if value in ('--bundle','-b'):
                    bundle = args[index+1]
                elif value.startswith('--bundle='):
                    bundle = value.split('=',1)[1]
            path = Path(bundle or os.getcwd())/'config.json'
            fd = os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
            with os.fdopen(fd) as stream:
                info = os.fstat(stream.fileno())
                if info.st_uid != 0 or info.st_mode & 0o022:
                    raise RuntimeError('UnsafeOCIBundle')
                spec = apply_policy(json.load(stream))
            fd,temporary = tempfile.mkstemp(prefix='.ocean-policy-',dir=path.parent)
            try:
                with os.fdopen(fd,'w') as stream:
                    json.dump(spec,stream);stream.flush();os.fsync(stream.fileno())
                os.replace(temporary,path)
            finally:
                Path(temporary).unlink(missing_ok=True)
        os.execv('/usr/bin/runc',['runc',*args])
    except Exception:
        print('Ocean resource isolation policy failed',file=sys.stderr)
        raise SystemExit(1)
