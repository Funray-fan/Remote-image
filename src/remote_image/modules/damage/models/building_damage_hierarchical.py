"""Fast multi-scale building damage classifier with hierarchical heads."""

from __future__ import annotations

import torch
import torch.nn as nn
import torch.nn.functional as functional

from .damage_resnet_fpn_author import (
    ResNet50BottomUp,
    _load_msra_r50_weights,
)


def adapt_first_conv_to_nine_channels(encoder: ResNet50BottomUp) -> None:
    old_conv = encoder.conv1
    new_conv = nn.Conv2d(
        9,
        old_conv.out_channels,
        kernel_size=old_conv.kernel_size,
        stride=old_conv.stride,
        padding=old_conv.padding,
        bias=False,
    )
    with torch.no_grad():
        for group in range(3):
            new_conv.weight[:, group * 3:(group + 1) * 3].copy_(
                old_conv.weight / 3.0
            )
    encoder.conv1 = new_conv


class HierarchicalBuildingDamageClassifier(nn.Module):
    """Predict damage/no-damage and minor/major/destroyed separately."""

    def __init__(self, pretrained: bool = True, dropout: float = 0.2):
        super().__init__()
        self.encoder = ResNet50BottomUp()
        if pretrained:
            _load_msra_r50_weights(self.encoder)
        adapt_first_conv_to_nine_channels(self.encoder)

        pooled_channels = (512 + 1024 + 2048) * 2 + 3
        self.trunk = nn.Sequential(
            nn.Linear(pooled_channels, 512),
            nn.LayerNorm(512),
            nn.GELU(),
            nn.Dropout(dropout),
        )
        self.damage_head = nn.Linear(512, 2)
        self.severity_head = nn.Linear(512, 3)

    @staticmethod
    def _pool(
        feature: torch.Tensor,
        mask: torch.Tensor,
    ) -> tuple[torch.Tensor, torch.Tensor]:
        global_feature = functional.adaptive_avg_pool2d(
            feature,
            output_size=1,
        ).flatten(1)
        resized_mask = functional.adaptive_avg_pool2d(
            mask,
            output_size=feature.shape[-2:],
        )
        denominator = resized_mask.sum(dim=(-2, -1)).clamp_min(1e-6)
        masked_feature = (
            feature * resized_mask
        ).sum(dim=(-2, -1)) / denominator
        return global_feature, masked_feature

    def forward(
        self,
        pre_image: torch.Tensor,
        post_image: torch.Tensor,
        building_mask: torch.Tensor,
    ) -> dict[str, torch.Tensor]:
        if pre_image.shape != post_image.shape:
            raise ValueError("pre_image and post_image shapes must match")
        if building_mask.shape[-2:] != pre_image.shape[-2:]:
            raise ValueError("building_mask spatial size must match images")

        difference = (post_image - pre_image).abs()
        input_tensor = torch.cat([pre_image, post_image, difference], dim=1)
        features = self.encoder(input_tensor)

        pooled = []
        mask_ratios = []
        for name in ("res3", "res4", "res5"):
            global_feature, masked_feature = self._pool(
                features[name],
                building_mask,
            )
            pooled.extend([global_feature, masked_feature])
            mask_ratios.append(
                functional.adaptive_avg_pool2d(
                    building_mask,
                    output_size=1,
                ).flatten(1)
            )

        encoded = self.trunk(torch.cat([*pooled, *mask_ratios], dim=1))
        return {
            "damage_logits": self.damage_head(encoded),
            "severity_logits": self.severity_head(encoded),
        }
