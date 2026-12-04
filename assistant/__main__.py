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
    parser.add_argument(
        "--web", action="store_true",
        help="Run the web server (http://127.0.0.1:<port>) instead of the TUI",
    )
    parser.add_argument(
        "--port", type=int, default=8765,
        help="Port for --web (default: 8765)",
    )
    args = parser.parse_args()

    if args.web:
        if args.files or args.workspace:
            parser.error("--files and --workspace are TUI options; use the upload in the web UI")
        from assistant.server import main as serve
        serve(port=args.port)
        return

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
