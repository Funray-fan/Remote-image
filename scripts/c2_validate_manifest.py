#!/usr/bin/env python3
"""Load and validate a C2 model manifest and optional inference overrides."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

from remote_image.modules.damage.manifest import (  # noqa: E402
    ManifestError,
    load_model_manifest,
    resolve_inference_options,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--overrides", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    try:
        manifest = load_model_manifest(args.manifest)
        overrides = {}
        if args.overrides:
            with args.overrides.open("r", encoding="utf-8") as handle:
                overrides = json.load(handle)
        resolved = resolve_inference_options(manifest, overrides)
    except (OSError, json.JSONDecodeError, ManifestError) as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1

    payload = {
        "status": "valid",
        "model_name": manifest.model_name,
        "model_version": manifest.model_version,
        "manifest_status": manifest.status,
        "resolved_options": resolved.to_dict(),
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(
            f"VALID {manifest.model_name}:{manifest.model_version} "
            f"options={resolved.to_dict()}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
