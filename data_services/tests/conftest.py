import pytest


@pytest.fixture(autouse=True)
def _no_tag_model(monkeypatch):
    """Tag generation calls an AI model when ANTHROPIC_API_KEY or
    TAG_GENERATION_CLI is set. A developer who exported one must not have the
    test suite call it: tests that want the model path patch it explicitly."""

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("TAG_GENERATION_CLI", raising=False)
