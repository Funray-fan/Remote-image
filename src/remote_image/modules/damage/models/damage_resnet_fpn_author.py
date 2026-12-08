"""
作者结构对照版：
Shared ResNet-50 + FPN + Bi-temporal Feature Concatenation
+ SemSegFPNHead

对齐作者代码的结构要点：
1. 两个时相共享同一个 ResNet-50-FPN Backbone。
2. ResNet-50 使用 Detectron2 风格 Bottleneck：
   stride 放在第一个 1x1 convolution。
3. ResNet 使用 FrozenBatchNorm。
4. FPN 输出通道数为 256，输出 P2-P5。
5. 对应时相特征沿通道维度拼接，得到 512 通道。
6. SemSegFPNHead 使用 conv_dims=512。
7. 分割头使用 GroupNorm(32, 512) 和 ReLU。
8. 各尺度独立卷积、上采样，最后逐尺度相加。
9. 输出五类 logits，不在模型内部计算 loss。

输入：
    pre_image:  [B, 3, H, W]
    post_image: [B, 3, H, W]

输出：
    logits: [B, 5, H, W]

注意：
    pretrained=False 时不加载预训练权重。
    输入归一化仍由现有数据管线负责。
"""

import pickle
from pathlib import Path

import torch
import torch.nn as nn
import torch.nn.functional as F


# ============================================================
# 1. FrozenBatchNorm
# ============================================================

class FrozenBatchNorm2d(nn.Module):
    """Detectron2 风格 FrozenBatchNorm2d。"""

    def __init__(self, num_features, eps=1e-5):
        super().__init__()

        self.eps = eps

        self.register_buffer(
            "weight",
            torch.ones(num_features)
        )
        self.register_buffer(
            "bias",
            torch.zeros(num_features)
        )
        self.register_buffer(
            "running_mean",
            torch.zeros(num_features)
        )
        self.register_buffer(
            "running_var",
            torch.ones(num_features)
        )

    def forward(self, x):
        scale = self.weight * torch.rsqrt(
            self.running_var + self.eps
        )
        bias = self.bias - self.running_mean * scale

        scale = scale.reshape(1, -1, 1, 1)
        bias = bias.reshape(1, -1, 1, 1)

        return x * scale + bias


# ============================================================
# 2. ResNet Bottleneck
# ============================================================

class Bottleneck(nn.Module):
    """
    ResNet-50 Bottleneck。

    与 Detectron2 默认 ResNet 配置一致：
    STRIDE_IN_1X1=True。
    """

    expansion = 4

    def __init__(
        self,
        in_channels,
        planes,
        stride=1,
        downsample=None,
    ):
        super().__init__()

        out_channels = planes * self.expansion

        self.conv1 = nn.Conv2d(
            in_channels,
            planes,
            kernel_size=1,
            stride=stride,
            bias=False,
        )
        self.bn1 = FrozenBatchNorm2d(planes)

        self.conv2 = nn.Conv2d(
            planes,
            planes,
            kernel_size=3,
            stride=1,
            padding=1,
            bias=False,
        )
        self.bn2 = FrozenBatchNorm2d(planes)

        self.conv3 = nn.Conv2d(
            planes,
            out_channels,
            kernel_size=1,
            bias=False,
        )
        self.bn3 = FrozenBatchNorm2d(out_channels)

        self.relu = nn.ReLU(inplace=True)
        self.downsample = downsample

    def forward(self, x):
        identity = x

        out = self.conv1(x)
        out = self.bn1(out)
        out = self.relu(out)

        out = self.conv2(out)
        out = self.bn2(out)
        out = self.relu(out)

        out = self.conv3(out)
        out = self.bn3(out)

        if self.downsample is not None:
            identity = self.downsample(x)

        out = out + identity
        out = self.relu(out)

        return out


# ============================================================
# 3. ResNet-50 Backbone
# ============================================================

class ResNet50BottomUp(nn.Module):
    """ResNet-50，输出 res2、res3、res4、res5。"""

    def __init__(self):
        super().__init__()

        self.in_channels = 64

        self.conv1 = nn.Conv2d(
            3,
            64,
            kernel_size=7,
            stride=2,
            padding=3,
            bias=False,
        )
        self.bn1 = FrozenBatchNorm2d(64)
        self.relu = nn.ReLU(inplace=True)
        self.maxpool = nn.MaxPool2d(
            kernel_size=3,
            stride=2,
            padding=1,
        )

        # ResNet-50: [3, 4, 6, 3]
        self.res2 = self._make_stage(64, 3, stride=1)
        self.res3 = self._make_stage(128, 4, stride=2)
        self.res4 = self._make_stage(256, 6, stride=2)
        self.res5 = self._make_stage(512, 3, stride=2)

        self._initialize_weights()

    def _make_stage(self, planes, blocks, stride):
        out_channels = planes * Bottleneck.expansion

        downsample = None

        if stride != 1 or self.in_channels != out_channels:
            downsample = nn.Sequential(
                nn.Conv2d(
                    self.in_channels,
                    out_channels,
                    kernel_size=1,
                    stride=stride,
                    bias=False,
                ),
                FrozenBatchNorm2d(out_channels),
            )

        layers = [
            Bottleneck(
                self.in_channels,
                planes,
                stride=stride,
                downsample=downsample,
            )
        ]

        self.in_channels = out_channels

        for _ in range(1, blocks):
            layers.append(
                Bottleneck(
                    self.in_channels,
                    planes,
                    stride=1,
                    downsample=None,
                )
            )

        return nn.Sequential(*layers)

    def _initialize_weights(self):
        for module in self.modules():
            if isinstance(module, nn.Conv2d):
                nn.init.kaiming_normal_(
                    module.weight,
                    mode="fan_out",
                    nonlinearity="relu",
                )

    def forward(self, x):
        x = self.conv1(x)
        x = self.bn1(x)
        x = self.relu(x)
        x = self.maxpool(x)

        res2 = self.res2(x)
        res3 = self.res3(res2)
        res4 = self.res4(res3)
        res5 = self.res5(res4)

        return {
            "res2": res2,
            "res3": res3,
            "res4": res4,
            "res5": res5,
        }


# ============================================================
# 4. FPN
# ============================================================

class ResNet50FPNBackbone(nn.Module):
    """
    ResNet-50 + FPN。

    FPN 输出：
        P2: 256 channels, stride 4
        P3: 256 channels, stride 8
        P4: 256 channels, stride 16
        P5: 256 channels, stride 32
    """

    def __init__(self, out_channels=256):
        super().__init__()

        self.bottom_up = ResNet50BottomUp()

        in_channels = {
            "res2": 256,
            "res3": 512,
            "res4": 1024,
            "res5": 2048,
        }

        self.in_features = (
            "res2",
            "res3",
            "res4",
            "res5",
        )

        self.lateral_convs = nn.ModuleDict()
        self.output_convs = nn.ModuleDict()

        for name in self.in_features:
            self.lateral_convs[name] = nn.Conv2d(
                in_channels[name],
                out_channels,
                kernel_size=1,
                bias=True,
            )

            self.output_convs[name] = nn.Conv2d(
                out_channels,
                out_channels,
                kernel_size=3,
                stride=1,
                padding=1,
                bias=True,
            )

        self._initialize_fpn()

        self.out_channels = out_channels
        self.size_divisibility = 32

    def _initialize_fpn(self):
        # 与 Detectron2 官方 FPN 的 c2_xavier_fill 保持一致
        for module in list(self.lateral_convs.values()) + list(
            self.output_convs.values()
        ):
            nn.init.kaiming_uniform_(
                module.weight,
                a=1,
            )
            nn.init.zeros_(module.bias)

    def forward(self, x):
        bottom_up_features = self.bottom_up(x)

        names = self.in_features

        # Lateral features
        laterals = {
            name: self.lateral_convs[name](
                bottom_up_features[name]
            )
            for name in names
        }

        # Top-down pathway
        results = {}

        previous = laterals["res5"]

        results["p5"] = self.output_convs["res5"](previous)

        for name, output_name, lower_name in [
            ("res4", "p4", "res5"),
            ("res3", "p3", "res4"),
            ("res2", "p2", "res3"),
        ]:
            previous = F.interpolate(
                previous,
                size=laterals[name].shape[-2:],
                mode="nearest",
            )

            previous = laterals[name] + previous

            results[output_name] = self.output_convs[name](
                previous
            )

        return {
            "p2": results["p2"],
            "p3": results["p3"],
            "p4": results["p4"],
            "p5": results["p5"],
        }


# ============================================================
# 5. Author SemSegFPNHead
# ============================================================

class AuthorSemSegFPNHead(nn.Module):
    """
    按作者 SemSegFPNHead 的源码结构实现。

    作者代码中的关键设置：
        conv_dims = 512
        common_stride = cfg.MODEL.SEM_SEG_HEAD.COMMON_STRIDE
        norm = cfg.MODEL.SEM_SEG_HEAD.NORM

    作者默认配置：
        NORM = "GN"

    因此这里使用 GroupNorm(32, 512)。
    """

    def __init__(
        self,
        num_classes=5,
        in_channels=512,
        conv_dims=512,
        common_stride=4,
        norm="GN",
    ):
        super().__init__()

        self.in_features = ("p2", "p3", "p4", "p5")

        self.feature_strides = {
            "p2": 4,
            "p3": 8,
            "p4": 16,
            "p5": 32,
        }

        self.common_stride = common_stride
        self.conv_dims = conv_dims
        self.num_classes = num_classes
        self.norm = norm

        self.scale_heads = nn.ModuleDict()

        for feature_name in self.in_features:
            stride = self.feature_strides[feature_name]

            head_length = max(
                1,
                int(
                    torch.log2(torch.tensor(float(stride))).item()
                    - torch.log2(
                        torch.tensor(float(common_stride))
                    ).item()
                ),
            )

            operations = []

            for _ in range(head_length):
                norm_module = (
                    nn.GroupNorm(32, conv_dims)
                    if norm == "GN"
                    else None
                )

                conv = nn.Conv2d(
                    conv_dims,
                    conv_dims,
                    kernel_size=3,
                    stride=1,
                    padding=1,
                    bias=(norm_module is None),
                )

                operations.append(conv)

                if norm_module is not None:
                    operations.append(norm_module)

                operations.append(nn.ReLU(inplace=True))

                if stride != common_stride:
                    operations.append(
                        nn.Upsample(
                            scale_factor=2,
                            mode="bilinear",
                            align_corners=False,
                        )
                    )

            self.scale_heads[feature_name] = nn.Sequential(
                *operations
            )

        self.predictor = nn.Conv2d(
            conv_dims,
            num_classes,
            kernel_size=1,
            stride=1,
            padding=0,
        )

        self._initialize_weights()

    def _initialize_weights(self):
        for module in self.modules():
            if isinstance(module, nn.Conv2d):
                nn.init.kaiming_normal_(
                    module.weight,
                    mode="fan_out",
                    nonlinearity="relu",
                )

                if module.bias is not None:
                    nn.init.zeros_(module.bias)

    def forward(self, features, output_size):
        x = None

        for feature_name in self.in_features:
            scale_feature = self.scale_heads[feature_name](
                features[feature_name]
            )

            if x is None:
                x = scale_feature
            else:
                if x.shape[-2:] != scale_feature.shape[-2:]:
                    scale_feature = F.interpolate(
                        scale_feature,
                        size=x.shape[-2:],
                        mode="bilinear",
                        align_corners=False,
                    )

                x = x + scale_feature

        logits = self.predictor(x)

        logits = F.interpolate(
            logits,
            size=output_size,
            mode="bilinear",
            align_corners=False,
        )

        return logits


# ============================================================
# 6. Full Bi-temporal Model
# ============================================================



def _load_msra_r50_weights(bottom_up, weight_path=None):
    """
    将 Detectron2 官方 MSRA R-50.pkl 权重严格加载到 ResNet50BottomUp。

    只加载 ResNet-50 主干，不加载 FPN、分割头和 ImageNet 分类层。
    """
    if weight_path is None:
        weight_path = (
            Path(__file__).resolve().parents[1]
            / "pretrained"
            / "author"
            / "R-50.pkl"
        )

    weight_path = Path(weight_path)

    if not weight_path.is_file():
        raise FileNotFoundError(
            f"找不到官方 MSRA R-50 权重文件：{weight_path}"
        )

    print(f"读取官方 MSRA R-50 权重：{weight_path}")

    with weight_path.open("rb") as f:
        weights = pickle.load(f, encoding="latin1")

    if not isinstance(weights, dict):
        raise TypeError("官方权重文件内容不是 dict。")

    mapping = {}

    def add_conv(source, dest):
        mapping[source + "_w"] = dest + ".weight"

    def add_bn(source, dest):
        for suffix, field in [
            ("_bn_gamma", "weight"),
            ("_bn_beta", "bias"),
            ("_bn_running_mean", "running_mean"),
            ("_bn_running_var", "running_var"),
        ]:
            mapping[source + suffix] = dest + "." + field

    add_conv("conv1", "conv1")
    add_bn("res_conv1", "bn1")

    for stage, blocks in [
        ("res2", 3),
        ("res3", 4),
        ("res4", 6),
        ("res5", 3),
    ]:
        for index in range(blocks):
            source_name = f"{stage}_{index}"
            dest_name = f"{stage}.{index}"

            for branch, conv, bn in [
                ("branch2a", "conv1", "bn1"),
                ("branch2b", "conv2", "bn2"),
                ("branch2c", "conv3", "bn3"),
            ]:
                add_conv(
                    f"{source_name}_{branch}",
                    f"{dest_name}.{conv}",
                )
                add_bn(
                    f"{source_name}_{branch}",
                    f"{dest_name}.{bn}",
                )

            if index == 0:
                add_conv(
                    f"{source_name}_branch1",
                    f"{dest_name}.downsample.0",
                )
                add_bn(
                    f"{source_name}_branch1",
                    f"{dest_name}.downsample.1",
                )

    target_state = bottom_up.state_dict()

    if len(mapping) != len(target_state):
        raise RuntimeError(
            f"映射数量不一致：映射 {len(mapping)} 项，"
            f"模型状态参数 {len(target_state)} 项。"
        )

    load_state = {}

    for source_name, dest_name in mapping.items():
        if source_name not in weights:
            raise KeyError(f"官方权重缺少参数：{source_name}")

        if dest_name not in target_state:
            raise KeyError(f"模型中不存在目标参数：{dest_name}")

        value = torch.as_tensor(
            weights[source_name].copy(),
            dtype=target_state[dest_name].dtype,
        )

        if value.shape != target_state[dest_name].shape:
            raise RuntimeError(
                f"参数形状不匹配：{source_name} -> {dest_name}，"
                f"官方 {tuple(value.shape)}，"
                f"模型 {tuple(target_state[dest_name].shape)}"
            )

        if not torch.isfinite(value).all().item():
            raise RuntimeError(
                f"官方权重存在 NaN/Inf：{source_name}"
            )

        load_state[dest_name] = value

    if set(load_state) != set(target_state):
        missing = set(target_state) - set(load_state)
        extra = set(load_state) - set(target_state)
        raise RuntimeError(
            f"权重映射不完整。缺失：{missing}；多余：{extra}"
        )

    # 严格加载，不允许遗漏任何 Backbone 状态参数
    result = bottom_up.load_state_dict(load_state, strict=True)

    if result.missing_keys or result.unexpected_keys:
        raise RuntimeError(f"严格加载结果异常：{result}")

    # 逐项验证实际加载结果
    loaded_state = bottom_up.state_dict()

    for key, expected in load_state.items():
        actual = loaded_state[key]
        if not torch.equal(actual.cpu(), expected.cpu()):
            raise RuntimeError(f"加载后逐项验证失败：{key}")

    print("官方 MSRA R-50 权重加载成功。")
    print(f"严格加载参数：{len(load_state)} / {len(target_state)}")
    print("逐项数值验证：全部通过")


class DamageResNetFPNAuthor(nn.Module):
    """
    作者双时相语义分割结构对照版。

    两个时相共享同一个 Backbone 实例。
    """

    def __init__(
        self,
        num_classes=5,
        pretrained=False,
        fpn_out_channels=256,
        head_channels=512,
    ):
        super().__init__()

        self.backbone = ResNet50FPNBackbone(
            out_channels=fpn_out_channels
        )

        if pretrained:
            _load_msra_r50_weights(
                self.backbone.bottom_up
            )

        self.sem_seg_head = AuthorSemSegFPNHead(
            num_classes=num_classes,
            in_channels=fpn_out_channels * 2,
            conv_dims=head_channels,
            common_stride=4,
            norm="GN",
        )

        self.num_classes = num_classes

    def forward(self, pre_image, post_image):
        if pre_image.ndim != 4 or post_image.ndim != 4:
            raise ValueError(
                "输入必须是 [B, C, H, W] 四维 Tensor"
            )

        if pre_image.shape != post_image.shape:
            raise ValueError(
                "灾前、灾后影像尺寸必须相同。"
            )

        output_size = post_image.shape[-2:]

        # 共享同一个 Backbone，分别提取两个时相
        pre_features = self.backbone(pre_image)
        post_features = self.backbone(post_image)

        # 对应尺度沿通道维度拼接
        fused_features = {}

        for key in post_features:
            fused_features[key] = torch.cat(
                [
                    post_features[key],
                    pre_features[key],
                ],
                dim=1,
            )

        logits = self.sem_seg_head(
            fused_features,
            output_size=output_size,
        )

        return logits


if __name__ == "__main__":
    torch.set_num_threads(2)

    model = DamageResNetFPNAuthor(
        num_classes=5,
        pretrained=False,
    )

    model.eval()

    x = torch.randn(1, 3, 128, 128)

    with torch.no_grad():
        output = model(x, x)

    print("输出尺寸：", tuple(output.shape))
    print("NaN：", torch.isnan(output).any().item())
    print("Inf：", torch.isinf(output).any().item())

    print(
        "参数量：",
        sum(p.numel() for p in model.parameters()) / 1e6,
        "M",
    )

    print(
        "GroupNorm 数量：",
        sum(
            isinstance(m, nn.GroupNorm)
            for m in model.modules()
        ),
    )

    print(
        "FrozenBatchNorm 数量：",
        sum(
            isinstance(m, FrozenBatchNorm2d)
            for m in model.modules()
        ),
    )
