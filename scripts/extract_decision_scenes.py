"""저장된 개인 판단에서 성향 비교 후보를 추출한다. 추론·대피 계산은 실행하지 않는다."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path


VERSION = "decision_scenes_v1"
TRAITS = {
    "risk_avoidance": "위험 회피",
    "crowd_avoidance": "혼잡 회피",
    "waiting_patience": "대기 인내",
    "exploration": "탐색 적극성",
    "social_following": "타인 추종성",
}
RULES = {
    "risk_avoidance": "두 경로 이상의 현재 위험 차이, 위험 관측 경로와 미관측 경로, 과거 위험 기억 또는 현재 위치의 위험. 대조는 모든 경로와 현재 위치의 연기·열이 관측상 정상인 경우만 포함.",
    "crowd_avoidance": "두 경로 이상의 현재 관측 인원 차이 또는 인원이 보이는 경로와 미관측 경로. 대조는 모든 경로에서 현재 관측 인원이 0인 경우만 포함.",
    "waiting_patience": "실제 대기 또는 관측된 정체가 있고 다른 경로나 허용된 wait 행동을 선택할 수 있는 경우. 대조는 대기·정체가 없는 복수 경로 장면.",
    "exploration": "복수 선택지 중 탐색 경계가 있거나 현재 확인된 경로와 미확인 경로가 함께 있는 경우. 대조는 모두 현재 확인된 비탐색 경로.",
    "social_following": "본인이 관측한 신선한 이동 흐름이 있고 경로별 일치 강도가 다른 경우. 대조는 유효한 양의 흐름 신호가 없는 복수 경로 장면이며, 사람이 없다는 뜻은 아님.",
}
EXCLUSIONS = {
    "invalid_record": "필수 판단·관측 구조가 없거나 값이 잘못됨",
    "non_model_source": "LLM 실응답·저장 응답 외의 기록(대체 규칙 포함)",
    "execution_constraint": "계단 내부 등 실행 제약이 있는 장면",
    "insufficient_choice": "복수 경로도, 현재 목표에서 대기할 선택도 없음",
    "duplicate_observation": "동일한 관측 스냅샷의 중복 기록",
}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def hazard(value):
    """불완전하거나 미관측인 위험을 정상으로 채우지 않는다."""
    if not isinstance(value, dict):
        return None
    smoke, heat = value.get("smoke"), value.get("heat")
    if smoke not in {"clear", "light", "dense", "opaque"} or heat not in {"normal", "warm", "hot"}:
        return None
    return smoke, heat


def exposed(value):
    return value is not None and value != ("clear", "normal")


def validate_record(row):
    if not isinstance(row, dict) or not isinstance(row.get("observation"), dict):
        return "invalid_record"
    o = row["observation"]
    required = {"agent_id", "time_s", "events", "floor", "phase", "profile", "familiarity",
                "current_target", "memory", "observations", "options", "local_hazard",
                "queue_wait_s", "allowed_movements", "private_knowledge"}
    if not required <= o.keys():
        return "invalid_record"
    if (not number(o["time_s"]) or o["time_s"] < 0 or not number(row.get("time_s"))
            or row["time_s"] != o["time_s"] or row.get("agent_id") != o["agent_id"]
            or not isinstance(o["agent_id"], (str, int)) or isinstance(o["agent_id"], bool)
            or not isinstance(o["current_target"], str)
            or not number(o["queue_wait_s"]) or o["queue_wait_s"] < 0):
        return "invalid_record"
    if any(not isinstance(o[k], list) for k in ("options", "memory", "observations", "events", "allowed_movements")):
        return "invalid_record"
    if (not isinstance(o["profile"], dict) or not isinstance(o["private_knowledge"], dict)
            or not isinstance(o["familiarity"], dict)):
        return "invalid_record"
    traits = o["profile"].get("traits")
    if not isinstance(traits, dict) or any(
        not isinstance(traits.get(t), dict) or traits[t].get("level") not in {"low", "normal", "high"}
        for t in TRAITS
    ):
        return "invalid_record"
    choice = row.get("model_choice")
    if not isinstance(choice, dict) or not {"priority", "memory", "observations", "movement"} <= choice.keys():
        return "invalid_record"
    ids = []
    for p in o["options"]:
        if (not isinstance(p, dict) or not isinstance(p.get("id"), str)
                or not isinstance(p.get("kind"), str) or type(p.get("state_is_current")) is not bool
                or not number(p.get("walking_s")) or p["walking_s"] < 0
                or "visible_people" not in p or "hazard" not in p
                or not isinstance(p.get("observation_ids"), list)):
            return "invalid_record"
        if p["visible_people"] is not None and (not number(p["visible_people"]) or p["visible_people"] < 0):
            return "invalid_record"
        for key in ("hazard", "past_state", "observed_flow"):
            if p.get(key) is not None and not isinstance(p[key], dict):
                return "invalid_record"
        ids.append(p["id"])
    if len(ids) != len(set(ids)):
        return "invalid_record"
    if any(row.get(key) == "fallback" for key in ("source", "decision_source")) or row.get("source") not in {"ollama_live", "ollama_cache"}:
        return "non_model_source"
    if o["phase"] == "on_stairs" or row.get("execution_constraint") or row.get("execution_source") == "stair_physical_constraint":
        return "execution_constraint"
    if o["phase"] not in {"walking", "queueing", "waiting"}:
        return "execution_constraint"
    can_wait = "wait" in o["allowed_movements"] and o["current_target"] in ids
    if len(ids) < 2 and not can_wait:
        return "insufficient_choice"
    return None


def classify(o, flow_ttl_s=3.0):
    options = o["options"]
    matches = {}

    def add(trait, role, reason, evidence, rank=1):
        matches[trait] = {"role": role, "reason": reason, "evidence": evidence, "rank": rank}

    if len(options) >= 2:
        current = {p["id"]: hazard(p["hazard"]) if p["state_is_current"] else None for p in options}
        known = {key: value for key, value in current.items() if value is not None}
        past = {p["id"]: hazard((p.get("past_state") or {}).get("hazard")) for p in options if not p["state_is_current"]}
        local = hazard(o["local_hazard"])
        risk_evidence = {"current": current, "past": past, "local": local}
        if len(set(known.values())) > 1:
            add("risk_avoidance", "candidate", "경로별 현재 관측 위험 차이", risk_evidence, 2)
        elif any(exposed(h) for h in known.values()) and len(known) < len(options):
            add("risk_avoidance", "candidate", "관측된 위험과 미관측 경로 사이의 선택", risk_evidence, 2)
        elif any(exposed(h) for h in past.values()):
            add("risk_avoidance", "candidate", "과거 위험 기억이 있는 선택(현재 위험으로 간주하지 않음)", risk_evidence)
        elif exposed(local) or any(exposed(h) for h in known.values()):
            add("risk_avoidance", "candidate", "위험 노출 맥락(경로 간 위험 차이는 미확인)", risk_evidence)
        elif len(known) == len(options) and all(h == ("clear", "normal") for h in known.values()) and local == ("clear", "normal"):
            add("risk_avoidance", "control", "모든 경로와 현재 위치에서 정상 연기·열 관측", risk_evidence, 0)

        people = {p["id"]: p["visible_people"] if p["state_is_current"] else None for p in options}
        counts = [value for value in people.values() if value is not None]
        if len(set(counts)) > 1:
            add("crowd_avoidance", "candidate", "경로별 현재 관측 인원 차이", people, 2)
        elif any(n > 0 for n in counts) and len(counts) < len(options):
            add("crowd_avoidance", "candidate", "인원이 보이는 경로와 인원 미관측 경로", people)
        elif len(counts) == len(options) and all(n == 0 for n in counts):
            add("crowd_avoidance", "control", "모든 경로에서 현재 관측 인원 0명", people, 0)

        frontiers = [p["id"] for p in options if p["kind"] == "frontier"]
        unknown = [p["id"] for p in options if not p["state_is_current"]]
        exploration = {"frontier_ids": frontiers, "not_current_ids": unknown,
                       "novelty": {p["id"]: p.get("novelty") for p in options}}
        if frontiers or 0 < len(unknown) < len(options):
            contrast = (0 < len(frontiers) < len(options)) or (0 < len(unknown) < len(options))
            add("exploration", "candidate", "탐색 경계 또는 확인·미확인 경로 사이의 선택", exploration, 2 if contrast else 1)
        elif not unknown:
            add("exploration", "control", "모든 선택지가 현재 확인된 비탐색 경로", exploration, 0)

        flows = {}
        for p in options:
            f = p.get("observed_flow") or {}
            age = o["time_s"] - f["observed_at_s"] if number(f.get("observed_at_s")) else None
            valid = (f.get("source") == "own_observed_movement" and age is not None
                     and 0 <= age <= flow_ttl_s and number(f.get("strength")))
            flows[p["id"]] = {"strength": max(0, min(1, f["strength"])) if valid else None,
                               "age_s": age, "source": f.get("source")}
        strengths = [f["strength"] or 0 for f in flows.values()]
        if max(strengths) > 0 and len(set(strengths)) > 1:
            add("social_following", "candidate", "본인이 관측한 이동 흐름의 경로별 일치 차이", flows, 2)
        elif not any(strengths):
            add("social_following", "control", "유효한 양의 이동 흐름 신호 없음(사람이 없다는 뜻 아님)", flows, 0)

    can_wait = "wait" in o["allowed_movements"] and any(p["id"] == o["current_target"] for p in options)
    waiting = o["queue_wait_s"] > 0 or o.get("wait_context_observed") is True
    patience = {"queue_wait_s": o["queue_wait_s"], "wait_context_observed": o.get("wait_context_observed"),
                "wait_allowed_at_current_target": can_wait, "option_count": len(options)}
    if waiting and (len(options) >= 2 or can_wait):
        add("waiting_patience", "candidate", "대기·정체 후 경로 유지·변경 또는 짧은 정지 선택", patience, 2 if o["queue_wait_s"] > 0 else 1)
    elif len(options) >= 2 and o["queue_wait_s"] == 0 and o.get("wait_context_observed") is False:
        add("waiting_patience", "control", "대기와 관측된 정체가 없는 복수 경로", patience, 0)
    return matches


def select_scenes(scenes, trait, role, limit, per_agent, min_gap_s):
    """결과 변화 여부를 보지 않고 근거 강도와 개인·시간 다양성으로 선택한다."""
    pool = [s for s in scenes if s["matches"].get(trait, {}).get("role") == role]
    counts, times, selected = Counter(), {}, []
    while pool and len(selected) < limit:
        pool.sort(key=lambda s: (counts[s["agent_id"]], -s["matches"][trait]["rank"],
                                 s["time_s"], str(s["agent_id"]), s["decision_index"]))
        item = pool.pop(0)
        aid = item["agent_id"]
        if counts[aid] >= per_agent or any(abs(item["time_s"] - t) < min_gap_s for t in times.get(aid, [])):
            continue
        selected.append(item["scene_id"])
        counts[aid] += 1
        times.setdefault(aid, []).append(item["time_s"])
    return selected


def analyze(data, *, limit=10, per_agent=2, min_gap_s=15.0, flow_ttl_s=3.0):
    if not isinstance(data, dict) or not isinstance(data.get("decisions"), list):
        raise ValueError("입력에는 decisions 배열이 있어야 합니다.")
    if limit < 1 or per_agent < 1 or not number(min_gap_s) or min_gap_s < 0 or not number(flow_ttl_s) or flow_ttl_s < 0:
        raise ValueError("표본 수·개인별 상한은 양수, 시간 기준은 유한한 0 이상이어야 합니다.")
    scenes, excluded, seen = [], [], set()
    for index, row in enumerate(data["decisions"]):
        reason = validate_record(row)
        if reason:
            excluded.append({"decision_index": index, "reason": reason})
            continue
        o = row["observation"]
        fingerprint = digest(o)
        if fingerprint in seen:
            excluded.append({"decision_index": index, "reason": "duplicate_observation"})
            continue
        seen.add(fingerprint)
        scenes.append({"scene_id": f"D{index:06d}", "decision_index": index,
                       "agent_id": o["agent_id"], "time_s": o["time_s"], "floor": o["floor"],
                       "phase": o["phase"], "option_count": len(o["options"]),
                       "observation_sha256": fingerprint, "matches": classify(o, flow_ttl_s)})
    selection, traits = {}, {}
    for trait, label in TRAITS.items():
        groups = {}
        for role in ("candidate", "control"):
            ids = select_scenes(scenes, trait, role, limit, per_agent, min_gap_s)
            groups[role] = {"available": sum(s["matches"].get(trait, {}).get("role") == role for s in scenes),
                            "selected": len(ids), "scene_ids": ids}
            for sid in ids:
                selection.setdefault(sid, []).append({"trait": trait, "role": role})
        traits[trait] = {"label": label, "criteria": RULES[trait], **groups}
    traits["overtaking_tendency"] = {"label": "추월 적극성", "status": "not_evaluated",
        "reason": "현재 의도적 추월 실행이 비활성화되어 직접 행동 비교 대상에서 제외. 성향의 무의미함이나 다른 판단에 대한 영향 부재를 뜻하지 않음."}
    samples = [{**s, "selected_for": selection[s["scene_id"]],
                "original_decision": data["decisions"][s["decision_index"]]}
               for s in scenes if s["scene_id"] in selection]
    report = {
        "schema_version": VERSION,
        "settings": {"per_trait_per_role": limit, "max_per_agent_per_trait_role": per_agent,
                     "min_same_agent_gap_s_per_trait_role": min_gap_s, "flow_ttl_s": flow_ttl_s},
        "total_decisions": len(data["decisions"]), "eligible_scenes": len(scenes),
        "matched_scenes": sum(bool(s["matches"]) for s in scenes), "selected_unique_scenes": len(samples),
        "exclusion_counts": dict(Counter(r["reason"] for r in excluded)),
        "exclusion_labels": EXCLUSIONS, "excluded_records": excluded, "traits": traits,
        "limitations": [
            "후보 추출 결과이며 성향 효과나 통계적 유의성을 검증한 결과가 아니다.",
            "대조 장면은 신호가 없거나 관측상 정상인 별도 장면이다. 인과 비교는 같은 원본 장면을 복제해 한 성향만 바꾸는 후속 실험에서 수행해야 한다.",
            "미관측·오래된 정보는 현재 안전·인원 0으로 취급하지 않는다. 이동 흐름 유효 시간은 분석 설정값이다.",
            "후보는 실제 경로 변경 여부나 모델의 성향 언급으로 선별하지 않는다. LLM 전략·코드 목표·실행 목표는 원본에 분리 보존한다.",
            "표본 선택은 성향·후보/대조별 개인 수와 시간 간격을 제한한 결정적 목적 표집이다. 대표 표본이나 독립 표본을 보장하지 않으며 같은 장면이 여러 성향에 포함될 수 있다.",
            "저장 응답은 관측 장면으로 사용할 수 있지만 독립 재추론 반복으로 세지 않는다. 원본 정책·모델을 현재 코드로 재검증하거나 재현한 결과가 아니다.",
        ],
    }
    return report, scenes, samples


def write_outputs(input_path, output_dir, **settings):
    input_path, output_dir = Path(input_path), Path(output_dir)
    # 새 전용 디렉터리에만 쓴다. 입력·활성 결과·기존 분석 결과를 덮어쓰지 않는다.
    if output_dir.exists():
        raise ValueError("출력 경로가 이미 있습니다. 새 분석 디렉터리를 지정하세요.")
    raw = input_path.read_bytes()
    source_hash = hashlib.sha256(raw).hexdigest()
    data = json.loads(raw)
    del raw
    report, scenes, samples = analyze(data, **settings)
    report["source"] = {"path": str(input_path.resolve()), "sha256": source_hash,
                        "run_metadata": {k: data[k] for k in ("schema_version", "scenario_hash", "input_config_sha256", "implementation_sha256", "computation") if k in data}}
    report["extractor_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    report["created_at_utc"] = datetime.now(timezone.utc).isoformat()
    output_dir.mkdir(parents=True, exist_ok=False)
    for name, content in (("report.json", report), ("scenes.json", scenes),
                          ("samples.json", {"schema_version": VERSION, "source": report["source"], "samples": samples})):
        (output_dir / name).write_text(json.dumps(content, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    selected = {s["scene_id"]: s["selected_for"] for s in samples}
    with (output_dir / "scenes.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(["장면 ID", "원본 판단 인덱스(0부터)", "인물 번호", "시각(초)", "층", "상태", "선택지 수", "성향", "구분", "선정 근거", "표본 선정", "LLM 전략", "코드 목표", "실행 목표"])
        for s in scenes:
            row = data["decisions"][s["decision_index"]]
            for trait, match in s["matches"].items():
                chosen = {"trait": trait, "role": match["role"]} in selected.get(s["scene_id"], [])
                writer.writerow([s["scene_id"], s["decision_index"], s["agent_id"], s["time_s"], s["floor"], s["phase"], s["option_count"],
                                 TRAITS[trait], "후보" if match["role"] == "candidate" else "대조", match["reason"], "선정" if chosen else "",
                                 row["model_choice"]["priority"], row.get("final_target"), row.get("executed_target")])
    return report


def main():
    parser = argparse.ArgumentParser(description="기존 결과에서 성향별 비교 후보·대조 장면을 추출합니다. LLM·FDS·대피 계산은 실행하지 않습니다.")
    parser.add_argument("--input", type=Path, default=Path("output/gaehwasan/results.json"), help="원본 결과 JSON")
    parser.add_argument("--output-dir", type=Path, help="새 분석 디렉터리(기존 경로 사용 불가)")
    parser.add_argument("--per-trait", type=int, default=10, help="성향별 후보·대조 각각의 최대 표본 수")
    parser.add_argument("--max-per-agent", type=int, default=2, help="성향·후보/대조별 한 사람의 최대 표본 수")
    parser.add_argument("--min-gap-s", type=float, default=15.0, help="같은 그룹·인물 표본의 최소 시각 간격")
    parser.add_argument("--flow-ttl-s", type=float, default=3.0, help="본인 관측 이동 흐름의 유효 시간(초)")
    args = parser.parse_args()
    output = args.output_dir or Path("output/analysis/decision_scenes") / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    try:
        report = write_outputs(args.input, output, limit=args.per_trait, per_agent=args.max_per_agent,
                               min_gap_s=args.min_gap_s, flow_ttl_s=args.flow_ttl_s)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"분석 실패: {exc}\n")
    print(f"분석 완료: {output}")
    print(f"전체 판단 {report['total_decisions']}개 · 비교 가능 {report['eligible_scenes']}개 · 선정 표본 {report['selected_unique_scenes']}개")
    for trait in TRAITS:
        t = report["traits"][trait]
        print(f"{t['label']}: 후보 {t['candidate']['available']}개(선정 {t['candidate']['selected']}개), 대조 {t['control']['available']}개(선정 {t['control']['selected']}개)")


if __name__ == "__main__":
    main()
