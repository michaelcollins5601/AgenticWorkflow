from test_validation import Fixture


class ReviewTests(Fixture):
    def test_policy(self):
        from agentic_workflow.review import required
        self.assertEqual([required(level, consequential) for level in (1,2,3) for consequential in (False,True)],
                         [False,False,False,True,True,True])

    def test_pending_self_open_stale_and_current(self):
        self.edit(level=3)
        report = self.cli(command='review')
        self.assertEqual(report['status'], 'pending')
        def record(name='other', disposition='resolved', code=0):
            return self.cli('--fingerprint', report['fingerprint'], '--reviewer', name,
                            '--evidence', 'Independent findings #44', '--severity', 'high',
                            '--disposition', disposition, command='review', code=code)
        record('writer', code=2)
        self.assertEqual(record(disposition='open')['status'], 'open')
        self.assertIn('review', self.guard('event','--event','Stop')['message'].lower())
        self.assertEqual(record()['status'], 'reviewed')
        self.source.write_text('follow-up')
        self.assertEqual(self.cli(command='review')['status'], 'stale')
        record(code=2)
