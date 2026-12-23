"""Summarize the two NVIDIA execute16 diagnostic traces without changing replay gates."""
import argparse
import json
from pathlib import Path


def summarize(frames):
    if [f['step'] for f in frames] != list(range(17)):
        raise ValueError('Need reset and all 16 controls')
    raw, cropped, native, converted, other = [], [], [], [], []
    totals = {kind: dict(changed_pixels=0, changed_channels=0, max_abs=0, above_one=0)
              for kind in ('raw', 'cropped')}
    history = []
    for i, f in enumerate(frames):
        d = f['diagnostic']
        if len(d['cameras']) != 3:
            raise ValueError('Expected three cameras')
        for kind, steps in [('raw', raw), ('cropped', cropped)]:
            if any(c[kind]['changed_channels'] for c in d['cameras'].values()):
                steps.append(i)
            for camera in d['cameras'].values():
                for key in totals[kind]:
                    v = camera[kind][key]
                    if key == 'max_abs':
                        totals[kind][key] = max(totals[kind][key], v)
                    else:
                        totals[kind][key] += v
        if d['state_deltas']:
            native.append(i)
        if not d['converted_state_exact']:
            converted.append(i)
        if any(k != 'reset' and not k.startswith(('state.', 'video.')) for k in f['source_mismatches']):
            other.append(i)
        indices = [max(0, i-offset) for offset in (6, 4, 2, 0)]
        history.append(dict(step=i, indices=indices,
                            raw_rgb_exact=not set(indices).intersection(raw),
                            cropped_rgb_exact=not set(indices).intersection(cropped),
                            converted_state_exact=not set(indices).intersection(converted),
                            instruction_exact='instruction' not in f['source_mismatches']))
    return dict(first_source_mismatch=next((f['step'] for f in frames if f['source_mismatches']), None),
                raw_rgb_differences=raw, cropped_rgb_differences=cropped, native_differences=native,
                converted_state_differences=converted, other_differences=other,
                totals=totals, history=history)


def cross_camera_reuse(reference, frames=None):
    """Unreported arrays matched their reference fingerprints in the worker."""
    groups = {}
    for i, row in enumerate(reference):
        actual = {} if frames is None else frames[i]['actual']
        for key, value in row['arrays'].items():
            if key.startswith('video.'):
                dtype, shape, sha = actual.get(key, value)
                groups.setdefault((dtype, tuple(shape), sha), []).append([i, key])
    return [dict(sha256=sha, occurrences=items) for (_, _, sha), items in groups.items()
            if len({key for _, key in items}) > 1]


def readback_summary(frames):
    """Keep marker-filled failed reads separate from acquired camera images."""
    reads = 0
    untouched = 0
    complete_writes = 0
    pre_errors = {}
    failed = []
    incomplete = []
    matched = []
    events = []
    retain = frames[0]['readback']['retain']
    for f in frames:
        audit = f['readback']
        if audit['retain'] != retain:
            raise ValueError('Treatment changed during replay')
        events.extend(audit['events'])
        cameras = set()
        for entry in audit['reads']:
            reads += 1
            before = entry['errors'][0]
            if before:
                pre_errors[hex(before)] = pre_errors.get(hex(before), 0) + 1
            complete_write = (entry['exists'] and entry['status'] == '0x8cd5'
                     and entry['bound'] == entry['fbo'] and not entry['untouched']
                     and entry['errors'][1:] == [0, 0])
            complete_writes += int(complete_write)
            valid = complete_write and not before
            if valid != entry['valid'] or valid != bool(entry['sha256']):
                raise ValueError('Inconsistent readback evidence')
            if not valid:
                failed.append(f['step'])
                untouched += int(entry['untouched'])
            else:
                cameras.update(entry['matches'])
        if not audit['reads'] or (failed and failed[-1] == f['step']):
            incomplete.append(f['step'])
        if cameras == set(f['diagnostic']['cameras']):
            matched.append(f['step'])
    return dict(retain=retain, reads=reads, invalid_reads=len(failed), untouched=untouched,
                complete_fbo_changed_buffer_no_read_error=complete_writes, pre_read_errors=pre_errors,
                invalid_or_missing_steps=incomplete, all_wrapper_hashes_matched=matched, events=events)


def render_summary(frames):
    """Report draw errors separately from the subsequent framebuffer checks."""
    from collections import Counter
    stages, messages, counts = Counter(), Counter(), Counter()
    matched_steps = []
    clean = total = 0
    clamp = frames[0]['readback']['render_trace']['clamp']
    preserve = frames[0]['readback']['render_trace'].get('preserve', False)
    substitutions = Counter()
    for frame in frames:
        audit = frame['readback']
        trace = audit['render_trace']
        if (not audit['retain'] or trace['clamp'] != clamp or
                trace.get('preserve', False) != preserve or (preserve and clamp)):
            raise ValueError('Inconsistent render treatment')
        matched = set()
        for sample, read in zip(trace['samples'], audit['reads'], strict=True):
            total += 1
            if read['valid'] and sample['rgb'] != read['sha256']:
                raise ValueError('Readback bytes changed')
            counts[str(sample['out_of_range'])] += 1
            messages.update(sample['driver_errors'])
            errors = {name: sample[name] for name in ('before_update', 'after_update',
                      'before_render', 'debug_setup', 'after_render', 'debug_query', 'before_read')}
            if preserve:
                errors['debug_material'] = sample['debug_material']
                values = sample['previous_values']
                if sum(values.values()) != sample['preserved'] or any(not 0 <= float(v) <= 1 for v in values):
                    raise ValueError('Invalid shininess substitution record')
                substitutions.update(values)
            for name, codes in errors.items():
                stages.update(f'{name} {code}' for code in codes)
            passed = read['valid'] and not any(errors.values()) and not sample['driver_errors']
            if passed != sample['clean']:
                raise ValueError('Inconsistent render status')
            clean += int(passed)
            if read['valid']:
                matched.update(sample['matches'])
        if matched == set(frame['diagnostic']['cameras']):
            matched_steps.append(frame['step'])
    extra = {'previous_shininess_counts': dict(substitutions)} if preserve else {}
    return dict(**extra, clamp=clamp, draws=total, clean=clean, stage_errors=dict(stages),
                driver_messages=dict(messages), out_of_range_counts=dict(counts),
                wrapper_match_steps=matched_steps)


def compare_shininess(runs, reference):
    """Distinguish treatment-induced drift from archived pixel differences."""
    draws = images = 0
    changed_draws, changed_images, archived_matches = [], [], [0, 0]
    repeat = any('repeat_exact' in read for run in runs for frame in run
                 for read in frame['readback'].get('reads', []))
    for i, (base, treatment, ref) in enumerate(zip(*runs, reference, strict=True)):
        traces = [f['readback']['render_trace'] for f in (base, treatment)]
        if [t['preserve'] for t in traces] != [repeat, True] or any(t['clamp'] for t in traces):
            raise ValueError('Unexpected shininess treatments')
        for j, (a, b) in enumerate(zip(*(t['samples'] for t in traces), strict=True)):
            draws += 1
            if a['rgb'] != b['rgb']:
                changed_draws.append([i, j])
        for key, expected in ref['arrays'].items():
            if not key.startswith('video.'):
                continue
            images += 1
            pair = [f['actual'].get(key, expected) for f in (base, treatment)]
            for arm, value in enumerate(pair):
                archived_matches[arm] += int(value == expected)
                if not any(s['flipped'] == value[2] or s['rgb'] == value[2] for s in traces[arm]['samples']):
                    raise ValueError('Wrapper image missing from direct readback')
            if pair[0] != pair[1]:
                changed_images.append([i, key])
    return dict(draws=draws, changed_draws=changed_draws, images=images,
                changed_images=changed_images, archive_matches=archived_matches)


def pixel_summary(frames):
    """Check repeated readbacks and retain raw-to-cropped pixel attribution."""
    from collections import Counter
    repeats = 0
    failures = []
    changes = []
    for frame in frames:
        for j, read in enumerate(frame['readback']['reads']):
            repeats += 1
            if not read['valid'] or not read['repeat_exact'] or read['repeat_error']:
                failures.append([frame['step'], j])
        for camera, stats in frame['diagnostic']['cameras'].items():
            if not stats['raw']['changed_channels']:
                if stats['cropped']['changed_channels']:
                    raise ValueError('Identical raw images produced different crop')
                continue
            pixels = stats['pixels']
            if not pixels['truncated']:
                for kind in ('raw', 'cropped'):
                    if len(pixels[kind]) != stats[kind]['changed_channels']:
                        raise ValueError('Incomplete pixel trace')
            effects = pixels.get('effects', [])
            explained = (len(effects) == len(pixels['raw']) and not pixels['truncated']
                         and all(e['alone'] == e['reverted'] for e in effects)
                         and Counter(tuple(p) for e in effects for p in e['alone'])
                         == Counter(map(tuple, pixels['cropped'])))
            changes.append(dict(step=frame['step'], camera=camera, independent=explained))
    return dict(repeated_reads=repeats, repeat_failures=failures, changes=changes)


def compare_traces(runs, reference=None):
    if len(runs) != 2:
        raise ValueError('Two fresh runs required')
    summaries = [summarize(run) for run in runs]
    changed = {}
    for i, (a, b) in enumerate(zip(*runs, strict=True)):
        if a.get('control_sha256') != b.get('control_sha256'):
            raise ValueError('Controls differ')
        if set(a['components']) != set(b['components']) or len(a['components']) != 8:
            raise ValueError('Missing component')
        mismatches = sorted(k for k in a['components'] if a['components'][k] != b['components'][k])
        if mismatches != sorted(b['repeat_mismatches']):
            raise ValueError('Repeat audit inconsistent')
        for key in mismatches:
            changed.setdefault(key, []).append(i)
    result = dict(runs=summaries, repeat_differences=changed)
    if any('readback' in f for frames in runs for f in frames):
        for summary, frames in zip(summaries, runs, strict=True):
            summary['readback'] = readback_summary(frames)
    if any('render_trace' in f.get('readback', {}) for frames in runs for f in frames):
        for summary, frames in zip(summaries, runs, strict=True):
            summary['render'] = render_summary(frames)
            if any('repeat_exact' in r for f in frames for r in f['readback']['reads']):
                summary['pixel_check'] = pixel_summary(frames)
    if reference is not None:
        if any(f.get('readback', {}).get('render_trace', {}).get('preserve') for run in runs for f in run):
            result['shininess'] = compare_shininess(runs, reference)
        result['reference_cross_camera_reuse'] = cross_camera_reuse(reference)
        for summary, frames in zip(summaries, runs, strict=True):
            summary['cross_camera_reuse'] = cross_camera_reuse(reference, frames)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('receipt', type=Path)
    receipt = json.loads(parser.parse_args().receipt.read_text())
    print(json.dumps(compare_traces(receipt['runs'], receipt['reference_frames']), indent=2))
