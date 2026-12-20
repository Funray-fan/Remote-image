# Final model loading

The v2 manifest is:

```text
models/manifests/damage-two-stage-hierarchical-r50-v2.json
```

The combined model package is not committed to Git:

```text
models/damage-two-stage-hierarchical-r50/v1/model.pt
```

SHA-256:

```text
77bbe65181d5e66a48bb3e6905bcba86fb45f6148ae12cd1c1360318867de2b3
```

The package contains both state dictionaries:

```text
localizer_state_dict
classifier_state_dict
```

Load both models with strict key checking:

```python
from remote_image.modules.damage.final_model_loader import (
    load_final_model_bundle,
)

bundle = load_final_model_bundle(
    "models/damage-two-stage-hierarchical-r50/v1/model.pt",
    "cuda",
)
localizer = bundle.localizer
classifier = bundle.classifier
```

`localizer` is a `DamageResNetUNetMultiTask`. It accepts pre-event and
post-event RGB tensors and returns `building_logits` and `damage_logits`.

`classifier` is a `HierarchicalBuildingDamageClassifier`. It accepts pre-event
RGB, post-event RGB and a building mask, and returns `damage_logits` and
`severity_logits`. The final public class mapping combines those heads as:

```text
damage=no-damage                  -> no-damage
damage=damage, severity=minor     -> minor-damage
damage=damage, severity=major     -> major-damage
damage=damage, severity=destroyed -> destroyed
low confidence or empty footprint -> un-classified
```

The strict package loader is:

```text
src/remote_image/modules/damage/final_model_loader.py
```

The full v2 `DamageModel` adapter is:

```text
src/remote_image/modules/damage/final_adapter.py
```

Register the adapter loader with C1:

```python
from remote_image.core.model_runtime import DamageRuntime
from remote_image.modules.damage.final_adapter import (
    make_final_damage_loader,
)

runtime = DamageRuntime(project_root=".")
runtime.register_model_loader(
    "damage-two-stage-hierarchical-r50",
    "v1",
    make_final_damage_loader(output_root="outputs"),
)
model = runtime.load_model(
    "models/manifests/damage-two-stage-hierarchical-r50-v2.json",
    device="cuda",
)
```
