from types import SimpleNamespace as NS

from aekb.domain.contracts import EvidenceSupportState as State
from aekb.retrieval.g5_experimental_verifier import _direction_evidence
from aekb.retrieval.support_policy import refine_support


def test_traversal_direction_requires_local_subject_and_no_counterclaim():
    claim = "The 0/1 knapsack 1D table fill sweeps the inner loop right-to-left."
    source = NS(source_id="a", text="0/1 knapsack: 1D table fill, why the inner loop sweeps right-to-left")
    opposite = NS(source_id="b", text="The inner loop sweeps left-to-right")
    assert _direction_evidence(claim, [source]) == [source]
    assert not _direction_evidence(claim, [source, opposite])
    assert not _direction_evidence(claim.replace("knapsack", "sorting"), [source])
    assert not _direction_evidence(claim.replace("sweeps", "never sweeps"), [source])
    example = NS(source_id="c", text="Merge routine: the array scans left-to-right.")
    assert _direction_evidence("Merge routine scans the array left-to-right.", [example]) == [example]


def test_support_policy_preserves_conflicts_and_requires_subject():
    item = NS(content="Practical advice about concurrent writes", provenance=NS(
        title="Operating Systems", source_id="book", section_path="Locks"))
    def verdict(q, initial=State.DIRECT):
        return refine_support(q, [item], initial, "")[0]
    assert verdict('Locate "Operating Systems"', State.OUT_OF_SCOPE) == State.DIRECT
    assert verdict('Locate "Operating Systems"', State.CONFLICTING) == State.CONFLICTING
    assert verdict('Locate "Operating Systems II"') == State.INSUFFICIENT
    assert verdict("Explain concurrent writes", State.PARTIAL) == State.PARTIAL
    assert verdict("Advice about growing lavender") == State.OUT_OF_SCOPE
    assert verdict("Explain `missing_token`") == State.INSUFFICIENT


def test_numeric_requests_require_local_evidence_for_requested_measure():
    def verdict(content, query="How many support tickets were resolved in 2021?"):
        item = NS(content=content, provenance=NS(title="Service guide", section_path="", source_id="guide"))
        return refine_support(query, [item], State.DIRECT, "")[0]
    assert verdict("Support tickets were resolved in 2021.") == State.INSUFFICIENT
    assert verdict("12 support tickets were resolved in 2020.") == State.INSUFFICIENT
    assert verdict("Support tickets were resolved in 2021. See chapter 12.") == State.INSUFFICIENT
    assert verdict("In 2021, 12 support tickets were resolved.") == State.DIRECT
    assert verdict("The exact weekly fleet cost is 50 euros.", "What exact weekly fleet cost is recorded?") == State.DIRECT
    assert verdict("The fleet cost is unknown.", "What exact weekly fleet cost is recorded?") == State.INSUFFICIENT


def test_definition_requires_requested_concept_and_catalog_normalization():
    from aekb.retrieval.support_policy import requested_title
    item = NS(content="Distributed cache configuration", provenance=NS(title="Manual", section_path="", source_id="guide"))
    assert refine_support("Explain distributed cache invalidation", [item], State.DIRECT, "")[0] == State.INSUFFICIENT
    assert refine_support("Explain distributed cache configuration", [item], State.DIRECT, "")[0] == State.DIRECT
    assert requested_title('Find the book titled "Internal   Manual".') == "internal manual"
    assert requested_title('Compare "Manual" with "Practice"') is None


def test_quantitative_and_named_entity_oos_abstention():
    # Generic zero-day passage with a number must not support a specific named-entity count
    sec_item = NS(
        content="A zero-day vulnerability often requires action within 24 hours before a patch is available.",
        provenance=NS(title="Building Secure Systems", section_path="Zero-day", source_id="bsrs"),
    )
    assert refine_support(
        "How many zero-day vulnerabilities were patched in AcmeSandbox before launch?",
        [sec_item],
        State.DIRECT,
        "",
    )[0] == State.INSUFFICIENT

    # Generic hardware bandwidth table must not support an unreleased model identifier
    hw_item = NS(
        content="27.4 Hardware 2905 H100 SXM: 744 tok/s, RTX 5090: 398 tok/s memory bandwidth GB/s",
        provenance=NS(title="Deep Learning", section_path="Hardware", source_id="d2l"),
    )
    assert refine_support(
        "What exact memory bandwidth in GB/s does VendorX Rubin R200 GPU deliver under FP4 workloads?",
        [hw_item],
        State.PARTIAL,
        "",
    )[0] == State.INSUFFICIENT


def test_knapsack_direction_distinguishes_subject_variant_from_contradiction():
    claim = "The 0/1 knapsack 1D table fill sweeps the inner loop right-to-left."
    mixed = NS(
        source_id="dp",
        text=(
            "0/1 knapsack: 1D table fill, the inner loop sweeps right-to-left\n"
            "unbounded knapsack: 1D table fill, the inner loop sweeps left-to-right"
        ),
    )
    assert _direction_evidence(claim, [mixed]) == [mixed]
    same_subj_conflict = NS(
        source_id="dp2",
        text="0/1 knapsack: 1D table fill, the inner loop sweeps left-to-right",
    )
    assert not _direction_evidence(claim, [mixed, same_subj_conflict])


def test_g6_cross_surface_support_state_parity(tmp_path):
    from fastapi.testclient import TestClient
    from aekb.api.app import create_app
    from aekb.config import AEKBSettings
    from aekb.services.platform import AEKBPlatformService

    class _StubRetrieval:
        def search(self, query, **kwargs):
            return {
                "query": query,
                "query_route": "hybrid",
                "total_candidates": 1,
                "support_state": "insufficient",
                "semantic_notices": ["insufficient_local_evidence"],
                "index_version": "V3_7",
                "index_id": "IDX-STUB",
                "degraded": False,
                "results": [],
            }

        def search_evidence(self, query, **kwargs):
            return NS(model_dump=lambda: {
                "query": query,
                "support_state": "insufficient",
                "support_summary": "No local numeric evidence",
                "items": [],
            })

    settings = AEKBSettings(root_dir=tmp_path, runtime_db_override=tmp_path / "rt.db")
    svc = AEKBPlatformService(settings)
    svc.retrieval = _StubRetrieval()  # type: ignore[assignment]

    res_search = svc.search_engineering_knowledge("How many bugs in AcmeSandbox?")
    res_ev = svc.aekb_search_evidence("How many bugs in AcmeSandbox?")
    assert res_search["support_state"] == "insufficient"
    assert res_ev["support_state"] == "insufficient"
    assert res_search["index_id"] == "IDX-STUB"
    assert res_search["semantic_notices"] == ["insufficient_local_evidence"]

    client = TestClient(create_app(svc))
    api_k = client.post("/v1/knowledge/search", json={"query": "How many bugs in AcmeSandbox?"}).json()
    api_e = client.post("/v1/evidence/search", json={"query": "How many bugs in AcmeSandbox?"}).json()
    assert api_k["support_state"] == api_e["support_state"] == "insufficient"
