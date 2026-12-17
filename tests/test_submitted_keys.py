import json
import sqlite3
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from mcp_lab.run_store import submitted_keys


class SubmittedKeysTests(unittest.TestCase):
    def test_workspace_isolation_duplicates_and_json_types(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute('CREATE TABLE workflow_runs (payload TEXT NOT NULL)')
        records = [
            {'workspace_id': 'a', 'request_key': 'beads:1'},
            {'workspace_id': 'a', 'request_key': 'beads:1'},
            {'workspace_id': 'a', 'request_key': 'beads:2'},
            {'workspace_id': 'b', 'request_key': 'beads:3'},
            {'workspace_id': 'a', 'request_key': 1},
            {'workspace_id': 'a', 'request_key': None},
            {'workspace_id': 'a'},
        ]
        db.executemany('INSERT INTO workflow_runs VALUES (?)',
                       ((json.dumps(item),) for item in records))

        @contextmanager
        def database():
            yield db

        with patch('mcp_lab.run_store._database', database):
            self.assertEqual(submitted_keys('a', ['beads:1', 'beads:1', 'beads:2',
                                                   'beads:3', '1', 'missing']),
                             {'beads:1', 'beads:2'})
            self.assertEqual(submitted_keys('b', ['beads:1', 'beads:3']), {'beads:3'})
            self.assertEqual(submitted_keys('a', []), set())


if __name__ == '__main__':
    unittest.main()
