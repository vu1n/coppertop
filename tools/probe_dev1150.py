"""Check two candidate reset differences offline using pinned RoboCasa data files."""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from coppertop.mechanism_robocasa import evidence
from coppertop.task_trace import differences, field_index


def pinned(path, blob):
    data = path.read_bytes()
    if hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest() != blob:
        raise ValueError(f'Unexpected RoboCasa source at {path}')
    return data


def mug_groups(root):
    # Read only the category literals. Reproduce the set iteration without
    # importing simulator code. Later hand-written groups exclude mugs.
    tree = ast.parse(pinned(root / 'models/objects/kitchen_objects.py',
                            'a6c4e42fefdabeb48b6a1e120de200d693c0cfd0'))
    categories = next(n.value for n in tree.body if isinstance(n, ast.Assign)
                      and getattr(n.targets[0], 'id', None) == 'OBJ_CATEGORIES')
    types = {}
    all_types = set()
    for category in categories.keywords:
        value = ast.literal_eval(next(k.value for k in category.value.keywords if k.arg == 'types'))
        types[category.arg] = [value] if isinstance(value, str) else value
        all_types = all_types.union(types[category.arg])
    groups = {'all': list(types), **{name: [name] for name in types}}
    for label in all_types:
        groups[label] = [name for name, labels in types.items() if label in labels]
    return [key for key, names in groups.items() if 'mug' in names]


def projection(groups, bases):
    task = {'env_fields': {'object_cfgs': [{'info': {'groups_containing_sampled_obj': groups}}]},
            'fixtures': {str(i): {'rng': rng} for i, rng in enumerate(bases)}}
    omissions = []
    projected = evidence(task, omissions)
    return field_index(projected, omissions)


def probe(root):
    # First pretrain draw only. A retry or supplied episode metadata could override it.
    layout, style = np.random.default_rng(1150).choice(
        [(i, j) for i in range(11, 61) for j in range(11, 61)]).tolist()
    path = root / f'models/assets/scenes/kitchen_layouts/train/layout{layout:03}.yaml'
    scene = yaml.safe_load(pinned(path, 'a05604d43df0f6140d16d177c8e871c5b8669aa0'))
    stacks = sum(1 for group in scene.values() for items in group.values()
                 if isinstance(items, list) for item in items if isinstance(item, dict)
                 and item.get('type') == 'stack' and item.get('enable', True))
    orders = set()
    for seed in range(1, 9):
        output = subprocess.check_output([sys.executable, __file__, str(root), '--groups'],
                                         env=dict(os.environ, PYTHONHASHSEED=str(seed)))
        orders.add(tuple(json.loads(output)))
    if len(orders) != 2:
        raise ValueError(f'Expected two mug orders, observed {orders}')
    first, second = sorted(orders)
    a, b = ([np.random.default_rng() for _ in range(stacks)] for _ in range(2))
    baseline = projection(first, a)
    receipt = json.loads((ROOT / 'docs/replay-review/live-fields.json').read_text())
    live, = [e['frame']['task_diagnostic'] for e in receipt['events']
             if e.get('frame', {}).get('task_diagnostic')]
    report = dict(first_draw=[layout, style], enabled_stacks=stacks, orders=[first, second])
    for label, groups, bases in [('labels', second, a), ('generators', first, b),
                                 ('combined', second, b)]:
        diff = differences(baseline, projection(groups, bases))
        report[label] = {key: diff[key] for key in ('counts', 'owners_total', 'same_leaf_multiset',
                                                    'omissions_added', 'omissions_removed')}
        if label == 'labels':
            report['string_paths'] = [s['path_id'] for s in diff['samples']]
            report['matches_live_strings'] = diff['samples'] == live['samples'][:2]
    report['matches_live_totals'] = all(live[k] == v for k, v in report['combined'].items())
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path, help='Pinned robocasa package directory')
    parser.add_argument('--groups', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    print(json.dumps(mug_groups(args.root) if args.groups else probe(args.root), indent=2))
