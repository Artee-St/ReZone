"""Slash command parser and handler dispatch."""
from __future__ import annotations
import shlex
from dataclasses import dataclass
from enum import Enum, auto
from typing import Optional


class CommandType(Enum):
    NEW = auto()
    SWITCH = auto()
    STOP = auto()
    RECORD = auto()
    UPLOAD = auto()
    SCOPE = auto()
    SCOPE_ALL = auto()
    LIST = auto()
    DELETE = auto()
    RENAME = auto()
    EXPORT = auto()
    HELP = auto()
    MODEL = auto()
    QUESTION = auto()     # not a command, a regular question
    ERROR = auto()        # parse error


@dataclass
class Command:
    type: CommandType
    args: str = ""        # everything after the command name, or error message


COMMAND_MAP = {
    "new": CommandType.NEW,
    "switch": CommandType.SWITCH,
    "stop": CommandType.STOP,
    "record": CommandType.RECORD,
    "upload": CommandType.UPLOAD,
    "scope": CommandType.SCOPE,
    "list": CommandType.LIST,
    "delete": CommandType.DELETE,
    "rename": CommandType.RENAME,
    "export": CommandType.EXPORT,
    "help": CommandType.HELP,
    "model": CommandType.MODEL,
}

COMMANDS_REQUIRING_ARG = {
    CommandType.NEW, CommandType.SWITCH, CommandType.UPLOAD,
    CommandType.DELETE, CommandType.RENAME, CommandType.SCOPE,
    CommandType.MODEL,
}

HELP_TEXT = """Available commands:
  /new <name>         Create a new workspace and start recording
  /switch <name>      Switch to a different workspace
  /stop               Stop recording in current workspace
  /record             Resume recording in current workspace
  /upload <file>      Ingest an audio file into current workspace
  /scope <name>       Query from one or more workspaces (use * for all)
  /model <name>       Switch model (local/api)
  /list               Show all workspaces
  /delete <name>      Delete a workspace
  /rename <name>      Rename current workspace
  /export             Export current transcript to markdown
  /help               Show this help

Type any other text to ask a question against the current scope."""


def parse_command(text: str) -> Command:
    """Parse a slash command or question from user input text."""
    text = text.strip()
    if not text:
        return Command(CommandType.QUESTION, "")

    # Not a slash command — it's a question
    if not text.startswith("/"):
        return Command(CommandType.QUESTION, text)

    # Handle /scope * as a special case
    if text.strip() == "/scope *":
        return Command(CommandType.SCOPE_ALL, "*")

    # Tokenize: split on spaces but respect quotes
    try:
        parts = shlex.split(text)
    except ValueError:
        return Command(CommandType.ERROR, "Invalid quoting in command")

    if not parts:
        return Command(CommandType.ERROR, "Empty command")

    # Strip the leading slash from the command name
    cmd_name = parts[0][1:].lower()  # remove "/"

    if cmd_name not in COMMAND_MAP:
        return Command(CommandType.ERROR, f"Unknown command: /{cmd_name}. Use /help to see available commands.")

    cmd_type = COMMAND_MAP[cmd_name]

    # /scope with args but not "*" → check if it's a multi-scope
    if cmd_type == CommandType.SCOPE and len(parts) > 1:
        args = " ".join(parts[1:])
        if args.strip() == "*":
            return Command(CommandType.SCOPE_ALL, "*")
        return Command(CommandType.SCOPE, args)

    # Commands that require an argument
    if cmd_type in COMMANDS_REQUIRING_ARG and len(parts) < 2:
        return Command(CommandType.ERROR, f"/{cmd_name} requires a name or argument")

    args = " ".join(parts[1:]) if len(parts) > 1 else ""

    return Command(cmd_type, args)
