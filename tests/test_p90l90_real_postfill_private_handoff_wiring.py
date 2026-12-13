"""No-order source-level regression for immediate P90 v3 first-fill handoff."""
from __future__ import annotations

import ast
from pathlib import Path


def test_protected_entry_does_not_own_trailing_or_exit_decision():
    runtime = Path("operations/connectivity/private_runtime.py").read_text(
        encoding="utf-8"
    )
    node = next(
        x for x in ast.parse(runtime).body
        if isinstance(x, ast.FunctionDef) and x.name == "execute_command"
    )
    body = ast.get_source_segment(runtime, node)
    assert body is not None
    assert "p90_real_postfill: tuple[str, str, tuple[str, ...]] | None = None" in body
    assert "p90_real_postfill = (" in body
    assert "_complete_protected_p90_entry(" in body
    assert "handoff_real_first_protected_fill(" not in body
    assert "_execute_first_fill_trailing(" not in body
    # Generic Execution still handles Exit-owned SET_TRAILING commands.
    assert "elif kind" in body
    # No EXIT decision/command is created in the Entry worker, even if
    # the Exchange has already accepted its initial TP and -10% SL.
    assert body.index("_complete_protected_p90_entry(") < (
        body.index('reconcile(connection, key, secret, "after_command")')
    )
    consumer = Path(
        "operations/connectivity/universal_exit_consumer.py"
    ).read_text(encoding="utf-8")
    assert "run_p90_exit_once(connection, now=current, **source_args)" in consumer
    exit_owner = Path(
        "operations/connectivity/p90_real_independent_exit.py"
    ).read_text(encoding="utf-8")
    assert "P90RealPostfillExitPort(" in exit_owner
    assert "P90RealExitExecutionPort(" in exit_owner
    assert "read_real_postfill_source_window(" in exit_owner
    assert "P90PrivateProofClient(" in exit_owner



def test_source_broker_is_bound_to_live_observer_not_private_credentials():
    runtime = Path("operations/monitoring/universal_entry_shadow.py").read_text(
        encoding="utf-8"
    )
    node = next(
        x for x in ast.parse(runtime).body
        if isinstance(x, ast.FunctionDef) and x.name == "_run_observer_epoch"
    )
    body = ast.get_source_segment(runtime, node)
    assert body is not None
    assert "target=serve_source_windows" in body
    assert "real_source_broker_thread.start()" in body
    assert "source_broker_ready.wait(timeout=3.0)" in body
    assert "read_exact_source_position(" in body
    assert "real_source_broker_stop.set()" in body
    assert "P90_REAL_POSTFILL_SOURCE_BROKER_NOT_BOUND" in body


def test_first_fill_source_helpers_contain_no_direct_bybit_mutation():
    source = Path(
        "operations/monitoring/p90l90_real_postfill_source_broker.py"
    ).read_text(encoding="utf-8")
    client = Path(
        "operations/connectivity/p90l90_real_postfill_source_client.py"
    ).read_text(encoding="utf-8")
    helper = Path(
        "operations/connectivity/p90l90_real_postfill_handoff.py"
    ).read_text(encoding="utf-8")
    assert "api_post(" not in source + client + helper
    assert "POST /v5/" not in source + client + helper
    assert "P90RealPostfillExitPort(" in helper
    assert "P90RealExitExecutionPort(" in helper
    assert "read_real_postfill_source_window(" in helper



def test_generic_reconcile_does_not_erase_signed_first_fill_order_execution_ids():
    """REAL postfill reads original signed IDs after generic account readback."""
    src = Path("operations/connectivity/private_runtime.py").read_text(
        encoding="utf-8"
    )
    module = ast.parse(src)
    reconcile_fn = next(
        node for node in module.body
        if isinstance(node, ast.FunctionDef) and node.name == "reconcile_position_ownership"
    )
    body = ast.get_source_segment(src, reconcile_fn)
    assert body is not None
    assert "initial_protection_evidence=" in body
    preserve = body.index("WHEN strategy_version=%s")
    signed = body.index("='SIGNED_BYBIT_MARKET_FILL_AND_POSITION'", preserve)
    keep = body.index("THEN initial_protection_evidence", signed)
    fallback = body.index("THEN %s::jsonb", keep)
    assert preserve < signed < keep < fallback
    assert '"2.0-p90l90-real-main-sub-20261028"' in body
    # A signed opening order is NOT the same as generic position-state
    # reconciliation; general account reads cannot rewrite its exact IDs.
    assert '"source": "BYBIT_POSITION_RECONCILIATION"' in body



def test_postfill_and_live_exit_have_mapping_rows_on_same_pg_transaction():
    """The private worker itself must remain tuple-row for Exchange inventory."""
    src = Path(
        "operations/connectivity/p90l90_real_postfill_handoff.py"
    ).read_text(encoding="utf-8")
    module = ast.parse(src)
    handoff = next(
        node for node in module.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "handoff_real_first_protected_fill"
    )
    body = ast.get_source_segment(src, handoff)
    assert body is not None
    assert "exit_db = P90RealMappedExitConnection(connection)" in body
    assert "load_exit_binding(\n        exit_db," in body
    assert "load_exit_binding(\n            exit_db," in body
    assert "P90RealExitExecutionPort(\n        exit_db," in body
    assert "PostgresExitShadowStore(exit_db)" in body
    assert "signed_position_reader(connection)" in body


def test_private_worker_postfill_modules_import_under_exact_service_path() -> None:
    runtime = Path("operations/connectivity/private_runtime.py").read_text(
        encoding="utf-8"
    )
    handoff = Path(
        "operations/connectivity/p90l90_real_postfill_handoff.py"
    ).read_text(encoding="utf-8")
    unit = Path("operations/systemd/cripta-private-runtime@.service").read_text(
        encoding="utf-8"
    )
    assert "from p90l90_real_postfill_handoff import (" not in runtime
    consumer = Path(
        "operations/connectivity/universal_exit_consumer.py"
    ).read_text(encoding="utf-8")
    assert "importlib.import_module(" in consumer
    assert 'f"{__package__}.p90_real_independent_exit"' in consumer
    assert 'else "p90_real_independent_exit"' in consumer
    assert "from p90l90_real_postfill_source_client import (" in handoff
    assert "from operations.connectivity.p90l90_real_postfill_source_client" not in handoff
    assert (
        "/srv/cripta/runtime/current/operations/connectivity"
        in unit
    )


def test_first_fill_handoff_failure_uses_canonical_entry_gate_reason() -> None:
    runtime = Path("operations/connectivity/private_runtime.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(runtime)
    handler = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "handle_exchange_mutation_barrier"
    )
    body = ast.get_source_segment(runtime, handler)
    assert body is not None
    assert 'error = f"EXCHANGE_MUTATION_BARRIER:' in body
    assert 'str(exc).startswith(' in body
    assert '"P90_REAL_FIRST_FILL_NATIVE_EXIT_HANDOFF_UNVERIFIED:"' in body
    assert "REAL_ENTRY_RUNTIME_NOT_READY_REASON" in body
    assert "disarm_new_entries(connection, gate_reason)" in body
    # Detailed failure remains durable diagnostics; only the global new-Entry
    # gate is normalized so the existing P90 Exit owner remains attached.
    assert "error[:500]" in body
