"""전략 편향 진단의 저장 응답·입력·계산 근거를 재검증하여 집계한다."""
from collections import Counter, defaultdict
from copy import deepcopy
import json
from pathlib import Path

from compare_decision_traits import digest, file_hash, intervene
from persona_evac.integration.private_strategy import resolve_private
from persona_evac.llm.private_decisions import project_private, private_schema, validate_private
from persona_evac.llm.ollama import atomic_json

ROOT = Path("output/analysis/strategy_diagnosis")


def main():
    sample_path = Path("output/analysis/decision_scenes/20261104_initial/samples.json")
    data = json.loads(sample_path.read_text(encoding="utf-8"))
    samples = data["samples"]
    by_id = {s["scene_id"]: s for s in samples}
    full_path = Path("output/gaehwasan/results.json")
    assert file_hash(full_path) == data["source"]["sha256"]
    full = json.loads(full_path.read_text(encoding="utf-8"))["decisions"]
    comparison_root = Path("output/analysis/trait_comparison/20261104_selected")
    trials = [json.loads(p.read_text(encoding="utf-8")) for p in (comparison_root / "trials").glob("*.json")]
    assert len(trials) == 540
    for t in trials:
        task = t["task"]
        o = intervene(by_id[task["scene_id"]]["original_decision"]["observation"], task["trait"], task["level"])
        body = [project_private(o)]
        assert body[0]["profile"]["traits"][task["trait"]]["level"] == task["level"]
        assert digest(body) == t["projected_input_sha256"]
        assert t["attempts"][0]["metrics"]["source"] == "ollama_live"
    full_audit = {
        "decisions": len(full), "strategies": dict(Counter(d["priority"] for d in full)),
        "memory_outcomes": dict(Counter(m["result"] for d in full for m in d["observation"]["memory"])),
        "scenes_with_still_blocked_memory": sum(any(m["result"] == "still_blocked" for m in d["observation"]["memory"]) for d in full),
        "nonzero_memory_cost_rows": sum(c.get("memory_cost", 0) != 0 for d in full for c in d.get("strategy_costs", [])),
        "experience_environment_identical_scores_and_target": sum(
            resolve_private(d["observation"], d["model_choice"]) == resolve_private(d["observation"], {**d["model_choice"], "priority": "environment"})
            for d in full),
    }
    sensitivity = []
    for s in samples:
        d = s["original_decision"]
        for selected in s["selected_for"]:
            if selected["role"] != "candidate":
                continue
            targets, relative, scores = [], [], []
            for level in ("low", "normal", "high"):
                o = intervene(d["observation"], selected["trait"], level)
                target, costs = resolve_private(o, d["model_choice"])
                targets.append(target)
                scores.append([c["score"] for c in costs])
                relative.append([round(c["score"] - costs[0]["score"], 3) for c in costs])
            sensitivity.append({"scene_id": s["scene_id"], "trait": selected["trait"], "targets": targets,
                "relative_cost_changed": len({tuple(r) for r in relative}) > 1,
                "target_changed": len(set(targets)) > 1, "scores": scores, "relative_costs": relative,
                "queue_wait_s": d["observation"]["queue_wait_s"], "allowed_movements": d["observation"]["allowed_movements"]})
    diagnostic_rows, diagnostic_sources = [], {}
    for path in sorted(ROOT.glob("20261104_*/results.json")):
        diagnostic_sources[str(path)] = file_hash(path)
        manifest = json.loads((path.parent / "manifest.json").read_text(encoding="utf-8"))
        assert file_hash(path.parent / "diagnostic_source.py") == manifest["script_sha256"]
        rows = json.loads(path.read_text(encoding="utf-8"))["rows"]
        for row in rows:
            assert row["status"] == "success"
            assert row["metrics"]["source"] == "ollama_live"
            row["result_path"] = str(path)
        diagnostic_rows.extend(rows)
    screening = defaultdict(list)
    followup = defaultdict(list)
    for row in diagnostic_rows:
        if row.get("trait"):
            followup[row["trait"]].append(row)
        else:
            screening[row["variant"]].append(row)
    # 출력 예시 제거/균형화 비교에서 입력과 허용 응답 집합은 같은지 확인한다.
    baseline = {r["scene_id"]: r for r in screening["baseline"]}
    for variant in ("no_experience_example", "balanced_examples"):
        for row in screening[variant]:
            base = baseline[row["scene_id"]]
            assert row["input"] == base["input"] and row["schema"] == base["schema"]
    for rows in followup.values():
        normalized = []
        for row in rows:
            body = deepcopy(row["input"])
            body[0]["profile"]["traits"][row["trait"]]["level"] = "normal"
            normalized.append(digest({"body": body, "schema": row["schema"], "prompt": row["prompt"]}))
        assert len(set(normalized)) == 1
    report = {
        "source_hashes": {str(full_path): file_hash(full_path), str(sample_path): file_hash(sample_path), **diagnostic_sources},
        "full_result_audit": full_audit,
        "comparison_request_audit": {
            "verified_requests": len(trials), "trait_levels_delivered": True, "raw_strategy_prefixes": dict(Counter(
                next(iter(t["attempts"][0]["raw_response"].values()))["priority"].split(":")[0] for t in trials)),
            "prompt_tokens_min": min(t["attempts"][0]["metrics"]["prompt_eval_count"] for t in trials),
            "prompt_tokens_max": max(t["attempts"][0]["metrics"]["prompt_eval_count"] for t in trials),
            "context_capacity": 4096,
            "risk_strategy_validates_on_all_samples": all(validate_private({str(s["agent_id"]): {
                "priority": "risk", "memory": [], "observations": [], "movement": "continue"}}, [s["original_decision"]["observation"]]) for s in samples),
            "allowed_priority_count_histogram": dict(Counter(len(private_schema([s["original_decision"]["observation"]])["properties"][str(s["agent_id"])]["properties"]["priority"]["enum"]) for s in samples)),
        },
        "diagnostic_requests": len(diagnostic_rows),
        "screening": {variant: {"requests": len(rows), "strategy_counts": dict(Counter(r["validated_choice"]["priority"] for r in rows)),
            "cases": [{"scene_id": r["scene_id"], "repeat": r["repeat"], "strategy": r["validated_choice"]["priority"],
                       "target": r["validated_choice"]["final_target"]} for r in sorted(rows, key=lambda r: (r["scene_id"], r["repeat"]))]}
            for variant, rows in screening.items()},
        "neutral_prompt_trait_followup": {trait: [{"scene_id": r["scene_id"], "level": r["level"], "repeat": r["repeat"],
            "strategy": r["validated_choice"]["priority"], "target": r["validated_choice"]["final_target"]}
            for r in sorted(rows, key=lambda r: (r["repeat"], r["level"]))] for trait, rows in followup.items()},
        "candidate_scorer_sensitivity": sensitivity,
        "limitations": [
            "등급별 추가 진단은 성향마다 한 장면씩 확인한 제한된 시험이다.",
            "출력 예시 제거는 운영 코드에 적용하지 않았다.",
            "진단 프롬프트에서 전략이 다양해지거나 등급에 반응해도 현실의 성격·행동 타당성이 검증된 것은 아니다.",
            "경험 전략과 environment의 동등성은 저장된 고정 관측의 점수·목표 계산에 한정된다. 전체 대피의 동등성을 재실행해 검증한 것은 아니다.",
            "성향 비용 계수는 사전 정의된 모델 가정이다. 비용 변화로 인한 목표 차이를 LLM의 성향 이해로 간주하지 않는다.",
        ],
    }
    atomic_json(ROOT / "diagnosis_report.json", report)
    print(json.dumps({"full_result_audit": full_audit,
        "screening": {k: v["strategy_counts"] for k, v in report["screening"].items()},
        "followup": report["neutral_prompt_trait_followup"],
        "candidate_sensitivity": {t: {"count": sum(r["trait"] == t for r in sensitivity),
             "relative_cost_changed": sum(r["trait"] == t and r["relative_cost_changed"] for r in sensitivity),
             "target_changed": sum(r["trait"] == t and r["target_changed"] for r in sensitivity)}
             for t in {r["trait"] for r in sensitivity}}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
