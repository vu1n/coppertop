from contextlib import chdir
import json
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np

from coppertop.chords import canonical, digest
from coppertop.mechanism_robocasa import evidence
from coppertop.task_trace import differences, field_index
from tools.dev1150_worker import task_diagnostic


def capture(value):
    missing = []
    projected = evidence(value, missing, 'task')
    return digest(canonical({'value': projected})), field_index(projected, missing)


class TaskTraceTests(unittest.TestCase):
    def test_order_and_object_identity(self):
        a = capture({'a': object(), 'b': np.arange(4)})
        b = capture({'b': np.arange(4), 'a': object()})
        self.assertEqual(a, b)

    def test_equal_omission_counts_are_insufficient(self):
        a, first = capture({'env_fields': {'x': object(), 'y': None}})
        b, second = capture({'env_fields': {'x': None, 'y': object()}})
        self.assertEqual(a, b)
        delta = differences(first, second)
        self.assertEqual(delta['counts'], {})
        self.assertEqual((delta['omissions_removed'], delta['omissions_added']), (1, 1))

    def test_signed_zero_and_rounded_integers(self):
        positive, first = capture(0.)
        negative, second = capture(-0.)
        self.assertNotEqual(positive, negative)
        self.assertEqual(differences(first, second)['counts'], {'signed_zero': 1})
        self.assertEqual(capture(np.int64(2**53))[0], capture(np.int64(2**53 + 1))[0])

    def test_bounded_output_and_distinct_typed_paths(self):
        a = capture({'env_fields': {'cache': [1], 'cache/0': 1}})[1]
        b = capture({'env_fields': {'cache': {'0': 1}, 'cache/0': 2}})[1]
        delta = differences(a, b, limit=1)
        self.assertEqual(delta['counts'], {'removed': 1, 'added': 1, 'changed': 1})
        self.assertEqual(len(delta['samples']), 1)

    def test_worker_localizes_fixture_change_without_raw_values(self):
        def sample(on):
            value = {'fixtures': {'private_name': {'_turned_on': on, 'name': 'sensitive-value'}}}
            return SimpleNamespace(task_index=capture(value)[1])
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            task_diagnostic(sample(False), 0, False)
            result = task_diagnostic(sample(True), 0, True)
            self.assertEqual(result['samples'][0]['owner'][-1], '_turned_on')
            self.assertEqual(result['counts'], {'changed': 1})
            self.assertNotIn('private_name', json.dumps(result))
            self.assertNotIn('sensitive-value', json.dumps(result))

    def test_same_adapter_digest_with_trace_and_field_localization(self):
        from unittest.mock import patch
        from coppertop.mechanism_robocasa import RoboCasaReplay

        sim = SimpleNamespace(model=SimpleNamespace(_model=SimpleNamespace()),
                              data=SimpleNamespace(_data=object()))
        env = RoboCasaReplay.__new__(RoboCasaReplay)
        machine = SimpleNamespace(_turned_on=False)
        env.physics = SimpleNamespace(sim=sim, fixtures={'machine': machine}, robots=[],
                                      rng=np.random.default_rng(17), _observables={}, _obs_cache={})
        env.states, env.images, env.observation = [], {}, {}
        env.control_ns, env.index, env.flags = 50_000_000, 0, (False, False, False)
        env.coverage = {'omissions': {}}
        double = SimpleNamespace(mjtState=SimpleNamespace(mjSTATE_INTEGRATION=1),
                                 mj_stateSize=lambda *_: 1,
                                 mj_getState=lambda m, d, state, flag: state.fill(0))
        with patch.dict('sys.modules', {'mujoco': double}):
            plain = env.frame()
            env.trace_task = True
            self.assertEqual(plain, env.frame())
            before = env.task_index
            machine._turned_on = True
            changed = env.frame()
        self.assertEqual([k for k, v in changed.components if dict(plain.components)[k] != v], ['task'])
        self.assertEqual(differences(before, env.task_index)['samples'][0]['owner'][-1], '_turned_on')

    def test_swapped_fields_distinguished_from_changed_values(self):
        def index(values):
            return capture({'env_fields': {'queue': values}})[1]
        before = index([1, 2, 2])
        swapped = differences(before, index([2, 2, 1]))
        self.assertTrue(swapped['same_leaf_multiset'])
        self.assertEqual(swapped['counts'], {'changed': 2})
        self.assertEqual(swapped['owners_total'], 1)
        self.assertEqual(swapped['samples'][0]['before_type'], 'int')
        self.assertFalse(differences(before, index([1, 1, 2]))['same_leaf_multiset'])
