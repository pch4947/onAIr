# Git Convention

## 작업 흐름

`main`에서 브랜치를 만들고 PR로 `main`에 합친다.

issue 생성 → branch 생성 → commit → push → PR → merge

- 저장소에 CI가 없다. PR을 합치기 전에 바꾼 파트의 검사를 로컬에서 돌린다 ([README](../README.md#커밋-전-체크)).
- 합쳐도 자동으로 배포되지 않는다. 배포는 VM에서 따로 한다 ([deploy/README.md](../deploy/README.md)).

## Commit 컨벤션

```
feat: 설명 (#이슈번호)
```

- 맨 뒤에 이슈번호 추가
- 앞에 붙이는 말: `feat`, `fix`, `docs`, `refactor`, `test`, `chore`

## Branch 컨벤션

```
feat/#이슈번호-(설명간단히)
```

## PR 제목 컨벤션

```
[TYPE] 설명 (#이슈번호)
```

예시:
- `[FEAT] 회원가입 API 구현 (#14)`
- `[FIX] 이미지 업로드 시 NPE 수정 (#23)`
- `[REFACTOR] 토큰 로직 분리 (#8)`
- `[DOCS] ERD 스키마 업데이트 (#6)`
- `[CHORE] CI/CD 파이프라인 추가 (#3)`
- `[RELEASE] v1.0.0 배포 (#30)`

TYPE: `FEAT`, `FIX`, `DOCS`, `REFACTOR`, `TEST`, `CHORE`, `RENAME`, `REMOVE`, `RELEASE`
