"""Opt-in EGL readback telemetry for one disposable replay worker."""
import ctypes as ct
import hashlib

import numpy as np


class ReadbackAudit:
    def __init__(self, retain):
        self.render_trace = None
        self.repeat_read = False
        self.retain = retain
        self.old = None
        self.events = []
        self.reads = []
        self.step = 0
        self.gl = ct.CDLL('libGL.so.1')
        self.gl.glIsFramebuffer.restype = ct.c_ubyte
        self.current = ct.CDLL('libEGL.so.1').eglGetCurrentContext
        self.current.restype = ct.c_void_p
        self.pattern = np.arange(256 * 256 * 3, dtype=np.uint8).reshape(256, 256, 3)

    def install(self):
        import gymnasium as gym
        make = gym.make

        def construct(*args, **kwargs):
            env = make(*args, **kwargs)
            gym.make = make
            self.attach(env.unwrapped.env.sim)
            return env

        gym.make = construct

    def attach(self, sim):
        import mujoco
        from robosuite.utils.binding_utils import MjRenderContext
        original = sim._render_context_offscreen
        old_id = id(original)
        if self.retain:
            self.old = sim
        destroy = MjRenderContext.__del__
        read = mujoco.mjr_readPixels
        self.events.append(dict(event='constructor', fbo=original.con.offFBO))

        def finalize(ctx):
            if id(ctx) == old_id:
                self.events.append(dict(event='old_cleanup', step=self.step, reads=len(self.reads),
                                        owner_current=self.current() == ctx.gl_ctx._context.address,
                                        current_present=bool(self.current())))
            destroy(ctx)

        def marked_read(**kw):
            gl = self.gl
            rgb = kw['rgb']
            fbo = kw['con'].offFBO
            before = gl.glGetError()
            bound = ct.c_int()
            gl.glGetIntegerv(0x8CAA, ct.byref(bound))  # GL_READ_FRAMEBUFFER_BINDING
            exists = bool(gl.glIsFramebuffer(fbo))
            status = gl.glCheckFramebufferStatus(0x8CA8)  # GL_READ_FRAMEBUFFER
            probe_error = gl.glGetError()
            rgb[:] = self.pattern
            result = read(**kw)
            after = gl.glGetError()
            untouched = bool(np.array_equal(rgb, self.pattern))
            valid = (exists and status == 0x8CD5 and bound.value == fbo
                     and not (before or probe_error or after or untouched))
            self.reads.append(dict(fbo=fbo, bound=bound.value, exists=exists, status=hex(status),
                                   errors=[before, probe_error, after], untouched=untouched,
                                   valid=valid, sha256=hashlib.sha256(rgb.tobytes()).hexdigest() if valid else None))
            if self.repeat_read:
                duplicate = np.bitwise_not(rgb)
                read(**dict(kw, rgb=duplicate))
                self.reads[-1]['repeat_error'] = gl.glGetError()
                self.reads[-1]['repeat_exact'] = bool(np.array_equal(rgb, duplicate))
            return result

        MjRenderContext.__del__ = finalize
        mujoco.mjr_readPixels = marked_read
        self.restore = (MjRenderContext, destroy, mujoco, read)
        if self.render_trace:
            self.render_trace.install()

    def frame(self, observation):
        images = {k: hashlib.sha256(v.tobytes()).hexdigest()
                  for k, v in observation.items() if k.startswith('video.')}
        for item in self.reads:
            item['matches'] = [k for k, v in images.items() if v == item['sha256']]
        result = dict(retain=self.retain, reads=self.reads, events=self.events)
        if self.render_trace:
            result["render_trace"] = self.render_trace.frame(observation, result)
        self.step += 1
        self.reads = []
        self.events = []
        return result

    def finish(self):
        if self.render_trace:
            self.render_trace.finish()
        if self.old is not None:
            self.old._render_context_offscreen.gl_ctx.make_current()
            self.old.free()
            self.old = None
        cls, destroy, module, read = self.restore
        cls.__del__ = destroy
        module.mjr_readPixels = read
        return self.events
