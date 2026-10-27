import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from task_queue.account_cluster_node import Agent, NodeError
from task_queue.account_cluster_store import ClusterStore
from task_queue.sheet_accounts import account_from_row


class ClaimKeepaliveTests(unittest.TestCase):
    def test_waiting_claim_stays_live_past_thirty_seconds(self):
        class Cipher:
            def seal(self, value, task):
                return json.dumps(value).encode()

            def open(self, value, task):
                return json.loads(value)

        now = [1000]
        with TemporaryDirectory() as directory:
            store = ClusterStore(Path(directory) / 'queue.sqlite3', cipher=Cipher(), clock=lambda: now[0])
            store.configure(10, 10, enabled=True)
            account = account_from_row('fixture/Sheet1', {
                'email': 'fixture@example.invalid', 'email_password': 'fixture-secret',
                'name': 'Example Person', 'proxy': 'proxy.invalid:443:u:p',
                'status': 'NEW', 'adsPowerId': '', 'rowNumber': 10})
            store.ingest([(10, account)])
            store.heartbeat('local', {'ready': True})

            def wait(seconds):
                now[0] += seconds
                return now[0] > 1070

            client = Mock()
            client.call.side_effect = lambda path, data: store.heartbeat('local', data)
            agent = SimpleNamespace(stop=SimpleNamespace(wait=wait), pending_claim='a' * 32,
                                    client=client, status=lambda: {'ready': True, 'active': []})
            Agent.claim_keepalive(agent)
            tasks = store.claim('local', 'a' * 32, {account.task_id})
            self.assertEqual([task['row'] for task in tasks], [10])
            self.assertGreater(client.call.call_count, 6)

    def test_idle_node_does_not_send_extra_heartbeats(self):
        agent = SimpleNamespace(stop=Mock(), pending_claim=None, client=Mock(), status=Mock())
        agent.stop.wait.side_effect = [False, False, True]
        Agent.claim_keepalive(agent)
        agent.client.call.assert_not_called()

    def test_transient_heartbeat_failure_does_not_end_keepalive(self):
        agent = SimpleNamespace(stop=Mock(), pending_claim='a' * 32, client=Mock(), status=lambda: {})
        agent.stop.wait.side_effect = [False, False, True]
        agent.client.call.side_effect = [NodeError('fixture connection failure'), {}]
        Agent.claim_keepalive(agent)
        self.assertEqual(agent.client.call.call_count, 2)


if __name__ == '__main__':
    unittest.main()
