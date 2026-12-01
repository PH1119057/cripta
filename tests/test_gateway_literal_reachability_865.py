from __future__ import annotations

from pathlib import Path

import pytest

from bybit_workbench import gateway_delta_865 as delta


def test_text_and_markdown_literal_runtime_dependencies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(delta, "ROOTS", {})
    src = tmp_path / "src"
    src.mkdir()
    paths = {"operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt", "docs/EXAMPLE.md"}
    (src / "runtime.py").write_text(
        'from pathlib import Path\nPath("CHATGPT_PROJECT_INSTRUCTIONS_RU.txt").read_text()\n'
        'Path("docs/EXAMPLE.md").read_text()\n'
    )
    assert delta.literal_runtime_paths(paths, gateway_root=tmp_path) == paths


def test_classification_is_not_a_runtime_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(delta, "ROOTS", {})
    src = tmp_path / "src"
    src.mkdir()
    path = "operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt"
    package = src / "bybit_workbench"
    package.mkdir()
    p = package / "component_identity_planner.py"
    p.write_text(f'NON_RUNTIME_EXACT = frozenset({{{path!r}}})\n')
    assert delta.literal_runtime_paths({path}, gateway_root=tmp_path) == set()
    p.write_text(p.read_text() + f'Path({path!r}).read_text()\n')
    assert delta.literal_runtime_paths({path}, gateway_root=tmp_path) == {path}
    p.write_text(f"NON_RUNTIME_EXACT = Path({path!r}).read_text()\\n")
    assert delta.literal_runtime_paths({path}, gateway_root=tmp_path) == {path}
    p.write_text('Path("CHATGPT_PROJECT_" "INSTRUCTIONS_RU.txt").read_text()\\n')
    assert delta.literal_runtime_paths({path}, gateway_root=tmp_path) == {path}
