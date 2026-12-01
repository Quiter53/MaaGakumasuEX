"""Product regressions start with public rules, independently of local play presets."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'agent'))


@pytest.fixture(autouse=True)
def isolated_card_rules(monkeypatch, tmp_path):
    from custom import card_rules

    # Tests that exercise persistence supply their own paths after this fixture.
    # Never rename, overwrite or read the user's live card_rules.json here.
    monkeypatch.setattr(card_rules, 'POLICY_PATH', tmp_path / 'card_rules.json')
    monkeypatch.setattr(card_rules, '_cultivation_store', None)
