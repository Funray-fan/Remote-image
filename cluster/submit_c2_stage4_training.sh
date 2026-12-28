#!/bin/bash
# Prepare the remote branch/manifest and submit the three isolated C2 jobs.

set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/Funray-fan/Remote-image.git}"
BRANCH="${BRANCH:-feature/c2-stage4-eval}"
PROJECT_DIR="${PROJECT_DIR:-/eaas/default/groups/public_cluster/home/u202530506116/Remote-image-stage4-c2}"
SOURCE_MANIFEST_DIR="${SOURCE_MANIFEST_DIR:-/eaas/default/groups/public_cluster/home/u202530506116/Remote-image-C2-clean/data_manifests}"
DATA_ROOT="${DATA_ROOT:-/eaas/default/groups/public_cluster/home/u202530506116/xbd_data}"
BUILDING_LABELS="${BUILDING_LABELS:-/eaas/default/groups/public_cluster/home/u202530506116/xbd_building_labels/building_labels.csv}"
COMBINED_BASE="${COMBINED_BASE:-/eaas/default/groups/public_cluster/home/u202530506116/Remote-image-C2-clean/models/damage-two-stage-hierarchical-r50/v1/model.pt}"
CLASSIFIER_BASE="${CLASSIFIER_BASE:-/eaas/default/groups/public_cluster/home/u202530506116/Remote-image-C2-clean/checkpoints/building_damage_hierarchical/best_model.pth}"
PYTHON="${PYTHON:-/home/u202530506116/app/miniconda3/envs/torch/bin/python}"
MANIFEST_DIR="${MANIFEST_DIR:-$PROJECT_DIR/outputs/c2_cluster}"

if [ ! -d "$PROJECT_DIR/.git" ]; then
  git clone --branch "$BRANCH" "$REPO_URL" "$PROJECT_DIR"
else
  git -C "$PROJECT_DIR" fetch origin "$BRANCH"
  git -C "$PROJECT_DIR" switch "$BRANCH"
  git -C "$PROJECT_DIR" pull --ff-only origin "$BRANCH"
fi

for required in "$SOURCE_MANIFEST_DIR/train.csv" "$SOURCE_MANIFEST_DIR/val.csv" "$SOURCE_MANIFEST_DIR/test.csv" "$BUILDING_LABELS"; do
  if [ ! -f "$required" ]; then
    echo "missing required remote input: $required" >&2
    exit 1
  fi
done
if [ ! -x "$PYTHON" ]; then
  echo "PyTorch environment interpreter not found: $PYTHON" >&2
  exit 1
fi
if [ -z "${BASE_CHECKPOINT:-}" ]; then
  if [ -f "$COMBINED_BASE" ]; then
    BASE_CHECKPOINT="$COMBINED_BASE"
  else
    BASE_CHECKPOINT="$CLASSIFIER_BASE"
  fi
fi
if [ ! -f "$BASE_CHECKPOINT" ]; then
  echo "base classifier checkpoint not found: $BASE_CHECKPOINT" >&2
  echo "Set BASE_CHECKPOINT to the released hierarchical classifier checkpoint." >&2
  exit 1
fi

mkdir -p "$PROJECT_DIR/logs" "$PROJECT_DIR/outputs/c2_training" "$MANIFEST_DIR"
export PYTHONPATH="$PROJECT_DIR/src"

if [ ! -f "$MANIFEST_DIR/dataset_manifest.json" ]; then
  "$PYTHON" "$PROJECT_DIR/scripts/c2_build_cluster_manifest.py" \
    --source-manifest-dir "$SOURCE_MANIFEST_DIR" \
    --data-root "$DATA_ROOT" \
    --building-labels "$BUILDING_LABELS" \
    --output-dir "$MANIFEST_DIR" \
    --dataset-version xbd-event-split-stage4
fi

cd "$PROJECT_DIR"
echo "Submitting baseline, class_weight and balanced_sampling as one serial GPU array."
sbatch \
  --export=ALL,PROJECT_DIR="$PROJECT_DIR",PYTHON="$PYTHON",DATASET_MANIFEST="$MANIFEST_DIR/dataset_manifest.json",BASE_CHECKPOINT="$BASE_CHECKPOINT",EPOCHS="${EPOCHS:-2}",BATCH_SIZE="${BATCH_SIZE:-2}",LEARNING_RATE="${LEARNING_RATE:-0.00008}",MAX_STEPS="${MAX_STEPS:-}" \
  cluster/c2_stage4_train_array.slurm
