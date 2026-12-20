# C2 fixed acceptance input

The normalized reference result is `expected_output.json`.

This fixture is synthetic but genuinely georeferenced:

```text
CRS: EPSG:4326
approximate pixel size: 0.5 m
size: 160 x 160 pixels
buildings: C2-BLD-001 and C2-BLD-002
```

It is used to verify the real model's software path, artifact contract and
command reproducibility. It is not evidence of real-world model accuracy.

Generate the input files with:

```bash
python scripts/c2_generate_acceptance_fixture.py
```

Run the trained model with:

```bash
PYTHONPATH=src python scripts/c2_predict.py \
  --manifest models/manifests/damage-two-stage-hierarchical-r50-v2.json \
  --pre tests/fixtures/c2_acceptance/pre_event.tif \
  --post tests/fixtures/c2_acceptance/post_event.tif \
  --footprints tests/fixtures/c2_acceptance/buildings.geojson \
  --study-boundary tests/fixtures/c2_acceptance/study_area.geojson \
  --event-id c2-acceptance-synthetic \
  --study-area-id c2-acceptance-area \
  --output-root outputs/c2_acceptance \
  --device cuda
```

Expected outputs:

```text
outputs/c2_acceptance/c2-acceptance-synthetic/stage2/damage_result.json
outputs/c2_acceptance/c2-acceptance-synthetic/stage2/damage_vector.gpkg
outputs/c2_acceptance/c2-acceptance-synthetic/stage2/tile_index.gpkg
outputs/c2_acceptance/c2-acceptance-synthetic/stage2/metadata.json
```

The real checkpoint has been run on CPU. `expected_output.json` records the
expected classes, confidence values, run command, environment and reference
artifact hashes.
