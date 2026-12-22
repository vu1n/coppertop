"""One fresh, policy-free RoboCasa replay. Only the local controller allocates compute."""
import hashlib
import json
from pathlib import Path
import sys
import traceback

import numpy as np


def fingerprint(value):
    a = np.ascontiguousarray(value)
    return [str(a.dtype), list(a.shape), hashlib.sha256(a.tobytes()).hexdigest()]


def pixel_delta(reference, actual):
    if (reference.shape != actual.shape or reference.ndim != 3 or reference.shape[-1] != 3
            or reference.dtype != np.uint8 or actual.dtype != np.uint8):
        raise ValueError('Expected matching uint8 RGB arrays')
    delta = actual.astype(np.int16) - reference.astype(np.int16)
    magnitude = np.abs(delta)
    return dict(changed_pixels=int(np.count_nonzero(magnitude.any(axis=2))),
                changed_channels=int(np.count_nonzero(delta)),
                max_abs=int(magnitude.max()), above_one=int(np.count_nonzero(magnitude > 1)),
                increased=int(np.count_nonzero(delta > 0)),
                sum_abs=int(magnitude.sum()))


def angular_delta(reference, actual):
    """Shortest rotation in radians, stable near zero and invariant to quaternion sign."""
    def unit(q):
        q = np.asarray(q, dtype=np.float64)
        n = np.linalg.norm(q)
        if q.shape != (4,) or not np.isfinite(n) or n == 0:
            raise ValueError('Invalid quaternion')
        return q / n

    a, b = unit(reference), unit(actual)
    if np.dot(a, b) < 0:
        b = -b
    return float(4 * np.arctan2(np.linalg.norm(a - b), np.linalg.norm(a + b)))


def renderer_info():
    """Query the current rendering context without creating a replacement."""
    import ctypes as ct
    import os
    import subprocess
    import mujoco
    info = {'mujoco': mujoco.mj_versionString()}
    try:
        info['gpu_driver'] = subprocess.check_output(
            ['nvidia-smi', '--query-gpu=name,driver_version', '--format=csv,noheader'],
            text=True, timeout=5, stderr=subprocess.DEVNULL).strip()[:160]
    except (OSError, subprocess.SubprocessError):
        try:
            info['gpu_driver'] = Path('/proc/driver/nvidia/version').read_text().splitlines()[0][:160]
        except (OSError, IndexError):
            info['gpu_driver'] = None
    try:
        info['context_api'] = os.environ.get('MUJOCO_GL')
        if info['context_api'] == 'osmesa':
            gl = ct.CDLL('libOSMesa.so.8')
            gl.OSMesaGetCurrentContext.restype = ct.c_void_p
            if not gl.OSMesaGetCurrentContext():
                raise RuntimeError('No current OSMesa context')
        else:
            egl = ct.CDLL('libEGL.so.1')
            egl.eglGetCurrentDisplay.restype = ct.c_void_p
            display = egl.eglGetCurrentDisplay()
            if not display:
                raise RuntimeError('No current EGL display')
            egl.eglQueryString.argtypes = [ct.c_void_p, ct.c_int]
            egl.eglQueryString.restype = ct.c_char_p
            for name, key in [('egl_vendor', 0x3053), ('egl_version', 0x3054)]:
                info[name] = (egl.eglQueryString(display, key) or b'').decode(errors='replace')[:160]
            gl = ct.CDLL('libGL.so.1')
        gl.glGetString.argtypes = [ct.c_uint]
        gl.glGetString.restype = ct.c_char_p
        for name, key in [('gl_vendor', 0x1F00), ('gl_renderer', 0x1F01), ('gl_version', 0x1F02)]:
            info[name] = (gl.glGetString(key) or b'').decode(errors='replace')[:160]
    except (AttributeError, OSError, RuntimeError) as exc:
        info['context_error'] = type(exc).__name__
        try:
            from OpenGL import GL
            for name in ('GL_VENDOR', 'GL_RENDERER', 'GL_VERSION'):
                info[name.lower()] = (GL.glGetString(getattr(GL, name)) or b'').decode(errors='replace')[:160]
        except Exception as fallback:
            info['gl_error'] = type(fallback).__name__
    return info


def isolate_reset(env, mixed, state, expected, initial_hash):
    import base64
    if set(state) != {k for k in expected if k.startswith('state.')}:
        raise ValueError('Reset state set')
    archive = dict(mixed)
    angles = {}
    for key, encoded in state.items():
        dtype, shape, _ = expected[key]
        ref = np.frombuffer(base64.b64decode(encoded, validate=True), dtype=dtype).reshape(shape)
        if fingerprint(ref) != expected[key]:
            raise ValueError('Reset state fingerprint')
        archive[key] = ref
        if 'rotation' in key:
            radians = angular_delta(ref, env.observation[key])
            angles[key] = dict(radians=radians, degrees=float(np.degrees(radians)),
                               max_abs_component=float(np.max(np.abs(ref.astype(float) - env.observation[key]))))
    sim = env.physics.sim
    model = {k: fingerprint(getattr(sim.model, k))
             for k in ('geom_rgba', 'cam_pos', 'cam_quat', 'light_pos', 'light_dir')}
    return dict(angles=angles, reset_with_archive_arrays=initial_hash(archive, env.entry, env.physics),
                converted_state_exact=fingerprint(env.entry.observation_to_state(archive)) ==
                                      fingerprint(env.entry.observation_to_state(env.observation)),
                flattened_physics=fingerprint(sim.get_state().flatten()), model_arrays=model,
                renderer=renderer_info())


def reset_diagnostic(env, references, expected, initial_hash, state=None):
    import base64
    import PIL
    import zlib
    cameras = {}
    mixed = dict(env.observation)
    if set(references) != {k for k in expected if k.startswith('video.')}:
        raise ValueError('Reset camera set')
    for key, encoded in references.items():
        raw = zlib.decompress(base64.b64decode(encoded, validate=True))
        reference = np.frombuffer(raw, dtype=np.uint8).reshape(256, 256, 3)
        if fingerprint(reference) != expected[key]:
            raise ValueError('Reset camera fingerprint')
        mixed[key] = reference
        actual = env.observation[key]
        summary = dict(raw=pixel_delta(reference, actual))
        cropped = [np.asarray(env.entry.center_crop(image, 0.95)) for image in (reference, actual)]
        summary['cropped'] = pixel_delta(*cropped)
        cameras[key] = summary
    physics = env.physics
    boxes = [v for v in physics.fixtures.values() if type(v).__name__ == 'Box']
    generators = [vars(v).get('rng') for v in boxes]
    # Recompute only for attribution. Never feed substituted images to the replay.
    result = dict(reset_with_archive_rgb=initial_hash(mixed, env.entry, physics),
                cameras=cameras, pillow=PIL.__version__, layout=int(physics.layout_id),
                style=int(physics.style_id), boxes=len(boxes),
                independent_box_rngs=len({id(g) for g in generators
                                           if isinstance(g, np.random.Generator) and g is not physics.rng}))
    if state is not None:
        result['isolation'] = isolate_reset(env, mixed, state, expected, initial_hash)
    return result


def renderer_pair(env, record, previous):
    """Compare verified reset views in worker-local scratch only."""
    cameras = record['reset_diagnostic']['cameras']
    if previous is None:
        with Path('software.npz').open('xb') as sink:
            np.savez(sink, **{k: env.observation[k] for k in cameras})
        return
    left = previous[0]
    a, b = [r['reset_diagnostic']['isolation'] for r in (left, record)]
    software, hardware = a['renderer'], b['renderer']
    checks = {
        'llvmpipe': 'llvmpipe' in software.get('gl_renderer', '').lower(),
        'nvidia': all('NVIDIA' in hardware.get(k, '') for k in ('gl_vendor', 'egl_vendor', 'gl_renderer'))
                  and 'L40S' in hardware['gl_renderer'],
        'physics': left['components']['physics'] == record['components']['physics'],
        'model': left['components']['model'] == record['components']['model'],
        'controller': left['components']['controller'] == record['components']['controller'],
        'rng': left['components']['rng'] == record['components']['rng'],
        'flattened_physics': a['flattened_physics'] == b['flattened_physics'],
        'model_arrays': a['model_arrays'] == b['model_arrays'],
        'state': native_reset(left) == native_reset(record),
    }
    deltas = {}
    with np.load('software.npz', allow_pickle=False) as images:
        for key in cameras:
            src, dst = images[key], env.observation[key]
            cropped = [np.asarray(env.entry.center_crop(image, 0.95)) for image in (src, dst)]
            deltas[key] = dict(raw=pixel_delta(src, dst), cropped=pixel_delta(*cropped))
    record['renderer_pair'] = dict(checks=checks, verified=all(checks.values()), cameras=deltas)


def native_reset(record):
    return {k: v for k, v in record['actual'].items() if k.startswith('state.')}


def task_diagnostic(env, step, repeat):
    from coppertop.chords import canonical
    from coppertop.task_trace import differences
    index = env.task_index
    path = Path(f'task-{step}.json')
    if repeat:
        return differences(json.loads(path.read_bytes()), index)
    # Only the two processes share this file in the worker's temporary directory.
    data = canonical(index)
    if len(data) > 16 * 1024**2:
        raise ValueError('Task index exceeds diagnostic size limit')
    with path.open('xb') as sink:
        sink.write(data)


def load_views(path, expected):
    """Verify every decoded reference against the immutable native arrays before reset."""
    import lzma
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected['views_sha256']:
        raise ValueError('View packet checksum')
    delta = np.frombuffer(lzma.decompress(data), dtype=np.uint8).reshape(17, 3, 256, 256, 3)
    views = np.cumsum(delta, axis=0, dtype=np.uint8)
    for row, images in zip(expected['frames'], views, strict=True):
        keys = sorted(k for k in row['arrays'] if k.startswith('video.'))
        for key, image in zip(keys, images, strict=True):
            if fingerprint(image) != row['arrays'][key]:
                raise ValueError('Archived RGB mismatch')
    return views


def channel_changes(before, after, limit=32):
    """Zero-based x, y, RGB channel index, reference byte, observed byte."""
    return [[int(x), int(y), int(c), int(before[y, x, c]), int(after[y, x, c])]
            for y, x, c in np.argwhere(before != after)[:limit]]


def pixel_sources(reference, live, crop):
    """Attribute changes on detached images only, using the official transform."""
    raw = channel_changes(reference, live)
    before, after = (np.asarray(crop(img, 0.95)) for img in (reference, live))
    result = dict(raw=raw, cropped=channel_changes(before, after),
                  truncated=bool(np.count_nonzero(reference != live) > 32
                                 or np.count_nonzero(before != after) > 32))
    if len(raw) <= 16 and not result['truncated']:
        effects = []
        for x, y, c, original, observed in raw:
            isolated = reference.copy()
            isolated[y, x, c] = observed
            restored = live.copy()
            restored[y, x, c] = original
            effects.append(dict(alone=channel_changes(before, np.asarray(crop(isolated, 0.95))),
                                reverted=channel_changes(np.asarray(crop(restored, 0.95)), after)))
        result['effects'] = effects
    return result


def trajectory_delta(env, row, references):
    import base64
    state = {}
    deltas = {}
    for key, encoded in row['state_bytes'].items():
        dtype, shape, _ = row['arrays'][key]
        ref = np.frombuffer(base64.b64decode(encoded, validate=True), dtype=dtype).reshape(shape)
        if fingerprint(ref) != row['arrays'][key]:
            raise ValueError('Archived state mismatch')
        state[key] = ref
        actual = env.observation[key]
        if fingerprint(actual) != row['arrays'][key]:
            diff = dict(max_abs=float(np.max(np.abs(actual.astype(float) - ref))))
            if 'rotation' in key:
                diff['degrees'] = float(np.degrees(angular_delta(ref, actual)))
            deltas[key] = diff
    keys = sorted(k for k in row['arrays'] if k.startswith('video.'))
    cameras = {}
    for key, image in zip(keys, references, strict=True):
        actual = env.observation[key]
        before, after = (np.asarray(env.entry.center_crop(x, 0.95)) for x in (image, actual))
        cameras[key] = dict(raw=pixel_delta(image, actual), cropped=pixel_delta(before, after))
        if getattr(env, 'trace_pixels', False) and cameras[key]['raw']['changed_channels']:
            cameras[key]['pixels'] = pixel_sources(image, actual, env.entry.center_crop)
    convert = env.entry.observation_to_state
    return dict(cameras=cameras, state_deltas=deltas,
                converted_state_exact=fingerprint(convert(state)) == fingerprint(convert(env.observation)))


def compare(env, expected, previous, initial_hash, emit, *, views=None):
    try:
        for i, row in enumerate(expected['frames']):
            frame = env.reset(1150) if i == 0 else env.step(expected['actions'][i-1])
            actual = {name: fingerprint(env.observation[name]) for name in row['arrays']}
            compared = {'step': frame.step, 'time_ns': frame.time_ns,
                        'flags': [frame.success, frame.terminated, frame.truncated],
                        'instruction': hashlib.sha256(env.observation['annotation.human.task_description'].encode()).hexdigest()}
            if i == 0:
                compared['reset'] = initial_hash(env.observation, env.entry, env.physics)
            bad = [k for k, v in compared.items() if v != row[k]]
            bad += [k for k, v in actual.items() if v != row['arrays'][k]]
            components = dict(frame.components)
            changed = []
            if previous is not None:
                prior = previous[i]
                changed = [k for k, v in components.items() if prior['components'][k] != v]
            record = dict(step=i, components=components, source_mismatches=bad,
                          repeat_mismatches=changed, actual={k: actual[k] for k in bad if k in actual})
            if getattr(env, 'trace_task', False):
                detail = task_diagnostic(env, i, previous is not None)
                if detail is not None:
                    record['task_diagnostic'] = detail
            if i == 0:
                record['reset'] = compared['reset']
            if i == 0 and 'reset_rgb' in expected:
                record['reset_diagnostic'] = reset_diagnostic(
                    env, expected['reset_rgb'], row['arrays'], initial_hash, expected.get('reset_state'))
            if i == 0 and expected.get('renderer_pair'):
                renderer_pair(env, record, previous)
            if views is not None:
                record['diagnostic'] = trajectory_delta(env, row, views[i])
                record['time_ns'] = frame.time_ns
                record['flags'] = compared['flags']
                if i:
                    record['control_sha256'] = fingerprint(np.asarray(expected['actions'][i-1], dtype='<f4'))[2]
            emit(record)
            if views is not None:
                # This open-loop diagnostic never changes the strict mismatch lists.
                if i == 0:
                    renderer = record['reset_diagnostic']['isolation']['renderer']
                    if 'NVIDIA' not in renderer.get('egl_vendor', '') or 'L40S' not in renderer.get('gl_renderer', ''):
                        raise ValueError('NVIDIA L40S context required')
                if any(compared['flags']) or (previous is not None and i == len(previous)-1):
                    break
                continue
            if expected.get('renderer_pair'):
                break
            if bad or changed or (previous is not None and i == len(previous)-1):
                break
    finally:
        env.close()


def main():
    from coppertop.mechanism_robocasa import RoboCasaReplay
    from coppertop.performance_runtime import observation_fingerprint
    expected = json.loads(Path('expected.json').read_text())
    if len(expected['frames']) != 17 or len(expected['actions']) != 16:
        raise ValueError('Window size')
    previous = None
    if sys.argv[1] == '2' and (not expected.get('renderer_pair') or Path('1.jsonl').exists()):
        previous = [json.loads(line) for line in Path('1.jsonl').read_text().splitlines()]
    views = None
    if 'views_sha256' in expected:
        controls = np.asarray(expected['actions'], dtype='<f4')
        if (expected.get('renderer_pair') or controls.shape != (16, 12)
                or fingerprint(controls)[2] != '2a2897759c9a0dd1dfe6a4e036bd6878f8294ea31b3846eda902c6dbe8d7f4a2'):
            raise ValueError('Expected frozen execute16 controls')
        views = load_views(Path('/tmp/views.xz'), expected)
    env = RoboCasaReplay(trace_task=True)
    env.trace_pixels = expected.get('render_trace') == 'pixels'
    audit = None
    if expected.get('context_audit') or expected.get('render_trace'):
        from readback_audit import ReadbackAudit
        audit = ReadbackAudit(retain=bool(expected.get('render_trace')) or sys.argv[1] == '2')
        if expected.get('render_trace'):
            from render_error_audit import RenderErrorAudit
            preserve = env.trace_pixels or expected['render_trace'] == 'previous'
            audit.repeat_read = env.trace_pixels
            treatment = env.trace_pixels or sys.argv[1] == '2'
            audit.render_trace = RenderErrorAudit(audit.gl, clamp=treatment and not preserve,
                                                   preserve=treatment and preserve)
        audit.install()
    with open(sys.argv[1]+'.jsonl', 'x') as out:
        def emit(row):
            if env.trace_pixels and row['step'] == 0:
                import PIL
                cpu = next((line.split(':', 1)[-1].strip() for line in Path('/proc/cpuinfo').read_text().splitlines()
                            if line.startswith('model name')), 'unknown')
                row['runtime'] = dict(cpu=cpu, pillow=PIL.__version__, numpy=np.__version__)
            if audit:
                row['readback'] = audit.frame(env.observation)
            print(json.dumps(row), file=out, flush=True)
        compare(env, expected, previous, observation_fingerprint, emit, views=views)
    if audit:
        print('LIFETIME', json.dumps(audit.finish()), flush=True)
    print('COVERAGE', json.dumps({k:len(v) for k,v in env.coverage['omissions'].items()}), flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        trace = [(Path(f.filename).name, f.name, f.lineno) for f in traceback.extract_tb(exc.__traceback__)[-7:]]
        print('DIAG_ERROR', json.dumps([type(exc).__name__,trace]), flush=True)
        sys.exit(1)
