# 프리비즈 공통 공간 처리 검토

## 실제 실패에서 확인한 책임 경계

5초 시나리오에서 민아가 복도 시작점에서 닫힌 문까지 뛴다. 프리비즈 작업 `f8f6e0bc`는 원문에서 달리기를 추출했고 설계·실행 트랙에도 `run`과 문 ID가 들어갔다. 문 모델의 기준점은 시작점에서 4m 떨어져 있었다. 충돌 검사는 문 기준점을 도착 좌표로 쓰는 경로를 `detour_route_unresolved`로 기록했고, 실행 트랙의 종점을 시작 좌표로 돌렸다. 설계 추적표는 트랙이 있으므로 `represented`였지만, 이동 검증은 계획 이동 거리 0m를 확인해 렌더링을 차단했다. Gemma의 구간 보정도 실행 스키마 검사를 통과하지 못했다. 최종 영상은 제출되지 않았다.

같은 문을 대상으로도 문 앞에서 멈추기, 손잡이 잡기, 열린 문을 통과하기에는 각각 다른 목적지가 필요하다. 필요한 관계를 행동 설계에서 명시하고, 객체 기준점·장애물 형상·접근 가능한 목적지를 별도 필드와 데이터로 관리한다. 이번 작업에서는 사례별 접근점 실험을 되돌렸다.

## 기존 경로와 분류

| 코드 영역 | 현재 보정과 발생 이유 | 제안 |
| --- | --- | --- |
| [공통 장면 어댑터](../ai_video/video_higgsfield_jutsu/python_backend/scene/common_scene_adapter.py#L325), [정규화](../ai_video/video_higgsfield_jutsu/python_backend/scene/canonical_scene.py#L110), [복구](../ai_video/video_higgsfield_jutsu/python_backend/scene/scene_recovery.py) | JSON 누락, 상대 대상과 좌표 불일치, 각도 누락을 메운다. 일부 경로는 목적지를 확인할 수 없으면 이동을 정지 상태로 대체한다. | 설계 스키마에 행동 주체·대상·종료 관계·시간 출처를 명시한다. 목적지 미확인은 실행 상태에 남기고 원래 행동 ID와 의도는 유지한다. 기존 저장 작업의 읽기 호환은 별도로 유지한다. |
| [장소 프리셋](../ai_video/video_higgsfield_jutsu/python_backend/layout/space_layout.py#L12), [상황별 어댑터 호출](../ai_video/video_higgsfield_jutsu/python_backend/scene/common_scene_adapter.py#L569) | 회의실, 사무실, 카페, 주방, 상점, 공원, 교차로, 행사장, 지하철 배치를 개별 함수가 보정한다. 통합 프리셋은 첫 인물 기준으로 가구를 배치하며 한 장면·한 장소 조건을 확인한다. | 가구 배치·통로·보행면·차로·대기 구역을 장소 템플릿 데이터로 제공한다. 인물을 확정된 장소에 배치한다. 템플릿이 주도하던 행동 추가와 카메라 수정은 의도·연출 단계로 옮긴다. |
| [소품 형상과 앵커](../ai_video/video_higgsfield_jutsu/python_backend/resources/scene_props.py#L487), [초기 착석과 집기](../ai_video/video_higgsfield_jutsu/python_backend/layout/initial_seating.py#L67), [지지면과 지형](../ai_video/video_higgsfield_jutsu/python_backend/scene/scene_state.py#L309) | 의자·소파·침대 지지면, 손잡이·버튼·선반, 좌석 배치, 바닥과 경사를 계산한다. 형상은 재사용되지만 행동별로 다시 계산하는 곳이 있다. | 객체 인스턴스에 지지면·접촉점·접근 영역·유효 방향·점유 상태를 기록한다. 기존 근사 형상과 앵커 카탈로그를 입력으로 쓴다. 접촉과 프레임별 관절 계산은 실행기에 둔다. |
| [상대 위치와 종점 재계산](../ai_video/video_higgsfield_jutsu/python_backend/scene/scene_relations.py#L1015), [충돌·우회](../ai_video/video_higgsfield_jutsu/python_backend/scene/scene_execution_links.py#L667), [배경 침범](../ai_video/video_higgsfield_jutsu/python_backend/scene/scene_background.py#L87) | 여러 단계에서 위치를 계산한다. 충돌 처리 내부에도 가구, 차로, 소품 집기, 정지, 옆을 지나가기 관련 조건이 있다. 성립하지 않는 이동은 시작 좌표로 되돌아갈 수 있다. | 접근 영역에서 후보 목적지를 구하고 하나의 경로 탐색기와 검증기로 평가한다. 종료 관계, 최소 진행, 접근 방향, 충돌 여유, 동작 시간, 다음 동작의 시작 조건을 함께 확인한다. 후보가 없으면 실행 불가 사유를 반환한다. |
| [관계·부착·운전 조작](../ai_video/video_higgsfield_jutsu/python_backend/scene/scene_execution_links.py#L75), [상태 보정](../ai_video/video_higgsfield_jutsu/python_backend/scene/scene_correction.py#L29), [소유권 보정](../ai_video/video_higgsfield_jutsu/python_backend/previs/ownership_repair.py#L10) | 착석·거치·소지·탑승 관계와 운전 조작을 복원한다. 같은 부모를 따라 움직이는 객체와 손에 든 소품은 일반 보행 장애물과 처리가 다르다. | 접촉·지지·부착·소유를 시간 구간별 관계 데이터로 관리한다. 이동 좌표계 변환, 소유 이전과 해제, 조작 관절 등 실제 실행 차이는 별도 동작 구현으로 둔다. |
| [차량·보행자·열차](../ai_video/video_higgsfield_jutsu/python_backend/layout/intersection_layout.py#L18), [차량 시점](../ai_video/video_higgsfield_jutsu/python_backend/layout/vehicle_motion.py#L28), [승강장 전환](../ai_video/video_higgsfield_jutsu/python_backend/layout/subway_layout.py#L168) | 차로 추종이나 문 개폐, 움직이는 열차와 승객의 좌표계 전환에는 별도 시간·운동 제약이 있다. | 보행·차로·승강장 연결에 공통 영역 인터페이스를 쓴다. 신호나 개폐에 따른 통과 조건을 데이터로 표현한다. 차량 회전 반경과 이동 플랫폼의 좌표계 전환 같은 물리 제약은 별도 모델로 유지한다. |
| [카메라와 구도](../ai_video/video_higgsfield_jutsu/python_backend/resources/scene_runtime.py#L997), [연출 구간 보정](../ai_video/video_higgsfield_jutsu/python_backend/previs/quality_control.py#L172) | 카메라를 만들거나 응시·구도 조건을 보정한다. 자세와 구도도 개별 재설계 경로를 가진다. | 확정된 이동·접촉을 카메라 입력으로 사용한다. 구도 실패는 카메라를 조정하거나 해당 구도만 재설계한다. 변경이 요구될 때에는 관련 행동 ID와 전·후 상태를 비교한다. |
| [배경 가이드](../ai_video/video_higgsfield_jutsu/python_backend/spatial/spatial_guide_generation.py#L265), [부분 장소 확장](../ai_video/video_higgsfield_jutsu/python_backend/video/location_background.py#L28) | 영상 생성 전에 첨부된 배경의 구조와 가구 배치를 이미지 생성·검증에 전달한다. 사진의 장면 구성과 물리적인 통과 가능성이 다른 문제다. | 프리비즈 전에 배경이 있으면 공간 구조 근거로 사용한다. 나중에 첨부한 배경은 기존 동선과 접촉이 들어맞는지 확인한 뒤 시작 구도에 반영한다. 맞지 않는 경우 해당 장소와 관련 동선만 다시 설계한다. |

## 제안하는 공통 인터페이스

1. **확정 공간 데이터**에 장소 ID와 버전, 좌표계, 관측 및 추정 근거, 이동 가능 면, 장애물, 접근 영역, 접촉점, 통과 영역을 둔다. 접근 영역은 객체별 좌표 두세 개로 고정할 필요 없이 객체 형상과 접근 방향에 따라 만들 수 있다. 문·게이트·승강장 연결은 상태에 따라 달라지는 공간 연결로 표현한다.
2. **Gemma 설계 데이터**에는 행동 ID, 주체, 대상, 행동 유형, 목적, 공간 관계, 방향, 시작·종료 시간, 종료 상태를 둔다. 종료 관계는 `near`, `on`, `reach`, `inside`, `through`, `beyond`처럼 서로 다른 후보 생성 규칙에 대응한다. 시나리오 원문과 발화·카메라 의도를 그대로 보존한다. 사용자가 직접 지정한 좌표와 시스템 초안으로 생성한 좌표를 구별한다.
3. **공간 해석·경로 탐색**은 관계에 맞는 후보를 생성한 후 기존 배치 잠금, 거리·방향, 객체 상태, 충돌 여유, 경로 길이와 시간으로 검증한다. 직선 우선 검색 후 여러 장애물을 우회할 수 있는 경로 탐색을 적용한다. 첫 적용은 평면 보행이며 단차·움직이는 장애물·차량은 후속 검증에서 확장한다. [프로토타입 경로](../ai_video/video_higgsfield_jutsu/python_backend/previs/space_prototype/space.py#L59)는 직교 장애물과 평면 이동의 검증에 쓸 수 있다.
4. **실행과 검증**에서는 같은 행동 ID에 목표 관계, 선택된 접근점, 경로, 실패 사유, 계획·실측 시작과 종료 상태를 기록한다. 경로가 없으면 `no_reachable_destination`, 목표 관계가 모호하면 `unresolved_goal_relation`, 시간이 부족하면 `insufficient_time`처럼 원인을 구별한다. 대상·시간·카메라 가운데 실패 항목만 재설계 대상으로 전달한다. 기존 충돌 검사와 좌표 이동 실측을 통과한 뒤 승인하도록 한다.

## 수정 범위 결정 기준

- 첫 변경은 공간 데이터와 목표 관계 계약을 만들고, 현재 결정 결과와 비교 가능한 공통 목적지 해석을 도입하는 범위가 적합하다. 문 앞 도착·닫힌 문 통과·열린 곳 통과·가구 앞 정지·접촉 후 이탈을 같은 해석기로 비교한다.
- 다음 변경은 기존 장소 배치의 형상·앵커·관계를 데이터로 옮기는 범위다. 거실, 긴 통로, 가구가 배치된 공간에서 동일 설계를 재생하고 도착 관계, 장애물 침범, 이동 거리, 동선·카메라 연속성, 실행 시간, 필수 행동 보존을 확인한다.
- 운영 경로에서 단계별 좌표 덮어쓰기 제거는 비교 검증 후 진행한다. 물리 실행 특수성, 외부 API 호환, 렌더 안전 검사와 작업 재개 처리를 유지한다.
