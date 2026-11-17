"""선정된 고정 관측에서 성향 하나씩 개입하여 실제 로컬 LLM 판단을 비교한다."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

from persona_evac.agent_policy import POLICY_HASH
from persona_evac.integration.private_strategy import resolve_private
from persona_evac.llm.ollama import LocalOllama, atomic_json
from persona_evac.llm.private_decisions import PROMPT, private_schema, project_private, validate_private

LEVELS = ("low", "normal", "high")
LABELS = {"risk_avoidance": "위험 회피", "crowd_avoidance": "혼잡 회피",
          "waiting_patience": "대기 인내", "exploration": "탐색 적극성", "social_following": "타인 추종성"}
CATEGORIES = {"target_changed": "이동 목표 변화", "strategy_only": "전략 변화·목표 동일",
              "intent_or_evidence_only": "이동 의도·참조 근거만 변화", "unchanged": "동일", "incomplete": "미완료"}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def intervene(observation, trait, level):
    if trait not in LABELS or level not in LEVELS:
        raise ValueError("지원하지 않는 성향 또는 등급입니다.")
    changed = deepcopy(observation)
    changed["profile"]["traits"][trait]["level"] = level
    check = deepcopy(changed)
    check["profile"]["traits"][trait]["level"] = observation["profile"]["traits"][trait]["level"]
    if check != observation:
        raise ValueError("선택한 등급 외의 입력이 변경되었습니다.")
    return changed


def choice_signature(choice):
    # 참조 배열의 순서는 행동 차이로 세지 않는다.
    return {"priority": choice["priority"], "movement": choice["movement"],
            "memory": sorted(choice["memory"]), "observations": sorted(choice["observations"])}


def category(rows):
    if len(rows) != 3 or any(row.get("status") != "success" for row in rows):
        return "incomplete"
    if len({row["choice"]["final_target"] for row in rows}) > 1:
        return "target_changed"
    if len({row["choice"]["model_choice"]["priority"] for row in rows}) > 1:
        return "strategy_only"
    if len({digest(choice_signature(row["choice"]["model_choice"])) for row in rows}) > 1:
        return "intent_or_evidence_only"
    return "unchanged"


def make_tasks(samples, rounds):
    tasks = []
    pair_index = 0
    for sample in samples:
        for selected in sample["selected_for"]:
            for repeat in range(rounds):
                offset = (pair_index + repeat) % 3
                for level in LEVELS[offset:] + LEVELS[:offset]:
                    tasks.append({"trial_id": f"{sample['scene_id']}__{selected['trait']}__r{repeat + 1}__{level}",
                                  "scene_id": sample["scene_id"], "trait": selected["trait"], "role": selected["role"],
                                  "repeat": repeat + 1, "level": level})
            pair_index += 1
    return tasks


def run_trial(task, sample, directory):
    destination = directory / "trials" / f"{task['trial_id']}.json"
    if destination.exists():
        saved = json.loads(destination.read_text(encoding="utf-8"))
        if saved.get("task") != task:
            raise ValueError("저장된 추론과 요청 조건이 다릅니다.")
        # 재개는 완료 호출을 다시 세지 않는다. 실패도 별도 기록으로 유지한다.
        return saved
    original = sample["original_decision"]["observation"]
    observation = intervene(original, task["trait"], task["level"])
    body = [project_private(observation)]
    result = {"task": task, "status": "failed", "observation_sha256": digest(observation),
              "projected_input_sha256": digest(body), "attempts": []}
    local = LocalOllama()
    local.settings["num_ctx"] = 4096
    for attempt in range(2):
        record = {"attempt": attempt + 1}
        try:
            raw, metrics = local.generate(PROMPT, body, private_schema([observation]), 768, prompt_batch_size=512)
            record.update(raw_response=raw, metrics=metrics)
            choice = validate_private(raw, [observation])[0]
            record["status"] = "success"
            result.update(status="success", choice=choice)
        except Exception as exc:
            record.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        result["attempts"].append(record)
        if result["status"] == "success":
            break
    local.client.close()
    atomic_json(destination, result)
    return result


def summarize(samples, trials, rounds):
    lookup = {(t["task"]["scene_id"], t["task"]["trait"], t["task"]["repeat"], t["task"]["level"]): t for t in trials}
    pairs = []
    for sample in samples:
        original = sample["original_decision"]
        base = original["observation"]
        for selected in sample["selected_for"]:
            trait = selected["trait"]
            per_round = []
            for repeat in range(1, rounds + 1):
                rows = [lookup.get((sample["scene_id"], trait, repeat, level), {"status": "missing"}) for level in LEVELS]
                item = {"repeat": repeat, "category": category(rows), "levels": {}}
                for level, row in zip(LEVELS, rows):
                    if row["status"] != "success":
                        item["levels"][level] = {"status": row["status"]}
                        continue
                    c = row["choice"]
                    # 두 경로는 진단용: 성향 비용 또는 LLM 선택 중 한쪽을 고정한다.
                    fixed_cost = intervene(base, trait, "normal")
                    fixed_choice = intervene(base, trait, level)
                    item["levels"][level] = {
                        "status": "success", "priority": c["model_choice"]["priority"],
                        "movement": c["model_choice"]["movement"], "model_choice": choice_signature(c["model_choice"]),
                        "resolved_target": c["final_target"],
                        "target_with_normal_trait_cost": resolve_private(fixed_cost, c["model_choice"])[0],
                        "target_with_original_model_choice": resolve_private(fixed_choice, original["model_choice"])[0],
                    }
                if item["category"] != "incomplete":
                    values = list(item["levels"].values())
                    item["strategy_changed"] = len({v["priority"] for v in values}) > 1
                    item["movement_changed"] = len({v["movement"] for v in values}) > 1
                    item["model_choice_target_effect_at_normal_cost"] = len({v["target_with_normal_trait_cost"] for v in values}) > 1
                    item["cost_target_effect_with_original_choice"] = len({v["target_with_original_model_choice"] for v in values}) > 1
                per_round.append(item)
            complete = all(r["category"] != "incomplete" for r in per_round)
            signatures = [digest({level: {key: values.get(key) for key in ("priority", "movement", "resolved_target")}
                                  for level, values in r["levels"].items()}) for r in per_round]
            repeatable = complete and len(set(signatures)) == 1
            pair = {"scene_id": sample["scene_id"], "agent_id": base["agent_id"], "time_s": base["time_s"],
                    "floor": base["floor"], "trait": trait, "role": selected["role"],
                    "original_level": base["profile"]["traits"][trait]["level"],
                    "original_priority": original["model_choice"]["priority"],
                    "original_resolved_target": original["final_target"], "original_executed_target": original.get("executed_target"),
                    "complete": complete, "repeatable_strategy_movement_target": repeatable,
                    "category": per_round[0]["category"] if complete and len({r["category"] for r in per_round}) == 1 else "incomplete" if not complete else "variable",
                    "any_target_changed": any(r["category"] == "target_changed" for r in per_round),
                    "rounds": per_round}
            pairs.append(pair)
    groups = []
    for trait, label in LABELS.items():
        for role in ("candidate", "control"):
            group = [p for p in pairs if p["trait"] == trait and p["role"] == role]
            groups.append({"trait": trait, "label": label, "role": role, "count": len(group),
                           "categories": dict(Counter(p["category"] for p in group)),
                           "repeatable_count": sum(p["repeatable_strategy_movement_target"] for p in group),
                           "any_target_changed": sum(p["any_target_changed"] for p in group),
                           "stable_target_changed": sum(p["repeatable_strategy_movement_target"] and p["category"] == "target_changed" for p in group)})
    return {"pairs": pairs, "groups": groups,
            "total_pairs": len(pairs), "complete_pairs": sum(p["complete"] for p in pairs),
            "categories": dict(Counter(p["category"] for p in pairs)),
            "repeatable_count": sum(p["repeatable_strategy_movement_target"] for p in pairs),
            "successful_trials": sum(t["status"] == "success" for t in trials),
            "failed_trials": sum(t["status"] != "success" for t in trials),
            "actual_requests": sum(len(t["attempts"]) for t in trials),
            "limitations": [
                "이동 목표는 현재 코드의 resolve_private 출력이다. 물리 엔진·후속 경로 보정·실제 궤적은 재실행하지 않았다.",
                "온도 0·고정 시드에서 새 요청을 반복했다. 반복은 실행 일관성 점검이며 독립 확률 표본 또는 통계적 유의성 검정이 아니다.",
                "전략만 변화는 전략이 달라져도 목표가 같은 범주이며 이동 의도·참조 근거도 함께 달라질 수 있다.",
                "원본 LLM 선택 고정 및 성향 비용 보통 고정 결과는 코드상 분리 진단이다. 두 효과를 더하거나 사람 행동의 인과 효과로 해석하지 않는다.",
                "반복 간 전략·이동 의도·목표가 달라진 장면은 성향 효과와 실행 변동을 분리해 해석해야 한다.",
                "원본 저장 응답을 실험 반복으로 재사용하지 않았다. 재개 시 완료된 호출 기록은 새 반복으로 세지 않는다.",
            ]}


def write_report(directory, report):
    atomic_json(directory / "report.json", report)
    with (directory / "comparisons.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["장면", "인물", "시각(초)", "층", "성향", "구분", "반복", "비교 결과", "반복 일관성", "등급", "LLM 전략", "이동 의도", "계산된 이동 목표", "성향 비용 보통 고정 목표", "원본 LLM 선택 고정 목표"])
        for p in report["pairs"]:
            for r in p["rounds"]:
                for level, v in r["levels"].items():
                    writer.writerow([p["scene_id"], p["agent_id"], p["time_s"], p["floor"], LABELS[p["trait"]],
                                     "후보" if p["role"] == "candidate" else "대조", r["repeat"], CATEGORIES[r["category"]],
                                     "일치" if p["repeatable_strategy_movement_target"] else "변동 또는 미완료", level,
                                     v.get("priority"), v.get("movement"), v.get("resolved_target"),
                                     v.get("target_with_normal_trait_cost"), v.get("target_with_original_model_choice")])


def main():
    parser = argparse.ArgumentParser(description="선정 장면에서 성향별 세 등급을 실제 로컬 LLM으로 비교합니다.")
    parser.add_argument("--input", type=Path, required=True, help="추출한 samples.json")
    parser.add_argument("--output-dir", type=Path, required=True, help="별도 비교 결과 디렉터리")
    parser.add_argument("--rounds", type=int, default=2, help="같은 조건의 새 요청 반복 횟수")
    parser.add_argument("--workers", type=int, default=2, help="독립 요청 동시 실행 수")
    parser.add_argument("--resume", action="store_true", help="완료 호출을 보존하고 중단 지점부터 재개")
    args = parser.parse_args()
    if args.rounds < 2 or not 1 <= args.workers <= 2:
        parser.error("반복은 2회 이상, 동시 실행 수는 1~2여야 합니다.")
    data = json.loads(args.input.read_text(encoding="utf-8"))
    samples = data["samples"]
    local = LocalOllama()
    local.settings["num_ctx"] = 4096
    for sample in samples:
        row = sample["original_decision"]
        if digest(row["observation"]) != sample["observation_sha256"]:
            raise ValueError("선정 표본의 관측 해시가 다릅니다.")
        if row["policy_hash"] != POLICY_HASH or row["model_digest"] != local.digest:
            raise ValueError("저장 당시 정책·모델과 현재 설정이 다릅니다.")
        if resolve_private(row["observation"], row["model_choice"])[0] != row["final_target"]:
            raise ValueError("저장 당시 이동 목표가 재현되지 않습니다.")
    signatures = {"samples_sha256": file_hash(args.input), "policy_hash": POLICY_HASH,
                  "code_sha256": {str(p): file_hash(p) for p in (Path(__file__), Path(resolve_private.__code__.co_filename),
                          Path(project_private.__code__.co_filename), Path(LocalOllama.generate.__code__.co_filename))},
                  "settings": local.settings, "rounds": args.rounds, "workers": args.workers,
                  "prompt_batch_size": 512, "prompt_sha256": hashlib.sha256(PROMPT.encode()).hexdigest()}
    local.client.close()
    directory = args.output_dir
    if directory.exists():
        if not args.resume:
            parser.error("기존 디렉터리는 덮어쓰지 않습니다. 새 경로나 --resume을 사용하세요.")
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        if manifest["signatures"] != signatures:
            raise ValueError("재개할 실행의 입력·코드·모델·설정이 다릅니다.")
    else:
        directory.mkdir(parents=True)
        atomic_json(directory / "manifest.json", {"signatures": signatures, "created_at_utc": datetime.now(timezone.utc).isoformat(),
                    "source": data["source"], "method": "관측 고정·한 성향의 등급만 개입·응답 캐시 없는 새 요청"})
    tasks = make_tasks(samples, args.rounds)
    by_id = {s["scene_id"]: s for s in samples}
    trials = []
    started = time.perf_counter()
    print(f"비교 시작: {len(samples)}개 장면, {len(tasks)}회 판단 요청", flush=True)
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = [executor.submit(run_trial, task, by_id[task["scene_id"]], directory) for task in tasks]
        for future in as_completed(futures):
            trials.append(future.result())
            if len(trials) % 10 == 0 or len(trials) == len(tasks):
                progress = {"completed": len(trials), "total": len(tasks), "failed": sum(t["status"] != "success" for t in trials),
                            "elapsed_s": round(time.perf_counter() - started, 1)}
                atomic_json(directory / "progress.json", progress)
                print(f"진행 {progress['completed']}/{progress['total']} · 실패 {progress['failed']} · 경과 {progress['elapsed_s']}초", flush=True)
    report = summarize(samples, trials, args.rounds)
    report["signatures"] = signatures
    report["wall_s_this_invocation"] = round(time.perf_counter() - started, 3)
    write_report(directory, report)
    print(f"비교 완료: {directory} · 분류 {report['categories']}", flush=True)
    if report["failed_trials"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
