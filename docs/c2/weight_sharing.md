# Model weight sharing

The model package remains outside Git:

```text
models/damage-two-stage-hierarchical-r50/v1/model.pt
```

SHA-256:

```text
77bbe65181d5e66a48bb3e6905bcba86fb45f6148ae12cd1c1360318867de2b3
```

## Verify the shared file

Before publishing, run:

```bash
ls -lh models/damage-two-stage-hierarchical-r50/v1/model.pt
sha256sum models/damage-two-stage-hierarchical-r50/v1/model.pt
```

The SHA-256 must exactly match the value above.

## Publish a stable shared link

When repository policy allows a team-readable release:

1. Open the repository Releases page.
2. Select **Draft a new release**.
3. Use tag `c2-model-v1-20261208`.
4. Title it `C2 hierarchical damage model v1`.
5. Attach `model.pt` directly as the release asset.
6. Record the SHA-256, input requirements and known limitations.
7. Publish and send the asset URL to the project manager.

Do not commit `model.pt` to a normal Git branch. If the file exceeds the
release-platform limit or cannot be public, upload it to team-approved shared
storage and provide an equivalently controlled link.
