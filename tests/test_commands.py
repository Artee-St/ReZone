"""Tests for slash command parser and dispatch."""
import pytest
from assistant.commands import parse_command, Command, CommandType


def test_parse_new():
    cmd = parse_command("/new CS 301 Week 3")
    assert cmd.type == CommandType.NEW
    assert cmd.args == "CS 301 Week 3"


def test_parse_new_no_name():
    cmd = parse_command("/new")
    assert cmd.type == CommandType.ERROR
    assert "name" in cmd.args.lower()


def test_parse_switch():
    cmd = parse_command("/switch Math 201")
    assert cmd.type == CommandType.SWITCH
    assert cmd.args == "Math 201"


def test_parse_stop():
    cmd = parse_command("/stop")
    assert cmd.type == CommandType.STOP
    assert cmd.args == ""


def test_parse_record():
    cmd = parse_command("/record")
    assert cmd.type == CommandType.RECORD


def test_parse_upload():
    cmd = parse_command("/upload lecture.mp3")
    assert cmd.type == CommandType.UPLOAD
    assert cmd.args == "lecture.mp3"


def test_parse_upload_no_file():
    cmd = parse_command("/upload")
    assert cmd.type == CommandType.ERROR


def test_parse_scope_single():
    cmd = parse_command("/scope CS 301")
    assert cmd.type == CommandType.SCOPE
    assert cmd.args == "CS 301"


def test_parse_scope_multi():
    cmd = parse_command('/scope "CS 301" "Math 201"')
    assert cmd.type == CommandType.SCOPE
    assert cmd.args == 'CS 301 Math 201'


def test_parse_scope_all():
    cmd = parse_command("/scope *")
    assert cmd.type == CommandType.SCOPE_ALL


def test_parse_list():
    cmd = parse_command("/list")
    assert cmd.type == CommandType.LIST


def test_parse_delete():
    cmd = parse_command("/delete CS 301")
    assert cmd.type == CommandType.DELETE
    assert cmd.args == "CS 301"


def test_parse_delete_no_name():
    cmd = parse_command("/delete")
    assert cmd.type == CommandType.ERROR


def test_parse_rename():
    cmd = parse_command("/rename New Name")
    assert cmd.type == CommandType.RENAME
    assert cmd.args == "New Name"


def test_parse_export():
    cmd = parse_command("/export")
    assert cmd.type == CommandType.EXPORT


def test_parse_help():
    cmd = parse_command("/help")
    assert cmd.type == CommandType.HELP


def test_parse_not_a_command():
    cmd = parse_command("what is backpropagation?")
    assert cmd.type == CommandType.QUESTION
    assert cmd.args == "what is backpropagation?"


def test_parse_empty():
    cmd = parse_command("")
    assert cmd.type == CommandType.QUESTION
    assert cmd.args == ""


def test_parse_unknown_command():
    cmd = parse_command("/foobar something")
    assert cmd.type == CommandType.ERROR
    assert "unknown" in cmd.args.lower()


def test_parse_model():
    cmd = parse_command("/model api")
    assert cmd.type == CommandType.MODEL
    assert cmd.args == "api"


def test_parse_model_no_arg():
    cmd = parse_command("/model")
    assert cmd.type == CommandType.ERROR


def test_parse_model_local():
    cmd = parse_command("/model local")
    assert cmd.type == CommandType.MODEL
    assert cmd.args == "local"
