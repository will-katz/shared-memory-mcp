"""Preview or explicitly send selected active Cursor passages to the hosted project."""
import argparse
from pathlib import Path
import sqlite3


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("ids", nargs="+")
    parser.add_argument("--upload", action="store_true")
    args = parser.parse_args()
    with sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True) as db:
        passages = []
        for identifier in dict.fromkeys(args.ids):
            row = db.execute("""
                SELECT source,text FROM passage WHERE id=?
                AND NOT EXISTS (SELECT 1 FROM superseded WHERE superseded.id=passage.id)
            """, (identifier,)).fetchone()
            if not row or not row[0].strip() or len(row[0]) > 350 or not row[1].strip() or len(row[1]) > 1500:
                parser.error(f"Passage {identifier} is missing, superseded, or incompatible with the hosted limits.")
            passages.append((identifier, *row))
    if args.upload:
        from connector import call
    for identifier, source, body in passages:
        if args.upload:
            print(identifier, call("save", {"source":source,"text":body})["state"])
        else:
            print(identifier, source, body, sep="\n")


if __name__ == "__main__":
    main()
