"""Small adapters between NumPy inference batches and a PyTorch model."""

from __future__ import annotations

from typing import Any, Callable

import numpy as np


class TorchAdapterError(ValueError):
    """Raised when a PyTorch model cannot be adapted to the C2 interface."""


def convert_output_layout(
    array: np.ndarray,
    *,
    output_layout: str,
    output_channels: int,
) -> np.ndarray:
    values = np.asarray(array)
    if output_layout == "nchw":
        if values.ndim != 4 or values.shape[1] != output_channels:
            raise TorchAdapterError(
                f"NCHW output must be Bx{output_channels}xHxW, got {values.shape}"
            )
        values = np.transpose(values, (0, 2, 3, 1))
    elif output_layout == "nhwc":
        if values.ndim != 4 or values.shape[-1] != output_channels:
            raise TorchAdapterError(
                f"NHWC output must be BxHxWx{output_channels}, got {values.shape}"
            )
    else:
        raise TorchAdapterError(f"unsupported output_layout {output_layout!r}")
    return np.ascontiguousarray(values)


def make_torch_forward(
    model: Any,
    *,
    device: str,
    input_mode: str = "pre_post_concat",
    output_key: str | None = None,
    output_layout: str = "nchw",
    output_channels: int = 5,
) -> Callable[[np.ndarray | None, np.ndarray, np.ndarray], np.ndarray]:
    """Create a NumPy batch forward function for an existing PyTorch model.

    Supported input modes:
    - pre_post_concat: concatenate pre and post along channels.
    - post_pre_concat: concatenate post and pre along channels.
    - tuple_pre_post: pass (pre_tensor, post_tensor) positionally.
    - post_only: pass post tensor only.
    """

    valid_modes = {
        "pre_post_concat",
        "post_pre_concat",
        "tuple_pre_post",
        "post_only",
    }
    if input_mode not in valid_modes:
        raise TorchAdapterError(f"unsupported input_mode {input_mode!r}")
    if output_layout not in {"nchw", "nhwc"}:
        raise TorchAdapterError(f"unsupported output_layout {output_layout!r}")
    if output_channels <= 0:
        raise TorchAdapterError("output_channels must be positive")

    try:
        import torch
    except ImportError as exc:
        raise TorchAdapterError("PyTorch is required for make_torch_forward") from exc

    model = model.to(device)
    model.eval()

    def _to_tensor(batch: np.ndarray) -> Any:
        if batch.ndim != 4:
            raise TorchAdapterError("batch must be BxHxWxC")
        tensor = torch.from_numpy(np.ascontiguousarray(batch)).to(
            device=device,
            dtype=torch.float32,
        )
        return tensor.permute(0, 3, 1, 2).contiguous()

    def forward(
        pre_batch: np.ndarray | None,
        post_batch: np.ndarray,
        valid_batch: np.ndarray,
    ) -> np.ndarray:
        del valid_batch
        post_tensor = _to_tensor(post_batch)
        pre_tensor = None if pre_batch is None else _to_tensor(pre_batch)
        with torch.no_grad():
            if input_mode == "post_only":
                output = model(post_tensor)
            elif input_mode == "tuple_pre_post":
                if pre_tensor is None:
                    raise TorchAdapterError("pre_event batch is required")
                output = model(pre_tensor, post_tensor)
            else:
                if pre_tensor is None:
                    raise TorchAdapterError("pre_event batch is required")
                if input_mode == "pre_post_concat":
                    model_input = torch.cat((pre_tensor, post_tensor), dim=1)
                else:
                    model_input = torch.cat((post_tensor, pre_tensor), dim=1)
                output = model(model_input)
            if output_key is not None:
                if not isinstance(output, dict) or output_key not in output:
                    raise TorchAdapterError(
                        f"model output does not contain key {output_key!r}"
                    )
                output = output[output_key]
            if hasattr(output, "logits"):
                output = output.logits
            if not hasattr(output, "detach"):
                raise TorchAdapterError("model output is not a PyTorch tensor")
            array = output.detach().float().cpu().numpy()
            return convert_output_layout(
                array,
                output_layout=output_layout,
                output_channels=output_channels,
            )

    return forward
