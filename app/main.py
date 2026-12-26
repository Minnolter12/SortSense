"""
SortSense command line.

    python -m app.main                              show the configuration
    python -m app.main --watch                      organize new downloads until Ctrl-C
    python -m app.main --watch --dry-run            only print what would happen
    python -m app.main --add-rule "Put invoices in Finance by year"
"""

import argparse
import logging

from app.config import settings


def print_banner() -> None:
    """Print the SortSense startup banner."""
    print("=" * 50)
    print("  SortSense \u2014 offline file organizer")
    print("=" * 50)
    print(f"  Watched directories  : {', '.join(str(d) for d in settings.watched_dirs)}")
    print(f"  Sorted directory     : {settings.sorted_base_dir}")
    print(f"  Confidence threshold : {settings.confidence_threshold}")
    print(f"  Optional local AI    : {'on (' + settings.gemma_model + ')' if settings.enable_ai else 'off'}")
    print("=" * 50)
    print("  Status: initialized, ready.")
    print("=" * 50)


def start_watcher_blocking(dry_run: bool = False) -> None:
    """Watch and organize until interrupted (Ctrl-C)."""
    import signal
    import threading

    from app.engine import SortSenseEngine
    from app.proposals import EXECUTED, FAILED

    def on_result(p) -> None:
        if p.status == EXECUTED:
            print(f"[moved]  {p.original_name} -> {p.executed_path}", flush=True)
        elif p.status == FAILED:
            print(f"[failed] {p.original_name}: {p.error}", flush=True)
        else:
            label = "review" if p.needs_review else "would move"
            print(f"[{label}] {p.original_name} -> {p.destination_dir or '(choose a folder)'} / {p.proposed_name} "
                  f"(confidence {p.confidence:.2f}) {' '.join(p.warnings)}", flush=True)

    engine = SortSenseEngine(on_result=on_result, auto_organize=False if dry_run else None,
                             on_skipped=lambda path, why: print(f"[skip]   {path.name}: {why}", flush=True))
    stop = threading.Event()
    for name in ("SIGINT", "SIGTERM"):  # Ctrl-C, and a service manager's stop
        signal.signal(getattr(signal, name), lambda *_: stop.set())
    engine.start()
    print("Watching the following directories (Ctrl-C to stop):")
    for d in engine.watch_dirs:
        print(f" - {d}", flush=True)
    try:
        while not stop.wait(1.0):  # short waits keep Ctrl-C responsive on Windows
            pass
    finally:
        engine.stop()
        print("Watcher stopped.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.main", description="SortSense command line")
    parser.add_argument("--watch", action="store_true", help="organize new downloads until interrupted")
    parser.add_argument("--dry-run", action="store_true", help="with --watch: report only, move nothing")
    parser.add_argument("--add-rule", metavar="TEXT", help="save a plain-language rule")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    if args.add_rule:
        from app.engine import SortSenseEngine
        rule, question = SortSenseEngine().add_instruction(args.add_rule)
        print(f"Saved rule: {rule.rule_name}" if rule else question)
        return 0 if rule else 1
    print_banner()
    if args.watch:
        start_watcher_blocking(dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
