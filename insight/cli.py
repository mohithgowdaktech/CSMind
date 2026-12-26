"""Local commands: python -m insight.cli models | seed | ingest | rollback | versions"""
import argparse
import json

from insight import config, ingest, models, snapshot


def main():
    parser = argparse.ArgumentParser(prog="insight")
    parser.add_argument("command", choices=("models", "seed", "ingest", "versions", "rollback"))
    parser.add_argument("target", nargs="?", help="batch name for ingest, version for rollback")
    options = parser.parse_args()
    if options.command == "models":
        models.download()
    elif options.command == "seed":
        from insight import synthetic
        synthetic.generate(config.var_dir() / "landing")
        print("Wrote three landing batches to", config.var_dir() / "landing")
    elif options.command == "ingest":
        for report in ingest.ingest(snapshot.store(), options.target) or [{"batch": "nothing new"}]:
            print(json.dumps(report))
    else:
        store = snapshot.LocalStore()
        if options.command == "rollback":
            if not options.target or not store.path(options.target).exists():
                parser.error("give an existing version")
            store.point(options.target)
        current = store.current()[0]
        for path in sorted(store.snapshots.glob("*.db")):
            print("*" if path.stem == current else " ", path.stem)


if __name__ == "__main__":
    main()
