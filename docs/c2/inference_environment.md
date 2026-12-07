# C2 inference environment

## Verified training environment

The model was trained and evaluated on the project GPU server under a
Python 3.10 environment. PyTorch used CUDA and bfloat16 mixed precision.

Run the following commands on the inference host and record their exact output
in the stage handoff:

```bash
python -c \
  "import platform, torch; print('python', platform.python_version()); print('torch', torch.__version__); print('cuda_build', torch.version.cuda); print('cuda_available', torch.cuda.is_available())"

python -c \
  "import rasterio, geopandas, shapely, PIL, numpy; print('rasterio', rasterio.__version__); print('geopandas', geopandas.__version__); print('shapely', shapely.__version__); print('pillow', PIL.__version__); print('numpy', numpy.__version__)"
```

The second command requires these packages:

```text
rasterio>=1.3
geopandas>=0.14
shapely>=2.0
pillow>=10.0
numpy>=1.24
```

## CPU support

The packaged state dictionaries can be loaded with `map_location="cpu"`.
Running both models on CPU is functionally supported but slower than CUDA.
CUDA is optional.

## Required request files

The current damage classifier needs:

```text
pre-event GeoTIFF
post-event GeoTIFF
building footprints
```

The two rasters and footprint file must use the same CRS and raster grid, and
each footprint needs a stable `building_id`.
