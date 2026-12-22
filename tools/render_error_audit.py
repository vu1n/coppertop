"""Stage-by-stage GL diagnostics in a disposable EGL replay process."""
import ctypes as ct
from collections import Counter
import hashlib

import numpy as np


def scene_limits(scene):
    """Return the scene fields that would send out-of-range values to GL."""
    for i in range(scene.ngeom):
        geom = scene.geoms[i]
        if not 0 <= geom.shininess <= 1:
            yield geom, 'shininess', min(1., max(0., geom.shininess)), dict(
                geom=i, matid=geom.matid, objid=geom.objid, objtype=geom.objtype)
    for i in range(scene.nlight):
        light = scene.lights[i]
        if light.directional:
            continue
        if not 0 <= light.exponent <= 128:
            yield light, 'exponent', min(128., max(0., light.exponent)), dict(light=i)
        if light.cutoff != 180 and not 0 <= light.cutoff <= 90:
            yield light, 'cutoff', min(90., max(0., light.cutoff)), dict(light=i)
        for j, value in enumerate(light.attenuation):
            if value < 0:
                yield light.attenuation, j, 0., dict(light=i)


def previous_values(scene, gl):
    """Follow MuJoCo 3.3.1 render_gl3.c's regular opaque pass ordering."""
    import mujoco as mj
    initial = ct.c_float()
    gl.glGetMaterialfv(0x0404, 0x1601, ct.byref(initial))  # GL_FRONT, GL_SHININESS
    head = np.empty(3)
    mj.mjv_cameraInModel(head, np.empty(3), np.empty(3), scene)
    head = head.astype(np.float32)
    reflective, opaque = [], []
    for i in range(scene.ngeom):
        g = scene.geoms[i]
        plane = g.type == mj.mjtGeom.mjGEOM_PLANE
        if g.rgba[3] < 0.995 or (plane and np.dot(head - g.pos, g.mat[2::3]) < 0):
            continue
        if (plane or g.type == mj.mjtGeom.mjGEOM_BOX) and g.reflectance > 0:
            reflective.append(i)
        else:
            opaque.append(i)
    previous = initial.value / 128.
    replacements = {}
    for i in reflective + opaque:
        value = scene.geoms[i].shininess
        if 0 <= value <= 1:
            previous = value
        else:
            replacements[i] = previous
    return replacements


def draw(scene, render, clamp, previous=None):
    changes = []
    findings = []
    try:
        for obj, field, bounded, ids in scene_limits(scene):
            indexed = isinstance(field, int)
            value = float(obj[field] if indexed else getattr(obj, field))
            name = f'attenuation[{field}]' if indexed else field
            findings.append(dict(ids, field=name, value=value, bounded=bounded))
            preserve = previous is not None and field == 'shininess' and ids['geom'] in previous
            if preserve:
                bounded = previous[ids['geom']]
                findings[-1]['previous'] = bounded
            if clamp or preserve:
                changes.append((obj, field, value))
                if indexed:
                    obj[field] = bounded
                else:
                    setattr(obj, field, bounded)
        render()
    finally:
        for obj, field, value in changes:
            if isinstance(field, int):
                obj[field] = value
            else:
                setattr(obj, field, value)
    return findings


class RenderErrorAudit:
    """Trace the pinned renderer without changing simulator or model arrays."""
    def __init__(self, gl, clamp, preserve=False):
        if clamp and preserve:
            raise ValueError("Choose one treatment")
        self.preserve = preserve
        self.gl = gl
        self.clamp = clamp
        self.pending = None
        self.samples = []
        self.examples = {}

    def errors(self):
        result = []
        for _ in range(16):
            error = self.gl.glGetError()
            if not error:
                return result
            result.append(hex(error))
        raise RuntimeError('GL error queue did not clear')

    def messages(self):
        # Only store driver errors. Avoid retaining performance notifications.
        buf = ct.create_string_buffer(4096)
        kind = ct.c_uint()
        errors = Counter()
        for _ in range(128):
            if not self.gl.glGetDebugMessageLog(1, len(buf), None, ct.byref(kind),
                                                None, None, None, buf):
                break
            if kind.value == 0x824C:  # GL_DEBUG_TYPE_ERROR
                errors[buf.value.decode(errors='replace')[:250]] += 1
        return dict(errors.most_common(6))

    def install(self):
        import mujoco
        update = mujoco.mjv_updateScene
        render = mujoco.mjr_render
        read = mujoco.mjr_readPixels

        def scene_update(*args, **kwargs):
            self.pending = dict(before_update=self.errors())
            result = update(*args, **kwargs)
            self.pending['after_update'] = self.errors()
            return result

        def traced_render(**kwargs):
            row = self.pending
            row['before_render'] = self.errors()
            self.gl.glEnable(0x92E0)  # GL_DEBUG_OUTPUT
            self.gl.glEnable(0x8242)  # GL_DEBUG_OUTPUT_SYNCHRONOUS
            self.messages()
            row['debug_setup'] = self.errors()
            scene = kwargs['scn']
            previous = previous_values(scene, self.gl) if self.preserve else None
            if previous is not None:
                row['preserved'] = len(previous)
                row['previous_values'] = dict(Counter(str(v) for v in previous.values()))
                row['debug_material'] = self.errors()
            findings = draw(scene, lambda: render(**kwargs), self.clamp, previous)
            row['after_render'] = self.errors()
            row['driver_errors'] = self.messages()
            row['debug_query'] = self.errors()
            row['out_of_range'] = len(findings)
            for item in findings:
                self.examples.setdefault(item['field'], item)

        def traced_read(**kwargs):
            row = self.pending
            row['before_read'] = self.errors()
            rgb = kwargs['rgb']
            result = read(**kwargs)
            # The inner ReadbackAudit checks the FBO, marker and read errors.
            # Preserve diagnostic hashes separately from strict validation.
            row['rgb'] = hashlib.sha256(rgb.tobytes()).hexdigest()
            row['flipped'] = hashlib.sha256(np.ascontiguousarray(rgb[::-1]).tobytes()).hexdigest()
            self.samples.append(row)
            self.pending = None
            return result

        mujoco.mjv_updateScene = scene_update
        mujoco.mjr_render = traced_render
        mujoco.mjr_readPixels = traced_read
        self.restore = mujoco, update, render, read

    def frame(self, observation, readback):
        hashes = {k: hashlib.sha256(v.tobytes()).hexdigest()
                  for k, v in observation.items() if k.startswith('video.')}
        for sample, check in zip(self.samples, readback['reads'], strict=True):
            sample['matches'] = {key: orientation for key, sha in hashes.items()
                                 for orientation in ('rgb', 'flipped') if sha == sample[orientation]}
            sample['clean'] = check['valid'] and not any(
                v for k, v in sample.items() if k.startswith(('before_', 'after_', 'debug_', 'driver_')))
        result = dict(clamp=self.clamp, preserve=self.preserve, samples=self.samples, examples=self.examples.copy())
        self.samples = []
        return result

    def finish(self):
        module, update, render, read = self.restore
        module.mjv_updateScene = update
        module.mjr_render = render
        module.mjr_readPixels = read
