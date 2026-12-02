"""Full OCR title matching keeps observed variants and competing families."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'agent'))
from card_name_text import canonical_card_title


def test_full_title_typo_preserves_each_visible_upgrade_suffix():
    names = ['輝くキミへ', '輝くキミへ+', '輝け！', '本番前夜', '眠気']
    for suffix in ('', '+', '++'):
        assert canonical_card_title('輝くキ三へ' + suffix, names) == '輝くキミへ' + suffix
    assert canonical_card_title('輝くキミヘ＋', names) == '輝くキミへ+'
    assert canonical_card_title('眠気', names) == '眠気'


def test_short_unknown_and_close_competing_names_remain_unresolved():
    names = ['覚悟', '覚醒', 'いつかあなたの隣で', 'いつもあなたの隣で']
    for query in ('覚吉', '???', 'いつむあなたの隣で'):
        assert canonical_card_title(query, names) is None
    assert canonical_card_title('いつかあなたの隣で', names) == 'いつかあなたの隣で'


def test_semantic_heart_keeps_two_catalog_families_distinct():
    names = ['微熱ノスタルジー', '微熱ノスタルジー+', '微熱ノスタルジー♡', '微熱ノスタルジー♡+']
    for name in names:
        assert canonical_card_title(name, names) == name
