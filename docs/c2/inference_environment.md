# C2 inference environment

## Verified training environment

The project GPU server environment was verified with this interpreter:

```text
/home/u202530506116/app/miniconda3/envs/torch/bin/python
```

Verified versions:

```text
Python      3.10.20
PyTorch     2.3.1
CUDA build  12.1
CUDA ready  True
NumPy       2.2.5
rasterio    1.4.4
geopandas   1.1.4
Shapely     2.1.2
Pillow      11.1.0
```

PyTorch used CUDA and bfloat16 mixed precision during training.

Re-run the following commands on an inference host and record any version
differences in the stage handoff:

```bash
python -c \
  "import platform, torch; print('python', platform.python_version()); print('torch', torch.__version__); print('cuda_build', torch.version.cuda); print('cuda_available', torch.cuda.is_available())"

python -c \
  "import rasterio, geopandas, shapely, PIL, numpy; print('rasterio', rasterio.__version__); print('geopandas', geopandas.__version__); print('shapely', shapely.__version__); print('pillow', PIL.__version__); print('numpy', numpy.__version__)"
```

The verified base environment already contains these packages:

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
