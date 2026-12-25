from dataclasses import replace
import pytest
from deploy.clinical.native_quarantine_contract import (
    MANDATORY_ROUTE_TESTS, EnrolledRole, Commissioning, RoleReadback,
    QuarantineReadback, assess,
)

def fixture():
    roles=tuple(EnrolledRole(r, str(i)*64, (str(i+3)*64,))
                for i,r in enumerate(("hid","audio","lighting"),1))
    e=Commissioning(True,"a"*64,"b"*64,"c"*64,"e"*64,"dedicated_usbipd_ingress",
                    roles,"d"*64,MANDATORY_ROUTE_TESTS,True)
    obs=tuple(RoleReadback(r.role,r.native_instance,True,0,(),r.known_share_fingerprints,r.known_share_fingerprints,0) for r in roles)
    o=QuarantineReadback(e.host,e.branch,e.guardian_source,e.transport_fingerprint,e.proof_sha256,"e"*32,
        4,10000,8000,8100,9000,e.enforcement_scope,True,True,True,
        True,True,True,True,obs,0,0,True,False,None)
    return e,o

def review(e,o,**kw):
    d=dict(independent_signature_verified=True,actual_commissioning_verified=True,
           host_epoch="e"*32,now_monotonic_ms=10000,previous_verified_sequence=3)
    d.update(kw);r=assess(e,o,**d)
    assert r.actuator_authorized is False and r.guest_admission_authorized is False
    return r

def test_positive_synthetic_only_for_guardian_review():
    e,o=fixture()
    assert review(e,o).evidence_qualified_for_guardian_review
    assert review(e,replace(o,current_protected=False)).evidence_qualified_for_guardian_review

@pytest.mark.parametrize("changes",[
 {"enabled":False}, {"host":"bad"}, {"proof_sha256":"bad"},
 {"enforcement_scope":"guest_cooperative_file"},
 {"route_tests":MANDATORY_ROUTE_TESTS-{"first_claim_race"}},
 {"route_tests":MANDATORY_ROUTE_TESTS-{"native_local_ipv6"}},
 {"route_tests":MANDATORY_ROUTE_TESTS-{"prelogin_boot_default_deny"}},
 {"route_tests":MANDATORY_ROUTE_TESTS-{"unrelated_role_isolation"}},
 {"actual_independent_output_inhibition_qualified":False},
])
def test_bad_commissioning(changes):
    e,o=fixture();assert not review(replace(e,**changes),o).evidence_qualified_for_guardian_review

@pytest.mark.parametrize("changes",[
 {"independent_signature_verified":False},{"actual_commissioning_verified":False},
 {"host_epoch":"f"*32},{"now_monotonic_ms":15001},{"now_monotonic_ms":9999},
 {"previous_verified_sequence":4},{"previous_verified_sequence":5},
])
def test_bad_source_clock_replay(changes):
    e,o=fixture();assert not review(e,o,**changes).evidence_qualified_for_guardian_review

@pytest.mark.parametrize("changes",[
 {"host":"f"*64},{"branch":"f"*64},{"guardian_source":"f"*64},
 {"commissioned_proof_sha256":"f"*64},{"host_epoch":"f"*32},{"transport_fingerprint":"f"*64},
 {"sequence":0},{"sequence":True},{"monotonic_ms":False},
 {"inventory_complete":False},{"relevant_policy_inventory_complete":False},
 {"actual_native_barrier_closed":False},{"actual_output_inhibited":False},
 {"durable_attach_admission_fence":False},{"old_guest_egress_impossible":False},
 {"current_branch_exact":False},{"foreign_share_count":1},{"foreign_current_claim_count":1},
 {"foreign_current_claim_count":None},{"foreign_inventory_unchanged":False},{"unresolved_prior_protected":True},
 {"unresolved_prior_protected":None},{"current_protected":True},{"current_protected":0},
 {"barrier_closed_ms":8200},{"barrier_closed_ms":8100},{"last_unshare_confirmed_ms":10001},
 {"first_unshare_ms":800},{"last_unshare_confirmed_ms":8000},
 {"enforcement_scope":"exact_role_ingress"},
])
def test_bad_current_evidence(changes):
    e,o=fixture();assert not review(e,replace(o,**changes)).evidence_qualified_for_guardian_review

@pytest.mark.parametrize("changes",[
 {"native_absent":False},{"usbip_claim_count":1},{"usbip_claim_count":None},
 {"native_instance":"f"*64},{"role":"rfid"},
 {"current_persisted_share_fingerprints":("a"*64,)},
 {"current_persisted_share_fingerprints":None},{"prior_persisted_share_fingerprints":("f"*64,)},
 {"removed_share_fingerprints":()},{"removed_share_fingerprints":("f"*64,)},
 {"removed_share_fingerprints":None},{"relevant_auto_bind_allow_count":1},
 {"relevant_auto_bind_allow_count":None},
])
def test_exact_role_inventory_and_no_first_claim(changes):
    e,o=fixture();bad=replace(o.roles[0],**changes)
    assert not review(e,replace(o,roles=(bad,)+o.roles[1:])).evidence_qualified_for_guardian_review

def test_missing_or_duplicate_role_or_share_denied():
    e,o=fixture()
    assert not review(e,replace(o,roles=o.roles[:2])).evidence_qualified_for_guardian_review
    assert not review(e,replace(o,roles=(o.roles[0],o.roles[0],o.roles[2]))).evidence_qualified_for_guardian_review
    bad=replace(e.role_inventory[0],known_share_fingerprints=e.role_inventory[1].known_share_fingerprints)
    assert not review(replace(e,role_inventory=(bad,)+e.role_inventory[1:]),o).evidence_qualified_for_guardian_review

def test_exact_role_ingress_can_review_foreign_only_if_commissioned_separately():
    e,o=fixture()
    e=replace(e,enforcement_scope="exact_role_ingress")
    o=replace(o,enforcement_scope="exact_role_ingress",foreign_share_count=1,foreign_current_claim_count=1)
    assert review(e,o).evidence_qualified_for_guardian_review
    assert not review(e,replace(o,actual_native_barrier_closed=False)).evidence_qualified_for_guardian_review

def test_exact_preexisting_unbound_role_needs_no_guessed_removal():
    e,o=fixture()
    old=o.roles[0]
    clean=replace(old,prior_persisted_share_fingerprints=(),removed_share_fingerprints=())
    assert review(e,replace(o,roles=(clean,)+o.roles[1:])).evidence_qualified_for_guardian_review
    guessed=replace(clean,removed_share_fingerprints=old.removed_share_fingerprints)
    assert not review(e,replace(o,roles=(guessed,)+o.roles[1:])).evidence_qualified_for_guardian_review
