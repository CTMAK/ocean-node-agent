"""Install the opt-in resource view; reload Docker without stopping containers."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import time


def main():
    if os.geteuid()!=0:
        raise SystemExit('Run as root on the Node host')
    source=Path(__file__).resolve().parent.parent
    if not shutil.which('lxcfs'):
        raise SystemExit('Install the lxcfs package before enabling hide_host_metrics')
    backup=Path('/var/backups/ocean-node-agent')/('resource-view-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
    backup.mkdir(mode=0o700,parents=True)
    root=Path('/var/lib/ocean-node-agent/resource-view');root.mkdir(mode=0o700,parents=True,exist_ok=True)
    cpu=root/'system/cpu';(cpu/'cpu0/topology').mkdir(mode=0o755,parents=True,exist_ok=True)
    for path in (root/'system',cpu,cpu/'cpu0',cpu/'cpu0/topology'):path.chmod(0o755)
    for name,text in {'online':'0\n','possible':'0\n','present':'0\n','offline':'\n','cpu0/online':'1\n','cpu0/topology/core_id':'0\n','cpu0/topology/physical_package_id':'0\n','cpu0/topology/thread_siblings_list':'0\n','cpu0/topology/core_cpus_list':'0\n','cpu0/topology/package_cpus_list':'0\n'}.items():
        path=cpu/name;path.write_text(text);path.chmod(0o444)
    path=root/'cpuinfo';path.write_text('processor\t: 0\nvendor_id\t: Ocean\nmodel name\t: Ocean virtual CPU\nphysical id\t: 0\nsiblings\t: 1\ncore id\t: 0\ncpu cores\t: 1\nflags\t: fpu sse sse2\n\n');path.chmod(0o444)
    dropin=Path('/etc/systemd/system/lxcfs.service.d/ocean.conf');dropin.parent.mkdir(mode=0o755,parents=True,exist_ok=True)
    desired='[Service]\nExecStart=\nExecStart=/usr/bin/lxcfs -l --enable-cfs --enable-pidfd /var/lib/lxcfs\n'
    if dropin.exists():shutil.copy2(dropin,backup/'lxcfs-ocean.conf')
    dropin.write_text(desired)
    subprocess.run(['systemctl','daemon-reload'],check=True)
    subprocess.run(['systemctl','enable','--now','lxcfs'],check=True)
    pid=subprocess.check_output(['systemctl','show','lxcfs','-p','MainPID','--value'],text=True).strip()
    flags=Path('/proc/'+pid+'/cmdline').read_bytes().split(b'\0')
    if b'--enable-cfs' not in flags or b'-l' not in flags:
        raise SystemExit('LXCFS is running with different flags; schedule its restart before enabling this view')
    profile=Path('/etc/ocean-node-agent/resource-seccomp.json');profile.parent.mkdir(mode=0o700,exist_ok=True)
    if profile.exists():shutil.copy2(profile,backup/'resource-seccomp.json')
    shutil.copyfile(source/'deploy/resource-seccomp.json',profile);profile.chmod(0o600)
    package=Path('/opt/ocean-node-agent/ocean_node_agent');package.mkdir(mode=0o755,parents=True,exist_ok=True)
    if (source/'ocean_node_agent/resource_view.py').resolve()!=(package/'resource_view.py').resolve():
        shutil.copyfile(source/'ocean_node_agent/resource_view.py',package/'resource_view.py')
    wrapper=Path('/usr/local/libexec/ocean-resource-runc');wrapper.parent.mkdir(mode=0o755,parents=True,exist_ok=True)
    shutil.copyfile(source/'deploy/ocean-resource-runc',wrapper);wrapper.chmod(0o755)
    config=Path('/etc/docker/daemon.json');data=json.loads(config.read_text()) if config.exists() else {}
    if config.exists():shutil.copy2(config,backup/'docker-daemon.json')
    expected={'path':str(wrapper)};previous=data.get('runtimes',{}).get('ocean-resource')
    if previous is not None and previous!=expected:raise SystemExit('A different runtime is already registered with this name')
    data.setdefault('runtimes',{})['ocean-resource']=expected
    candidate=backup/'candidate.json';candidate.write_text(json.dumps(data,indent=2)+'\n')
    subprocess.run(['dockerd','--validate','--config-file',str(candidate)],check=True)
    config.parent.mkdir(mode=0o755,exist_ok=True);shutil.copyfile(candidate,config);config.chmod(0o600)
    subprocess.run(['systemctl','reload','docker'],check=True)
    for _ in range(20):
        registered=json.loads(subprocess.check_output(['docker','info','--format','{{json .Runtimes}}'],text=True))
        if 'ocean-resource' in registered:break
        time.sleep(.25)
    else:raise RuntimeError('Resource runtime registration failed')
    print('Resource view installed; Docker reloaded; backup:',backup)


if __name__=='__main__':
    main()
