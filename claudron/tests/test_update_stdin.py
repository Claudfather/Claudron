"""`claudron capture --update PATH --stdin`: an addendum's text as JSON on stdin."""

from __future__ import annotations

import io
import json

import pytest

from claudron import CAPABILITIES, ops
from claudron.cli import main
from claudron.contract import contract
from claudron.schema import parse_note

from .test_capture import _cgit, _existing, git_vault  # noqa: F401 - the fixture

REL = "_shared/knowledge/retry-strategy.md"
FIELDS = ("`body`", "`asserted_by`", "`run_id`")
LONG = ('# A heading\n\nShe said "wait", it\'s `retry`, 5 % of {all} <b>and</b> a \\ at the end \\\n'
        "## Another\n---\n| a | b |\n\tnaïve, 日本語, 🙂\n\n") * 400 + "The last line."


@pytest.fixture
def note(git_vault):  # noqa: F811 - the fixture
    """A committed note in a git vault that keeps ``.claudron/`` out of its commits."""
    path = _existing(git_vault)
    (git_vault / ".gitignore").write_text(".claudron/\n")
    _cgit(git_vault, "add", "-A")
    _cgit(git_vault, "commit", "-qm", "the note to update")
    return path


@pytest.fixture
def update(git_vault, monkeypatch, capsys):  # noqa: F811 - the fixture
    """Run the command with ``sent`` on stdin (bytes as they are, else as JSON); exit code, stdout, stderr."""
    def run(sent, *args: str, rel: str = REL):
        raw = sent if isinstance(sent, bytes) else json.dumps(sent).encode()
        # As the C and C.UTF-8 locales open it: a byte that isn't UTF-8 gets through a plain read.
        monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(raw), "utf-8", errors="surrogateescape"))
        code = main(["--vault", str(git_vault), "capture", "--update", rel, "--stdin", *args])
        out = capsys.readouterr()
        return code, out.out, out.err
    return run


def _state(vault, note):
    return note.read_bytes(), _cgit(vault, "rev-parse", "HEAD").stdout, _cgit(vault, "status", "--porcelain").stdout


def _refused(said, *words: str):
    """Exit 2, the fields it takes, and with ``--json`` the envelope a program reads."""
    code, out, err = said
    assert code == 2
    reply = json.loads(out)
    assert reply["ok"] is False and reply["command"] == "capture"
    assert [e["code"] for e in reply["errors"]] == ["request"]
    assert (reply["data"]["action"], reply["data"]["written"]) == ("rejected", False)
    assert reply["data"]["reason"] == err.strip()
    for word in (*FIELDS, *words):
        assert word in err


def test_a_long_text_arrives_as_it_was_written(git_vault, note, update):  # noqa: F811
    code, out, _ = update({"body": LONG}, "--json")
    assert code == 0
    data = json.loads(out)["data"]
    assert (data["action"], data["written"]) == ("updated", True)
    _, body, err = parse_note(note.read_text())
    assert err is None and body.endswith(f"\n\n{LONG}\n") and body.count("## Addendum — ") == 1
    assert _cgit(git_vault, "status", "--porcelain").stdout == ""


def test_the_note_and_the_answer_are_those_of_body(git_vault, note, update, capsys):  # noqa: F811
    before = note.read_bytes()
    assert main(["--vault", str(git_vault), "capture", "--update", REL, "--body", LONG, "--json"]) == 0
    answer, written = capsys.readouterr().out, note.read_bytes()
    subject = _cgit(git_vault, "log", "-1", "--format=%B").stdout
    note.write_bytes(before)
    _cgit(git_vault, "commit", "-qam", "as it was")
    code, out, err = update({"body": LONG}, "--json")
    assert (code, out, err, note.read_bytes()) == (0, answer, "", written)
    assert _cgit(git_vault, "log", "-1", "--format=%B").stdout == subject


UNUSABLE = {
    "nothing": b"",
    "only blanks": b" \n",
    "broken JSON": b"{",
    "too deep": b"[" * 100_000,
    "a number too long to read": b"1" * 5_000,
    "a byte that is not UTF-8": b'{"body": "caf\xe9"}',
    "UTF-16": '{"body": "text"}'.encode("utf-16"),
    "a list": ["text"],
    "a string": "text",
    "a number": 5,
    "null": None,
    "no field": {},
    "body null": {"body": None},
    "body empty": {"body": ""},
    "body of blanks": {"body": " \n\t"},
    "body a number": {"body": 5},
    "body a list": {"body": ["text"]},
    "body an object": {"body": {"a": "text"}},
    "body half a character": {"body": "\ud800"},
    "body in capitals": {"Body": "text"},
    "asserted_by unknown": {"body": "text", "asserted_by": "boss"},
    "asserted_by a list": {"body": "text", "asserted_by": ["user"]},
}


@pytest.mark.parametrize("sent", UNUSABLE.values(), ids=UNUSABLE)
def test_a_request_it_cannot_use_leaves_the_note_alone(git_vault, note, update, sent):  # noqa: F811
    before = _state(git_vault, note)
    _refused(update(sent, "--json"))
    code, out, err = update(sent)
    assert (code, out) == (2, "") and all(f in err for f in FIELDS)
    assert _state(git_vault, note) == before


@pytest.mark.parametrize("field", ["title", "type", "tags", "owner", "project", "fleet", "kind", "relations",
                                   "source_url", "source_type", "note"])
def test_a_field_of_a_whole_note_is_refused_by_name(git_vault, note, update, field):  # noqa: F811
    before = _state(git_vault, note)
    _refused(update({"body": "text", field: "x"}, "--json"), f"'{field}'")
    assert _state(git_vault, note) == before


@pytest.mark.parametrize("args", [["--body", "text"], ["--body", ""], ["--source-url", "https://example.test/a"],
                                  ["--source-type", "url"]])
def test_a_second_text_or_a_source_beside_stdin_is_refused(git_vault, note, update, args):  # noqa: F811
    before = _state(git_vault, note)
    _refused(update({"body": "text"}, *args, "--json"), args[0], "--stdin")
    assert _state(git_vault, note) == before


def test_a_note_that_is_not_there_is_refused(git_vault, note, update):  # noqa: F811
    _refused(update({"body": "text"}, "--json", rel="_shared/knowledge/nope.md"), "no such note")
    _refused(update({"body": "text"}, "--json", rel="../outside.md"), "no such note")


def test_a_reviewed_note_takes_only_what_the_user_asserted(git_vault, note, update):  # noqa: F811
    note.write_text(note.read_text().replace("owner: mason\n", "owner: mason\nmaturity: verified\n"))
    _cgit(git_vault, "commit", "-qam", "reviewed")
    before = _state(git_vault, note)
    _refused(update({"body": "From a page."}, "--json"), "reviewed")
    _refused(update({"body": "From a page.", "asserted_by": "agent"}, "--json"), "reviewed")
    # The key counts before the flag, as for a new note.
    _refused(update({"body": "From a page.", "asserted_by": "tool"}, "--asserted-by", "user", "--json"), "reviewed")
    assert _state(git_vault, note) == before
    assert update({"body": "The user said so.", "asserted_by": "user"})[0] == 0
    assert update({"body": "And said more.", "asserted_by": None}, "--asserted-by", "user")[0] == 0
    assert "The user said so." in note.read_text() and "And said more." in note.read_text()


def test_a_run_id_from_either_place_tags_the_commit(git_vault, note, update):  # noqa: F811
    def last():
        return _cgit(git_vault, "log", "-1", "--format=%(trailers:key=Claudron-Run)").stdout.strip()
    assert update({"body": "One.", "run_id": "night-1"})[0] == 0 and last() == "Claudron-Run: night-1"
    assert update({"body": "Two."}, "--run-id", "night-2")[0] == 0 and last() == "Claudron-Run: night-2"
    assert update({"body": "Three.", "run_id": "night-3"}, "--run-id", "night-2")[0] == 0
    assert last() == "Claudron-Run: night-3"


@pytest.mark.parametrize("run_id", ["two words", "", 7, ["night-1"]])
def test_a_bad_run_id_writes_nothing(git_vault, note, update, run_id):  # noqa: F811
    before = _state(git_vault, note)
    _refused(update({"body": "text", "run_id": run_id}, "--json"), "invalid run id")
    assert _state(git_vault, note) == before


def test_no_commit_stages_the_note_and_takes_no_run(git_vault, note, update):  # noqa: F811
    before = _state(git_vault, note)
    _refused(update({"body": "text", "run_id": "night-1"}, "--no-commit", "--json"), "--no-commit")
    assert _state(git_vault, note) == before
    assert update({"body": "Staged only."}, "--no-commit")[0] == 0
    after = _state(git_vault, note)
    assert after[1] == before[1] and after[2] == f"M  {REL}\n"


def test_a_refusal_is_in_the_log_of_its_run(git_vault, note, update):  # noqa: F811
    assert update({"body": "", "run_id": "night-1"})[0] == 2
    (line,) = (git_vault / ".claudron/runs/night-1/ops.jsonl").read_text().splitlines()
    event = json.loads(line)
    assert (event["kind"], event["verb"], event["action"]) == ("write.refused", "addendum", "rejected")
    assert event["v"] == ops.OPS_VERSION


def test_the_engine_declares_it(git_vault, capsys):  # noqa: F811
    assert "update-stdin" in CAPABILITIES and "update-stdin" in contract()["capabilities"]
    for command in ("status", "contract"):
        assert main(["--vault", str(git_vault), command, "--json"]) == 0
        assert "update-stdin" in json.loads(capsys.readouterr().out)["data"]["capabilities"]
