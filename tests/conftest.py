"""Keep tests independent of local model credentials."""
import pytest

@pytest.fixture(autouse=True)
def offline_environment(monkeypatch):
    monkeypatch.setenv("EXPENSE_AUDIT_ALLOW_LIVE_LLM", "0")
    for name in ("EXPENSE_AUDIT_API_KEY", "OPENAI_API_KEY", "EXPENSE_AUDIT_BASE_URL", "EXPENSE_AUDIT_MODEL"):
        monkeypatch.delenv(name, raising=False)
