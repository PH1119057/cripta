from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


ACTIVE_PROJECT_SOURCE_FAMILIES = (
    "CHATGPT_INTERACTION_RULES_RU*.md",
    "CRIPTA_ASSISTANT_WORK_RULES_RU_*.md",
    "CRIPTA_ARCHITECTURE_RULES_RU_*.md",
    "DOCUMENTATION_INDEX_RU*.md",
    "CRIPTA_GLOSSARY_RU*.md",
    "CURRENT_PROJECT_MAP_RU*.md",
    "TRADING_CONTOUR_RU*.md",
    "OBSERVATION_ANALYTICS_RU*.md",
    "DEVELOPMENT_RELEASE_RULES_RU*.md",
    "RESEARCH_COMPUTE_RULES_RU*.md",
    "SECURITY.md",
)

LEGACY_STANDALONE_DOCS = (
    "PROJECT_GOVERNANCE_RU.md",
    "DOCUMENT_AUTHORITY_RU.md",
    "PROJECT_ARCHITECTURE_RU.md",
    "STRATEGY_ENTRY_ARCHITECTURE_RU.md",
    "SIGNAL_LIFECYCLE_CONTRACT_RU.md",
    "STRATEGY_DISPATCHER_ARCHITECTURE_RU.md",
)


def test_documentation_index_is_the_active_authority_router() -> None:
    index = _read("docs/DOCUMENTATION_INDEX_RU.md")
    interaction = _read("docs/CHATGPT_INTERACTION_RULES_RU.md")
    agents = _read("AGENTS.md")
    work_rules = _read("docs/CRIPTA_ASSISTANT_WORK_RULES_RU_V1.md")

    assert "**Статус:** канонический индекс документации" in index
    assert "# 3. 11 файлов ChatGPT Project Source" in index
    for family in ACTIVE_PROJECT_SOURCE_FAMILIES:
        assert family in index

    assert "`AGENTS.md` — GitHub-only bootstrap" in index
    assert "GitHub `PH1119057/cripta:main`" in interaction
    assert "синхронизированное operational mirror" in interaction
    assert "HARD_STOP=YES" in interaction
    assert "OWNER_DECISION_REQUIRED=YES" in interaction

    # The old standalone documentation topology must not silently regain
    # authority merely because historical copies still exist in archive/history.
    for legacy_name in LEGACY_STANDALONE_DOCS:
        assert legacy_name not in index

    for token in ("REMOTE_HEAD", "SOURCE_HEAD", "INSTALLED_COMMIT", "LOADED_COMMIT"):
        assert token in work_rules
    assert "DEPLOY EXACT VERIFIED COMMIT" in work_rules
    assert "INDEPENDENT REMOTE SHA VERIFICATION" in work_rules

    assert "AUTHORITATIVE: GitHub PH1119057/cripta:main" in agents
    assert "OPERATIONAL MIRROR: /srv/cripta/source_checkout" in agents


def test_upper_architecture_and_supporting_contour_preserve_layer_ownership() -> None:
    architecture = _read("docs/CRIPTA_ARCHITECTURE_RULES_RU_V1.md")
    trading = _read("docs/TRADING_CONTOUR_RU.md")
    observation = _read("docs/OBSERVATION_ANALYTICS_RU.md")

    assert "Strategy layer — единственный владелец торгового смысла" in architecture
    assert "Entry Engine — универсальный активный исполнитель EntryPlan." in architecture
    assert "Exit Engine получает/claim-ит эту StrategyPosition" in architecture
    assert "Execution — техническая граница биржевой мутации." in architecture
    assert "`Risk` не является самостоятельным верхнеуровневым слоем." in architecture

    assert "Entry не вводит winner/priority/arbitration между Strategy." in trading
    assert "EXCHANGE_POSITION_OWNERSHIP_CONFLICT — штатный admission outcome" in trading

    assert "- не читает PnL Strategy как рыночный признак;" in observation
    assert "- не создаёт StrategySignal;" in observation
    assert "- не закрывает позицию по собственной оценке;" in observation


def test_root_markdown_contains_only_stable_bootstrap_entrypoints() -> None:
    assert {path.name for path in ROOT.glob("*.md")} == {"README.md", "AGENTS.md"}


def test_root_bootstrap_links_every_current_document() -> None:
    readme = _read("README.md")
    agents = _read("AGENTS.md")
    current_docs = (
        "docs/CHATGPT_INTERACTION_RULES_RU.md",
        "docs/CRIPTA_ASSISTANT_WORK_RULES_RU_V1.md",
        "docs/CRIPTA_ARCHITECTURE_RULES_RU_V1.md",
        "docs/DOCUMENTATION_INDEX_RU.md",
        "docs/CRIPTA_GLOSSARY_RU.md",
        "docs/CURRENT_PROJECT_MAP_RU.md",
        "docs/TRADING_CONTOUR_RU.md",
        "docs/OBSERVATION_ANALYTICS_RU.md",
        "docs/DEVELOPMENT_RELEASE_RULES_RU.md",
        "docs/RESEARCH_COMPUTE_RULES_RU.md",
        "docs/SECURITY.md",
    )
    for relative_path in current_docs:
        assert (ROOT / relative_path).is_file()
        assert relative_path in readme
        stem = relative_path.removesuffix(".md").removesuffix("_V1")
        assert stem in agents


def test_routed_process_section_numbering_is_continuous() -> None:
    import re

    for relative_path in (
        "docs/DEVELOPMENT_RELEASE_RULES_RU.md",
        "docs/RESEARCH_COMPUTE_RULES_RU.md",
    ):
        content = _read(relative_path)
        numbers = [
            int(match.group(1))
            for match in re.finditer(r"^#{1,2} (\d+)\.\s", content, flags=re.MULTILINE)
        ]
        assert numbers == list(range(1, max(numbers) + 1))


def test_security_is_mandatory_base_preread_and_all_current_docs_are_project_source() -> None:
    index = _read("docs/DOCUMENTATION_INDEX_RU.md")
    work = _read("docs/CRIPTA_ASSISTANT_WORK_RULES_RU_V1.md")
    interaction = _read("docs/CHATGPT_INTERACTION_RULES_RU.md")
    readme = _read("README.md")
    agents = _read("AGENTS.md")

    assert "`SECURITY*.md` — обязательный technical security baseline" in interaction
    bootstrap = _read("operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt")
    current_workstream_heading = any(
        marker in bootstrap
        for marker in (
            "## 3. Три РАБОЧИХ контура",
            "## 3. Четыре WORKSTREAMS",
        )
    )
    if current_workstream_heading:
        # New mandatory full-read: META + WORK + SECURITY, with INDEX routing.
        assert "docs/SECURITY.md" in work
        assert "docs/SECURITY.md" in index
        assert "docs/SECURITY.md" in readme
        assert "docs/SECURITY.md" in agents
        assert "New chat: FULL META / WORK / SECURITY" in work
        assert "docs/CRIPTA_ASSISTANT_WORK_RULES_RU_*.md" in index
        assert "DOCUMENTATION_INDEX_RU" in work
    else:
        # Legacy bootstrap remains valid until the docs-only PR is merged.
        assert "7. docs/SECURITY.md" in work
        assert "7. docs/SECURITY.md" in index
        assert "7. [docs/SECURITY.md]" in readme
        assert "7. `docs/SECURITY.md`" in agents
    assert "Все 11 current docs входят в ChatGPT Project Source." in index


def test_process_state_vocabulary_has_single_glossary_authority() -> None:
    glossary = _read("docs/CRIPTA_GLOSSARY_RU.md")
    development = _read("docs/DEVELOPMENT_RELEASE_RULES_RU.md")
    research = _read("docs/RESEARCH_COMPUTE_RULES_RU.md")

    for token in ("PREPARED", "RUNNING", "COMPLETE", "FAILED", "BLOCKED"):
        assert f"**{token}**" in glossary
    assert "находятся только в\n`docs/CRIPTA_GLOSSARY_RU*.md §15`" in development
    assert "находятся в `docs/CRIPTA_GLOSSARY_RU*.md §15`" in research


def test_position_mode_mismatch_entity_and_map_fault_set_are_explicit() -> None:
    glossary = _read("docs/CRIPTA_GLOSSARY_RU.md")
    current_map = _read("docs/CURRENT_PROJECT_MAP_RU.md")

    assert "`EXCHANGE_POSITION_MODE_MISMATCH` остаётся operational/lifecycle fault." in glossary
    assert "`block_reason` не меняет его entity" in glossary
    for fault in (
        "CAPITAL_RESERVATION_STUCK",
        "EXCHANGE_POSITION_OWNERSHIP_INVARIANT_BROKEN",
        "EXCHANGE_POSITION_MODE_MISMATCH",
        "POSITION_WITHOUT_EXIT_OWNER",
        "POSITION_WITHOUT_CONFIRMED_INITIAL_PROTECTION",
    ):
        assert fault in current_map


def test_documentation_maintenance_contract_is_explicit_and_bootstrapped() -> None:
    index = _read("docs/DOCUMENTATION_INDEX_RU.md")
    interaction = _read("docs/CHATGPT_INTERACTION_RULES_RU.md")
    readme = _read("README.md")

    assert "# 17. Documentation maintenance invariant" in index
    for token in (
        "Topology / bootstrap",
        "Нумерация и ссылки",
        "Один owner для повторяемых списков",
        "MAP time semantics",
        "Release/runtime identity",
        "Open architecture decisions",
        "Обязательный documentation gate",
    ):
        assert token in index
    assert "INDEX §17 documentation gate" in interaction
    assert "DOCUMENTATION_INDEX_RU.md §17" in readme


def test_server_side_scripts_require_effective_actor_permission_preflight() -> None:
    work = _read("docs/CRIPTA_ASSISTANT_WORK_RULES_RU_V1.md")
    development = _read("docs/DEVELOPMENT_RELEASE_RULES_RU.md")
    security = _read("docs/SECURITY.md")
    agents = _read("AGENTS.md")

    assert "Effective-actor permission preflight обязателен" in work
    for heading in (
        "## 19.1 Filesystem permission preflight выполняется ДО server-side mutation",
        "## 19.2 Проверяется право на операцию",
        "## 19.3 Systemd permission состоит из двух независимых gates",
        "## 19.4 Permission failure — preparation defect",
    ):
        assert heading in development
    assert "ReadWritePaths=" in development
    assert "operations/infrastructure/cripta-permission-preflight" in development
    assert "`chmod 777`" in security
    assert "Server-side write scripts" in agents


def test_operational_delta_identity_cannot_claim_live_identity_pass() -> None:
    glossary = _read("docs/CRIPTA_GLOSSARY_RU.md")
    development = _read("docs/DEVELOPMENT_RELEASE_RULES_RU.md")
    current_map = _read("docs/CURRENT_PROJECT_MAP_RU.md")

    assert "**OPERATIONAL_DELTA_COMMIT**" in glossary
    assert "## 26.1 Operational delta не маскируется под full release" in development
    for token in (
        "REMOTE_HEAD",
        "SOURCE_HEAD",
        "INSTALLED_COMMIT",
        "LOADED_COMMIT",
        "OPERATIONAL_DELTA_COMMIT",
    ):
        assert token in development
        assert token in current_map
    assert (
        "SOURCE_LIVE_IDENTITY                  = NOT READY FOR ARM "
        "(operational deltas outside full release)"
    ) in current_map
    assert "# 18. LIVE / MICRO_LIVE readiness — CHECKED HERE 2026-09-28" in current_map


def test_documentation_index_section_numbering_is_continuous() -> None:
    import re

    index = _read("docs/DOCUMENTATION_INDEX_RU.md")
    numbers = [
        int(match.group(1))
        for match in re.finditer(r"^# (\d+)\.\s", index, flags=re.MULTILINE)
    ]
    assert numbers == list(range(1, max(numbers) + 1))


def test_current_canonical_section_identifiers_are_unique() -> None:
    import re

    current_docs = (
        "docs/CHATGPT_INTERACTION_RULES_RU.md",
        "docs/CRIPTA_ASSISTANT_WORK_RULES_RU_V1.md",
        "docs/CRIPTA_ARCHITECTURE_RULES_RU_V1.md",
        "docs/DOCUMENTATION_INDEX_RU.md",
        "docs/CRIPTA_GLOSSARY_RU.md",
        "docs/CURRENT_PROJECT_MAP_RU.md",
        "docs/TRADING_CONTOUR_RU.md",
        "docs/OBSERVATION_ANALYTICS_RU.md",
        "docs/DEVELOPMENT_RELEASE_RULES_RU.md",
        "docs/RESEARCH_COMPUTE_RULES_RU.md",
        "docs/SECURITY.md",
    )
    heading = re.compile(r"^#{1,6}\s+(\d+(?:\.\d+)*)(?:\.)?(?:\s|$)")

    for relative_path in current_docs:
        occurrences: dict[str, list[int]] = {}
        for line_number, line in enumerate(_read(relative_path).splitlines(), start=1):
            match = heading.match(line)
            if match:
                occurrences.setdefault(match.group(1), []).append(line_number)
        duplicates = {
            section_id: lines
            for section_id, lines in occurrences.items()
            if len(lines) > 1
        }
        assert duplicates == {}, f"{relative_path}: duplicate section IDs {duplicates}"


def test_current_server_profile_is_explicit_and_routed() -> None:
    work = _read("docs/CRIPTA_ASSISTANT_WORK_RULES_RU_V1.md")
    current_map = _read("docs/CURRENT_PROJECT_MAP_RU.md")
    development = _read("docs/DEVELOPMENT_RELEASE_RULES_RU.md")
    index = _read("docs/DOCUMENTATION_INDEX_RU.md")
    readme = _read("README.md")
    agents = _read("AGENTS.md")

    assert "## 1.4 Current server execution profile — CHECKED HERE 2026-09-28" in current_map
    for actor in ("root", "cripta", "postgres", "sentinelx"):
        assert actor in current_map
    for path_token in (
        "/srv/cripta/source_checkout",
        "/data/cripta/research_runs",
        "/data/cripta/jobs",
        "/srv/cripta-share/reports",
    ):
        assert path_token in current_map

    assert "## 5.1 Server-side script authoring начинается с actor/path contract" in development
    assert "CURRENT_PROJECT_MAP_RU*.md §1.4" in development
    assert "## 17.8 Current server operational profile" in index
    assert "CURRENT_PROJECT_MAP_RU*.md §1.4" in work
    assert "CURRENT_PROJECT_MAP_RU.md §1.4" in readme
    assert "CURRENT_PROJECT_MAP_RU*.md §1.4" in agents


def test_server_profile_keeps_sensitive_transport_out() -> None:
    current_map = _read("docs/CURRENT_PROJECT_MAP_RU.md")
    security = _read("docs/SECURITY.md")

    assert "Credential/key/SSH details в этот snapshot не входят." in current_map
    assert "credentials/key/SSH transport details" in security



def test_chatgpt_ui_capacity_limits_are_canonical_and_within_budget() -> None:
    interaction = _read("docs/CHATGPT_INTERACTION_RULES_RU.md")
    work = _read("docs/CRIPTA_ASSISTANT_WORK_RULES_RU_V1.md")
    index = _read("docs/DOCUMENTATION_INDEX_RU.md")
    readme = _read("README.md")
    agents = _read("AGENTS.md")

    assert len(ACTIVE_PROJECT_SOURCE_FAMILIES) == 11
    assert len(ACTIVE_PROJECT_SOURCE_FAMILIES) <= 12

    for body in (interaction, work, index, readme, agents):
        assert "8000" in body
        assert "12" in body

    assert "PROJECT_INSTRUCTIONS_MAX_CHARS = 8000" in index
    assert "PROJECT_SOURCE_MAX_FILES       = 12" in index
    assert "CURRENT_PROJECT_SOURCE_FILES   = 11" in index
    assert "добавление 12-го current file требует отдельного OWNER DECISION" in index
    assert "13-й current file = HARD STOP" in index


def test_project_source_split_is_forbidden_when_it_consumes_ui_capacity() -> None:
    interaction = _read("docs/CHATGPT_INTERACTION_RULES_RU.md")
    work = _read("docs/CRIPTA_ASSISTANT_WORK_RULES_RU_V1.md")
    index = _read("docs/DOCUMENTATION_INDEX_RU.md")

    assert "Нельзя дробить current\ncanonical document" in interaction
    assert "Нельзя решать рост документации простым split current docs." in work
    assert "split current document только ради размера/удобства запрещён" in index


def test_server_side_writer_routing_is_cross_route_and_data_forensic_is_explicit() -> None:
    index = _read("docs/DOCUMENTATION_INDEX_RU.md")
    work = _read("docs/CRIPTA_ASSISTANT_WORK_RULES_RU_V1.md")
    research = _read("docs/RESEARCH_COMPUTE_RULES_RU.md")
    readme = _read("README.md")
    agents = _read("AGENTS.md")

    assert "long compute / data forensic" in index
    assert "независимо от primary route" in index
    assert "DEVELOPMENT_RELEASE §5.1 + §19.1–19.4" in work
    assert "Research route не отменяет server-side permission/actor contract." in research
    assert "data forensic / compute" in readme
    assert "server-side writer/effective-actor change" in agents


def test_version_controlled_project_instructions_template_is_within_ui_limits() -> None:
    template_path = ROOT / "operations" / "bootstrap" / "CHATGPT_PROJECT_INSTRUCTIONS_RU.txt"
    assert template_path.is_file()
    template = template_path.read_text(encoding="utf-8")

    # Check both normal LF storage and a conservative CRLF representation.
    assert len(template) <= 8000
    assert len(template.replace("\n", "\r\n")) <= 8000

    current_workstream_heading = any(
        marker in template
        for marker in (
            "## 3. Три РАБОЧИХ контура",
            "## 3. Четыре WORKSTREAMS",
        )
    )
    if current_workstream_heading:
        markers = (
            "Project Instructions ≤8000 символов",
            "Source ≤12 файлов (сейчас 11)",
            "docs/CHATGPT_INTERACTION_RULES_RU*.md",
            "docs/CRIPTA_ASSISTANT_WORK_RULES_RU_*.md",
            "docs/SECURITY.md",
            "docs/DOCUMENTATION_INDEX_RU*.md",
            "DEV §13.1",
            "DEV §5.1",
            "MAP §1.4",
            "RESEARCH §8.1",
            "runtime не зависит напрямую от research artifacts",
            "SentinelX",
            "PRE_OWNER_BLOCKER_GATE",
            "SENTINEL_POLICY_GAP",
            "DOCS",
            "CORE",
            "RESEARCH",
            "MAINTENANCE",
        )
    else:
        markers = (
            "Project Instructions: не более 8000 символов",
            "Project Source: не более 12 файлов",
            "current Project Source bundle: 11 файлов",
            "data forensic -> `docs/RESEARCH_COMPUTE_RULES_RU*.md`",
            "DEVELOPMENT_RELEASE §5.1 + §19.1–19.4",
            "CURRENT_PROJECT_MAP §1.4",
        )
    for marker in markers:
        assert marker in template

    index = _read("docs/DOCUMENTATION_INDEX_RU.md")
    assert "operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt" in index
    assert "derived UI bootstrap artifact" in index
    assert len(ACTIVE_PROJECT_SOURCE_FAMILIES) == 11


def test_project_instructions_are_stable_bootstrap_not_task_status() -> None:
    import re

    template = _read("operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt")

    assert len(template.replace("\n", "\r\n")) <= 6500
    assert re.search(r"(?<!\S)#\d+", template) is None
    assert "Scope checker/rail = NOT_IMPLEMENTED" not in template
    assert "current status читать из DEV/INDEX" in template


def test_pre_owner_blocker_gate_requires_recovery_before_escalation() -> None:
    interaction = _read("docs/CHATGPT_INTERACTION_RULES_RU.md")
    development = _read("docs/DEVELOPMENT_RELEASE_RULES_RU.md")
    work = _read("docs/CRIPTA_ASSISTANT_WORK_RULES_RU_V1.md")
    index = _read("docs/DOCUMENTATION_INDEX_RU.md")
    readme = _read("README.md")
    agents = _read("AGENTS.md")
    bootstrap = _read("operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt")

    for content in (interaction, development, work, index, readme, agents, bootstrap):
        assert "PRE_OWNER_BLOCKER_GATE" in content
    for content in (interaction, development, index, readme, agents, bootstrap):
        assert "SENTINEL_POLICY_GAP" in content
    for content in (interaction, development, work, index, readme, agents, bootstrap):
        for token in ("STOP_OPERATION", "STOP_RELEASE", "TERMINAL_HARD_STOP"):
            assert token in content

    meta_gate = interaction.split("### PRE_OWNER_BLOCKER_GATE", 1)[1].split("# 12.", 1)[0]
    assert "OWNER_REPORT_PENDING=YES" in meta_gate
    assert "CANON_READ_RECEIPT" in meta_gate
    assert "не заменяет исполнение" in meta_gate
    assert "Не откладывать safety notification" in meta_gate
    policy = development.split("## 19.5 ", 1)[1].split("### 19.5.1 ", 1)[0]
    assert "не спрашивает повторное согласие" in policy
    assert "structured allowlist repair" in policy
    for marker in (
        "dry_run=true",
        "dry_run=false",
        'validator_preset="yaml"',
        'sentinel_restart(service="sentinelx-cloud-core")',
        'sentinel_capabilities(detail="full")',
        "Не регистрировать wildcard",
        "Не изменять policy для обхода",
    ):
        assert marker in policy
    retry = development.split("## 19.6 ", 1)[1].split("### 19.6.2 ", 1)[0]
    assert "не расширять policy самостоятельно" not in retry


def test_pre_owner_blocker_gate_transitions_and_stops_are_scoped() -> None:
    development = _read("docs/DEVELOPMENT_RELEASE_RULES_RU.md")
    states = development.split("### 19.6.3 ", 1)[1].split("### 19.6.4 ", 1)[0]
    gate = development.split("### 19.6.4 ", 1)[1].split("## 20.", 1)[0]
    expected = (
        "TOOL_TRANSIENT",
        "SENTINEL_POLICY_GAP",
        "UNIX_PERMISSION_GAP",
        "APPLICATION_BLOCKED",
        "SECURITY_DENIED_EXACT_PATH",
        "OUTCOME_UNKNOWN",
        "OWNER_ACTION_REQUIRED",
        "TERMINAL_HARD_STOP",
        "COMPLETED",
    )
    assert states.split("```text\n", 1)[1].split("\n```", 1)[0].splitlines() == list(expected)
    assert "terminal tokens" not in states
    assert "`SECURITY_DENIED`, `BLOCKED_UPSTREAM_OPENAI`" in states
    assert "не переименовывать runtime/API/DB identifiers" in states
    transitions = {
        "TOOL_TRANSIENT": "Reconcile target, then automatic bounded retry",
        "SENTINEL_POLICY_GAP": "Approved narrow §19.5 repair, readback, continue",
        "UNIX_PERMISSION_GAP": "Verify actor/path/permission contract",
        "APPLICATION_BLOCKED": "Reproduce and repair defect",
        "SECURITY_DENIED_EXACT_PATH": "No automatic retry/bypass; independent work",
        "OUTCOME_UNKNOWN": "Reconciliation only; no duplicate mutation",
        "RECOVERY_PASS": "Continue original task",
        "RECOVERY_EXHAUSTED": "Check remaining mandatory dependency, independent stages",
    }
    for token, action in transitions.items():
        assert f"| {token} | {action}" in gate
    for marker in (
        "SENTINEL_POLICY_GAP != OWNER_ACTION_REQUIRED",
        "SECURITY_DENIED_EXACT_PATH != GLOBAL_HARD_STOP",
        "FIXABLE_FAILURE != TERMINAL_STATUS",
        "RECOVERY_PASS != TASK_COMPLETED",
        "CANON_READ != CANON_EXECUTED",
        "ALL_ACCEPTANCE_GATES_PASS -> COMPLETED",
        "RECOVERY_EXHAUSTED + MANDATORY_DEPENDENCY",
        "OWNER_ACTION_REQUIRED=YES",
        "немедленный STOP",
        "не повторяется автоматически",
        "Before interruption",
    ):
        assert marker in gate
    bootstrap = _read("operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt")
    stop = bootstrap.split("## 8. ОБЯЗАТЕЛЬНЫЙ STOP", 1)[1]
    assert "продолжать causal repair" in stop
    assert "только reconciliation" in stop
    assert "не выполнять зависимую mutation" in stop
    assert "RECOVERY_PASS ≠ TASK_COMPLETED" in stop

def test_capability_family_schema_is_typed_and_not_claimed_as_deployed() -> None:
    security = _read("docs/SECURITY.md")
    current_map = _read("docs/CURRENT_PROJECT_MAP_RU.md")
    capability = security.split("## Tool capability families", 1)[1].split(
        "## Public repository security gate", 1
    )[0]

    for field in (
        "CAPABILITY_ID",
        "EFFECTIVE_ACTOR",
        "ABSOLUTE_EXECUTABLE",
        "FIXED_SUBCOMMAND",
        "ALLOWED_FLAGS",
        "DYNAMIC_ARGUMENT_SCHEMA",
        "ALLOWED_ROOTS / SERVICES / SCHEMAS / REPOSITORIES",
        "COMMAND_SIDE_EFFECT_CLASS = READ_ONLY | WRITE | ADMIN | FINANCIAL",
        "PROJECT_AUTHORIZATION_CLASS",
        "OUTPUT / TIME BOUNDS",
        "DENIAL / RECOVERY ROUTE",
    ):
        assert field in capability

    for unsafe_wildcard in (
        "`sudo *`",
        "`git *`",
        "`systemctl *`",
        "`journalctl *`",
        "`python -c *`",
        "`psql -c *`",
    ):
        assert unsafe_wildcard in capability

    assert "TARGET_COMMAND_SIDE_EFFECT = READ_ONLY" in capability
    assert "POLICY_CHANGE_SIDE_EFFECT  = ADMIN" in capability
    for status in (
        "CAPABILITY_FAMILY_CANON=YES",
        "SENTINEL_CAPABILITY_FAMILY_IMPLEMENTED=NO",
        "SENTINEL_CONFIG_MIGRATED=NO",
        "PRODUCTION_POLICY_CHANGED=NO",
    ):
        assert status in capability
    assert "CURRENT_SENTINEL_CAPABILITY_INVENTORY=CHECKED_HERE" in current_map
    assert "CURRENT_ALLOWED_COMMANDS=525" in current_map
    assert "PRODUCTION_POLICY_CHANGED_BY_THIS_DOCS_CHANGESET=NO" in current_map


def test_operation_actor_capability_matrix_has_one_canonical_owner() -> None:
    development = _read("docs/DEVELOPMENT_RELEASE_RULES_RU.md")
    index = _read("docs/DOCUMENTATION_INDEX_RU.md")
    work = _read("docs/CRIPTA_ASSISTANT_WORK_RULES_RU_V1.md")
    readme = _read("README.md")
    agents = _read("AGENTS.md")
    matrix = development.split("## 13.1 ", 1)[1].split("## 13.2 ", 1)[0]

    assert "single canonical owner" in matrix
    expected_routes = {
        "PostgreSQL runtime forensic": "Unix `cripta`, exact runtime DB role",
        "PostgreSQL administrative/schema audit": "Unix `postgres`, exact audit DB role",
        "DDL, migration, schema repair, historical backfill": "normally `postgres`",
        "SentinelX policy edit/restart": "`sentinel.policy.edit`",
        "Exchange/financial mutation": "all LIVE/financial/identity/reconciliation gates",
    }
    for operation, route in expected_routes.items():
        row = next(line for line in matrix.splitlines() if f"| {operation} |" in line)
        assert route in row
    assert "target classification, not current physical\nimplementation" in matrix

    ownership = index.split("## 17.17 ", 1)[1].split("# 18.", 1)[0]
    for owner in (
        "SECURITY v1.6",
        "DEVELOPMENT_RELEASE §13.1/§19.5–19.6.4",
        "CHATGPT_INTERACTION_RULES §11.1/§17.3",
        "CRIPTA_GLOSSARY §15",
        "CURRENT_PROJECT_MAP §1.4",
    ):
        assert owner in ownership
    assert "WORK does not copy\nthose matrices" in work
    assert "README не дублирует эти\nконтракты" in readme
    assert "этот bootstrap не копирует\nматрицу" in agents


def test_pre_owner_blocker_receipt_has_exact_required_fields() -> None:
    interaction = _read("docs/CHATGPT_INTERACTION_RULES_RU.md")
    start = interaction.index("```text\nPRE_OWNER_BLOCKER_RECEIPT") + len("```text\n")
    receipt = interaction[start:].split("\n```", 1)[0].splitlines()
    assert receipt == [
        "PRE_OWNER_BLOCKER_RECEIPT",
        "REQUESTED_OPERATION",
        "CANONICAL_OPERATION_OWNER",
        "CANONICAL_ACTOR",
        "EFFECTIVE_ACTOR",
        "CAPABILITY_ID",
        "COMMAND_SCHEMA",
        "SIDE_EFFECT_CLASS",
        "FAILURE_LAYER / DISPOSITION",
        "TARGET_RECONCILIATION",
        "RECOVERY_ROUTE / ACTIONS / RESULT",
        "INDEPENDENT_WORK_CONTINUED",
        "REMAINING_MANDATORY_GATE",
        "OWNER_ACTION = NONE | exact decision/action",
    ]
    gate = interaction.split("### PRE_OWNER_BLOCKER_GATE", 1)[1].split("# 12.", 1)[0]
    assert "Неизвестное поле записывается как `NOT_CHECKED_HERE`" in gate
    assert "не превращается автоматически в `OWNER_ACTION_REQUIRED`" in gate
    refusal = interaction.split("## 17.3 ", 1)[1].split("## 17.4 ", 1)[0]
    assert "заполнить\n`PRE_OWNER_BLOCKER_RECEIPT`" in refusal
    assert "operation, canonical\nactor и capability по DEV §13.1" in refusal


def test_failure_layers_are_distinct_from_stable_controller_dispositions() -> None:
    glossary = _read("docs/CRIPTA_GLOSSARY_RU.md")
    development = _read("docs/DEVELOPMENT_RELEASE_RULES_RU.md")
    vocabulary = glossary.split("Operation/capability vocabulary:", 1)[1].split(
        "**Architecture capability**", 1
    )[0]
    layers = (
        "ACTOR_MISMATCH",
        "COMMAND_SCHEMA_REJECTED",
        "DB_GRANT_GAP",
        "SECURITY_POLICY_CHANGE_REQUIRED",
    )
    for layer in layers:
        assert f"**{layer}**" in vocabulary

    states = development.split("### 19.6.3 ", 1)[1].split("### 19.6.4 ", 1)[0]
    enum = states.split("```text\n", 1)[1].split("\n```", 1)[0].splitlines()
    for layer in layers:
        assert layer not in enum
        assert layer in states
    assert "`FAILURE_LAYER` уточняет disposition" in states
    assert "`DB_GRANT_GAP` относится к correct DB role/current_user/grant/owner proof" in states


def test_map_does_not_present_historical_sentinel_commands_as_current() -> None:
    current_map = _read("docs/CURRENT_PROJECT_MAP_RU.md")
    profile = current_map.split("## 1.4 ", 1)[1].split("## 1.5 ", 1)[0]

    for stale in (
        "87 разрешённых командных префиксов",
        "config.yaml.bak.20261027-190436-916974",
        "dbecd991566484fdfb0724f308fbd023ca6d455a",
        "29edfcaa693bd35c8f97e8ed81cadb325bead937",
        "### SentinelX scoped postgres installer rail",
        "### Read-only access route — CHECKED HERE 2026-10-15",
    ):
        assert stale not in profile
    assert "### SentinelX capability snapshot — CHECKED HERE 2026-12-14" in profile
    assert "SENTINEL_REDUNDANT_LINES_REMOVED=29" in profile
    assert "SENTINEL_LEGACY_POSTGRES_REMOVED=7" in profile
    assert "MICROSTRUCTURE_JOINT_4F_ALLOWLIST=KEEP" in profile
    assert "RESEARCH_ALLOWLIST_SAFE_DELETE_CANDIDATES=0" in profile
    assert "Full SentinelX allowlist classification — CHECKED HERE 2026-12-14" in profile
    assert "exactly `525` `allowed_commands`" in profile
    assert "`KEEP` | 227" in profile
    assert "REVIEW` | 298" in profile
    assert "DELETE` | 0" in profile
    assert "Maintenance REVIEW obligation map — CHECKED HERE 2026-12-14" in profile
    assert "TOTAL REVIEW                   138" in profile
    assert "No equivalence proof currently exists" in profile
    assert "Backup REVIEW obligation map — CHECKED HERE 2026-12-14" in profile
    assert "TOTAL REVIEW                                 = 28" in profile
    assert "No backup entry is therefore a safe deletion" in profile
    assert "PostgreSQL REVIEW obligation map — CHECKED HERE 2026-12-14" in profile
    assert "TOTAL REVIEW                                    = 8" in profile
    assert "The snapshot therefore proves no safe" in profile
    assert "Python REVIEW obligation map — CHECKED HERE 2026-12-14" in profile
    assert "the presence of `python3` does not imply permission" in profile
    assert "equivalence is proven from the config snapshot" in profile
    assert "Service REVIEW obligation map — CHECKED HERE 2026-12-14" in profile
    assert "TOTAL REVIEW                                  = 20" in profile
    assert "They cannot be safely" in profile
    assert "SERVICE source-contract audit — CHECKED HERE 2026-12-14" in profile
    assert "SERVICE_CONTRACT_STATUS=KEEP" in profile
    assert "SERVICE_SAFE_DELETE_CANDIDATES=0" in profile
    assert "SERVICE_SAFE_CONSOLIDATE_CANDIDATES=0" in profile
    assert "SERVICE_INVOCATION_FREQUENCY=NOT_CHECKED_HERE" in profile
    assert "SERVICE_CONFIG_CHANGED=NO" in profile
    assert "SERVICE_RUNTIME_DB_PRODUCTION_CHANGED=NO" in profile
    assert "Git REVIEW obligation map — CHECKED HERE 2026-12-14" in profile
    assert "TOTAL REVIEW                                  = 7" in profile
    assert "These obligations are not" in profile
    assert "GIT source-contract audit — CHECKED HERE 2026-12-14" in profile
    assert "GIT_CONTRACT_STATUS=KEEP" in profile
    assert "GIT_SAFE_DELETE_CANDIDATES=0" in profile
    assert "GIT_SAFE_CONSOLIDATE_CANDIDATES=0" in profile
    assert "GIT_INVOCATION_FREQUENCY=NOT_CHECKED_HERE" in profile
    assert "Dashboard REVIEW obligation map — CHECKED HERE 2026-12-14" in profile
    assert "TOTAL REVIEW                                  = 4" in profile
    assert "Dashboard source-contract audit — CHECKED HERE 2026-12-14" in profile
    assert "DASHBOARD_CONTRACT_STATUS=KEEP" in profile
    assert "DASHBOARD_SAFE_DELETE_CANDIDATES=0" in profile
    assert "DASHBOARD_SAFE_CONSOLIDATE_CANDIDATES=0" in profile
    assert "Network/package and OTHER REVIEW obligation map — CHECKED HERE 2026-12-14" in profile
    assert "NETWORK_PACKAGE REVIEW                         = 15" in profile
    assert "OTHER REVIEW                                   = 44" in profile
    assert "NETWORK_PACKAGE_CONTRACT_STATUS=KEEP" in profile
    assert "OTHER_CONTRACT_STATUS=KEEP" in profile
    assert "NETWORK_PACKAGE_SAFE_DELETE_CANDIDATES=0" in profile
    assert "OTHER_SAFE_DELETE_CANDIDATES=0" in profile
    assert "Snapshot-wide disposition closure — CHECKED HERE 2026-12-14" in profile
    assert "TOTAL         525" in profile
    assert "REVIEW evidence audit — CHECKED HERE 2026-12-14" in profile
    assert "Actual invocation frequency for the 298 `REVIEW` entries is" in profile
    assert "This is an evidence gap, not proof" in profile
    assert "additional `DELETE` or `CONSOLIDATE` is authorized" in profile
    assert "PostgreSQL REVIEW bounded audit — CHECKED HERE 2026-12-14" in profile
    assert "POSTGRES_INVOCATION_FREQUENCY=NOT_CHECKED_HERE" in profile
    assert "POSTGRES_SAFE_DELETE_CANDIDATES=0" in profile
    assert "all eight remain `REVIEW`" in profile
    assert "Backup REVIEW bounded audit — CHECKED HERE 2026-12-14" in profile
    assert "BACKUP_STALE_DATED_PATH_ENTRIES=20" in profile
    assert "BACKUP_STALE_PATHS_CONFIRMED=YES" in profile
    assert "BACKUP_DELETE_AUTHORIZATION=NO" in profile
    assert "BACKUP_CONSOLIDATE_AUTHORIZATION=NO" in profile
    assert "Backup capability-equivalence audit — CHECKED HERE 2026-12-14" in profile
    assert "BACKUP_REVIEW_EQUIVALENCE=PARTIAL" in profile
    assert "BACKUP_HASH_ARCHIVE_REPLACEMENT=NOT_PROVEN_BY_REVIEW_ONLY" in profile
    assert "BACKUP_20_ENTRY_DELETE_AUTHORIZATION=NO" in profile
    assert "Backup full-proof implementation boundary — CHECKED HERE 2026-12-14" in profile
    assert "SOURCE_FULL_RESTORE_PROOF=IMPLEMENTED" in profile
    assert "LIVE_FULL_RESTORE_RECEIPT=NOT_CHECKED_HERE" in profile
    assert "BACKUP_LIVE_RECEIPT_EQUIVALENCE=NOT_CHECKED_HERE" in profile
    assert "BACKUP_NEXT_MUTATION=BLOCKED_FOR_EVIDENCE" in profile
    assert "Этот MAP не хранит reusable literal commands" in profile
    assert "runtime audit, admin/schema audit и\nmigration — разные routes" in profile


def test_maintenance_workstream_separates_source_from_runtime_acceptance() -> None:
    development = _read("docs/DEVELOPMENT_RELEASE_RULES_RU.md")
    index = _read("docs/DOCUMENTATION_INDEX_RU.md")
    interaction = _read("docs/CHATGPT_INTERACTION_RULES_RU.md")
    work = _read("docs/CRIPTA_ASSISTANT_WORK_RULES_RU_V1.md")
    readme = _read("README.md")
    agents = _read("AGENTS.md")
    bootstrap = _read("operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt")

    for content in (interaction, work, index, readme, agents, bootstrap):
        assert "MAINTENANCE" in content

    for path in (
        "operations/maintenance/**",
        "tests/maintenance/**",
        "scripts/maintenance/**",
        ".github/scripts/maintenance/**",
        ".github/workflows/maintenance-*.yml",
    ):
        assert path in development

    source_status = (
        "MAINTENANCE_CANON=YES",
        "MAINTENANCE_SCOPE_ENFORCEMENT=SOURCE_IMPLEMENTED",
        "MAINTENANCE_SCOPE_TESTS=SOURCE_PRESENT",
        "MAINTENANCE_CI_SOURCE_PRESENT=YES",
        "MAINTENANCE_COMPONENT_RAIL=SOURCE_PRESENT",
    )
    runtime_status = (
        "MAINTENANCE_GITHUB_ENFORCEMENT=NOT_CHECKED_HERE",
        "MAINTENANCE_PRODUCTION_INSTALLED=NOT_CHECKED_HERE",
        "MAINTENANCE_LOADED_IDENTITY=NOT_CHECKED_HERE",
        "MAINTENANCE_RUNTIME_BEHAVIOR=NOT_CHECKED_HERE",
        "MAINTENANCE_PRODUCTION_EXECUTION=NOT_AUTHORIZED_BY_THIS_DOCS_CHANGE",
    )
    for token in source_status + runtime_status:
        assert token in development
        assert token in index

    for stale_token in (
        "MAINTENANCE_SCOPE_ENFORCEMENT=NOT_IMPLEMENTED",
        "MAINTENANCE_COMPONENT_RAIL=NOT_IMPLEMENTED",
    ):
        assert stale_token not in development
        assert stale_token not in index

    for relative_path in (
        ".github/scripts/workstream-scope.js",
        ".github/scripts/workstream-scope.test.js",
        ".github/workflows/workstream-boundary.yml",
        ".github/workflows/maintenance-release-transaction.yml",
        "operations/maintenance/release_transaction.py",
        "tests/maintenance/test_release_transaction.py",
    ):
        assert (ROOT / relative_path).is_file()

    assert "SOURCE MERGED" in development
    assert "!= MAINTENANCE TOOL INSTALLED" in development
    assert "!= MAINTENANCE JOB AUTHORIZED" in development


def test_default_ci_workflows_do_not_run_windows_jobs() -> None:
    for relative_path in (
        ".github/workflows/quality.yml",
        ".github/workflows/lifecycle-protection-validation.yml",
        ".github/workflows/r07-universal-entry-consumer.yml",
    ):
        workflow = _read(relative_path)
        assert "windows-latest" not in workflow

    quality = _read(".github/workflows/quality.yml")
    assert "runs-on: ubuntu-latest" in quality
    assert "Ruff regression gate (NEW_DIAGNOSTICS=0)" in quality
    assert "mypy regression gate (NEW_ERRORS=0)" in quality
    assert ".venv/bin/python -m pytest" in quality


def test_source_runtime_research_filesystem_contours_are_canonical() -> None:
    work = _read("docs/CRIPTA_ASSISTANT_WORK_RULES_RU_V1.md")
    glossary = _read("docs/CRIPTA_GLOSSARY_RU.md")
    development = _read("docs/DEVELOPMENT_RELEASE_RULES_RU.md")
    research = _read("docs/RESEARCH_COMPUTE_RULES_RU.md")
    current_map = _read("docs/CURRENT_PROJECT_MAP_RU.md")
    index = _read("docs/DOCUMENTATION_INDEX_RU.md")
    readme = _read("README.md")
    agents = _read("AGENTS.md")
    template = _read("operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt")

    roots = (
        "/srv/cripta/source_checkout",
        "/srv/cripta/runtime",
        "/data/cripta/research",
        "/data/cripta/script_archive",
    )
    for token in roots:
        assert token in work
        assert token in development
        assert token in current_map
        assert token in index
        assert token in readme
        assert token in agents

    assert "**SOURCE contour / SOURCE_ROOT**" in glossary
    assert "**RUNTIME contour / RUNTIME_CODE_ROOT**" in glossary
    assert "**RESEARCH contour / RESEARCH_ROOT**" in glossary
    assert "**Research source snapshot**" in glossary
    assert "## 42. SOURCE / RUNTIME / RESEARCH filesystem contours" in development
    assert "## 17. Research filesystem contour" in research
    assert "SOURCE_REPRODUCIBILITY=PASS" in research
    assert "runtime не зависит напрямую от research artifacts" in template
    assert "FILESYSTEM_CONTOUR_SEPARATION" in index


def test_research_run_requires_source_capture_and_data_disk_output() -> None:
    research = _read("docs/RESEARCH_COMPUTE_RULES_RU.md")
    current_map = _read("docs/CURRENT_PROJECT_MAP_RU.md")

    for token in (
        "run_manifest.json",
        "source_commit.txt",
        "source_snapshot/",
        "source_sha256.txt",
        "input_provenance.json",
    ):
        assert token in research

    assert "все новые server-side research writes живут на" in research
    assert "/data/cripta/research_runs" in research
    assert "after PHASE R2 no new research output is allowed" in current_map
    assert "RESEARCH_ROOT      = /data/cripta/research         PRESENT / current" in current_map
    assert "Final cleanup removed all transition-only roots" in current_map
    assert "/data/cripta/research_runs" in current_map
    assert "PHASE R1  COMPLETE" in current_map
    assert "PHASE R2  COMPLETE" in current_map
    assert "PHASE R4  COMPLETE" in current_map
    assert "PHASE T1  COMPLETE" in current_map

def test_current_operational_sources_do_not_use_legacy_research_bridges() -> None:
    roots = (ROOT / "operations", ROOT / "research" / "server", ROOT / "scripts")
    forbidden = (
        "/srv/cripta/research_runs",
        "/srv/cripta/research/",
        "/srv/cripta/research_cache",
        "/srv/cripta/research_inputs",
        "/srv/cripta/test_gate_venv",
        "/srv/cripta/reports",
        "/srv/cripta/operations",
        "/srv/cripta/config",
        "/srv/cripta/dataset",
    )
    findings: list[str] = []
    for root in roots:
        for path in root.rglob("*"):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            try:
                body = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            for token in forbidden:
                if token in body:
                    findings.append(f"{path.relative_to(ROOT)}: {token}")
    assert findings == []

def test_legacy_research_discovery_and_final_filesystem_state_are_explicit() -> None:
    research = _read("docs/RESEARCH_COMPUTE_RULES_RU.md")
    current_map = _read("docs/CURRENT_PROJECT_MAP_RU.md")

    for token in (
        "legacy path miss != data missing",
        "/data/cripta/research/runs",
        "/data/cripta/research/manifests",
        "/srv/cripta-share/reports",
        "/data/cripta/script_archive",
    ):
        assert token in research

    for token in (
        "Final filesystem state, CHECKED HERE 2026-09-30",
        "_legacy_srv_reports_20260911",
        "_legacy_data_research_stage_20260909",
        "_legacy_system_offload_research_runs_20260911",
        "_legacy_data_research_cache_20260930",
        "FILESYSTEM_RESTRUCTURING=COMPLETE",
    ):
        assert token in current_map

def test_retired_entry_shadow_scanner_and_legacy_worktrees_do_not_return() -> None:
    installer = _read("operations/infrastructure/install_verified_release.sh")
    current_map = _read("docs/CURRENT_PROJECT_MAP_RU.md")
    assert (
        "cripta-entry-shadow-scanner.service|cripta-entry-shadow-scanner.service"
        not in installer
    )
    assert "Entry shadow scanner RETIRED by owner decision 2026-10-01" in current_map

    forbidden = (
        "/data/cripta/research/worktrees/minute_entry_book_v1",
        "/data/cripta/research/worktrees/universal_entry_v1",
    )
    roots = (ROOT / "operations", ROOT / "scripts", ROOT / "research" / "server")
    findings: list[str] = []
    for root in roots:
        for file in root.rglob("*"):
            if not file.is_file() or "__pycache__" in file.parts:
                continue
            try:
                body = file.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            for token in forbidden:
                if token in body:
                    findings.append(f"{file.relative_to(ROOT)}: {token}")
    assert findings == []

def test_bybit_kz_quarantine4_is_absent_from_research_acquisition_defaults() -> None:
    forbidden = ("1000PEPEUSDT", "DOGEUSDT", "NEARUSDT", "XLMUSDT")

    downloader = _read("research/server/download_frozen_segment.py")
    expansion = _read("research/server/cripta-download-expansion.service")
    latency_unit = _read("research/server/connectivity/cripta-bybit-latency.service")
    latency_probe = _read("research/server/connectivity/latency_probe.py")
    opportunity = _read("research/server/monitoring/opportunity_tracker.py")

    for symbol in forbidden:
        assert symbol not in downloader
        assert symbol not in expansion
        assert symbol not in latency_unit
        assert symbol not in latency_probe
        assert symbol not in opportunity

    rules = _read("docs/RESEARCH_COMPUTE_RULES_RU.md")
    current_map = _read("docs/CURRENT_PROJECT_MAP_RU.md")
    for symbol in forbidden:
        assert symbol in rules
        assert symbol in current_map

