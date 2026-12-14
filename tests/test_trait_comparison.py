"""고정 장면의 단일 성향 개입 및 전략·목표 비교 분류 검증."""
from copy import deepcopy
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "compare_decision_traits", Path(__file__).resolve().parents[1] / "scripts/compare_decision_traits.py"
)
comparison = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(comparison)


def result(priority="time", target="A", movement="continue", observations=None):
    return {"status": "success", "choice": {"final_target": target,
        "model_choice": {"priority": priority, "movement": movement, "memory": [], "observations": observations or []}}}


class TraitComparisonTest(unittest.TestCase):
    def test_intervention_changes_only_requested_level(self):
        original = {"profile": {"traits": {"risk_avoidance": {"level": "normal", "assumption": "원본 근거"},
                                          "crowd_avoidance": {"level": "low"}}},
                    "memory": [{"id": "M1"}], "options": [{"id": "A"}]}
        snapshot = deepcopy(original)
        changed = comparison.intervene(original, "risk_avoidance", "high")
        self.assertEqual(original, snapshot)
        expected = deepcopy(original)
        expected["profile"]["traits"]["risk_avoidance"]["level"] = "high"
        self.assertEqual(changed, expected)
        with self.assertRaises(ValueError):
            comparison.intervene(original, "overtaking_tendency", "high")

    def test_strategy_and_target_are_distinct(self):
        self.assertEqual(comparison.category([result(), result("risk"), result()]), "strategy_only")
        self.assertEqual(comparison.category([result(), result(target="B"), result()]), "target_changed")
        self.assertEqual(comparison.category([result(), result(movement="wait"), result()]), "intent_or_evidence_only")
        self.assertEqual(comparison.category([result(), result(), result()]), "unchanged")
        self.assertEqual(comparison.category([result(), {"status": "failed"}, result()]), "incomplete")

    def test_reference_order_is_not_a_change(self):
        self.assertEqual(comparison.category([result(observations=ids) for ids in (["O1", "O2"], ["O2", "O1"], ["O1", "O2"])]), "unchanged")

    def test_each_pair_gets_fresh_distinct_trials_and_rotated_order(self):
        samples = [{"scene_id": "D1", "selected_for": [{"trait": "risk_avoidance", "role": "candidate"},
                                                        {"trait": "crowd_avoidance", "role": "control"}]}]
        tasks = comparison.make_tasks(samples, 2)
        self.assertEqual(len(tasks), 12)
        self.assertEqual(len({t["trial_id"] for t in tasks}), 12)
        self.assertNotEqual(tasks[0]["level"], tasks[3]["level"])
        for trait in ("risk_avoidance", "crowd_avoidance"):
            for repeat in (1, 2):
                self.assertEqual({t["level"] for t in tasks if t["trait"] == trait and t["repeat"] == repeat}, set(comparison.LEVELS))

    def test_summary_separates_repeat_variation_and_cost_diagnostic(self):
        sample = {"scene_id": "D1", "selected_for": [{"trait": "risk_avoidance", "role": "candidate"}],
                  "original_decision": {"observation": {"agent_id": 1, "time_s": 10, "floor": "B2",
                      "profile": {"traits": {"risk_avoidance": {"level": "normal"}}}},
                      "model_choice": result()["choice"]["model_choice"], "final_target": "A", "executed_target": "A"}}
        trials = []
        for task in comparison.make_tasks([sample], 2):
            changed = task["level"] == "high"
            row = result(target="B" if changed else "A")
            trials.append({**row, "task": task, "attempts": [{"status": "success"}]})
        def resolve(observation, choice):
            return ("B" if observation["profile"]["traits"]["risk_avoidance"]["level"] == "high" else "A"), []
        with patch.object(comparison, "resolve_private", side_effect=resolve):
            report = comparison.summarize([sample], trials, 2)
            self.assertEqual(report["categories"], {"target_changed": 1})
            pair = report["pairs"][0]
            self.assertTrue(pair["repeatable_strategy_movement_target"])
            self.assertTrue(pair["rounds"][0]["cost_target_effect_with_original_choice"])
            self.assertFalse(pair["rounds"][0]["model_choice_target_effect_at_normal_cost"])
            for t in trials:
                if t["task"]["repeat"] == 2:
                    t["choice"]["final_target"] = "A"
            varied = comparison.summarize([sample], trials, 2)
            self.assertEqual(varied["categories"], {"variable": 1})
            self.assertFalse(varied["pairs"][0]["repeatable_strategy_movement_target"])


if __name__ == "__main__":
    unittest.main()
