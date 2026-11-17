# 실행·재생·분석 도구

최종 결과와 복원은 [보존 안내](../docs/final-result.md), 기존 비교 실험은 [분석 안내](../docs/analysis/README.md)를 따릅니다.

- `runtime_data.py`: 분할 실행 데이터 묶음의 검증·복원·생성. 최종 결과 해시가 다르면 중단합니다.
- `build_pages.py`, `check_pages_security.py`: 저장 결과만 내보내고 공개 파일과 비밀정보를 검사합니다.
- `build_gaehwasan.py`, `measure_station_layout.py`, `prepare_station_connections.py`, `prepare_private_profiles.py`: 기존 지도·입력 준비 도구입니다.
- `prepare_gas_fds.py`, `finish_gas_fds.py`, `activate_gas_fds.ps1`, `verify_fds_station.py`: 가스 FDS 처리 도구입니다. 새 계산은 별도로 명시할 때만 수행합니다.
- `extract_decision_scenes.py`, `compare_decision_traits.py`, `render_trait_comparison.py`: 고정 장면 추출·성향별 판단 비교·HTML 보고서 생성입니다.
- `verify_*.cjs`: 화면 기능별 검증입니다. Python 회귀 검사는 `tests`에 있습니다.

가스 도입 전 FDS 처리·과거 변경 전 코드·삭제된 중간 산출물에 의존하는 도구 14개와 이전 조사 자료 3개를 공개본에서 정리했습니다. 보존 원본 실행과 그 안의 입력·소스·검증 근거는 유지합니다.
