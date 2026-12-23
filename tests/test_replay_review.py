from dataclasses import replace
import json
import unittest

from coppertop.chords import canonical
from coppertop.replay_review import (FIXTURE, ROOT, Integrator, candidate, compare,
                                      fingerprint, fixture, review)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.tape, self.positions = fixture()
        self.original = canonical(self.tape.record(FIXTURE))
        self.key = fingerprint(self.tape)
        self.view = candidate(self.tape, self.positions)

    def tearDown(self):
        self.assertEqual(self.original, canonical(self.tape.record(FIXTURE)))

    def test_checked_in_review_is_reproducible(self):
        report = review()
        self.assertEqual(report, json.loads((ROOT / 'docs/replay-review/report.json').read_text()))
        self.assertEqual(report['decision'], 'park')
        self.assertEqual(report['live']['replay'], 'not_run')
        self.assertEqual(report['synthetic']['status'], 'bounded_parity')
        self.assertIsNone(report['manifest']['boundary']['prefix_outcome'])

    def test_corrupt_control(self):
        bad = replace(self.tape, actions=self.tape.actions[::-1])
        with self.assertRaisesRegex(ValueError, 'digest'):
            compare(bad, self.key, self.view)

    def test_missing_action(self):
        with self.assertRaisesRegex(ValueError, 'post-control'):
            replace(self.tape, actions=self.tape.actions[:3] + self.tape.actions[4:])

    def test_offset(self):
        shifted = candidate(self.tape, self.positions[1:])
        with self.assertRaisesRegex(ValueError, 'causal'):
            compare(self.tape, self.key, shifted)

    def test_seed_mismatch(self):
        with self.assertRaisesRegex(ValueError, 'Seed'):
            compare(replace(self.tape, seed=1151), self.key, self.view)

    def test_truncated_ending(self):
        short = replace(self.tape, actions=self.tape.actions[:-1], frames=self.tape.frames[:-1])
        flagged = replace(self.tape, frames=self.tape.frames[:-1] +
                          (replace(self.tape.frames[-1], truncated=True),))
        for tape in (short, flagged):
            with self.assertRaisesRegex(ValueError, 'Incomplete'):
                compare(tape, fingerprint(tape), self.view)

    def test_future_is_excluded(self):
        altered = replace(self.tape, actions=self.tape.actions[:4] + self.tape.actions[4:][::-1],
                          frames=self.tape.frames[:-1] + (replace(self.tape.frames[-1], success=True),))
        self.assertEqual(self.view, candidate(altered, self.positions[:5]))
        for extra in ({'success': True}, {'reviewer_label': 'good'},
                      {'actions': self.tape.actions[:5]}, {'frames': [0, 0, 2, 5]}):
            with self.assertRaisesRegex(ValueError, 'causal'):
                compare(self.tape, self.key, self.view | extra)

    def test_first_divergence_and_cleanup(self):
        for step in (0, 3, 4, 9, 16):
            class Drift(Integrator):
                def frame(self):
                    frame = super().frame()
                    if frame.step < step:
                        return frame
                    parts = dict(frame.components, controller='0' * 64)
                    return replace(frame, components=tuple(parts.items()))

                def close(self):
                    self.closed = True

            env = Drift()
            result = compare(self.tape, self.key, self.view, lambda: env)
            self.assertEqual(result['first_divergence'], {'step': step, 'field': 'controller'})
            self.assertTrue(env.closed)
