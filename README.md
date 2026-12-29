# agent-harness v2

AI 코딩 에이전트 여러 개가 계획, 구현, 검증을 나눠 맡고 사람은 결정만 하도록 돕는 하네스다.

지금은 만드는 중이다. 작업을 워커에게 맡기고, 다른 세션으로 검증하고, 위험도를 매기고, 명령을 실행 전에 검사하는 데까지 있다. 실행 전 검사는 프로젝트마다 직접 켜야 동작한다.

## 왜 만드나

에이전트 하나에게 일을 맡기는 것은 쉽다. 여러 개를 함께 굴리면 다른 문제가 생긴다.

- 대화가 끊기면 어디까지 했는지 잊는다.
- 자기가 만든 것을 자기가 검증하면 잘못을 놓친다.
- 위험한 명령을 막으려다 보면 사람이 하루 종일 확인 창을 누르게 된다.

v2는 상태를 파일에 남기고, 구현한 세션과 다른 세션이 검증하고, 정해진 위험만 막는다.

## v1에서 배운 것

v1은 2026년 11월 9일부터 실제 서비스 9개를 관리하고 있다.

| v1에서 겪은 일 | v2에서 바꾼 것 |
|---|---|
| 안전하다고 증명하지 못한 명령을 모두 확인하려다 검사 코드가 4,493줄이 됐다 | 금지 항목, 운영 배포, 유료 서비스만 찾고 나머지는 허용하고 기록한다 |
| 프로젝트마다 큰 상태 파일 하나를 잠금 없이 덮어썼다 | 작업마다 파일을 나누고, 잠금과 원자적 교체로 저장한다 |
| 코드와 프로젝트 상태가 한 레포에 섞여 공개하기 어려웠다 | 상태는 별도의 비공개 레포에 둔다 |
| 지시문에 순서를 길게 적었다 | 목표, 지켜야 할 조건, 재는 방법, 참고 문서만 적는다 |

자세한 내용은 [계획](docs/v2-plan.md)과 [설계](docs/design.md)에 있다.

## 써 보기

파이썬 3.11 이상, git, pipx가 필요하다. 외부 패키지는 쓰지 않는다.

```sh
python3 tools/install.py
harness init --state-dir <빈 폴더나 빈 비공개 레포를 복제한 폴더>
harness doctor
harness project add sample --repo owner/sample --test-command "npm test"
harness task add sample --file task.json
harness task start sample T1
harness task finish sample T1 --pr 12
harness verify start sample T1
harness verify record sample T1
harness risk sample T1
harness report sample
harness check run
harness status
harness sync
```

상태 폴더의 위치와 기기별 경로는 `~/.config/agent-harness/`에 저장된다.

## 개발

```sh
git config core.hooksPath .githooks
python tests/run.py
```

커밋 훅은 메시지의 대시 남발과 괄호 풀이를 막는다. CI는 PR마다 Ubuntu에서 테스트를 돌리고 PR 글을 검사한다. Windows 테스트는 main에 들어갈 때만 돈다.

## 라이선스

[MIT](LICENSE)

## 진행 상황

| 단계 | 내용 | 상태 |
|---|---|---|
| 0 | 설계 | 완료 |
| 1 | 골격 | 리뷰 중 |
| 2 | 위임 | 리뷰 중 |
| 3 | 검증 | 리뷰 중 |
| 4 | 위험도 판정 | 리뷰 중 |
| 5 | 실행 전 검사 | 리뷰 중 |
| 6 | 배우기와 보고 | 리뷰 중 |
| 7 | 연습 프로젝트 | 리뷰 중 |
| 8 | v1에서 넘어오기 | 계획 리뷰 중 |
