"""Bi-temporal ResNet50-UNet for building damage segmentation."""

from __future__ import annotations

import torch
import torch.nn as nn
import torch.nn.functional as functional

from .damage_resnet_fpn_author import (
    ResNet50BottomUp,
    _load_msra_r50_weights,
)


def _norm(channels: int) -> nn.Module:
    groups = 32
    while channels % groups != 0 and groups > 1:
        groups //= 2
    return nn.GroupNorm(groups, channels)


class ConvNormAct(nn.Sequential):
    def __init__(self, in_channels: int, out_channels: int):
        super().__init__(
            nn.Conv2d(
                in_channels,
                out_channels,
                kernel_size=3,
                padding=1,
                bias=False,
            ),
            _norm(out_channels),
            nn.ReLU(inplace=True),
        )


class FusionProjection(nn.Sequential):
    def __init__(self, in_channels: int, out_channels: int):
        super().__init__(
            nn.Conv2d(in_channels * 2, out_channels, kernel_size=1, bias=False),
            _norm(out_channels),
            nn.ReLU(inplace=True),
        )


class DecoderBlock(nn.Module):
    def __init__(self, in_channels: int, skip_channels: int, out_channels: int):
        super().__init__()
        self.block = nn.Sequential(
            ConvNormAct(in_channels + skip_channels, out_channels),
            ConvNormAct(out_channels, out_channels),
        )

    def forward(self, x: torch.Tensor, skip: torch.Tensor) -> torch.Tensor:
        x = functional.interpolate(
            x,
            size=skip.shape[-2:],
            mode="bilinear",
            align_corners=False,
        )
        return self.block(torch.cat([x, skip], dim=1))


class DamageResNetUNet(nn.Module):
    """Shared ResNet50 encoder with a conventional U-Net decoder."""

    def __init__(
        self,
        num_classes: int = 5,
        pretrained: bool = True,
        decoder_channels: tuple[int, int, int, int] = (256, 192, 128, 64),
    ):
        super().__init__()
        self.num_classes = num_classes
        self.encoder = ResNet50BottomUp()
        if pretrained:
            _load_msra_r50_weights(self.encoder)

        self.fuse2 = FusionProjection(256, decoder_channels[3])
        self.fuse3 = FusionProjection(512, decoder_channels[2])
        self.fuse4 = FusionProjection(1024, decoder_channels[1])
        self.fuse5 = FusionProjection(2048, decoder_channels[0])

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
        self.final_block = ConvNormAct(decoder_channels[3], decoder_channels[3])
        self.classifier = nn.Conv2d(decoder_channels[3], num_classes, 1)

    def forward(
        self,
        pre_image: torch.Tensor,
        post_image: torch.Tensor,
    ) -> torch.Tensor:
        if pre_image.shape != post_image.shape:
            raise ValueError("pre_image and post_image shapes must match")
        pre = self.encoder(pre_image)
        post = self.encoder(post_image)

        s2 = self.fuse2(torch.cat([pre["res2"], post["res2"]], dim=1))
        s3 = self.fuse3(torch.cat([pre["res3"], post["res3"]], dim=1))
        s4 = self.fuse4(torch.cat([pre["res4"], post["res4"]], dim=1))
        s5 = self.fuse5(torch.cat([pre["res5"], post["res5"]], dim=1))

        d4 = self.decoder4(s5, s4)
        d3 = self.decoder3(d4, s3)
        d2 = self.decoder2(d3, s2)
        logits = self.classifier(self.final_block(d2))
        return functional.interpolate(
            logits,
            size=pre_image.shape[-2:],
            mode="bilinear",
            align_corners=False,
        )
