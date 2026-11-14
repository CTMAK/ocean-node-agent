import copy
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4
from ocean_node_agent import resource_view


class ResourceViewTests(unittest.TestCase):
    def spec(self):
        return {'root':{'readonly':True},'process':{'user':{'uid':1000},'noNewPrivileges':True,'capabilities':{'bounding':[]}},
                'linux':{'maskedPaths':['/proc/kcore'],'seccomp':{'defaultAction':'SCMP_ACT_ERRNO','syscalls':[{'action':'SCMP_ACT_ALLOW','names':['read','write']}]}}}

    def test_policy_adds_masks_without_weakening_docker_filters(self):
        spec=self.spec();original=copy.deepcopy(spec['linux']['seccomp'])
        resource_view.apply_policy(spec)
        self.assertEqual(spec['linux']['seccomp'],original)
        self.assertIn('/proc/kcore',spec['linux']['maskedPaths'])
        self.assertIn('/proc/zoneinfo',spec['linux']['maskedPaths'])
        self.assertIn('/proc/pressure',spec['linux']['maskedPaths'])
        resource_view.apply_policy(spec)
        self.assertEqual(len(spec['linux']['maskedPaths']),len(set(spec['linux']['maskedPaths'])))

    def test_unsafe_policy_is_rejected(self):
        for kind in ('uid','capabilities','root','seccomp','sysinfo','privileges'):
            spec=self.spec()
            if kind=='uid':spec['process']['user']['uid']=0
            elif kind=='capabilities':spec['process']['capabilities']['bounding']=['CAP_SYS_ADMIN']
            elif kind=='root':spec['root']['readonly']=False
            elif kind=='seccomp':spec['linux']['seccomp']['defaultAction']='SCMP_ACT_ALLOW'
            elif kind=='sysinfo':spec['linux']['seccomp']['syscalls'][0]['names'].append('sysinfo')
            else:spec['process']['noNewPrivileges']=False
            with self.subTest(kind=kind),self.assertRaises(RuntimeError):resource_view.apply_policy(spec)

    def test_fixed_mounts_and_single_cpu_affinity(self):
        with patch.object(resource_view,'ready'),patch.object(resource_view.os,'sched_getaffinity',return_value={2,5}):
            args=resource_view.docker_args({'session_id':str(uuid4())})
        self.assertEqual(args[args.index('--runtime')+1],'ocean-resource')
        self.assertEqual(args[args.index('--cgroupns')+1],'private')
        self.assertIn(args[args.index('--cpuset-cpus')+1],{'2','5'})
        mounts=[args[i+1] for i,value in enumerate(args) if value=='--mount']
        self.assertTrue(all(',readonly,' in mount for mount in mounts))
        self.assertTrue(any('dst=/proc/meminfo,' in mount for mount in mounts))

    def test_seccomp_keeps_default_deny_and_blocks_sysinfo(self):
        profile=json.loads((Path(__file__).parents[1]/'deploy/resource-seccomp.json').read_text())
        self.assertEqual(profile['defaultAction'],'SCMP_ACT_ERRNO')
        self.assertFalse(any(rule['action']=='SCMP_ACT_ALLOW' and 'sysinfo' in rule['names'] for rule in profile['syscalls']))
        self.assertTrue(any(rule['action']=='SCMP_ACT_ERRNO' and 'sysinfo' in rule['names'] for rule in profile['syscalls']))

    def test_chat_start_waits_for_container_before_confirming_running(self):
        from ocean_node_agent.runtime import Runtime
        runtime=Runtime({'node_id':'ocean-node-test','image':'python@sha256:'+'a'*64,
            'terminal_images':{'codex':{'image':'sha256:'+'b'*64,'version':'fixture'}},'hide_host_metrics':True})
        record={'session_id':str(uuid4()),'epoch':1,'grant_id':'c'*32,'terminal_agent':'codex',
                'session_mode':'chat','expires_at':9999999999}
        with patch.object(resource_view,'docker_args',return_value=['--runtime','ocean-resource']), \
             patch.object(runtime,'run'),patch.object(runtime,'running',side_effect=[False,False,True,True]), \
             patch('ocean_node_agent.runtime.Chat') as chat,patch('ocean_node_agent.runtime.time.sleep') as sleep:
            chat.return_value.process.poll.return_value=None
            runtime._start_terminal(record,Path('/fixture/session/1'))
        self.assertEqual(sleep.call_count,2)
