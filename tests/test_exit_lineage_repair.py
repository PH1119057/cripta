def test_exit_lineage_repair_rewrites_only_exact_request():
    import component_dependency_prepare as stage

    request = {
        "schema_version": 6,
        "operation": "PREPARE_SEALED_SUCCESSOR",
        "component": "EXIT",
        "source_commit": "a" * 40,
        "baseline_commit": "b" * 40,
        "dependency_digest": "c" * 64,
        "prior_manifest_sha256": "d" * 64,
        "prior_unit_sha256": "e" * 64,
        "prior_binding_main": "f" * 40,
        "prior_binding_request_sha256": "0" * 64,
        "prior_successor_main": "1" * 40,
        "prior_successor_request_sha256": "2" * 64,
        "preinitial_market_observation_sha256": "3" * 64,
        "preinitial_market_source_commit": "4" * 40,
        "preinitial_market_artifact_digest": "5" * 64,
        "preinitial_market_dependency_digest": "6" * 64,
    }
    raw = stage.dep.canonical(request)
    with stage._pinned_exit_lineage_repair(
        raw_sha256=stage.dep.digest(raw), baseline_commit="b" * 40,
        requested_prior_manifest_sha256="d" * 64,
        verified_prior_manifest_sha256="7" * 64,
        verified_prior_successor_main="8" * 40,
        verified_prior_successor_request_sha256="9" * 64,
    ):
        repaired = stage._successor_request(raw)
        assert repaired["prior_manifest_sha256"] == "7" * 64
        assert repaired["prior_successor_main"] == "8" * 40
        assert repaired["prior_successor_request_sha256"] == "9" * 64
    assert stage._successor_request(raw)["prior_manifest_sha256"] == "d" * 64


def test_host_reuse_propagates_lineage_repair_to_dynamic_stage():
    import component_dependency_prepare as stage
    import component_release_host as host

    repair = {
        "raw_sha256": "a" * 64,
        "baseline_commit": "b" * 40,
        "requested_prior_manifest_sha256": "c" * 64,
        "verified_prior_manifest_sha256": "d" * 64,
        "verified_prior_successor_main": "e" * 40,
        "verified_prior_successor_request_sha256": "f" * 64,
    }
    assert stage._EXIT_LINEAGE_REPAIR.get() is None
    with host._pinned_stage_exit_lineage_repair(stage, repair):
        assert stage._EXIT_LINEAGE_REPAIR.get() is not None
        assert stage._EXIT_LINEAGE_REPAIR.get()[3] == "d" * 64
    assert stage._EXIT_LINEAGE_REPAIR.get() is None
