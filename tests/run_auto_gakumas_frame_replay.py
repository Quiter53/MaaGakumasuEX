"""Compare upstream vision with the verified EX hand/HUD adapters. No input."""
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
from auto_gakumas_worker import load_upstream
from auto_gakumas_frames import MaaOCR
from auto_gakumas_hand import HandReadError, read_hand
from auto_gakumas_hud import read_hif_hud

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--source', type=Path, required=True)
parser.add_argument('--output', type=Path, required=True)
parser.add_argument('--image', type=Path, action='append', required=True)
parser.add_argument('--plan', choices=('sense', 'logic'), required=True)
parser.add_argument('--p-idol-id', type=int, required=True)
args = parser.parse_args()
api = load_upstream(args.source.resolve())
from demo.vision.live_adb_recognizer import LiveScreenRecognizer
db = api.DB(str(args.source / 'gakumas_library.db'))
ocr = MaaOCR(ROOT / 'assets/resource/base')
records = []
for path in args.image:
    reader = LiveScreenRecognizer(db=db, plan=args.plan, scenario_id='hif_honsen', p_idol_id=args.p_idol_id)
    reader.ocr = reader.en_ocr = ocr
    start = time.perf_counter()
    rgb = np.asarray(Image.open(path).convert('RGB'))
    obs = reader.recognize(rgb)
    hand, hand_error = [], None
    try:
        hand = [card.model_dump() for card in read_hand(ocr, rgb, db, args.plan)]
    except HandReadError as error:
        hand_error = {'message': str(error), 'slots': error.slots}
    hud = read_hif_hud(rgb, ocr)
    row = {'image': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
           'seconds': time.perf_counter()-start, 'upstream_observation': obs.model_dump(),
           'adapted_hand': hand, 'hand_error': hand_error, 'adapted_hud': hud}
    records.append(row)
    print(json.dumps({'image': path.name, 'seconds': row['seconds'], 'scene': obs.scene_type,
                      'cards': [(c['name'],c['card_id']) for c in hand], 'hand_error': hand_error and hand_error['message'],
                      'remaining': obs.turns_remaining, 'hud':{key: hud[key] for key in ('stamina','genki','score')}},
                      ensure_ascii=False), flush=True)
args.output.parent.mkdir(parents=True, exist_ok=True)
args.output.write_text(json.dumps({'records': records, 'inputs_sent': 0}, ensure_ascii=False, indent=2),encoding='utf-8')
