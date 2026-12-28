#!/bin/bash
#SBATCH --job-name=c2-stage4-train
#SBATCH --partition=gpu
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=4
#SBATCH --gres=gpu:1
#SBATCH --array=0-2%1
#SBATCH --time=12:00:00
#SBATCH --output=logs/c2_stage4_train_%A_%a.log

set -euo pipefail

PROJECT_DIR="${PROJECT_DIR:-/eaas/default/groups/public_cluster/home/u202530506116/Remote-image-stage4-c2}"
PYTHON="${PYTHON:-/home/u202530506116/app/miniconda3/envs/torch/bin/python}"
DATASET_MANIFEST="${DATASET_MANIFEST:-$PROJECT_DIR/outputs/c2_cluster/dataset_manifest.json}"
COMBINED_BASE="${COMBINED_BASE:-/eaas/default/groups/public_cluster/home/u202530506116/Remote-image-C2-clean/models/damage-two-stage-hierarchical-r50/v1/model.pt}"
CLASSIFIER_BASE="${CLASSIFIER_BASE:-/eaas/default/groups/public_cluster/home/u202530506116/Remote-image-C2-clean/checkpoints/building_damage_hierarchical/best_model.pth}"
if [ -z "${BASE_CHECKPOINT:-}" ]; then
  if [ -f "$COMBINED_BASE" ]; then
    BASE_CHECKPOINT="$COMBINED_BASE"
  else
    BASE_CHECKPOINT="$CLASSIFIER_BASE"
  fi
fi
EPOCHS="${EPOCHS:-2}"
BATCH_SIZE="${BATCH_SIZE:-2}"
LEARNING_RATE="${LEARNING_RATE:-0.00008}"

strategies=(baseline class_weight balanced_sampling)
STRATEGY="${strategies[$SLURM_ARRAY_TASK_ID]}"
RUN_DIR="${RUN_DIR:-$PROJECT_DIR/outputs/c2_training/${STRATEGY}-job${SLURM_JOB_ID}-task${SLURM_ARRAY_TASK_ID}}"

if [ -d /opt/app/nvidia/595.84/lib ]; then
  export LD_LIBRARY_PATH="/opt/app/nvidia/595.84/lib:${LD_LIBRARY_PATH:-}"
fi
export PYTHONPATH="$PROJECT_DIR/src"

cd "$PROJECT_DIR"
mkdir -p logs outputs/c2_training

echo "job=$SLURM_JOB_ID array_task=$SLURM_ARRAY_TASK_ID node=$SLURMD_NODENAME strategy=$STRATEGY"
echo "project=$PROJECT_DIR"
echo "manifest=$DATASET_MANIFEST"
echo "base_checkpoint=$BASE_CHECKPOINT"
echo "run_dir=$RUN_DIR"

test -f "$DATASET_MANIFEST"
test -f "$BASE_CHECKPOINT"

nvidia-smi
"$PYTHON" -c "import torch; assert torch.cuda.is_available(), 'GPU was not allocated'; print('torch', torch.__version__, 'cuda', torch.version.cuda, 'ready', torch.cuda.is_available())"

if [ -n "${MAX_STEPS:-}" ]; then
  "$PYTHON" -u scripts/c2_stage4_train.py \
    --dataset-manifest "$DATASET_MANIFEST" \
    --strategy "$STRATEGY" \
    --output-dir "$RUN_DIR" \
    --model-version "${STRATEGY}-v1" \
    --base-checkpoint "$BASE_CHECKPOINT" \
    --epochs "$EPOCHS" \
    --batch-size "$BATCH_SIZE" \
    --learning-rate "$LEARNING_RATE" \
    --device cuda \
    --crop-size 128 \
    --context-ratio 0.30 \
    --amp \
    --max-steps "$MAX_STEPS"
else
  "$PYTHON" -u scripts/c2_stage4_train.py \
    --dataset-manifest "$DATASET_MANIFEST" \
    --strategy "$STRATEGY" \
    --output-dir "$RUN_DIR" \
    --model-version "${STRATEGY}-v1" \
    --base-checkpoint "$BASE_CHECKPOINT" \
    --epochs "$EPOCHS" \
    --batch-size "$BATCH_SIZE" \
    --learning-rate "$LEARNING_RATE" \
    --device cuda \
    --crop-size 128 \
    --context-ratio 0.30 \
    --amp
fi

echo "completed=$RUN_DIR"
