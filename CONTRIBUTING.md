# 브랜치 규칙

- `dev`: 개발 브랜치. **직접 커밋하지 않아요.** `dev`에서 `feature/<작업 이름>`을 만들어 작업하고, PR로 `dev`에 병합해요.
- `release`: 배포 브랜치. `dev`가 바뀌면 CI(`.github/workflows/ci.yml`)가 테스트를 돌리고, 통과하면 `dev`를 `release`로 자동 병합해요. 손으로 커밋하지 않아요.
- `main`: 처음 만든 기준 브랜치예요. 새 작업은 `dev`를 기준으로 해요.

```bash
git fetch origin
git checkout -b feature/my-change origin/dev
# ... 작업, 커밋 ...
git push -u origin feature/my-change
gh pr create --base dev
```

CI는 `dev`·`release`로 가는 PR마다 오프라인 테스트(`python -m unittest discover -s tests`)를 돌려요. LLM과 모델 없이 1초 안에 끝나요.
