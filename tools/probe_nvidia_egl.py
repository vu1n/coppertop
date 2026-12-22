"""Verify headless NVIDIA OpenGL and pixel readback without a simulator or GPU SDK."""
import ctypes as c
import json
import os
from pathlib import Path
import subprocess
import tempfile


def probe(result):
    ptr, integer, uint = c.c_void_p, c.c_int, c.c_uint
    def args(*values):
        return (integer * len(values))(*values)

    def require(ok, stage):
        if not ok:
            raise RuntimeError(stage)

    egl = c.CDLL('libEGL.so.1')
    egl.eglGetProcAddress.argtypes = [c.c_char_p]
    egl.eglGetProcAddress.restype = ptr

    def fn(name, ret, *types):
        address = egl.eglGetProcAddress(name.encode())
        require(address, name)
        return c.CFUNCTYPE(ret, *types)(address)

    devices = (ptr * 16)()
    count = integer()
    require(fn('eglQueryDevicesEXT', uint, integer, ptr, ptr)(16, devices, c.byref(count)), 'query_devices')
    result['devices'] = count.value
    require(count.value, 'no_devices')
    display = fn('eglGetPlatformDisplayEXT', ptr, uint, ptr, ptr)(0x313F, devices[0], None)
    require(display, 'device_display')
    require(fn('eglInitialize', uint, ptr, ptr, ptr)(display, None, None), 'initialize')
    try:
        query = fn('eglQueryString', c.c_char_p, ptr, integer)
        for key, token in [('egl_vendor', 0x3053), ('egl_version', 0x3054)]:
            result[key] = (query(display, token) or b'').decode()[:160]
        require('NVIDIA' in result['egl_vendor'], 'wrong_egl_vendor')
        require(fn('eglBindAPI', uint, uint)(0x30A2), 'bind_opengl')
        # RGB8, OpenGL, pbuffer. EGL_NONE terminates the list.
        attrs = args(0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3033, 1, 0x3040, 8, 0x3038)
        config = ptr()
        choose = fn('eglChooseConfig', uint, ptr, ptr, ptr, integer, ptr)
        require(choose(display, attrs, c.byref(config), 1, c.byref(count)) and count.value, 'config')
        surface = fn('eglCreatePbufferSurface', ptr, ptr, ptr, ptr)(
            display, config, args(0x3057, 4, 0x3056, 4, 0x3038))
        require(surface, 'pbuffer')
        context = fn('eglCreateContext', ptr, ptr, ptr, ptr, ptr)(display, config, None, None)
        require(context, 'context')
        current = fn('eglMakeCurrent', uint, ptr, ptr, ptr, ptr)
        require(current(display, surface, surface, context), 'make_current')
        strings = fn('glGetString', c.c_char_p, uint)
        for key, token in [('gl_vendor', 0x1F00), ('gl_renderer', 0x1F01), ('gl_version', 0x1F02)]:
            result[key] = (strings(token) or b'').decode()[:160]
        require('NVIDIA' in result['gl_vendor'] and 'NVIDIA' in result['gl_renderer'], 'wrong_renderer')
        fn('glClearColor', None, *([c.c_float] * 4))(1, 0, 1, 1)
        fn('glClear', None, uint)(0x4000)
        pixels = (c.c_ubyte * 64)()
        fn('glReadPixels', None, integer, integer, integer, integer, uint, uint, ptr)(
            0, 0, 4, 4, 0x1908, 0x1401, pixels)
        require(fn('glGetError', uint)() == 0, 'gl_error')
        require(all(bytes(pixels[i:i+3]) == b'\xff\x00\xff' for i in range(0, 64, 4)), 'pixels')
        result['pixels_verified'] = 16
        require(current(display, None, None, None), 'release')
    finally:
        fn('eglTerminate', uint, ptr)(display)


def main():
    result = {'verified': False}
    try:
        try:
            result['driver'] = subprocess.check_output(
                ['nvidia-smi', '--query-gpu=name,driver_version', '--format=csv,noheader'],
                timeout=5, text=True, stderr=subprocess.DEVNULL).strip()[:160]
        except (OSError, subprocess.SubprocessError):
            result['driver'] = None
        with tempfile.TemporaryDirectory() as tmp:
            library = 'libEGL_nvidia.so.0'
            config = Path(tmp) / 'nvidia.json'
            config.write_text(json.dumps({'file_format_version': '1.0.0', 'ICD': {'library_path': library}}))
            os.environ['__EGL_VENDOR_LIBRARY_FILENAMES'] = str(config)
            c.CDLL(library)
            probe(result)
            result['verified'] = True
    except (OSError, RuntimeError) as exc:
        result['error'] = str(exc)[:180]
    print('CT05EGL ' + json.dumps(result), flush=True)
    return 0 if result['verified'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
