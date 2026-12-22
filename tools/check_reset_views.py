"""Check whether the fresh reset hashes match transformed archived camera views."""
import argparse
import json
from pathlib import Path
import sys
import tempfile

import PIL

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.compare_dev1150 import CAMERAS, ROOT, cropped_frames, read_prefix
from tools.dev1150_worker import fingerprint


def check(directory):
    targets = set()
    for name in ('live-reset', 'live-fields'):
        receipt = json.loads((ROOT / f'docs/replay-review/{name}.json').read_bytes())
        for event in receipt['events']:
            if 'frame' in event:
                frame = event['frame']
                if frame['step'] != 0:
                    raise ValueError('Expected only reset events')
                targets.add(tuple(frame['actual'][key][2] for key in CAMERAS))
    hashes, = targets
    identities = json.loads((ROOT / 'manifests/clef-recovery/dev-archive-identities.json').read_bytes())
    matches = []
    checked = 0
    with tempfile.TemporaryDirectory() as temp:
        for identity in identities['archives']:
            _, _, observations = read_prefix(directory, identity, Path(temp) / identity['attempt'])
            crops = cropped_frames(observations)
            for i, row in enumerate(observations):
                for key in CAMERAS:
                    for crop, rgb in enumerate((row[key], crops[key][i])):
                        for transpose, view in enumerate((rgb, rgb.transpose(1, 0, 2))):
                            for y in (1, -1):
                                for x in (1, -1):
                                    for c in (1, -1):
                                        sha = fingerprint(view[::y, ::x, ::c])[2]
                                        checked += 1
                                        if sha in hashes:
                                            matches.append(dict(cadence=identity['cadence'], step=i,
                                                                source=key, target=CAMERAS[hashes.index(sha)],
                                                                crop=bool(crop), transpose=bool(transpose),
                                                                strides=[y, x, c]))
    return dict(pillow=PIL.__version__, candidate_views=checked, matches=matches)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    print(json.dumps(check(parser.parse_args().directory), indent=2))
