"""Replay full selected-card effects from a portable real-battle corpus."""
import sys
import json
import hashlib
import argparse
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from auto_gakumas_frames import MaaOCR
from auto_gakumas_worker import load_upstream
from auto_gakumas_effective_cards import resolve_detail_frame


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--fixtures', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    api = load_upstream(args.source)
    db = api.DB(str(args.source / 'gakumas_library.db'))
    ocr = MaaOCR(ROOT / 'assets/resource/base')
    document = json.loads((args.fixtures / 'cases.json').read_text('utf-8'))
    ids = document['owned_ids'] + document['generated_ids']
    records = []
    for case in document['cases']:
        path = args.fixtures / case['path']
        rgb = np.asarray(Image.open(path).convert('RGB'))
        row, effect = resolve_detail_frame(db, ids, ocr, rgb, card_box=case['box'])
        assert row['id'] == case['card_id'], (case['path'], row['id'], case['card_id'])
        records.append({'path': case['path'], 'card_id': row['id'], 'effect': effect,
                        'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
    assert records, 'The corpus must not be empty'
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({'passed': True, 'inputs_sent': 0, 'records': records},
                                     ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'{len(records)} real selected-card frames passed; inputs=0')


if __name__ == '__main__':
    main()
