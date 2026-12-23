import unittest
from types import SimpleNamespace

import numpy as np

from tools.dev1150_worker import compare, fingerprint
from coppertop.chords import digest


class SimulatorDouble:
    def __init__(self, camera_drift=None, controller_drift=None):
        self.entry = self.physics = None
        self.camera_drift = camera_drift
        self.controller_drift = controller_drift
        self.closed = False

    def reset(self, seed):
        self.i = 0
        return self.frame()

    def step(self, action):
        self.i += 1
        return self.frame()

    def frame(self):
        self.observation = {'camera': np.array([int(self.i == self.camera_drift)], dtype=np.uint8),
                            'annotation.human.task_description': 'mug'}
        return SimpleNamespace(step=self.i, time_ns=self.i*50_000_000, success=False,
                               terminated=False, truncated=False,
                               components={'controller': str(self.i == self.controller_drift)})

    def close(self):
        self.closed = True


class ReplayTests(unittest.TestCase):
    def run_pass(self, env, previous=None):
        frames = [dict(step=i, time_ns=i*50_000_000, flags=[False]*3,
                       arrays={'camera':fingerprint(np.zeros(1, dtype=np.uint8))},
                       instruction=digest(b'mug')) for i in range(17)]
        frames[0]['reset'] = 'initial'
        rows = []
        compare(env, dict(frames=frames, actions=[[0.]*12]*16), previous,
                lambda *args:'initial', rows.append)
        self.assertTrue(env.closed)
        return rows

    def test_frozen_continuation(self):
        first = self.run_pass(SimulatorDouble())
        self.assertEqual(len(first), 17)
        self.assertEqual(self.run_pass(SimulatorDouble(), first), first)

    def test_first_camera_difference_bounds_repeat(self):
        first = self.run_pass(SimulatorDouble(camera_drift=4))
        self.assertEqual(first[-1]['source_mismatches'], ['camera'])
        self.assertEqual(self.run_pass(SimulatorDouble(), first)[-1]['step'], 4)

    def test_unobserved_controller_difference_stops_repeat(self):
        first = self.run_pass(SimulatorDouble())
        second = self.run_pass(SimulatorDouble(controller_drift=7), first)
        self.assertEqual(second[-1]['step'], 7)
        self.assertEqual(second[-1]['repeat_mismatches'], ['controller'])


class CameraTests(unittest.TestCase):
    def test_signed_delta_and_pixel_counts(self):
        from tools.dev1150_worker import pixel_delta
        before = np.array([[[255, 0, 4], [8, 9, 10]]], np.uint8)
        after = np.array([[[0, 1, 4], [8, 8, 10]]], np.uint8)
        self.assertEqual(pixel_delta(before, after),
                         dict(changed_pixels=2, changed_channels=3, max_abs=255,
                              above_one=1, increased=1, sum_abs=257))
        with self.assertRaises(ValueError):
            pixel_delta(before, after[:, :1])

    def test_reset_rejects_wrong_bytes_and_separates_crop(self):
        import base64
        import zlib
        from tools.dev1150_worker import reset_diagnostic
        reference = np.zeros((256, 256, 3), np.uint8)
        actual = reference.copy()
        actual[0, 0, 0] = 1
        key = 'video.left'
        env = SimpleNamespace(entry=SimpleNamespace(center_crop=lambda image, ratio: image[1:-1, 1:-1]),
                              observation={key: actual},
                              physics=SimpleNamespace(layout_id=56, style_id=43, fixtures={}))
        packet = {key: base64.b64encode(zlib.compress(reference.tobytes())).decode()}
        def identify(observation, *_):
            return fingerprint(observation[key])

        with self.assertRaises(ValueError):
            reset_diagnostic(env, packet, {key: fingerprint(actual)}, identify)
        report = reset_diagnostic(env, packet, {key: fingerprint(reference)}, identify)
        self.assertEqual(report['reset_with_archive_rgb'], fingerprint(reference))
        self.assertIs(env.observation[key], actual)
        result = report['cameras'][key]
        self.assertEqual(result['raw']['changed_channels'], 1)
        self.assertEqual(result['cropped']['changed_channels'], 0)


class RotationTests(unittest.TestCase):
    def test_quaternion_distance(self):
        from tools.dev1150_worker import angular_delta
        q = [0, 0, 0, 1]
        self.assertEqual(angular_delta(q, [0, 0, 0, -2]), 0)
        self.assertAlmostEqual(angular_delta(q, [1, 0, 0, 1]), np.pi / 2)
        self.assertAlmostEqual(angular_delta(q, [1, 0, 0, 0]), np.pi)
        self.assertAlmostEqual(angular_delta(q, [1e-12, 0, 0, 1]), 2e-12, places=22)
        for bad in ([0]*4, [0, 0, np.nan, 1], [0, 1]):
            with self.assertRaises(ValueError):
                angular_delta(q, bad)

    def test_archive_substitution_preserves_live_physics(self):
        import base64
        from unittest.mock import patch
        from tools.dev1150_worker import isolate_reset
        key = 'state.base_rotation'
        ref = np.array([0, 0, 0, 1], np.float32)
        live = np.array([1, 0, 0, 0], np.float32)
        model = SimpleNamespace(**{k: np.zeros(3) for k in
                                   ('geom_rgba', 'cam_pos', 'cam_quat', 'light_pos', 'light_dir')})
        sim = SimpleNamespace(model=model, get_state=lambda: np.ones(2))
        env = SimpleNamespace(physics=SimpleNamespace(sim=sim), observation={key: live},
                              entry=SimpleNamespace(observation_to_state=lambda obs: obs[key]))

        def identify(obs, entry, physics):
            self.assertIs(physics, env.physics)
            self.assertEqual(obs['video.left'], 'archive')
            return fingerprint(obs[key])

        with patch('tools.dev1150_worker.renderer_info', return_value={}):
            result = isolate_reset(env, {'video.left': 'archive'}, {key: base64.b64encode(ref.tobytes())},
                                   {key: fingerprint(ref)}, identify)
        self.assertEqual(result['reset_with_archive_arrays'], fingerprint(ref))
        self.assertFalse(result['converted_state_exact'])
        self.assertEqual(result['flattened_physics'], fingerprint(np.ones(2)))
        self.assertEqual(result['angles'][key]['degrees'], 180)
        self.assertIs(env.observation[key], live)


class RendererPairTests(unittest.TestCase):
    def test_pair_requires_context_and_state_matches(self):
        from copy import deepcopy
        from tempfile import TemporaryDirectory
        from contextlib import chdir
        from tools.dev1150_worker import renderer_pair
        image = np.zeros((2, 2, 3), dtype=np.uint8)
        env = SimpleNamespace(observation={'video.left': image},
                              entry=SimpleNamespace(center_crop=lambda img, ratio: img))
        first = dict(actual={}, components=dict(physics='p', model='m', controller='c', rng='r'),
                     reset_diagnostic=dict(cameras={'video.left': {}}, isolation=dict(
                         renderer={'gl_renderer': 'llvmpipe'}, flattened_physics='p', model_arrays={})))
        with TemporaryDirectory() as scratch, chdir(scratch):
            renderer_pair(env, first, None)
            image[1, 0, 1] = 3
            second = deepcopy(first)
            renderer_pair(env, second, [first])
            self.assertFalse(second['renderer_pair']['verified'])
            second['reset_diagnostic']['isolation']['renderer'] = dict(
                gl_vendor='NVIDIA Corporation', egl_vendor='NVIDIA', gl_renderer='NVIDIA L40S')
            renderer_pair(env, second, [first])
            self.assertTrue(second['renderer_pair']['verified'])
            self.assertEqual(second['renderer_pair']['cameras']['video.left']['raw']['sum_abs'], 3)
            second['components']['model'] = 'changed'
            renderer_pair(env, second, [first])
            self.assertFalse(second['renderer_pair']['verified'])


class TrajectoryTests(unittest.TestCase):
    def test_diagnostic_keeps_strict_failure_and_steps_frozen_tape(self):
        from unittest.mock import patch
        frames = [dict(step=i, time_ns=i*50_000_000, flags=[False]*3,
                       arrays={'camera': fingerprint(np.zeros(1, np.uint8))},
                       instruction=digest(b'mug')) for i in range(17)]
        frames[0]['reset'] = 'initial'
        expected = dict(frames=frames, actions=[[float(i)]*12 for i in range(16)], reset_rgb={})
        renderer = dict(egl_vendor='NVIDIA', gl_renderer='NVIDIA L40S')
        env = SimulatorDouble(camera_drift=0)
        rows = []
        with patch('tools.dev1150_worker.reset_diagnostic', return_value={'isolation': {'renderer': renderer}}), \
                patch('tools.dev1150_worker.trajectory_delta', return_value={}), \
                patch.object(env, 'step', wraps=env.step) as step:
            compare(env, expected, None, lambda *a: 'initial', rows.append, views=[None]*17)
            self.assertEqual([call.args[0] for call in step.call_args_list], expected['actions'])
        self.assertEqual(rows[0]['source_mismatches'], ['camera'])
        self.assertEqual(rows[-1]['step'], 16)
        self.assertTrue(env.closed)


class TraceSummaryTests(unittest.TestCase):
    def test_camera_reuse_includes_matched_reference_and_ignores_same_view(self):
        from tools.summarize_dev1150 import cross_camera_reuse
        a = ['uint8', [256, 256, 3], 'a']
        b = ['uint8', [256, 256, 3], 'b']
        ref = [{'arrays': {'video.left': a, 'video.right': b}}]*2
        self.assertFalse(cross_camera_reuse(ref))
        runs = [{'actual': {}}, {'actual': {'video.right': a}}]
        matches = cross_camera_reuse(ref, runs)
        self.assertEqual(matches[0]['occurrences'], [[0, 'video.left'], [1, 'video.left'], [1, 'video.right']])

    def test_invalid_marker_cannot_count_as_acquired_image(self):
        from tools.summarize_dev1150 import readback_summary
        item = dict(exists=True, bound=1, fbo=1, status='0x8cd5', errors=[0, 0, 0],
                    untouched=False, valid=True, sha256='image', matches=['video.left'])
        failed = dict(item, errors=[1286, 0, 1286], untouched=True, valid=False, sha256=None, matches=[])
        frames = [dict(step=i, diagnostic=dict(cameras={'video.left': {}}),
                       readback=dict(retain=False, reads=[r], events=[]))
                  for i, r in enumerate([item, failed])]
        summary = readback_summary(frames)
        self.assertEqual(summary['all_wrapper_hashes_matched'], [0])
        self.assertEqual(summary['invalid_or_missing_steps'], [1])
        self.assertEqual(summary['untouched'], 1)
        self.assertEqual(summary['complete_fbo_changed_buffer_no_read_error'], 1)
        item.update(errors=[1281, 0, 0], valid=False, sha256=None, matches=[])
        summary = readback_summary(frames)
        self.assertEqual(summary['complete_fbo_changed_buffer_no_read_error'], 1)
        self.assertEqual(summary['invalid_reads'], 2)
        self.assertEqual(summary['pre_read_errors'], {'0x501': 1, '0x506': 1})
        failed['sha256'] = 'marker'
        with self.assertRaises(ValueError):
            readback_summary(frames)


class RenderAuditTests(unittest.TestCase):
    def test_scene_limits_are_temporary_and_directional_lights_ignored(self):
        from tools.render_error_audit import draw
        geom = SimpleNamespace(shininess=1.5, matid=7, objid=8, objtype=5)
        light = SimpleNamespace(directional=False, exponent=129., cutoff=120., attenuation=[1., -1., 0.])
        scene = SimpleNamespace(ngeom=1, geoms=[geom], nlight=2,
                                lights=[light, SimpleNamespace(directional=True)])

        def values():
            return geom.shininess, light.exponent, light.cutoff, light.attenuation[1]

        original = values()
        self.assertEqual(len(draw(scene, lambda: self.assertEqual(values(), original), False)), 4)

        def failed_render():
            self.assertEqual(values(), (1., 128., 90., 0.))
            raise RuntimeError('failed draw')

        with self.assertRaisesRegex(RuntimeError, 'failed draw'):
            draw(scene, failed_render, True)
        self.assertEqual(values(), original)
        light.cutoff = 180.
        self.assertNotIn('cutoff', [item['field'] for item in draw(scene, lambda: None, False)])

    def test_successful_read_does_not_erase_draw_error(self):
        from tools.summarize_dev1150 import render_summary
        sample = dict(before_update=[], after_update=[], before_render=[], debug_setup=[],
                      after_render=['0x501'], driver_errors={'invalid material': 1},
                      debug_query=[], before_read=[], out_of_range=1, rgb='image',
                      matches={'video.left': 'rgb'}, clean=False)
        audit = dict(retain=True, reads=[dict(valid=True, sha256='image')],
                     render_trace=dict(clamp=False, samples=[sample]))
        frame = dict(step=0, readback=audit, diagnostic=dict(cameras={'video.left': {}}))
        summary = render_summary([frame])
        self.assertEqual(summary['clean'], 0)
        self.assertEqual(summary['wrapper_match_steps'], [0])
        self.assertEqual(summary['stage_errors'], {'after_render 0x501': 1})
        sample['clean'] = True
        with self.assertRaises(ValueError):
            render_summary([frame])

    def test_previous_shininess_is_temporary_and_does_not_modify_lights(self):
        from tools.render_error_audit import draw
        geom = SimpleNamespace(shininess=-1., matid=7, objid=8, objtype=5)
        light = SimpleNamespace(directional=False, exponent=1., cutoff=120., attenuation=[1., 0., 0.])
        scene = SimpleNamespace(ngeom=1, geoms=[geom], nlight=1, lights=[light])
        snapshots = []
        findings = draw(scene, lambda: snapshots.append((geom.shininess, light.cutoff)), False, {0: .75})
        self.assertEqual(snapshots, [(.75, 120.)])
        self.assertEqual(geom.shininess, -1.)
        self.assertEqual(findings[0]['previous'], .75)

    def test_identical_treatment_can_still_differ_from_archive(self):
        from tools.summarize_dev1150 import compare_shininess
        def run(preserve):
            trace = dict(samples=[dict(rgb='raw', flipped='live')], preserve=preserve, clamp=False)
            return [dict(readback=dict(render_trace=trace), actual={'video.left': ['uint8', [3], 'live']})]
        reference = [dict(arrays={'video.left': ['uint8', [3], 'archived']})]
        result = compare_shininess([run(False), run(True)], reference)
        self.assertEqual(result['archive_matches'], [0, 0])
        self.assertEqual(result['changed_images'], [])
        self.assertEqual(result['changed_draws'], [])


class PixelSourceTests(unittest.TestCase):
    def test_pixel_attribution_separates_discarded_channel_and_preserves_inputs(self):
        from tools.dev1150_worker import pixel_sources
        reference = np.full((3, 4, 3), 49, dtype=np.uint8)
        live = reference.copy()
        live[0, 0, 2] = 50
        live[1, 2, 1] = 48

        def crop(image, ratio):
            self.assertEqual(ratio, .95)
            return np.repeat(image[:, 1:], 2, axis=1)

        original = live.copy()
        result = pixel_sources(reference, live, crop)
        self.assertEqual(result['raw'], [[0, 0, 2, 49, 50], [2, 1, 1, 49, 48]])
        self.assertEqual(result['effects'][0], dict(alone=[], reverted=[]))
        self.assertEqual(result['cropped'], [[2, 1, 1, 49, 48], [3, 1, 1, 49, 48]])
        self.assertEqual(result['effects'][1], dict(alone=result['cropped'], reverted=result['cropped']))
        np.testing.assert_array_equal(live, original)
        self.assertTrue((reference == 49).all())

    def test_dense_difference_marks_trace_as_truncated(self):
        from tools.dev1150_worker import pixel_sources
        reference = np.zeros((4, 4, 3), dtype=np.uint8)
        result = pixel_sources(reference, reference + 1, lambda x, ratio: x)
        self.assertTrue(result['truncated'])
        self.assertEqual(len(result['raw']), 32)
        self.assertNotIn('effects', result)
