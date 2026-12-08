"""Bi-temporal ResNet50-UNet with separate building and damage heads."""

from __future__ import annotations

import torch
import torch.nn as nn
import torch.nn.functional as functional

from .damage_resnet_fpn_author import (
    ResNet50BottomUp,
    _load_msra_r50_weights,
)
from .damage_resnet_unet import DecoderBlock, _norm


class TemporalFusionProjection(nn.Sequential):
    """Fuse pre/post features and an explicit absolute temporal difference."""

    def __init__(self, in_channels: int, out_channels: int):
        super().__init__(
            nn.Conv2d(in_channels * 3, out_channels, kernel_size=1, bias=False),
            _norm(out_channels),
            nn.ReLU(inplace=True),
        )

    def forward(
        self,
        pre_feature: torch.Tensor,
        post_feature: torch.Tensor,
    ) -> torch.Tensor:
        temporal_difference = (post_feature - pre_feature).abs()
        fused = torch.cat(
            [pre_feature, post_feature, temporal_difference],
            dim=1,
        )
        return super().forward(fused)


class DamageResNetUNetMultiTask(nn.Module):
    """Shared ResNet50 encoder with building and four-class damage heads."""

    def __init__(
        self,
        pretrained: bool = True,
        decoder_channels: tuple[int, int, int, int] = (256, 192, 128, 64),
    ):
        super().__init__()
        self.encoder = ResNet50BottomUp()
        if pretrained:
            _load_msra_r50_weights(self.encoder)

        self.fuse2 = TemporalFusionProjection(256, decoder_channels[3])
        self.fuse3 = TemporalFusionProjection(512, decoder_channels[2])
        self.fuse4 = TemporalFusionProjection(1024, decoder_channels[1])
        self.fuse5 = TemporalFusionProjection(2048, decoder_channels[0])

        self.decoder4 = DecoderBlock(
            decoder_channels[0],
            decoder_channels[1],
            decoder_channels[1],
        )
        self.decoder3 = DecoderBlock(
            decoder_channels[1],
            decoder_channels[2],
            decoder_channels[2],
        )
        self.decoder2 = DecoderBlock(
            decoder_channels[2],
            decoder_channels[3],
            decoder_channels[3],
        )
        self.final_block = nn.Sequential(
            nn.Conv2d(
                decoder_channels[3],
                decoder_channels[3],
                kernel_size=3,
                padding=1,
                bias=False,
            ),
            _norm(decoder_channels[3]),
            nn.ReLU(inplace=True),
        )

        self.building_classifier = nn.Conv2d(
            decoder_channels[3],
            1,
            kernel_size=1,
        )
        self.damage_classifier = nn.Conv2d(
            decoder_channels[3],
            4,
            kernel_size=1,
        )

    def forward(
        self,
        pre_image: torch.Tensor,
        post_image: torch.Tensor,
    ) -> dict[str, torch.Tensor]:
        if pre_image.shape != post_image.shape:
            raise ValueError("pre_image and post_image shapes must match")

        pre = self.encoder(pre_image)
        post = self.encoder(post_image)

        s2 = self.fuse2(pre["res2"], post["res2"])
        s3 = self.fuse3(pre["res3"], post["res3"])
        s4 = self.fuse4(pre["res4"], post["res4"])
        s5 = self.fuse5(pre["res5"], post["res5"])

        d4 = self.decoder4(s5, s4)
        d3 = self.decoder3(d4, s3)
        d2 = self.decoder2(d3, s2)
        features = self.final_block(d2)

        output_size = pre_image.shape[-2:]
        building_logits = functional.interpolate(
            self.building_classifier(features),
            size=output_size,
            mode="bilinear",
            align_corners=False,
        )
        damage_logits = functional.interpolate(
            self.damage_classifier(features),
            size=output_size,
            mode="bilinear",
            align_corners=False,
        )
        return {
            "building_logits": building_logits,
            "damage_logits": damage_logits,
        }
