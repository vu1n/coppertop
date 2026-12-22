"""Offline DEV1150 inventory and synthetic boundary check. No provider or actor."""
import json
from pathlib import Path

from .chords import canonical, digest, window_indices
from .mechanism import Frame, ReplayMismatch, Tape, native_actions, replay
from .performance_eval import MODEL_REVISION, SOURCE_PINS

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = 'manifests/clef-recovery/dev-archive-identities.json'
BOUNDARY = 4
PERIOD_NS = 50_000_000
SEED = 1150
FIXTURE = {'simulator': 'integer-integrator-v1', 'policy': 'ramp-v1'}


class Integrator:
    """Synthetic scalar observations with a hidden accumulated controller."""

    def reset(self, seed):
        self.step_index = self.velocity = 0
        self.positions = [seed]
        return self.frame()

    def step(self, action):
        self.velocity += int(action[0])
        self.positions.append(self.positions[-1] + self.velocity)
        self.step_index += 1
        return self.frame()

    def frame(self):
        value = self.positions[-1]
        fields = dict(physics=value, controller=self.velocity, model=FIXTURE['simulator'],
                      task='integrate', rng=self.positions[0], observables=self.step_index,
                      history=self.positions[-7:], observation=value)
        return Frame(self.step_index, self.step_index * PERIOD_NS,
                     tuple((k, digest(canonical(v))) for k, v in fields.items()))

    def close(self):
        pass


def fixture():
    env = Integrator()
    frames = [env.reset(SEED)]
    actions = native_actions([[i + 1] + [0] * 11 for i in range(16)], chunk=True)
    frames.extend(env.step(action) for action in actions)
    env.close()
    return Tape('synthetic-integrator', SEED, actions, tuple(frames)), env.positions


def fingerprint(tape):
    return digest(canonical(tape.record(FIXTURE)))


def candidate(tape, positions):
    """Only past controls and sampled observations enter the candidate document."""
    indices, valid = window_indices(BOUNDARY, BOUNDARY + 1, (-6, -4, -2, 0))
    return {'frames': list(indices), 'valid': list(valid),
            'observations': [positions[i] for i in indices],
            'actions': [list(a) for a in tape.actions[:BOUNDARY]]}


def check_candidate(tape, view):
    # Independently check the exact causal schema and source links for frame 4.
    indices = [0, 0, 2, 4]
    expected = {'frames': indices, 'valid': [False, True, True, True],
                'actions': tape.actions[:BOUNDARY],
                'observations': [dict(tape.frames[i].components)['observation'] for i in indices]}
    hashed = {**view, 'observations': [digest(canonical(v)) for v in view['observations']]}
    if canonical(hashed) != canonical(expected):
        raise ValueError('Candidate differs from causal native view')


def compare(tape, expected_digest, view, factory=Integrator):
    if tape.seed != SEED:
        raise ValueError('Seed mismatch')
    if len(tape.actions) != 16 or tape.frames[-1].truncated:
        raise ValueError('Incomplete frozen continuation')
    if fingerprint(tape) != expected_digest:
        raise ValueError('Source digest mismatch')
    check_candidate(tape, view)
    try:
        result = replay(factory, tape, prefix_steps=BOUNDARY, continuation_steps=12)
    except ReplayMismatch as error:
        return {'status': 'diverged', 'first_divergence': {'step': error.step, 'field': error.field}}
    return dict(result, first_divergence=None)


def review():
    source = (ROOT / INVENTORY).read_bytes()
    archive = next(a for a in json.loads(source)['archives']
                   if a['attempt'] == 'mechanism-3ae4005ef2000970')
    tape, positions = fixture()
    original = fingerprint(tape)
    view = candidate(tape, positions)
    comparison = compare(tape, original, view)
    if fingerprint(tape) != original:
        raise ValueError('Source changed during comparison')
    return {
        'manifest': {
            'inventory': INVENTORY, 'inventory_sha256': digest(source),
            'reported_archive': archive,
            'recording_contract_unverified_against_bytes': {
                'schema': 'generated_official_rollout v1', 'task': 'CoffeeSetupMug',
                'source_revisions': SOURCE_PINS, 'xiaomi_weights': MODEL_REVISION,
                'policy_seed': 20261006, 'mujoco': '3.3.1',
                'reset': 'Fresh Python/NumPy seed 1150, pretrain constructor 1000, reset 1150',
                'indices': 'Observation 0 at reset. Action i maps observation i to i+1.',
                'state': '16D native', 'actions': '12D float32, 16 per query',
                'control_period_ns': PERIOD_NS, 'observations_inclusive': [0, 211],
                'actions_inclusive': [0, 210], 'terminated': None, 'truncated': None,
                'measured_query_times': None},
            'boundary': {'last_observation': BOUNDARY, 'time_ns': BOUNDARY * PERIOD_NS,
                         'past_actions_inclusive': [0, 3], 'frozen_actions_inclusive': [4, 15],
                         'prefix_outcome': None},
            'synthetic': dict(FIXTURE, schema='mechanism_replay_tape v1', seed=tape.seed,
                              tape_sha256=original, reset='position=seed, velocity=0',
                              end='open prefix at observation 16')},
        'live': {'status': 'unknown', 'native_view_check': 'not_run', 'replay': 'not_run',
                 'first_divergence': None, 'capture': 'unassessed', 'execution': 'unscored',
                 'missing': ['local archive and release objects', 'pinned simulator and assets',
                             'original per-step latent component witnesses']},
        'synthetic': dict(comparison, native_view='exact', history=view['frames'],
                          capture='structural checks passed', execution='unscored',
                          source_unchanged=True),
        'decision': 'park'}


if __name__ == '__main__':
    print(json.dumps(review(), indent=2, sort_keys=True))
