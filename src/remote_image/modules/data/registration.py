"""阶段四 R1：独立检查点配准核查与配准检查图。

R1 工作内容第 3 条：接收 R3 正射后选取分布在中心和边缘的同名点，检查与底图
偏移，报告投影、点数、残差、最大误差及无法判读区域。

* 检查点 CSV 四列：``reference_x, reference_y, measured_x, measured_y``，
  统一使用同一米制投影（``target_crs``）；残差 = measured − reference。
* 参与解算的控制点（GCP）不得当作检查点：参考坐标与 GCP 重合直接拒绝。
* 落在正射有效像元之外的点记为“无法判读”，不计入残差，单列行号。
* 本模块只做数值核查，不修改照片、正射或检查点文件。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from remote_image.core.contracts import CheckItem, RasterAsset, RasterValidationReport
from remote_image.core.validation import ContractValidationError

CHECKPOINT_COLUMNS = ("reference_x", "reference_y", "measured_x", "measured_y")


class RegistrationCheckError(ContractValidationError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _read_points(checkpoints: Path) -> list[dict[str, float]]:
    from remote_image.modules.data.photos import _gcp_xy, _read_coordinate_rows

    return _read_coordinate_rows(checkpoints, CHECKPOINT_COLUMNS, "配准检查点 CSV")


def check_registration_points(
    ortho: RasterAsset,
    checkpoints: Path,
    target_crs: str,
    *,
    output_dir: Path | None = None,
    gcp_path: Path | None = None,
    minimum_points: int = 5,
    draw_figure: bool = True,
) -> RasterValidationReport:
    """计算检查点残差并（可选）写 JSON 报告与配准检查图。"""
    try:
        import numpy as np
        import rasterio
        from pyproj import CRS, Transformer
    except ImportError as exc:  # pragma: no cover
        raise RegistrationCheckError("INPUT_INVALID", "配准检查需要 rasterio/pyproj/numpy") from exc
    from remote_image.modules.data import ortho as _ortho

    source = Path(ortho.path)
    if not source.is_file():
        raise RegistrationCheckError("INPUT_MISSING", f"正射文件不存在：{source.as_posix()}")
    try:
        target = CRS.from_user_input(target_crs)
    except Exception as exc:
        raise RegistrationCheckError("CRS_MISMATCH", f"无法解析目标 CRS：{target_crs}") from exc
    if not target.is_projected:
        raise RegistrationCheckError("INPUT_INVALID", f"配准检查需要米制投影 CRS（当前 {target_crs}）")
    checkpoint_file = Path(checkpoints)
    if not checkpoint_file.is_file():
        raise RegistrationCheckError("INPUT_MISSING", f"检查点 CSV 不存在：{checkpoint_file.as_posix()}")
    points = _read_points(checkpoint_file)
    if gcp_path is not None and Path(gcp_path).is_file():
        from remote_image.modules.data.photos import _gcp_xy

        shared = _gcp_xy(Path(gcp_path))
        reused = [
            index for index, point in enumerate(points, start=1)
            if (round(point["reference_x"], 6), round(point["reference_y"], 6)) in shared
        ]
        if reused:
            raise RegistrationCheckError(
                "INPUT_INVALID",
                f"第 {reused} 个检查点的参考坐标与 GCP 重合；不得用参与解算的控制点代替独立检查点",
            )

    checks: list[CheckItem] = []
    warnings: list[str] = []
    metrics: dict[str, Any] = {"target_crs": target.to_string(), "point_count": len(points)}
    if len(points) < minimum_points:
        warnings.append(f"检查点只有 {len(points)} 个，少于建议的 {minimum_points} 个（应分布在中心与边缘）")
        checks.append(CheckItem("point_count", "warning", f">={minimum_points}", len(points), "检查点数量不足"))

    with rasterio.open(source) as dataset:
        if dataset.crs is None:
            raise RegistrationCheckError("CRS_MISMATCH", f"正射缺少 CRS：{source.as_posix()}")
        if not CRS.from_user_input(dataset.crs).equals(target):
            raise RegistrationCheckError(
                "CRS_MISMATCH", f"正射 CRS {dataset.crs} 与检查点约定 CRS {target_crs} 不一致",
            )
        bounds = tuple(float(value) for value in dataset.bounds)
        epsg = target.to_string()
        transformer = Transformer.from_crs(epsg, dataset.crs.to_wkt(), always_xy=True)
        mask = dataset.dataset_mask()
        height, width = mask.shape
        inverse = ~dataset.transform
        evaluable: list[dict[str, float]] = []
        outside: list[int] = []
        for index, point in enumerate(points, start=1):
            x, y = transformer.transform(point["measured_x"], point["measured_y"])
            col, row = inverse * (x, y)
            row_i, col_i = int(math.floor(row)), int(math.floor(col))
            if 0 <= row_i < height and 0 <= col_i < width and mask[row_i, col_i] > 0:
                evaluable.append(point)
            else:
                outside.append(index)

    metrics["evaluable_point_count"] = len(evaluable)
    metrics["outside_valid_extent_rows"] = outside
    if outside:
        warnings.append(f"{len(outside)} 个检查点落在正射有效像元之外（行号 {outside}），记为无法判读，不计入残差")
        checks.append(CheckItem("inside_valid_extent", "warning", "all points evaluable", len(outside), "存在无法判读的检查点"))
    if not evaluable:
        checks.append(CheckItem("evaluable_points", "fail", ">=1", 0, "没有可判读的检查点，无法计算残差"))
        metrics.update({"rmse_m": None, "max_error_m": None, "mean_dx_m": None, "mean_dy_m": None})
    else:
        dx = np.array([point["measured_x"] - point["reference_x"] for point in evaluable])
        dy = np.array([point["measured_y"] - point["reference_y"] for point in evaluable])
        error = np.hypot(dx, dy)
        metrics.update({
            "rmse_m": round(float(np.sqrt(np.mean(error ** 2))), 6),
            "max_error_m": round(float(error.max()), 6),
            "mean_dx_m": round(float(dx.mean()), 6),
            "mean_dy_m": round(float(dy.mean()), 6),
            "mean_error_m": round(float(error.mean()), 6),
        })
        checks.append(CheckItem("evaluable_points", "pass", ">=1", len(evaluable), "可计算残差"))
        # 检查点应分布在中心与边缘：以质心距离分半，报告两侧点量，不作为精度判定
        center_x = float(np.mean([point["reference_x"] for point in evaluable]))
        center_y = float(np.mean([point["reference_y"] for point in evaluable]))
        distances = sorted(
            math.hypot(point["reference_x"] - center_x, point["reference_y"] - center_y) for point in evaluable
        )
        median = distances[len(distances) // 2]
        inner = sum(1 for value in distances if value <= median)
        metrics["central_point_count"] = inner if median > 0 else len(evaluable)
        metrics["edge_point_count"] = len(evaluable) - metrics["central_point_count"] if median > 0 else 0
        if len(evaluable) >= 2 and (metrics["central_point_count"] == 0 or metrics["edge_point_count"] == 0):
            warnings.append("检查点未能同时覆盖中心与边缘，代表性不足")

    artifacts: dict[str, Path] = {}
    if output_dir is not None:
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        report_path = out / "registration_check.json"
        report_path.write_text("{}", encoding="utf-8")  # 先占位，函数末尾重写完整内容
        artifacts["registration_check"] = report_path
        if draw_figure:
            try:
                import matplotlib

                matplotlib.use("Agg")
                import matplotlib.pyplot as plt

                with rasterio.open(source) as dataset:
                    max_side = 480
                    scale = min(1.0, max_side / max(dataset.width, dataset.height))
                    out_h, out_w = max(1, int(dataset.height * scale)), max(1, int(dataset.width * scale))
                    try:
                        image = dataset.read([1, 2, 3], out_shape=(3, out_h, out_w), resampling=rasterio.enums.Resampling.nearest)
                        image = np.transpose(image, (1, 2, 0)).astype("float32")
                        if image.max() > 255:
                            image = image / image.max() * 255
                        image = np.clip(image, 0, 255).astype("uint8")
                    except Exception:
                        band = dataset.read(1, out_shape=(out_h, out_w))
                        low, high = np.nanpercentile(band, [2, 98])
                        scaled = (band - low) / max(high - low, 1e-9)
                        image = np.stack([np.clip(scaled, 0, 1)] * 3, axis=-1).astype("float32")
                fig, ax = plt.subplots(figsize=(7.2, 5.2), dpi=140)
                ax.imshow(image, extent=(bounds[0], bounds[2], bounds[1], bounds[3]))
                ref_x = [point["reference_x"] for point in points]
                ref_y = [point["reference_y"] for point in points]
                error_all = [math.hypot(p["measured_x"] - p["reference_x"], p["measured_y"] - p["reference_y"]) for p in points]
                sc = ax.scatter(ref_x, ref_y, c=error_all, cmap="autumn_r", s=32, edgecolors="black", linewidths=0.5, zorder=3)
                for index, point in enumerate(points, start=1):
                    ax.annotate(str(index), (point["reference_x"], point["reference_y"]), xytext=(3, 3), textcoords="offset points", fontsize=7)
                ax.set_title(f"Registration check | n={len(evaluable)} | RMSE={metrics.get('rmse_m')} m | max={metrics.get('max_error_m')} m", fontsize=9)
                ax.set_xlabel(f"X ({epsg})")
                ax.set_ylabel(f"Y ({epsg})")
                fig.colorbar(sc, ax=ax, shrink=0.8, label="point error (m)")
                ax.ticklabel_format(useOffset=False, style="plain")
                fig.tight_layout()
                figure_path = out / "registration_check.png"
                fig.savefig(figure_path)
                plt.close(fig)
                artifacts["registration_check_figure"] = figure_path
            except Exception as exc:  # pragma: no cover - 绘图可选
                warnings.append(f"配准检查图生成失败：{type(exc).__name__}: {exc}")

    status = "fail" if any(check.status == "fail" for check in checks) else ("warning" if warnings or any(check.status == "warning" for check in checks) else "pass")
    report = RasterValidationReport(
        status=status, checks=tuple(checks), metrics=metrics, warnings=tuple(warnings), artifacts=artifacts,
    )
    if output_dir is not None:
        from remote_image.core.serialization import to_payload

        artifacts["registration_check"].write_text(
            json.dumps(to_payload(report), ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
    return report
