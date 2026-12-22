"""Compare immutable DEV1150 recordings up to the first different action, offline."""
import argparse
import io
import json
from pathlib import Path
import sys
import tempfile

import numpy as np
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from coppertop.chords import LocalStore, digest, frame_id, window_indices
from coppertop.decision_recording import array, CAMERAS
from coppertop.mechanism_runtime import input_hash
from coppertop.official_recording import STATE_FIELDS
from coppertop.record_archive import unpack_archive
from coppertop.xiaomi import native_state

# Counts and uncompressed lengths from the two R2 completion receipts.
TOTALS = {16: (2013, 161620102), 8: (2214, 202491087)}


def read_prefix(directory, identity, output):
    cadence = identity['cadence']
    sha = identity['archive_sha256']
    count, size = TOTALS[cadence]
    descriptor = dict(schema_version=1, format='coppertop-episode-tar',
                      archive=dict(sha256=sha, size=identity['archive_bytes']),
                      manifest_sha256=identity['manifest_sha256'], file_count=count, raw_bytes=size)
    unpack_archive(directory / (sha + '.tar'), descriptor, output)
    episode = json.loads((output / 'episode.json').read_bytes())
    store = LocalStore(output / 'store')

    def get(key):
        return json.loads(store.get(key))

    if (episode['chords_release'] != identity['release'] or episode['seed'] != 1150
            or episode['task'] != 'CoffeeSetupMug' or episode['recipe']['replan_steps'] != cadence):
        raise ValueError('Wrong DEV1150 recording')
    record = get(get(identity['release'])['episodes'][0])
    rows = pq.ParquetFile(io.BytesIO(store.get(record['signals']))).read().to_pylist()
    chunk = array(store, get(record['queries'])['queries'][0]['chunk'])
    if chunk.shape != (16, 12) or chunk.dtype != np.float32:
        raise ValueError('Invalid first proposal')
    observations = []
    for i in range(9):
        row = rows[i]
        raw = get(row['observation'])
        values = {k: array(store, v) for k, v in raw['native'].items()}
        state = np.concatenate([values[k] for k, _ in STATE_FIELDS])
        if (row['step'] != i or row['time_ns'] != i * 50_000_000
                or row['frame_id'] != frame_id(record['episode_id'], i)
                or not np.array_equal(state, row['state'])
                or raw['instruction'] != record['instruction']
                or (i < 8 and np.asarray(row['action'], '<f4').tobytes() != chunk[i].tobytes())):
            raise ValueError(f'Inconsistent native links at frame {i}')
        observations.append(values)
    indices, _ = window_indices(4, 5, (-6, -4, -2, 0))
    states = np.array([native_state(rows[i]['state']) for i in indices], dtype=np.float32)
    images = {k: np.stack([observations[i][k] for i in indices]) for k in CAMERAS}
    evidence = dict(archive_sha256=sha, release=identity['release'],
                    reset_sha256=episode['initial_observation_sha256'],
                    first_chunk_f32_sha256=digest(chunk.tobytes()),
                    frame4_input_sha256=input_hash((states, images, record['instruction'])))
    return evidence, rows, observations


def cropped_frames(observations):
    """Apply the repository's Xiaomi 0.95 crop and bilinear resize to raw RGB."""
    from coppertop.gpu_smoke import messages
    images = {key.removeprefix('video.'): [row[key] for row in observations] for key in CAMERAS}
    content = messages(images, '')[0]['content']
    videos = [item['video'] for item in content if item['type'] == 'video']
    return {k: np.stack(frames) for k, frames in zip(CAMERAS, videos, strict=True)}


def compare(directory, *, crop=False):
    identities = json.loads((ROOT / 'manifests/clef-recovery/dev-archive-identities.json').read_bytes())
    with tempfile.TemporaryDirectory() as temp:
        runs = {a['cadence']: read_prefix(directory, a, Path(temp) / a['attempt'])
                for a in identities['archives'] if a['cadence'] in TOTALS}
    left, rows, obs = runs[16]
    right, other, refs = runs[8]
    if left['reset_sha256'] != right['reset_sha256']:
        raise ValueError('Different reset fingerprints')
    if crop:
        import PIL
        cropped_left, cropped_right = cropped_frames(obs), cropped_frames(refs)
    changes = []
    for i in range(9):
        for key in ('action', 'success', 'terminated', 'truncated'):
            if rows[i][key] != other[i][key] and not (i == 8 and key == 'action'):
                raise ValueError(f'Unmatched {key} at {i}')
        for key, _ in STATE_FIELDS:
            if obs[i][key].tobytes() != refs[i][key].tobytes():
                raise ValueError(f'Unmatched {key} at {i}')
        for key in CAMERAS:
            a, b = obs[i][key], refs[i][key]
            if a.shape != (256, 256, 3) or a.shape != b.shape or a.dtype != np.uint8 or b.dtype != np.uint8:
                raise ValueError('Unexpected RGB format')
            if crop:
                a, b = cropped_left[key][i], cropped_right[key][i]
            for y, x, channel in np.argwhere(a != b):
                changes.append(dict(frame=i, camera=key, x=int(x), y=int(y), channel='RGB'[channel],
                                    execute16=int(a[y, x, channel]), execute8=int(b[y, x, channel])))
    if crop:
        return dict(pillow=PIL.__version__, crop_ratio=0.95, resampling='bilinear',
                    compared_frames=list(range(9)), rgb_differences=changes,
                    frame4_history_rgb_exact=not any(c['frame'] in (0, 2, 4) for c in changes))
    return dict(execute16=left, execute8=right, fresh_simulator_replay=False,
                matched_controls=8, identical_native_state_frames=list(range(9)),
                action_8_matches=rows[8]['action'] == other[8]['action'],
                rgb_differences=changes, frame4_exact=left['frame4_input_sha256']==right['frame4_input_sha256'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, help='Directory containing both <sha256>.tar archives')
    parser.add_argument('--crop', action='store_true', help='Compare evaluator-cropped images only')
    args = parser.parse_args()
    print(json.dumps(compare(args.directory, crop=args.crop), indent=2))
