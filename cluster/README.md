# C2 Stage 4 cluster training

The three isolated classifier experiments run as one serial Slurm GPU array:

```text
array task 0: baseline
array task 1: class_weight
array task 2: balanced_sampling
```

`--array=0-2%1` keeps the strategies sequential so they do not compete for the
same GPU allocation. The job reads train/val only and does not evaluate test.

On the remote cluster:

```bash
cd /eaas/default/groups/public_cluster/home/u202530506116
bash Remote-image-stage4-c2/cluster/submit_c2_stage4_training.sh
```

If the repository has not been cloned yet:

```bash
git clone --branch feature/c2-stage4-eval \
  https://github.com/Funray-fan/Remote-image.git \
  /eaas/default/groups/public_cluster/home/u202530506116/Remote-image-stage4-c2
bash /eaas/default/groups/public_cluster/home/u202530506116/Remote-image-stage4-c2/cluster/submit_c2_stage4_training.sh
```

Fast smoke test:

```bash
MAX_STEPS=10 EPOCHS=1 BATCH_SIZE=2 \
bash cluster/submit_c2_stage4_training.sh
```

Before a full run, confirm `SOURCE_MANIFEST_DIR`, `DATA_ROOT`, `BUILDING_LABELS`
and especially `BASE_CHECKPOINT`. The default base checkpoint follows the
previous server handoff path for `building_damage_hierarchical/best_model.pth`.
If a combined localizer+classifier checkpoint is available, set
`BASE_CHECKPOINT` to that file so the resulting checkpoint remains a complete
two-stage package.

Logs are written to `logs/c2_stage4_train_<array-job>_<task>.log`; each task
writes to a distinct directory under `outputs/c2_training/`.
