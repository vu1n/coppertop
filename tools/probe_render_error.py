"""Offline positive and negative controls for the optional render error audit."""
import argparse
import ctypes as ct
import json
from pathlib import Path
import subprocess
import sys

from probe_context_lifetime import PINS, SCENE, pinned_egl


def trial(case, clamp, preserve=False):
    import mujoco
    from readback_audit import ReadbackAudit
    from render_error_audit import RenderErrorAudit
    from robosuite.utils.binding_utils import MjSim, MjRenderContextOffscreen

    def create(xml):
        sim = MjSim.from_xml_string(xml)
        MjRenderContextOffscreen(sim, 0)
        return sim

    if mujoco.mj_versionString() != '3.3.1':
        raise RuntimeError('MuJoCo 3.3.1 required')
    audit = ReadbackAudit(True)
    audit.render_trace = RenderErrorAudit(audit.gl, clamp, preserve=preserve)
    audit.attach(create(SCENE))
    xml = SCENE
    if case == 'shininess':
        xml = xml.replace('<worldbody>', '<asset><material name="m" shininess="1.5"/></asset><worldbody>')
        xml = xml.replace('<geom ', '<geom material="m" ')
    if case == 'previous':
        xml = xml.replace('<worldbody>', '<asset><material name="bad" shininess="-1"/>'
                          '<material name="good" shininess="0.75"/></asset><worldbody>')
        xml = xml.replace('<geom ', '<geom type="sphere" size=".1" pos="-.5 0 0" '
                          'material="good"/><geom material="bad" ')
    if case == 'cutoff':
        xml = xml.replace('<worldbody>', '<worldbody><light pos="0 0 1" cutoff="120" castshadow="false"/>')
    sim = create(xml)
    audit.gl.glGetString.restype = ct.c_char_p
    renderer = audit.gl.glGetString(0x1F01).decode()
    try:
        frames = []
        for name in ('left', 'right', 'wrist'):
            rgb = sim.render(width=256, height=256, camera_name=name)
            row = audit.frame({'video.' + name: rgb})
            sample, = row['render_trace']['samples']
            check, = row['reads']
            if not check['valid'] or check['matches'] != ['video.' + name]:
                raise RuntimeError('Readback failed')
            if preserve and (sample['previous_values'] != {'0.75': 1}
                             or sim._render_context_offscreen.scn.geoms[1].shininess != -1):
                raise RuntimeError('Incorrect previous value or failed scene restoration')
            expected = [] if preserve or clamp or case == 'normal' else ['0x501']
            if sample['after_render'] != expected or sample['clean'] != (not expected):
                raise RuntimeError(f'Unexpected GL result {sample}')
            frames.append(sample)
        result = dict(case=case, clamp=clamp, renderer=renderer, samples=frames)
        if case == 'previous':
            result['preserve'] = preserve
        return result
    finally:
        sim.free()
        audit.finish()


def experiment(package, previous=False):
    with pinned_egl(package) as (tmp, env):
        cases = []
        for case in (('previous',) if previous else ('normal', 'shininess', 'cutoff')):
            for treatment in (('0', '1', '2') if previous else ('0', '1')):
                cmd = [sys.executable, str(Path(__file__).resolve()), str(package), '--case', case, treatment]
                cases.append(json.loads(subprocess.check_output(cmd, cwd=tmp, env=env, timeout=60)))
        if previous:
            hashes = [[f['rgb'] for f in r['samples']] for r in cases]
            if hashes[0] != hashes[2] or hashes[0] == hashes[1]:
                raise RuntimeError('Unexpected changes in control images')
        return dict(scope='llvmpipe synthetic scene, MuJoCo 3.3.1', source_sha256=PINS, cases=cases)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('package', type=Path)
    parser.add_argument('--previous', action='store_true', help='Compare unchanged, zero and previous shininess')
    parser.add_argument('--case', nargs=2, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.case:
        result = trial(args.case[0], args.case[1] == '1', args.case[1] == '2')
    else:
        result = experiment(args.package, args.previous)
    print(json.dumps(result, indent=2))
