# 검증: {{title}}

구현하지 않은 새 세션으로서 이 작업이 정말 되는지 확인한다. 구현한 쪽의 설명을 믿지 말고 직접 재고 직접 문제 상황을 만든다.

## 목표
아래 목표가 이루어졌는지 판단할 근거가 `.harness/review.json`에 있다.

> {{goal}}

## 지켜야 할 조건
- 코드를 고치지 않는다. 커밋하거나 올리지 않는다. 시험하려고 만든 파일은 지운다.
- 검증 대상은 {{target}}이다. 이 폴더는 이미 그 상태다.
- 위험도 점수를 적지 않는다.
- 아래 조건을 구현이 지켰는지도 본다.
{{constraints}}
- 맡은 경로: {{paths}}

## 확인할 것
{{measures}}

{{scenarios}}

문제 상황은 실제로 만들어 본다. 코드만 읽고 통과로 적지 않는다. 확인하지 못했으면 `skip`으로 적고 이유를 쓴다.

정확성, 빠진 테스트, 보안과 비밀값, 레포 규칙도 살펴 문제가 있으면 `findings`에 적는다.

## 결과 형식
`.harness/review.json`에 아래 모양으로 쓴다. `checks`에는 모든 번호의 답이 있어야 한다.

```json
{{example}}
```

- `result`는 `pass`, `fail`, `skip` 중 하나다. `evidence`에는 실행한 것과 나온 결과를 적는다.
- `findings`가 없으면 빈 목록으로 둔다. 있으면 한 항목은 이렇게 적는다.
  `{"severity": "high", "area": "correctness", "location": "파일:줄", "summary": "무엇이 문제인지", "scenario": "어떤 상황에서 어떻게 잘못되는지"}`
- 구조가 바뀌거나 변경이 크면 `diagram`에 Mermaid 그림을 넣는다. 바뀐 뒤의 모습을 `flowchart LR`로 그리고, 새로 생긴 것에는 이름 앞에 `새`를 붙인다. 상자는 열 개를 넘기지 않는다.
- `severity`는 `high`, `medium`, `low` 중 하나다. 실제로 잘못된 결과가 나오면 `high`다.
- `area`는 `correctness`, `tests`, `security`, `rules` 중 하나다.

{{context}}## 참고 문서
{{references}}

{{common}}
