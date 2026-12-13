"""Run real Maa recognition and selection against portable Lab game fixtures."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixtures', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((args.fixtures / 'cases.json').read_text(encoding='utf-8'))
    args.output.mkdir(parents=True, exist_ok=False)
    records = []
    for case in manifest['cases']:
        image = args.fixtures / case['image']
        assert hashlib.sha256(image.read_bytes()).hexdigest() == case['sha256'], image
        output = args.output / (image.stem + '.json')
        command = [sys.executable, str(root / 'tools/replay_hif_selection_route.py'),
                   '--image', str(image), '--output', str(output)]
        if case['image'] == 'pouch-unselected.png':
            command += ['--item-preview-dir', str(args.fixtures)]
        if case['image'] == 'mascot-unselected.png':
            command += ['--item-preview-dir', str(args.fixtures), '--item-custom']
        if case['image'] == 'decoration-flower.png':
            command += ['--item-preview-dir', str(args.fixtures), '--item-decoration']
        if selection := case.get('selection'):
            command += ['--selected-box', *map(str, selection['box']), '--selected-name', selection['name']]
        process = subprocess.run(command, cwd=root, capture_output=True, text=True, encoding='utf-8',
                                 errors='replace', env={**os.environ, 'PYTHONUTF8': '1'})
        if process.returncode:
            raise RuntimeError(f"{case['image']}: {process.stdout}\n{process.stderr}")
        result = json.loads(output.read_text(encoding='utf-8'))
        for key, expected in case['expected'].items():
            assert result[key] == expected, (case['image'], key, result[key], expected)
        for key, length in case.get('lengths', {}).items():
            assert len(result[key]) == length, (case['image'], key, result[key])
        assert result['inputs_sent'] == 0
        records.append({'image': case['image'], 'sha256': case['sha256'], 'passed': True})
        print(f"PASS {case['image']}", flush=True)
    (args.output / 'summary.json').write_text(json.dumps({'cases': records, 'inputs_sent': 0}, indent=2)+'\n', encoding='utf-8')


if __name__ == '__main__':
    main()
