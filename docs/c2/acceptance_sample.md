# Fixed acceptance sample

The current damage classifier requires building footprints. Two images alone
are insufficient.

A real fixed acceptance sample must contain:

```text
event_id
pre_event.tif
post_event.tif
buildings.gpkg
```

Required metadata:

- Both rasters use the same CRS and pixel grid.
- RGB band order and NoData policy are recorded.
- Building footprints use the same CRS as the rasters.
- Every building has a stable `building_id`.

Expected stage-2 artifacts:

```text
damage_vector.gpkg
tile_index.gpkg
metadata.json
damage_result.json
```

The xBD PNG files used for training do not contain a verifiable geospatial
transform. They must not be presented as georeferenced acceptance data without
an authoritative transform from the data owner.

Status: waiting for a real PreparedInputs sample from R1/the data owner.
