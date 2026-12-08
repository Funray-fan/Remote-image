# Fixed acceptance sample

The damage classifier requires pre-event imagery, post-event imagery and
building footprints.

A small georeferenced engineering fixture is committed under:

```text
tests/fixtures/c2_acceptance/
```

It contains:

```text
pre_event.tif
post_event.tif
buildings.geojson
study_area.geojson
request.json
expected_output.json
```

The fixture is synthetic and is not evidence of real-world accuracy. It exists
to verify CRS handling, model loading, crop construction, class mapping,
artifact writing and the v2 contract.

Run the real packaged model:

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

The real checkpoint has been run successfully on CPU. Expected classes,
confidence values, run parameters, sizes and reference hashes are recorded in
`expected_output.json`. GeoPackage files remain outside Git.
