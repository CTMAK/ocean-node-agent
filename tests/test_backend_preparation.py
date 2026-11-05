"""Protocol checks with fake runtime, not Docker/FUSE verification."""
import concurrent.futures
import json
import time
import unittest
from unittest.mock import patch

from tests import test_lifecycle as baseline
uid = baseline.uid


class PreparationTest(unittest.TestCase):
    setUp = baseline.LifecycleTest.setUp
    request = baseline.LifecycleTest.request
    call = baseline.LifecycleTest.call
    prepare = baseline.LifecycleTest.prepare
    running = baseline.LifecycleTest.running
    def confirmed_lease(self, record, root):
        return {"session_id": record["session_id"], "grant_id": record["grant_id"],
                "epoch": record["epoch"], "remaining_seconds": 600,
                "expires_at": time.time() + 600}

    def test_renew_lost_ack_and_trace_retry(self):
        self.running()
        self.storage.lease = self.confirmed_lease
        request = self.request("session.lease_update")
        request["trace_id"] = uid()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.service.handle(request), range(8)))
        self.assertTrue(all(r == results[0] for r in results))
        self.assertIn("result", results[0])
        deadline = self.service.deadlines[self.session]
        request["trace_id"] = uid()
        self.assertEqual(results[0], self.service.handle(request))
        self.assertEqual(deadline, self.service.deadlines[self.session])
        self.assertGreater(deadline, time.monotonic()+500)

    def test_delayed_response_cannot_revive_old_deadline(self):
        self.running()
        old = self.service.deadlines[self.session]
        self.storage.lease = self.confirmed_lease
        with patch("ocean_node_agent.service.time.monotonic", side_effect=[old-1, old-1, old+1, old+1]):
            result = self.call("session.lease_update")
        self.assertIn("error", result)
        record = self.registry.get(self.session)
        self.assertEqual("RecoveryRequired", record["state"])
        self.assertTrue(self.service.root(record).exists())

    def test_lease_mismatch_failure_and_restart(self):
        self.running()
        self.storage.lease = lambda r, p: {**self.confirmed_lease(r, p), "epoch": 99}
        self.assertIn("error", self.call("session.lease_update"))
        self.service.reconcile()
        self.storage.lease = self.confirmed_lease
        self.assertIn("error", self.call("session.lease_update"))

    def test_inventory_is_sanitized_and_reports_recovery(self):
        self.running()
        self.service.reconcile()
        value = self.service.inventory()
        text = json.dumps(value)
        self.assertNotIn("secret-token", text)
        self.assertNotIn(self.temp.name, text)
        self.assertTrue(value["sessions"][0]["recovery_required"])
        self.assertFalse(value["capabilities"]["same_container_resume"])

    def test_clock_rollback_does_not_extend_deadline(self):
        self.running()
        record = self.registry.get(self.session)
        self.service.deadlines[self.session] = time.monotonic()-1
        with patch("ocean_node_agent.service.time.time", return_value=1):
            self.assertIn("error", self.call("session.lease_update"))

    def test_lease_partial_failure_preserves_staging(self):
        self.running()
        def lost_ack(record, root):
            raise TimeoutError("credential-must-not-be-logged")
        self.storage.lease = lost_ack
        with self.assertLogs("ocean", level="INFO") as captured:
            result = self.call("session.lease_update")
        self.assertIn("error", result)
        self.assertNotIn("credential-must-not-be-logged", " ".join(captured.output))
        record = self.registry.get(self.session)
        self.assertEqual("RecoveryRequired", record["state"])
        self.assertTrue(record["writers_stopped"])
        self.assertTrue(self.service.root(record).exists())

    def test_pending_lease_update_requires_recovery_after_restart(self):
        self.running()
        self.storage.lease = self.confirmed_lease
        request = self.request("session.lease_update")
        self.registry.begin(request)
        self.service.lease_update(self.registry.get(self.session), request)
        self.service.reconcile()
        with self.assertRaises(baseline.AgentError) as failed:
            self.service.handle(request)
        self.assertEqual("OutcomeUnknown", failed.exception.code)
        self.assertTrue(self.service.inventory()["sessions"][0]["recovery_required"])

    def test_inventory_handler_requires_backend_identity(self):
        from types import SimpleNamespace
        from ocean_node_agent.server import handler_type
        handler = object.__new__(handler_type(self.service, "controller"))
        handler.path = "/v1/inventory"
        replies = []
        handler.reply = lambda status, payload: replies.append((status, payload))
        handler.connection = SimpleNamespace(getpeercert=lambda: {"subject": ((("commonName", "other-service"),),)})
        with patch.object(self.service, "inventory", side_effect=AssertionError("unauthorized inventory")):
            handler.do_GET()
        self.assertEqual(403, replies[-1][0])
        handler.connection = SimpleNamespace(getpeercert=lambda: {"subject": ((("commonName", "controller"),),)})
        handler.do_GET()
        self.assertEqual(200, replies[-1][0])
        self.assertEqual("ocean-node-test", replies[-1][1]["result"]["node_id"])
