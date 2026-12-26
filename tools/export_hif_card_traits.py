"""Extract decision facts from the same public pcard snapshot as import_card_art.

The portable agent never reads network data or a user's mutable card library.
Only export rows for which the app already ships an identity. Duplicate-name
rules and "once during lesson" are independent fields.
"""

import json
import hashlib
import argparse
from pathlib import Path


def export(snapshot: Path, root: Path):
    raw = snapshot.read_bytes()
    variants = {}
    for row in json.loads(raw.decode("utf-8-sig")):
        variants.setdefault(row["id"], {})[row["upgradeCount"]] = row
    library = json.loads((root / "assets/config/card_library.json").read_text(encoding="utf-8"))
    entries = {}
    for card in sorted(library["cards"], key=lambda c: c["name"]):
        rows = variants[card["cardId"]]
        base = rows[0]
        name = card["name"]
        if name in entries or name != base["name"] or base["libraryHidden"]:
            raise ValueError(f"Unverified card identity {name}")
        for row in rows.values():
            once = any(line.get("text") == "レッスン中1回" for line in row["produceDescriptions"])
            position = row["playMovePositionType"]
            if position not in (5, 6) or once != (position == 6) or position != base["playMovePositionType"]:
                raise ValueError(f"Check variant-dependent usage limit for {row['name']}")
            if row["noDeckDuplication"] != base["noDeckDuplication"]:
                raise ValueError(f"Check variant-dependent deck limit for {row['name']}")
        entries[name] = [
            card["rarity"],
            card["planType"],
            card["origin"],
            card["isConversion"],
            card["unlockProducerLevel"],
            card["extra"],
            base["playMovePositionType"] == 6,
            base["noDeckDuplication"],
            max(r["maxCustomizeCount"] for r in rows.values()),
        ]
    document = {
        "source": library["source"],
        "snapshot_sha256": hashlib.sha256(raw).hexdigest(),
        "fields": ["rarity", "plan", "origin", "conversion", "level", "extra", "once", "unique", "customizations"],
        "cards": entries,
    }
    # One line per identity to keep future data updates reviewable.
    lines = ["{"] + [f'\t"{k}": {json.dumps(v, ensure_ascii=False)},' for k, v in document.items() if k != "cards"]
    lines += ['\t"cards": {', ",\n".join(f"\t\t{json.dumps(k, ensure_ascii=False)}: {json.dumps(v)}" for k, v in entries.items()), "\t}", "}"]
    (root / "agent/custom/hif_cards.json").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return len(entries)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("snapshot", type=Path, help="pcard JSON snapshot used for the shipped card library")
    print(export(parser.parse_args().snapshot, Path(__file__).resolve().parents[1]))
