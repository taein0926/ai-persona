"""성향 장면 추출의 관측 경계·표집·원본 보존을 검증한다."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


SPEC = importlib.util.spec_from_file_location(
    "extract_decision_scenes", Path(__file__).resolve().parents[1] / "scripts/extract_decision_scenes.py"
)
scenes = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(scenes)


def record(agent=1, time=20):
    options = [{"id": target, "kind": "up_stair", "state_is_current": True,
                "walking_s": 10, "visible_people": 0, "hazard": {"smoke": "clear", "heat": "normal"},
                "observation_ids": ["O1"], "past_state": None, "observed_flow": None}
               for target in ("A", "B")]
    return {"agent_id": agent, "time_s": time, "source": "ollama_live",
            "model_choice": {"priority": "time", "memory": [], "observations": ["O1"], "movement": "continue"},
            "final_target": "A", "executed_target": "B",
            "observation": {"agent_id": agent, "time_s": time, "events": [], "floor": "B2", "phase": "walking",
                            "profile": {"traits": {t: {"level": "normal"} for t in scenes.TRAITS}},
                            "familiarity": {"level": "familiar"}, "current_target": "A", "memory": [],
                            "observations": [{"id": "O1"}], "options": options,
                            "local_hazard": {"smoke": "clear", "heat": "normal"}, "queue_wait_s": 0,
                            "wait_context_observed": False, "allowed_movements": ["continue", "hurry"],
                            "private_knowledge": {"local_ids": {}}}}


class DecisionScenesTest(unittest.TestCase):
    def test_unknown_and_stale_are_not_clear_or_empty_controls(self):
        row = record()
        row["observation"]["options"][1].update(state_is_current=False, visible_people=0,
            past_state={"hazard": {"smoke": "dense", "heat": "warm"}})
        matches = scenes.classify(row["observation"])
        self.assertEqual(matches["risk_avoidance"]["role"], "candidate")
        self.assertIsNone(matches["risk_avoidance"]["evidence"]["current"]["B"])
        self.assertNotIn("crowd_avoidance", matches)
        row["observation"]["options"][1].update(state_is_current=True, hazard=None, visible_people=None, past_state=None)
        matches = scenes.classify(row["observation"])
        self.assertNotIn("risk_avoidance", matches)
        self.assertNotIn("crowd_avoidance", matches)

    def test_contrast_candidates_and_distinct_execution(self):
        row = record()
        p = row["observation"]["options"][1]
        p.update(hazard={"smoke": "dense", "heat": "hot"}, visible_people=8,
                 observed_flow={"source": "own_observed_movement", "observed_at_s": 19, "strength": .7})
        report, index, samples = scenes.analyze({"decisions": [row]})
        for trait in ("risk_avoidance", "crowd_avoidance", "social_following"):
            self.assertEqual(index[0]["matches"][trait]["role"], "candidate")
        self.assertEqual(samples[0]["original_decision"]["final_target"], "A")
        self.assertEqual(samples[0]["original_decision"]["executed_target"], "B")
        self.assertEqual(report["traits"]["overtaking_tendency"]["status"], "not_evaluated")

    def test_flow_requires_own_fresh_observation(self):
        for source, observed_at in (("engine", 20), ("own_observed_movement", 16.9), ("own_observed_movement", 21)):
            with self.subTest(source=source, observed_at=observed_at):
                row = record()
                row["observation"]["options"][0]["observed_flow"] = {
                    "source": source, "observed_at_s": observed_at, "strength": .8}
                match = scenes.classify(row["observation"])["social_following"]
                self.assertEqual(match["role"], "control")
        row["observation"]["options"][0]["observed_flow"]["observed_at_s"] = 17
        self.assertEqual(scenes.classify(row["observation"])["social_following"]["role"], "candidate")

    def test_wait_with_one_route_is_action_comparison(self):
        row = record()
        o = row["observation"]
        o.update(options=o["options"][:1], phase="queueing", queue_wait_s=8, allowed_movements=["continue", "wait"])
        report, index, _ = scenes.analyze({"decisions": [row]})
        self.assertEqual(report["eligible_scenes"], 1)
        self.assertEqual(set(index[0]["matches"]), {"waiting_patience"})
        o["allowed_movements"] = ["continue"]
        self.assertEqual(scenes.validate_record(row), "insufficient_choice")

    def test_frontier_is_not_a_known_safe_exit(self):
        row = record()
        row["observation"]["options"][1].update(kind="frontier", novelty=1, state_is_current=False, hazard=None)
        matches = scenes.classify(row["observation"])
        self.assertEqual(matches["exploration"]["role"], "candidate")
        self.assertNotIn("risk_avoidance", matches)

    def test_exclusion_audit_and_duplicate_snapshots(self):
        fallback, stair, malformed, one = (record(i) for i in range(2, 6))
        fallback["decision_source"] = "fallback"
        stair["observation"]["phase"] = "on_stairs"
        stair["observation"]["options"] = []
        malformed["observation"]["options"][0]["walking_s"] = float("nan")
        one["observation"]["options"] = one["observation"]["options"][:1]
        report, _, _ = scenes.analyze({"decisions": [record(), record(), fallback, stair, malformed, one]})
        self.assertEqual(report["eligible_scenes"], 1)
        self.assertEqual(report["exclusion_counts"], {key: 1 for key in scenes.EXCLUSIONS})

    def test_sampling_is_deterministic_diverse_and_not_outcome_selected(self):
        data = {"decisions": [record(1, t) for t in (20, 21, 40, 41)] + [record(2, 20), record(3, 20)]}
        original = deepcopy(data)
        report, index, samples = scenes.analyze(data, limit=4, per_agent=2, min_gap_s=15)
        chosen = report["traits"]["risk_avoidance"]["control"]["scene_ids"]
        self.assertEqual(chosen, ["D000000", "D000004", "D000005", "D000002"])
        self.assertEqual(data, original)
        self.assertEqual((report, index, samples), scenes.analyze(data, limit=4, per_agent=2, min_gap_s=15))
        for row in data["decisions"]:
            row.update(final_target="B", executed_target="B")
            row["model_choice"]["priority"] = "risk"
        other, _, _ = scenes.analyze(data, limit=4, per_agent=2, min_gap_s=15)
        self.assertEqual(report, other)

    def test_outputs_preserve_input_and_original_snapshot_and_refuse_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "input.json"
            data = {"decisions": [record()]}
            source.write_text(json.dumps(data), encoding="utf-8")
            before = source.read_bytes()
            report = scenes.write_outputs(source, root / "analysis")
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(report["source"]["sha256"], scenes.hashlib.sha256(before).hexdigest())
            saved = json.loads((root / "analysis/samples.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["samples"][0]["original_decision"], data["decisions"][0])
            self.assertEqual(saved["samples"][0]["observation_sha256"], scenes.digest(data["decisions"][0]["observation"]))
            self.assertTrue((root / "analysis/scenes.csv").read_text(encoding="utf-8-sig").startswith("장면 ID,"))
            with self.assertRaises(ValueError):
                scenes.write_outputs(source, root / "analysis")

    def test_empty_results_and_invalid_parameters(self):
        report, index, samples = scenes.analyze({"decisions": []})
        self.assertEqual((report["eligible_scenes"], index, samples), (0, [], []))
        for settings in ({"limit": 0}, {"per_agent": 0}, {"flow_ttl_s": float("nan")}, {"min_gap_s": -1}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                scenes.analyze({"decisions": []}, **settings)


if __name__ == "__main__":
    unittest.main()
