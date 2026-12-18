from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest import TestCase

from bybit_workbench.strategy_monitor.demands import DataDemand
from bybit_workbench.strategy_monitor.engine import (
    AlgorithmResult,
    CandidateDraft,
    Checkpoint,
    InputFact,
    MarketFrame,
    Scope,
    ScopeKey,
    ScopeStatus,
    calculate,
    run_cycle,
    run_scope,
)
from bybit_workbench.universal_entry.contracts import FrozenPolicy, TradeDirection

NOW = datetime(2026, 12, 18, 12, tzinfo=UTC)
POLICY = FrozenPolicy.from_mapping()
DEMAND = DataDemand(
    "closed_candle.v1", "source", "instrument", "AAA", "5m", 48, 60, "closed", "original",
)
KEY = ScopeKey("a", 1, "strategy", "1", "fp", "plan", "source", "instrument", "AAA")
SCOPE = Scope(KEY, "test.v1", POLICY, (DEMAND,), frozenset({TradeDirection.LONG}), 30,
              DEMAND.data_type_id, DEMAND.grain)
FRAME = MarketFrame("source", "instrument", 100, None, "original-1", NOW, True, (
    InputFact(DEMAND, NOW, 48, True, POLICY),
))


def algorithm(
    parameters: FrozenPolicy, previous: FrozenPolicy | None, frame: MarketFrame,
) -> AlgorithmResult:
    return AlgorithmResult(FrozenPolicy.from_mapping({"last": frame.source_event_id}), (
        CandidateDraft(TradeDirection.LONG, Decimal("42.5"), parameters),
    ))


class MemoryStore:
    def __init__(self) -> None:
        self.rows: dict[ScopeKey, Checkpoint] = {}
        self.status: dict[ScopeKey, ScopeStatus] = {}
        self.commits = 0
        self.lose_response = False

    def read_checkpoint(self, key: ScopeKey) -> Checkpoint | None:
        return self.rows.get(key)

    def commit(self, checkpoint: Checkpoint) -> bool:
        self.rows[checkpoint.key] = checkpoint
        self.commits += 1
        if self.lose_response:
            self.lose_response = False
            raise OSError("disconnected")
        return True

    def record_status(self, key: ScopeKey, status: ScopeStatus, now: datetime) -> None:
        self.status[key] = status


class EngineTests(TestCase):
    def test_compute_and_idempotent_unknown_commit_recovery(self) -> None:
        store = MemoryStore()
        store.lose_response = True
        registry = {"test.v1": algorithm}
        status = run_scope(SCOPE, store, lambda *_: FRAME, registry, NOW)
        self.assertEqual(status.reason, "COMMIT_OUTCOME_UNKNOWN")
        self.assertIsNone(status.output_ok)
        candidate_id = store.rows[KEY].candidates[0].candidate_id
        status = run_scope(SCOPE, store, lambda *_: FRAME, registry, NOW)
        self.assertEqual(status.reason, "EXACT_REPLAY")
        self.assertEqual(store.commits, 1)
        self.assertEqual(store.rows[KEY].candidates[0].candidate_id, candidate_id)

    def test_multiple_events_per_publication_preserve_order(self) -> None:
        store = MemoryStore()
        registry = {"test.v1": algorithm}
        run_scope(SCOPE, store, lambda *_: FRAME, registry, NOW)
        first_id = store.rows[KEY].candidates[0].candidate_id
        next_frame = replace(
            FRAME, previous_publication_id=FRAME.publication_id, previous_event_index=0,
            event_index=1, source_event_id="original-2",
        )
        gap = replace(next_frame, event_index=2)
        self.assertFalse(run_scope(SCOPE, store, lambda *_: gap, registry, NOW).input_ok)
        self.assertEqual(store.rows[KEY].event_index, 0)
        status = run_scope(SCOPE, store, lambda *_: next_frame, registry, NOW)
        self.assertTrue(status.output_ok)
        self.assertEqual(status.event_index, 1)
        self.assertNotEqual(store.rows[KEY].candidates[0].candidate_id, first_id)
        self.assertEqual(
            run_scope(SCOPE, store, lambda *_: next_frame, registry, NOW).reason,
            "EXACT_REPLAY",
        )
        self.assertEqual(store.commits, 2)
        next_publication = replace(
            next_frame, publication_id=101, previous_event_index=1,
            event_index=0, source_event_id="original-3",
        )
        self.assertTrue(
            run_scope(SCOPE, store, lambda *_: next_publication, registry, NOW).output_ok,
        )
        self.assertEqual(store.rows[KEY].previous_event_index, 1)

    def test_gap_and_recovery_exact_cursor(self) -> None:
        store = MemoryStore()
        registry = {"test.v1": algorithm}
        run_scope(SCOPE, store, lambda *_: FRAME, registry, NOW)
        next_at = NOW + timedelta(seconds=10)
        next_frame = replace(FRAME, publication_id=103, source_event_id="original-2",
                             event_at=next_at, previous_publication_id=99)
        status = run_scope(SCOPE, store, lambda *_: next_frame, registry, next_at)
        self.assertFalse(status.input_ok)
        self.assertIsNone(status.output_ok)
        self.assertEqual(store.commits, 1)
        next_frame = replace(next_frame, previous_publication_id=100)
        status = run_scope(SCOPE, store, lambda *_: next_frame, registry, next_at)
        self.assertTrue(status.output_ok)
        self.assertEqual(store.rows[KEY].publication_id, 103)

    def test_insufficient_or_stale_input_is_not_output_failure(self) -> None:
        for fact in (replace(FRAME.facts[0], history_units=47),
                     replace(FRAME.facts[0], continuous=False),
                     replace(FRAME.facts[0], observed_at=NOW-timedelta(seconds=61))):
            store = MemoryStore()
            status = run_scope(SCOPE, store, lambda *_, fact=fact: replace(FRAME, facts=(fact,)),
                               {"test.v1": algorithm}, NOW)
            self.assertFalse(status.input_ok)
            self.assertIsNone(status.output_ok)
            self.assertEqual(store.commits, 0)

    def test_no_candidate_is_success_and_older_event_has_original_expiry(self) -> None:
        store = MemoryStore()

        def no_candidate(
            parameters: FrozenPolicy, previous: FrozenPolicy | None, frame: MarketFrame,
        ) -> AlgorithmResult:
            return AlgorithmResult(POLICY, ())

        status = run_scope(SCOPE, store, lambda *_: FRAME, {"test.v1": no_candidate}, NOW)
        self.assertTrue(status.output_ok)
        self.assertEqual(store.rows[KEY].candidates, ())
        later = NOW + timedelta(seconds=100)
        value = calculate(SCOPE, None, FRAME, algorithm, later)
        self.assertLess(value.candidates[0].valid_until, later)

    def test_one_strategy_failure_does_not_block_another(self) -> None:
        second = replace(SCOPE, key=replace(KEY, activation_id="b"), algorithm_id="missing")
        store = MemoryStore()
        result = run_cycle((second, SCOPE), store, lambda *_: FRAME, {"test.v1": algorithm}, NOW)
        self.assertFalse(result[second.key].output_ok)
        self.assertTrue(result[second.key].input_ok)
        self.assertTrue(result[KEY].output_ok)
        self.assertEqual(store.commits, 1)

    def test_replay_different_content_is_blocked(self) -> None:
        store = MemoryStore()
        registry = {"test.v1": algorithm}
        run_scope(SCOPE, store, lambda *_: FRAME, registry, NOW)
        wrong = replace(FRAME, source_event_id="changed")
        status = run_scope(SCOPE, store, lambda *_: wrong, registry, NOW)
        self.assertEqual(status.reason, "REPLAY_CONTENT_MISMATCH")
        self.assertEqual(store.commits, 1)
