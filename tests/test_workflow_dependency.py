"""A deferred run must not start while its predecessor is unfinished."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from workflow.live import pipeline
from workflow.live.paths import write_json


class WorkflowDependencyTests(unittest.TestCase):
    def test_pause_failure_and_pending_jobs_do_not_release_successor(self):
        with tempfile.TemporaryDirectory() as tmp:
            batch = Path(tmp)
            write_json(batch / 'queue.json', {'projects': []})
            results = iter([
                {'status': 'paused'},
                {'status': 'incomplete', 'failures': [{'error': 'failed song'}]},
                {'status': 'ready', 'pending': 1},
                {'status': 'ready', 'failures': [{'error': 'failed song'}]},
                {'status': 'ready', 'pending': 0, 'failures': []},
            ])
            with patch.object(pipeline, 'read_json', side_effect=lambda *a: next(results)), \
                    patch.object(pipeline.time, 'sleep') as sleep, \
                    patch.object(pipeline, 'HostPool') as pool:
                pipeline.wait_for_batch(batch)
            self.assertEqual(sleep.call_count, 4)
            pool.assert_not_called()

    def test_missing_predecessor_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, 'queue.json'):
                pipeline.wait_for_batch(Path(tmp))

    def test_cli_waits_before_starting_standard_pipeline(self):
        from workflow.live import __main__ as cli
        with tempfile.TemporaryDirectory() as tmp:
            target, previous = Path(tmp) / 'next', Path(tmp) / 'previous'
            calls = []
            with patch.object(cli, 'wait_for_batch', side_effect=lambda p: calls.append('wait')), \
                    patch.object(cli, 'run_batch', side_effect=lambda *a, **kw: calls.append('run') or {'status': 'ready'}) as run:
                cli.main(['run', '--batch', str(target), '--after-batch', str(previous),
                          '--from', 'source', '--to', 'preview', '--local'])
            self.assertEqual(calls, ['wait', 'run'])
            self.assertTrue(run.call_args.args[2]['wait_for_dispatch'])


if __name__ == '__main__':
    unittest.main()
