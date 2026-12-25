from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime,timezone
from remote_image.modules.data.ortho import register_stage3_ortho,study_area_from_file
from remote_image.modules.uav.interfaces import check_orthomosaic,build_orthomosaic
from remote_image.core.contracts import OrthomosaicRequest
from remote_image.modules.damage.interfaces import check_applicability
from remote_image.core.model_manifest import load_model_manifest
from remote_image.core.serialization import to_payload
import json,shutil
root=Path.cwd()
f=root/"tests/fixtures/stage3_synthetic"
area=study_area_from_file(f/"ortho_area.geojson")
m=load_model_manifest(root/"models/manifests/damage-two-stage-hierarchical-r50-v2.json",project_root=root)
import os
os.environ.pop("REMOTE_IMAGE_ODM_COMMAND",None)  # isolate missing-engine check in this process
(root/"work").mkdir(exist_ok=True)
with TemporaryDirectory() as td:
 d=Path(td); source=d/"raw";source.mkdir()
 req=OrthomosaicRequest("fixture",area,source,"unknown","none",None,d/"export")
 try:build_orthomosaic(req)
 except Exception as e:print("raw command probe, no engine or photos:",e)
 dst=source/"odm_orthophoto"/"odm_orthophoto.tif"
 dst.parent.mkdir(); shutil.copyfile(f/"ortho_source.tif",dst)
 a=build_orthomosaic(req)
 b=register_stage3_ortho(event_id="fixture",ortho_path=a.path,study_area=area,target_crs="EPSG:32650",output_dir=d/"reg",source="synthetic",license_id="synthetic-fixture",source_type="uav_orthomosaic",is_substitute=True,acquired_at=datetime(2023,8,5,tzinfo=timezone.utc))
 q=check_orthomosaic(b.ortho_asset,None,"EPSG:32650",.8)
 c=check_applicability(m,b.ortho_asset)
 result=dict(fixture_only=True,raw_reconstruction=False,registration=b.report.status,coverage=b.report.metrics["study_area_coverage"],ortho_qa=q.status,metrics=q.metrics,gate=to_payload(c))
 print(json.dumps(result,ensure_ascii=False,indent=2))
 (root/'work/ortho-check4.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
 assert c.applicability!='applicable' and q.status!="fail" and b.report.status!="fail"
