import pytest

from app.services.hcm_evidence import audit
from app.services.hcm_golden_rules import evaluate_single_golden_rule as evaluate


def test_screening_partial_evidence_cannot_release():
    row = dict(id="m", doc_id="x", end_node_name="收缩期喷射性杂音", relation_type="HAS_SYMPTOM",
               ev={"quote":"收缩期喷射性杂音和心电图异\n常"}, live=True, supported=True, reviewed_by="human")
    assert [c["passed"] for c in audit(1,[row],[])[0]] == [False,False,True,False]
    for confirmed, expected in [(None,"INSUFFICIENT_DATA"),(True,"NOT_APPLICABLE"),(False,"HIT")]:
        assert evaluate("HCM-G01",dict(confirmed_hcm=confirmed,unexplained_syncope=True))["status"] == expected


@pytest.mark.parametrize("age,mm,z,excluded,family,gene,expected",[
    (17,16,2,True,True,True,"NO_MATCH"), (17,10,2.01,True,None,None,"HIT"),
    (17,16,3,None,None,None,"INSUFFICIENT_DATA"),(18,12.9,3,True,True,True,"NO_MATCH"),
    (18,13,None,True,True,None,"HIT"),(18,14.9,None,True,None,True,"HIT"),
    (18,14,None,True,False,None,"INSUFFICIENT_DATA"),(18,15,None,None,None,None,"INSUFFICIENT_DATA"),
    (18,15,None,False,True,True,"NO_MATCH"),(18,15,None,True,None,None,"HIT")])
def test_morphology(age,mm,z,excluded,family,gene,expected):
    assert evaluate("HCM-G02",dict(age_years=age,max_lv_wall_thickness_mm=mm,
        pediatric_wall_thickness_z_score=z,secondary_hypertrophy_excluded=excluded,
        hcm_family_history=family,sarcomere_pathogenic_variant=gene))["status"] == expected


@pytest.mark.parametrize("rest,val,exercise,status,subtype,threshold",[
    (29,None,None,"INSUFFICIENT_DATA",None,None),
    (29,29,None,"INSUFFICIENT_DATA",None,None),
    (29,29,29,"NO_MATCH","non_obstructive",False),
    (29,30,None,"HIT","latent_obstruction",None),
    (29,29,50,"HIT","latent_obstruction",True),
    (30,None,None,"HIT","resting_obstruction",None),
    (49,None,None,"HIT","resting_obstruction",None),
    (50,None,None,"HIT","resting_obstruction",True)])
def test_gradients(rest,val,exercise,status,subtype,threshold):
    r=evaluate("HCM-G03",dict(confirmed_hcm=True,age_years=42,resting_lvotg_mmhg=rest,
        valsalva_lvotg_mmhg=val,exercise_lvotg_mmhg=exercise,refractory_symptoms_on_medical_therapy=True))
    assert (r["status"],r.get("inferred_subtype"),r["reaches_srt_gradient_50"]) == (status,subtype,threshold)
