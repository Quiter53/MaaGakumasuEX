"""Current hand effects must not silently rewrite owned-card identity."""
import sys
import copy
import json
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from auto_gakumas_effective_cards import EffectiveCardError, detail_body, reconcile_description


def test_owned_expense_uses_observed_magnitude_not_a_required_minus():
    from auto_gakumas_inventory import owned_cost

    for text in ('-5', '5', '５', '-12', '0'):
        assert owned_cost({'cost': [{'text': text}]}) == abs(int(text))
    for texts in ([], ['+5'], ['5.0'], ['5', '2'], [''], ['100'], ['体力5']):
        with pytest.raises(ValueError):
            owned_cost({'cost': [{'text': text} for text in texts]})


def test_exam_wording_preserves_start_trigger_and_battle_upgrade_duration():
    from auto_gakumas_effective_cards import description_text
    assert description_text('試験・ステージ開始時手札に入る') == description_text('レッスン開始時手札に入る')
    assert description_text('手札をすべて試験・ステージ中強化') == description_text('手札をすべてレッスン中強化')
    assert description_text('試験・ステージ終了時手札に入る') != description_text('レッスン開始時手札に入る')
    assert description_text('手札をすべてこのターン中強化') != description_text('手札をすべてレッスン中強化')


def test_owned_effect_icon_grouping_preserves_duration_and_wrapped_numbers():
    from auto_gakumas_inventory import owned_effect_lines
    def line(text, x, y, w):
        return {'text': text, 'box': [x, y, w, 30]}
    icon = line('0', 246, 161, 40)
    label = line('好印象+7', 275, 161, 117)
    number = line('4', 190, 200, 30)
    duration = line('ターンの間', 235, 200, 180)
    wrapped = line('5', 190, 240, 30)
    rows = [icon, label, number, duration, wrapped]
    assert owned_effect_lines({'lines': rows}) == rows[1:]
    # A number after its label is an effect value, not a preceding icon.
    label = line('好印象', 210, 280, 90)
    value = line('7', 315, 280, 30)
    assert owned_effect_lines({'lines': [label, value]}) == [label, value]
    cost_icon = line('SS', 28, 251, 37)
    cost_label = line('やる気消費2', 55, 251, 152)
    assert owned_effect_lines({'lines': [cost_icon, cost_label]}) == [cost_label]
    mixed_icon = line('1S2', 76, 401, 36)
    condition = line('やる気が3以上の場合', 111, 403, 245)
    assert owned_effect_lines({'lines': [mixed_icon, condition]}) == [condition]
    # Letters and digits in prose or a wide text box remain meaningful text.
    for token in (line('1S2', 76, 401, 80), line('12', 50, 401, 20)):
        assert owned_effect_lines({'lines': [token, condition]}) == [token, condition]
    numeric_glyph = line('155', 32, 254, 28)
    cost_text = line('やる気消費2', 59, 254, 148)
    assert owned_effect_lines({'lines': [numeric_glyph, cost_text]}) == [cost_text]
    # Keep real quantities after a label, on wrapped rows, and before a
    # duration phrase, irrespective of how many digits OCR recognized.
    for number, label in ((line('155', 220, 254, 28), cost_text),
                          (line('155', 32, 290, 28), cost_text),
                          (line('12', 32, 254, 28), line('ターンの間', 60, 254, 130)),
                          (line('320', 32, 254, 80), line('好印象', 112, 254, 100))):
        assert owned_effect_lines({'lines': [number, label]}) == [number, label]
    heart_icon = line('C', 203, 170, 20)
    stamina_label = line('体力消費3', 240, 162, 112)
    assert owned_effect_lines({'lines': [heart_icon, stamina_label]}) == [stamina_label]
    prose = line('SS', 28, 251, 37)
    ordinary = line('以上の場合', 80, 251, 150)
    assert owned_effect_lines({'lines': [prose, ordinary]}) == [prose, ordinary]


def test_increase_spelling_does_not_change_numbers_or_effect_direction():
    from auto_gakumas_effective_cards import description_text
    assert description_text('好印象増加量增加+50%（5ターン）') == description_text('好印象増加量増加+50%（5ターン）')
    assert description_text('増加+50%') != description_text('増加+60%')
    assert description_text('増加+50%') != description_text('減少+50%')


def row():
    return {'description': 'やる気消費3\n好印象+5\nスキルカード使用数追加+1\n好印象が10以上の場合、好印象+2\n重複不可',
            'parsed_effects_json': json.dumps({'cost': [{'actions': [assign('motivation', 3, '-=')]}],
                'actions': [{'actions': [assign('goodImpressionTurns', 5), assign('cardUsesRemaining', 1)]},
                            {'conditions': ['goodImpressionTurns >= 10'], 'actions': [assign('goodImpressionTurns', 2)]}]})}


def assign(lhs, value, op='+='):
    return {'type': 'assignment', 'lhs': lhs, 'op': op, 'rhs': {'type': 'number', 'value': value}}


def test_support_plus_plus_uses_upgraded_template_with_both_owned_variants():
    from types import SimpleNamespace

    from auto_gakumas_effective_cards import resolve_detail, bind_hand_copies
    def variant(cid, upgraded, genki, impression):
        return {'id': cid, 'name': 'やる気は満点' + ('+' if upgraded else ''), 'upgraded': upgraded,
                'upgraded_id': None if upgraded else 137,
                'description': f'元気+{genki}\n好印象+{impression}',
                'parsed_effects_json': json.dumps({'cost': [], 'actions': [
                    {'actions': [assign('genki', genki), assign('goodImpressionTurns', impression)]}]})}
    cards = {136: variant(136, False, 1, 4), 137: variant(137, True, 2, 5)}
    db = SimpleNamespace(get_card_by_id=cards.get, get_cards_for_plan=lambda _: list(cards.values()))
    lines = [{'text': text, 'bbox': [113, y, 360, y+25]} for text, y in
             [('やる気は満点++', 298), ('Mental', 333), ('元気+4', 363), ('好印象+5', 401)]]
    row, effect = resolve_detail(db, [136, 137], lines)
    assert row['id'] == 137 and effect['template_id'] == 137
    assert effect['edits'] == [{'variable': 'genki', 'before': 2, 'after': 4}]
    bound, overlays = bind_hand_copies(db, [136, 137], {0: row, 1: row}, {0: effect, 1: effect},
                                      lambda index, ids: resolve_detail(db, ids, lines))
    assert [item['id'] for item in bound.values()] == [137, 136]
    assert overlays[1]['owned_id'] == 136 and overlays[1]['template_id'] == 137


def test_observed_support_bonus_preserves_conditional_bonus_and_cost():
    original = row()
    before = copy.deepcopy(original)
    parsed, edits = reconcile_description(original, original['description'].replace('好印象+5', '好印象+6'))
    assert edits == [{'variable': 'goodImpressionTurns', 'before': 5, 'after': 6}]
    assert parsed['actions'][0]['actions'][0]['rhs']['value'] == 6
    assert parsed['actions'][1]['actions'][0]['rhs']['value'] == 2
    assert parsed['cost'][0]['actions'][0]['rhs']['value'] == 3
    assert original == before


@pytest.mark.parametrize('before,after', [('10以上', '9以上'), ('好印象', '集中')])
def test_changed_conditions_or_effects_are_not_guessed(before, after):
    original = row()
    with pytest.raises(EffectiveCardError):
        reconcile_description(original, original['description'].replace(before, after))


def test_observed_cost_changes_only_its_unique_resource_assignment():
    original = row()
    parsed, edits = reconcile_description(original, original['description'].replace('消費3', '消費2'))
    assert parsed['cost'][0]['actions'][0] == assign('motivation', 2, '-=')
    assert edits == [{'variable': 'cost:motivation', 'before': 3, 'after': 2}]
    assert parsed['actions'] == json.loads(original['parsed_effects_json'])['actions']
    for cost in ([{'actions': [assign('stamina', 3, '-=')]}],
                 [{'actions': [assign('motivation', 3, '-='), assign('stamina', 3, '-=')]}],
                 [{'conditions': ['stamina > 10'], 'actions': [assign('motivation', 3, '-=')]}]):
        modified = json.loads(original['parsed_effects_json'])
        modified['cost'] = cost
        with pytest.raises(EffectiveCardError):
            reconcile_description(dict(original, parsed_effects_json=json.dumps(modified)),
                                  original['description'].replace('消費3', '消費2'))


def test_duplicate_ast_destinations_are_rejected():
    original = row()
    parsed = json.loads(original['parsed_effects_json'])
    parsed['actions'][1]['actions'][0]['rhs']['value'] = 5
    original['parsed_effects_json'] = json.dumps(parsed)
    with pytest.raises(EffectiveCardError, match='unique'):
        reconcile_description(original, original['description'].replace('好印象+5', '好印象+6'))


def test_independent_extra_use_bullet_can_move_but_effect_dependencies_cannot():
    original = {'description': '元気+6\n次のターン、手札をすべてレッスン中強化\nスキルカード使用数追加+1',
                'parsed_effects_json': json.dumps({'actions': [
                    {'actions': [{'type': 'assignment', 'lhs': 'cardUsesRemaining', 'op': '+=',
                                  'rhs': {'type': 'number', 'value': 1}}]}]})}
    observed = '元気+6\nスキルカード使用数追加+1\n次のターン、手札をすべて試験・ステージ中強化'
    parsed, edits = reconcile_description(original, observed)
    assert parsed == json.loads(original['parsed_effects_json']) and not edits
    assert reconcile_description(original, observed.replace('すべて', 'すベて')) == (parsed, [])
    grouped = json.loads(original['parsed_effects_json'])
    grouped['actions'][0]['actions'].insert(0, {'type': 'assignment', 'lhs': 'genki', 'op': '+=',
                                              'rhs': {'type': 'number', 'value': 6}})
    assert reconcile_description(dict(original, parsed_effects_json=json.dumps(grouped)), observed) == (grouped, [])
    # Legacy callers with flattened OCR cannot prove a standalone reordered
    # bullet, but their unchanged description must continue to match.
    reordered_catalog = dict(original, description=observed)
    assert reconcile_description(reordered_catalog, observed.replace('\n', ''))[1] == []
    parsed, edits = reconcile_description(original, '元気+1\n' + observed)
    assert edits == [{'variable': 'genki', 'before': 0, 'after': 1, 'kind': 'added'}]
    for changed in ('元気+6\n次のターン、\nスキルカード使用数追加+1\n手札をすべてレッスン中強化',
                    observed.replace('次のターン', '以降のターン')):
        with pytest.raises(EffectiveCardError):
            reconcile_description(original, changed)
    for metadata in ({'conditions': ['x']}, {'phase': 'turnStart'}, {'ttl': 1}):
        ast = json.loads(original['parsed_effects_json'])
        ast['actions'][0].update(metadata)
        with pytest.raises(EffectiveCardError):
            reconcile_description(dict(original, parsed_effects_json=json.dumps(ast)), observed)
    dependent = dict(original, description='元気+6\n元気の100%分パラメータ上昇\nスキルカード使用数追加+1')
    with pytest.raises(EffectiveCardError):
        reconcile_description(dependent, '元気の100%分パラメータ上昇\n元気+6\nスキルカード使用数追加+1')


def test_timed_impression_bonus_and_implicit_100_percent_trigger():
    original = {'description': '好印象が10以上の場合、使用可\n好印象強化+200%（4ターン）\n'
                '以降の4ターンの間、直接効果で好印象が増加後、好印象の100%分パラメータ上昇',
                'parsed_effects_json': json.dumps({'actions': [
                    {'actions': [{'type': 'call', 'name': 'setGoodImpressionTurnsEffectBuff',
                                  'args': [{'type': 'number', 'value': 2}, {'type': 'number', 'value': 4}]}]},
                    {'phase': 'goodImpressionTurnsIncreased', 'ttl': 4, 'conditions': ['isDirectEffect'],
                     'actions': [{'type': 'assignment', 'lhs': 'score', 'op': '+=',
                                  'rhs': {'type': 'identifier', 'name': 'goodImpressionTurns'}}]}]})}
    observed = original['description'].replace('200%', '270%').replace('100%', '130%')
    parsed, edits = reconcile_description(original, observed)
    assert parsed['actions'][0]['actions'][0]['args'][0]['value'] == 2.7
    trigger = parsed['actions'][1]
    assert trigger['actions'][0]['rhs']['right']['value'] == 1.3
    assert trigger['ttl'] == 4 and trigger['conditions'] == ['isDirectEffect']
    assert len(edits) == 2
    with pytest.raises(EffectiveCardError):
        reconcile_description(original, observed.replace('4ターン', '5ターン'))
    with pytest.raises(EffectiveCardError):
        reconcile_description(original, observed.replace('10以上', '9以上'))


def test_detail_rows_follow_reading_order_including_wrapped_values():
    lines = [{'text': text, 'bbox': bounds} for text, bounds in [
        ('+5', [15, 198, 55, 226]), ('やる気+4', [113, 124, 222, 154]),
        ('励まし⁺', [207, 55, 320, 89]), ('Mental', [234, 91, 296, 111]),
        ('好印象', [381, 159, 495, 192]), ('やる気が6以上の場合、', [113, 159, 357, 190]),
        ('+', [23, 94, 36, 107]),
    ]]
    assert detail_body(lines) == 'やる気+4やる気が6以上の場合好印象+5'


def test_wrapped_single_character_is_not_an_effect_icon():
    lines = [{'text': text, 'bbox': box} for text, box in [
        ('Active', [237, 257, 290, 278]),
        ('ランダムな山札か捨札の眠気を除外に移', [42, 292, 499, 317]),
        ('動', [20, 330, 44, 354]),
        ('当', [75, 358, 117, 398]),
        ('スキルカード使用数追加+1', [100, 364, 412, 392]),
    ]]
    assert detail_body(lines) == 'ランダムな山札か捨札の眠気を除外に移動スキルカード使用数追加+1'


def test_numeric_icon_glyph_is_not_a_leading_effect_but_wrapped_number_is():
    lines = [
        {'text': 'Mental', 'bbox': [235, 333, 294, 351]},
        {'text': '1', 'bbox': [85, 369, 102, 388]},
        {'text': 'やる気+3', 'bbox': [111, 365, 220, 394]},
        {'text': '好印象+', 'bbox': [410, 400, 494, 432]},
        {'text': '4', 'bbox': [18, 439, 54, 464]},
    ]
    assert detail_body(lines) == 'やる気+3好印象+4'


def test_wrapped_trigger_with_punctuation_is_not_an_icon():
    lines = [{'text': text, 'bbox': box} for text, box in [
        ('Mental', [235, 332, 294, 349]),
        ('以降、', [37, 395, 127, 430]),
        ('メンタルスキルカード使用', [186, 399, 476, 429]),
        ('時、', [18, 435, 60, 465]),
        ('やる気+1', [111, 434, 223, 466]),
    ]]
    assert detail_body(lines) == '以降メンタルスキルカード使用時やる気+1'
    lines[3]['text'] = '時'
    assert detail_body(lines) == '以降メンタルスキルカード使用時やる気+1'
def test_leading_support_effect_is_added_before_original_actions():
    original = {'description': 'やる気消費1\n好印象+5\n好印象強化+10%',
                'parsed_effects_json': json.dumps({'actions': [{'actions': [
                    {'type': 'assignment', 'lhs': 'goodImpressionTurns', 'op': '+=',
                     'rhs': {'type': 'number', 'value': 5}}]}], 'cost': []})}
    parsed, edits = reconcile_description(original, 'やる気消費1元気+1好印象+5好印象強化+10%')
    assert edits == [{'variable': 'genki', 'before': 0, 'after': 1, 'kind': 'added'}]
    assert [block['actions'][0]['lhs'] for block in parsed['actions']] == ['genki', 'goodImpressionTurns']
    assert len(json.loads(original['parsed_effects_json'])['actions']) == 1
    for unknown in ('やる気消費1元気+1%好印象+5好印象強化+10%',
                    'やる気消費1体力が50%以上の場合元気+1好印象+5好印象強化+10%'):
        with pytest.raises(EffectiveCardError):
            reconcile_description(original, unknown)


def test_score_ratio_edit_preserves_its_hp_condition():
    original = {'description': '体力が100%の場合、好印象の320%分パラメータ上昇',
                'parsed_effects_json': json.dumps({'actions': [{
                    'conditions': [{'type': 'comparison', 'op': '==', 'left': {'type': 'identifier', 'name': 'stamina'},
                                    'right': {'type': 'identifier', 'name': 'maxStamina'}}],
                    'actions': [{'type': 'assignment', 'lhs': 'score', 'op': '+=', 'rhs': {
                        'type': 'binary', 'op': '*', 'left': {'type': 'identifier', 'name': 'goodImpressionTurns'},
                        'right': {'type': 'number', 'value': 3.2}}}]}]})}
    parsed, edits = reconcile_description(original, '体力が100%の場合、好印象の360%分スコア上昇')
    assert parsed['actions'][0]['actions'][0]['rhs']['right']['value'] == 3.6
    assert edits == [{'variable': 'scoreRatio:goodImpressionTurns', 'before': 3.2, 'after': 3.6}]
    assert parsed['actions'][0]['conditions'] == json.loads(original['parsed_effects_json'])['actions'][0]['conditions']
    with pytest.raises(EffectiveCardError):
        reconcile_description(original, '体力が80%の場合、好印象の360%分スコア上昇')


def test_simplified_cost_spelling_preserves_cost_value():
    original = {'description': 'やる気消費2\n好印象+1',
                'parsed_effects_json': json.dumps({'cost': [], 'actions': []})}
    parsed, edits = reconcile_description(original, 'やる気消费2好印象+1')
    assert parsed == {'cost': [], 'actions': []} and edits == []
    for text in ('やる気消费3好印象+1', '体力消费2好印象+1'):
        with pytest.raises(EffectiveCardError):
            reconcile_description(original, text)


def test_turn_word_confusable_preserves_duration():
    original = {'description': '好印象強化+200%（4ターン）',
                'parsed_effects_json': json.dumps({'actions': []})}
    assert reconcile_description(original, '好印象強化+200%（4夕ーン）') == ({'actions': []}, [])
    with pytest.raises(EffectiveCardError):
        reconcile_description(original, '好印象強化+200%（3夕ーン）')

