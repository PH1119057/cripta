from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from bybit_workbench import gateway_delta_865 as delta


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.DEVNULL)


def test_git_delta_represents_historical_deletion_without_exempting_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    for key, value in (("user.email", "test@example.invalid"), ("user.name", "test")):
        subprocess.run(["git", "-C", str(repo), "config", key, value], check=True)
    (repo / "deleted.md").write_text("historical\n")
    (repo / "changed.py").write_text("before\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "baseline"], check=True)
    baseline = _git(repo, "rev-parse", "HEAD").decode().strip()
    (repo / "deleted.md").unlink()
    (repo / "changed.py").write_text("after\n")
    (repo / "added.py").write_text("new\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "delta"], check=True)
    head = _git(repo, "rev-parse", "HEAD").decode().strip()
    monkeypatch.setattr(delta, "GLOBAL", baseline)

    result = delta.git_delta(repo, head)

    assert result == {
        "added.py": delta.git_blob(b"new\n"),
        "changed.py": delta.git_blob(b"after\n"),
        "deleted.md": delta.git_blob(b"historical\n"),
    }
    assert _git(repo, "ls-tree", "-z", head, "--", "deleted.md") == b""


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
    p.write_text(f"NON_RUNTIME_EXACT = Path({path!r}).read_text()\n")
    assert delta.literal_runtime_paths({path}, gateway_root=tmp_path) == {path}
    p.write_text('Path("CHATGPT_PROJECT_" "INSTRUCTIONS_RU.txt").read_text()\n')
    assert delta.literal_runtime_paths({path}, gateway_root=tmp_path) == {path}
