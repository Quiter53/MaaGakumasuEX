"""Build a small exact-title index from vertesan/gakumasu-diff/ProduceItem.yaml.

No YAML dependency or game data download at runtime. Do not infer absence
from a fuzzy title, icon colour, drink slots, or a card list.
"""

import re
import json
import hashlib
import argparse
from pathlib import Path


def export(snapshot: Path, destination: Path):
    raw = snapshot.read_bytes()
    items = re.findall(r"^- id: (\S+)\n  assetId: .+\n  rarity: .+\n  name: (.+?)\n", raw.decode("utf-8-sig").replace("\r\n", "\n"), re.M)
    if ("pitem_00-2-004-0", "ふわふわでもこもこ") not in items or ("pitem_00-3-265-0", "H.I.Fワッペン") not in items:
        raise ValueError("未确认目标支援 P 道具与 HIF 徽章，请检查数据版本")
    titles = sorted({name for _, name in items})
    if len(titles) < 500 or any(name.startswith(('"', "'", "|", ">")) for name in titles):
        raise ValueError("请核对 P 道具数据结构")
    data = {"source": "vertesan/gakumasu-diff/ProduceItem.yaml", "snapshot_sha256": hashlib.sha256(raw).hexdigest(), "titles": titles}
    destination.write_text(json.dumps(data, ensure_ascii=False, indent="\t") + "\n", encoding="utf-8", newline="\n")
    return len(titles)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("snapshot", type=Path)
    print(export(parser.parse_args().snapshot, Path(__file__).resolve().parents[1] / "agent/custom/produce/opening_items.json"))
