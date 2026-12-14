from copy import deepcopy
import unittest
import tempfile
from unittest.mock import patch

from persona_evac.integration.private_strategy import eligible_experience_ids
from persona_evac.integration.private_agents import default_choice
from persona_evac.llm.private_decisions import private_schema, validate_private, PROMPT


def observation():
    traits = ['risk_avoidance', 'crowd_avoidance', 'waiting_patience', 'exploration', 'social_following']
    return {'agent_id': 1, 'time_s': 30, 'profile': {'traits': {t: {'level': 'normal'} for t in traits}},
            'memory': [{'id': 'M1', 'stair_id': 'A', 'result': 'still_blocked', 'waited_s': 8, 'stalled_s': 0}],
            'observations': [{'id': 'O1'}], 'allowed_movements': ['continue'], 'current_target': 'A',
            'queue_wait_s': 8, 'local_hazard': {'smoke': 'clear', 'heat': 'normal'},
            'options': [{'id': 'A', 'kind': 'up_stair', 'walking_s': 5, 'visible_people': 0,
                         'hazard': {'smoke': 'clear', 'heat': 'normal'}, 'state_is_current': True, 'observation_ids': ['O1']}]}


class ExperienceEligibilityTest(unittest.TestCase):
    def test_unblocked_unavailable_and_zero_time_memories_are_rejected(self):
        for change in ({'result': 'advanced'}, {'result': 'little_progress'}, {'result': 'reached_next_floor'},
                       {'stair_id': 'not_known'}, {'waited_s': 0}, {'waited_s': float('nan')}, {'waited_s': True}):
            with self.subTest(change=change):
                o = observation()
                o['memory'][0].update(change)
                self.assertEqual(eligible_experience_ids(o), set())
                choices = private_schema([o])['properties']['1']['properties']['priority']['enum']
                self.assertFalse(any(c.startswith('experience') for c in choices))
                self.assertEqual(default_choice(o)['priority'], 'environment')
                for priority in ('experience:M1', 'experience'):
                    with self.assertRaises(ValueError):
                        validate_private({'1': {'priority': priority, 'memory': ['M1'], 'observations': [], 'movement': 'continue'}}, [o])

    def test_valid_wait_or_stall_is_allowed_and_raw_response_preserved(self):
        for wait, stall in ((8, 0), (0, 6)):
            o = observation()
            o['memory'][0].update(waited_s=wait, stalled_s=stall)
            self.assertEqual(eligible_experience_ids(o), {'M1'})
            self.assertIn('experience:M1', private_schema([o])['properties']['1']['properties']['priority']['enum'])
            raw = {'1': {'priority': 'experience:M1', 'memory': [], 'observations': ['O1'], 'movement': 'continue'}}
            before = deepcopy(raw)
            result = validate_private(raw, [o])[0]
            self.assertEqual(raw, before)
            self.assertEqual(result['model_choice']['memory'], ['M1'])
            self.assertGreater(result['strategy_costs'][0]['memory_cost'], 0)
            self.assertEqual(default_choice(o)['priority'], 'experience')

    def test_prefix_cannot_reference_advanced_memory_even_with_valid_memory_added(self):
        o = observation()
        o['memory'].append({'id': 'M2', 'stair_id': 'A', 'result': 'advanced', 'waited_s': 0, 'stalled_s': 0})
        with self.assertRaises(ValueError):
            validate_private({'1': {'priority': 'experience:M2', 'memory': ['M1'], 'observations': [], 'movement': 'continue'}}, [o])

    def test_prompt_has_no_experience_output_example(self):
        self.assertNotIn('priority=experience', PROMPT)

    def test_decision_revision_separates_cache_without_rewriting_old_response(self):
        from persona_evac.llm import private_decisions as decisions
        from pathlib import Path
        o = observation()
        o.update(events=[], floor='B2', phase='walking', familiarity={'level':'familiar', 'prior_hash':'test'},
                 private_knowledge={'local_ids':{}, 'known_landmarks':[]})
        o['profile'].update(uuid='test', experiment_seed=1, persona_sha256='test', version='test')
        class Local:
            model='test'; digest='test'
            def __init__(self): self.settings={}; self.calls=0
            def generate(self, *args, **kwargs):
                self.calls += 1
                return {'1': {'priority':'risk','memory':[],'observations':[],'movement':'continue'}}, {'wall_s':0}
        with tempfile.TemporaryDirectory() as directory:
            local=Local()
            provider=decisions.PrivateDecisions(directory, local)
            _, first=provider.decide([o])
            old_path=Path(directory)/decisions.VERSIONS['decision']/(first['cache_key']+'.json')
            old_bytes=old_path.read_bytes()
            with patch.object(decisions, 'DECISION_REVISION', 'test-next-revision'):
                _, second=provider.decide([o])
                _, cached=provider.decide([o])
            self.assertNotEqual(first['cache_key'], second['cache_key'])
            self.assertEqual(second['decision_revision'], 'test-next-revision')
            self.assertEqual(cached['source'], 'ollama_cache')
            self.assertEqual(local.calls, 2)
            self.assertEqual(old_path.read_bytes(), old_bytes)


if __name__ == '__main__':
    unittest.main()
