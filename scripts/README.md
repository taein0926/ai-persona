# 현재 도구

앱 소스는 `src`, 웹 화면은 `frontend`, 회귀 검사는 `tests`에 있습니다.

- **실행 데이터 묶음**: `runtime_data.py`의 `pack`·`install`·`verify`. 현재 결과와 원본 해시를 검사합니다.
- **시뮬레이션 실행·재생**: `run_station_simulation.py`로 개화산역 대피 계산을 실행하고, `build_saved_run_replay.py`로 저장 실행용 압축 재생 자료를 생성·검증합니다.
- **지도·초기 입력**: `build_gaehwasan.py`, `prepare_station_connections.py`, `prepare_private_profiles.py`, `prepare_stair_offset_30m_100.py`(계단 입구 30m 이격 100명 배치).
- **50·100·200명 사전 입력**: `prepare_population_200.py`는 기존 100명 원본·초기값·배치·성향을 유지하고 NVIDIA Nemotron 원본 100명을 추가해 200명 입력을 준비·검증합니다(`--verify-only` 지원). `prepare_normal_population_200.py`는 20–89세 절단 정규분포·균형 성비 200명 표본(`200_normal_evac`)과 문헌 기반 이동속도(`evacuation_speed_v1`)를 생성하며, `refine_normal_population_200.py`는 역 친숙도(`metro_residence_context_v1`)와 `full_persona_v4` Z-score 상대평가 등급을 반영합니다.
- **계단 앞 화재 FDS**: `stair_fire_fds.py`의 `prepare`·`finish`. `configs/scenarios/gaehwasan_stair_fire.json`을 기존 지도에 조합해 새 폴더에서 계산하며 활성 결과는 교체하지 않습니다.
- **결과 감사·검증**: `audit_private_result.py`, `inspect_private_result.py`, `audit_movement_recurrence.py`, `audit_native_stair_entries.py`, `audit_portal_boundaries.py`, `verify_fds_station.py`, `verify_movement_stalls.py`, `verify_connector_approaches.py`, `check_result_retention.cjs`.
- **성향 비교 장면 추출·비교**: `extract_decision_scenes.py`, `compare_decision_traits.py`.
- **화면 Playwright 검증**: `verify_private_ui.cjs`, `verify_trait_filters.cjs`, `verify_station_ready.cjs`, `verify_saved_replay.cjs`, `verify_history_panel.cjs`, `verify_run_replay.cjs`.
- **정적 Pages 배포·보안 검사**: `prepare_pages_replay.py`, `build_pages.py`, `check_pages_security.py`, `final_result.py`. `prepare_pages_replay.py`로 특정 실행을 `runtime/pages/` 공개 재생 묶음으로 내보내고(`--append-to`로 보조 인원 재생 자료 추가), GitHub Actions가 이를 검증해 공개 정적 페이지를 생성합니다.

## 시설 입구 장기 정체 검사

```powershell
python scripts/verify_connector_approaches.py <결과.json> --output <새 보고서.json>
```

모든 시설 진입점 0.75m 이내에서 30초 이상 위치 변화가 0.25m 이내인 보행·진입 대기를 기록하고, 종료까지 남아 있으면 종료 코드 1을 반환합니다. 원본 결과나 기존 보고서를 덮어쓰지 않습니다.

## 성향 비교 장면 추출·비교

`extract_decision_scenes.py`는 저장된 판단에서 성향별 후보·대조 장면을 추출하며 추론이나 대피 계산을 실행하지 않습니다.

```powershell
docker compose exec -T app python scripts/extract_decision_scenes.py --input output/gaehwasan/results.json
```

`compare_decision_traits.py`는 추출된 `samples.json`의 `selected_for` 성향을 한 번에 하나씩 낮음·보통·높음으로 변경해 새 LLM 판단을 비교합니다(명시적 실행 시에만 추론 요청).
