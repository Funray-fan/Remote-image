# C2 delivery status

## Delivered

- Stage-2 inference, aggregation, manifest and packaging utilities.
- Final localizer and hierarchical classifier architectures.
- Combined model package load procedure and SHA-256.
- Independent event-level test metrics.
- Model manifest and strict checkpoint loader.
- Known limitations and fixed acceptance-sample requirements.
- GPU-server dependency and CUDA availability verification.
- Strict loading verification of the real packaged checkpoint on the GPU server.
- V2 `DamageModel` adapter with GeoTIFF and footprint input.
- V2 CLI entry point and georeferenced engineering fixture.

## Metrics

```text
Localization precision: 0.798944
Localization recall:    0.718197
Localization F1:        0.756421

Damage accuracy:        0.832480
Damage macro-F1 (4):    0.400554
```

The damage metrics use ground-truth building footprints. They do not represent
end-to-end localization-plus-classification performance.

## Not yet delivered

- A real disaster PreparedInputs sample supplied by the data owner.
- Expected class/confidence values captured from the real checkpoint on the
  fixed engineering fixture.

These gaps must remain explicit in the pull request. The trained model must not
be described as a completed end-to-end runtime until they are closed.
