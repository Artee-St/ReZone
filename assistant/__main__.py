"""Entry point for python -m assistant."""
import argparse
import sys
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Live Lecture Assistant",
    )
    parser.add_argument(
        "--files", nargs="*", default=[],
        help="Audio files to ingest at startup (requires a workspace)",
    )
    parser.add_argument(
        "--workspace", "-w", type=str, default=None,
        help="Workspace name to ingest files into (creates one if not found)",
    )
    args = parser.parse_args()

    from assistant.tui import LectureAssistantApp

    app = LectureAssistantApp()

    if args.files:
        if args.workspace:
            ws = app.ws_manager.get_by_name(args.workspace)
            if not ws:
                ws = app.ws_manager.create(args.workspace)
                app.indexer.get_or_create_collection(ws.id)
        else:
            ws = app.ws_manager.active_workspace
            if not ws:
                ws = app.ws_manager.create("Default")
                app.indexer.get_or_create_collection(ws.id)

        for f in args.files:
            path = Path(f)
            if path.exists():
                app.file_ingest.ingest(str(path), ws.id)
                print(f"Ingesting: {path.name} → {ws.name}")
            else:
                print(f"File not found: {f}", file=sys.stderr)

    app.run()


if __name__ == "__main__":
    main()
