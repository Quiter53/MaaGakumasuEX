"""Real original-ONNX/Maa OCR replay on Lab game frames, with no inputs."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from auto_gakumas_frames import MaaOCR
from auto_gakumas_hand import HandReadError, read_hand
from auto_gakumas_worker import load_upstream


EXPECTED_IDS = {
    '20260813-000157-503-battle.png': [711, 98, 742],
    '20260813-013947-919-battle.png': [299, 399, 89],
    '20260813-013953-592-battle.png': [399, 89],
    '20260813-020212-150-battle.png': [427, 305, 181],
    '20260813-215954-231-battle.png': [4, 2, 742],
    'exam1-turn1.png': [676, 128, 67],
    'exam1-turn2.png': [672, 585, 674],
}
EXPECTED_INCOMPLETE_SLOTS = {
    '20260813-012653-613-battle.png': 3,
    '20260813-013931-780-battle.png': 5,
    '20260813-013939-039-battle.png': 4,
    '20260813-014012-152-battle.png': 4,
    '20260813-015059-717-battle.png': 4,
    'stuck-game.png': 5,
    'owned-drawer-24.png': 0,
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--fixtures', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    api = load_upstream(args.source.resolve())
    model_sha = hashlib.sha256((ROOT / 'assets/resource/base/model/detect/cards.onnx').read_bytes()).hexdigest()
    assert model_sha == '44f0af9247df55b423cec41999baa8a655e67e86f590f28f0e852c1fef62f0f7'
    db = api.DB(str(args.source / 'gakumas_library.db'))
    ocr = MaaOCR(ROOT / 'assets/resource/base')
    paths = sorted((args.fixtures / 'hand').glob('*.png'))
    paths += [args.fixtures / 'card_rules/stuck-game.png', args.fixtures / 'deck/owned-drawer-24.png']
    paths += [args.fixtures / 'hif-selection-route' / name for name in ('exam1-turn1.png', 'exam1-turn2.png')]
    records = []
    for path in paths:
        frame = np.asarray(Image.open(path).convert('RGB'))
        row = {'image': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
        start = time.perf_counter()
        try:
            cards = read_hand(ocr, frame, db, 'logic')
            row.update(complete=True, cards=[card.model_dump() for card in cards])
        except HandReadError as exc:
            row.update(complete=False, error=str(exc), slots=exc.slots)
        if path.name in EXPECTED_IDS:
            assert row['complete'], row
            assert [card['card_id'] for card in row['cards']] == EXPECTED_IDS[path.name], row
            assert all(card.upgraded == bool(db.get_card_by_id(card.card_id)['upgraded']) for card in cards), row
        else:
            assert not row['complete'], row
            assert len(row['slots']) == EXPECTED_INCOMPLETE_SLOTS[path.name], row
        if path.name == 'stuck-game.png':
            assert [slot['card_id'] for slot in row['slots']] == [None, 715, 23, 153, 23]
            assert row['slots'][0]['possible_ids'] == [294, 295]
            # The raised fifth card leaves the fourth '+' visible below it.
            assert row['slots'][3]['possible_ids'] == []
            assert row['slots'][0]['label'] == 'useless'
        row['seconds'] = time.perf_counter() - start
        records.append(row)
        print(json.dumps({'image': path.name, 'complete': row['complete'], 'seconds': row['seconds'],
                          'ids': [card['card_id'] for card in row.get('cards', [])],
                          'error': row.get('error')}, ensure_ascii=False), flush=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({'passed': True, 'records': records, 'inputs_sent': 0, 'model_sha256': model_sha},
                                     ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
