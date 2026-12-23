"""Offline two-context MuJoCo readback experiment. Run each case in a fresh process."""
import argparse
from contextlib import contextmanager
import ctypes
import gc
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import weakref


PINS = {
    'utils/binding_utils.py': 'a3d2526fb2e60875e2c3a87b8828b8e3b512781708c80d0c96ee6024980896c8',
    'renderers/context/egl_context.py': '72ff1e153da85b85a35ebd0350c4693d3b89ffd5e1f13ff49813b7a3ad4c51c6',
}
SCENE = """<mujoco><worldbody>
<camera name="left" pos="-.3 0 2"/><camera name="right" pos=".3 0 2"/>
<camera name="wrist" pos="0 0 1"/>
<geom type="sphere" size=".3" rgba="1 0 0 1"/>
</worldbody></mujoco>"""


def trial(mode, at):
    import mujoco
    import numpy as np
    from OpenGL import GL
    from robosuite.utils.binding_utils import MjSim, MjRenderContextOffscreen

    if mujoco.mj_versionString() != '3.3.1':
        raise RuntimeError('MuJoCo 3.3.1 required')

    def create():
        sim = MjSim.from_xml_string(SCENE)
        MjRenderContextOffscreen(sim, 0)
        return sim

    def fbo(sim):
        return sim._render_context_offscreen.con.offFBO

    # Only the explicit gc.collect() below should determine the collection step.
    gc.disable()
    old = create()
    ref = weakref.ref(old)
    first_id = fbo(old)
    if mode == 'early':
        old.free()
    if mode != 'retain':
        del old
    active = create()
    renderer = GL.glGetString(GL.GL_RENDERER).decode()
    gl = ctypes.CDLL('libGL.so.1')
    gl.glIsFramebuffer.restype = ctypes.c_ubyte
    read = mujoco.mjr_readPixels
    pattern = np.arange(256 * 256 * 3, dtype=np.uint8).reshape(256, 256, 3)

    def marked_read(**kwargs):
        # Never examine uninitialized memory. A successful read overwrites this marker.
        kwargs['rgb'][:] = pattern
        return read(**kwargs)

    mujoco.mjr_readPixels = marked_read
    baseline = {}
    failed = []
    errors = set()
    untouched = 0
    try:
        for step in range(17):
            if step == at:
                before = bool(gl.glIsFramebuffer(fbo(active)))
                alive = ref() is not None
                if mode == 'owner':
                    # Drop the temporary reference before collection. Only the EGL
                    # context binding should differ from the late-finalization case.
                    ref()._render_context_offscreen.gl_ctx.make_current()
                gc.collect()
                collected = alive and ref() is None
                active._render_context_offscreen.gl_ctx.make_current()
                after = bool(gl.glIsFramebuffer(fbo(active)))
            for camera in ('left', 'right', 'wrist'):
                rgb = active.render(width=256, height=256, camera_name=camera)
                err = gl.glGetError()
                if err:
                    errors.add(hex(err))
                unchanged = np.array_equal(rgb, pattern)
                untouched += int(unchanged)
                digest = hashlib.sha256(rgb.tobytes()).hexdigest()
                if step == 0:
                    baseline[camera] = digest
                if err or unchanged or digest != baseline[camera]:
                    failed.append(step)
        if len(set(baseline.values())) != 3:
            raise ValueError('Expected three distinct initial views')
        return dict(mode=mode, collect_at=at, renderer=renderer, mujoco=mujoco.mj_versionString(),
                    old_fbo=first_id, new_fbo=fbo(active), old_collected_at_trigger=collected,
                    framebuffer_before=before, framebuffer_after=after, reads=51,
                    first_failure=min(failed, default=None), failures=len(failed),
                    untouched=untouched, errors=sorted(errors), initial_views=baseline)
    finally:
        mujoco.mjr_readPixels = read
        active._render_context_offscreen.gl_ctx.make_current()
        active.free()
        if mode == 'retain':
            old._render_context_offscreen.gl_ctx.make_current()
            old.free()


@contextmanager
def pinned_egl(package):
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / 'robosuite'
        for name, sha in PINS.items():
            data = (package / name).read_bytes()
            if hashlib.sha256(data).hexdigest() != sha:
                raise ValueError(f'Unexpected pinned source {name}')
            dest = target / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        # Isolate the two verified modules from robosuite package initialization.
        (target / '__init__.py').touch()
        (target / 'macros.py').write_text('MUJOCO_GPU_RENDERING = True\n')
        env = dict(os.environ, PYTHONPATH=tmp, MUJOCO_GL='egl', PYOPENGL_PLATFORM='egl',
                   LIBGL_ALWAYS_SOFTWARE='1', MESA_SHADER_CACHE_DISABLE='true')
        yield tmp, env


def experiment(package):
    with pinned_egl(package) as (tmp, env):
        cases = []
        for at in (5, 11):
            for mode in ('late', 'owner', 'early', 'retain'):
                cmd = [sys.executable, str(Path(__file__).resolve()), str(package), '--case', mode, str(at)]
                cases.append(json.loads(subprocess.check_output(cmd, cwd=tmp, env=env, timeout=60)))
        return dict(scope='local synthetic scene, explicit collection', source_sha256=PINS, cases=cases)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('package', type=Path, help='Path to the pinned robosuite package directory')
    parser.add_argument('--case', nargs=2, help=argparse.SUPPRESS)
    opts = parser.parse_args()
    result = trial(opts.case[0], int(opts.case[1])) if opts.case else experiment(opts.package)
    print(json.dumps(result, indent=2))
