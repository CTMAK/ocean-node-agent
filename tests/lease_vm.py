"""Real short leases on dedicated retained fixtures; run on Storage VM."""
import json
import time
import uuid
from pathlib import Path

from ocean_node_agent.client import Client as NodeClient
from ocean_zfs.client import Client as StorageClient


def main():
    storage = StorageClient(**json.loads(Path('/etc/ocean-zfs/clients/backend.json').read_text()))
    node = NodeClient(**json.loads(Path('/etc/ocean-node-controller/controller.json').read_text()))
    project = 'lease-test-' + uuid.uuid4().hex[:12]
    storage.call('project.create', project_id=project, owner_id='node-test',
                 quotas={'live': 64*1024**2, 'total': 128*1024**2, 'state': 64*1024**2})
    checks = []
    sessions = []
    for mode in ('renew', 'missed_update', 'revoke'):
        session, trace = str(uuid.uuid4()), str(uuid.uuid4())
        sessions.append(session)
        grant = storage.call('grant.create', operation_id=str(uuid.uuid4()), project_id=project,
                             directory='Backend', session_id=session, node_cn='ocean-node-test',
                             native_session_id='lease-test', agent_type='ocean-test',
                             harness_version='test-v1', ttl_seconds=12)
        def rpc(operation, data=None):
            return node.call(dict(version=1, trace_id=trace, operation_id=str(uuid.uuid4()),
                                  operation=operation, node_id='ocean-node-test', session_id=session,
                                  grant_id=grant['grant_id'], epoch=grant['epoch'], data=data or {}))
        try:
            assert rpc('session.prepare', dict(grant=grant, restore=False,
                                              native_session_id='lease-test'))['result']['state'] == 'Prepared'
            assert rpc('session.start')['result']['state'] == 'Running'
            storage.call('grant.renew', operation_id=str(uuid.uuid4()), grant_id=grant['grant_id'],
                         session_id=session, epoch=grant['epoch'], ttl_seconds=40)
            if mode == 'renew':
                assert 'result' in rpc('session.lease_update')
                time.sleep(max(0, grant['expires_at']-time.time()+2))
                assert rpc('session.status')['result']['state'] == 'Running'
                assert rpc('session.quiesce')['result']['writers_stopped']
                saved = rpc('session.checkpoint')['result']
                assert saved['durable']
                assert rpc('session.finish', dict(generation=saved['generation']))['result']['state'] == 'Finished'
                checks.append('renew survives original TTL then durable finish')
            elif mode == 'missed_update':
                time.sleep(max(0, grant['expires_at']-time.time()+3))
                assert 'error' in rpc('session.lease_update')
                record = rpc('session.status')['result']
                assert record['state'] == 'RecoveryRequired' and record['writers_stopped']
                checks.append('Storage-only renewal cannot bypass Node expiry')
            else:
                storage.call('grant.revoke', grant_id=grant['grant_id'])
                assert 'error' in rpc('session.lease_update')
                record = rpc('session.status')['result']
                assert record['state'] == 'RecoveryRequired' and record['writers_stopped']
                checks.append('revoke between renewal and update fails closed')
            print('PASS', checks[-1], flush=True)
        finally:
            storage.call('grant.revoke', grant_id=grant['grant_id'])
    print(json.dumps(dict(project_id=project, sessions=sessions, checks=checks,
                          retained_fixture=True, recovery_staging_retained=True)))


if __name__ == '__main__':
    main()
