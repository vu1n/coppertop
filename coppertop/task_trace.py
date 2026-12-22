"""Localize differences in the exact task projection without disclosing field values."""
from collections import Counter
import json
import re

from .chords import canonical, digest


SIGNED_ZERO = {digest(canonical({'value': x})) for x in (0.0, -0.0)}


def field_index(projected, omissions):
    """Index leaves of the existing JSON projection. Preserve signed zero and list order."""
    fields = {}
    types = {}

    def visit(value, path):
        if isinstance(value, dict) and value:
            for key, child in value.items():
                visit(child, path + [key])
        elif isinstance(value, list) and value:
            for i, child in enumerate(value):
                visit(child, path + [i])
        else:
            # Encoding the typed path avoids ambiguity between /-containing keys and
            # nested fields, or list positions and string keys.
            key = canonical(path).decode().strip()
            fields[key] = digest(canonical({'value': value}))
            types[key] = type(value).__name__

    visit(projected, [])
    return {'fields': fields, 'types': types, 'omissions': sorted(set(omissions))}


def _label(key):
    if type(key) is int or re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]{0,47}', key):
        return key
    return '#' + digest(canonical([key]))[:12]


def differences(before, after, limit=8):
    """Bound the public diagnostic. The replay verdict still uses the original hash."""
    left, right = before['fields'], after['fields']
    samples = []
    counts = Counter()
    owners = Counter()
    for path in sorted(left.keys() | right.keys()):
        if left.get(path) == right.get(path):
            continue
        kind = 'added' if path not in left else 'removed' if path not in right else 'changed'
        if kind == 'changed' and {left[path], right[path]} == SIGNED_ZERO:
            kind = 'signed_zero'
        counts[kind] += 1
        keys = json.loads(path)
        # Report the owning attribute, not arbitrary nested metadata or fixture names.
        owner = keys[:2] if keys[:1] == ['env_fields'] else keys[:3]
        if owner[:1] == ['fixtures'] and len(owner) > 1:
            owner[1] = 'fixture_' + digest(canonical([owner[1]]))[:12]
        label = [_label(k) for k in owner]
        owners[tuple(label)] += 1
        if len(samples) < limit:
            samples.append({'kind': kind, 'owner': label,
                            'before_type': before['types'].get(path),
                            'after_type': after['types'].get(path),
                            'path_id': digest(path.encode())[:16]})
    old, new = set(before['omissions']), set(after['omissions'])
    return {'counts': dict(counts), 'samples': samples,
            'owners_total': len(owners), 'top_owners': owners.most_common(limit),
            'same_leaf_multiset': Counter(left.values()) == Counter(right.values()),
            'omissions_added': len(new-old), 'omissions_removed': len(old-new)}
