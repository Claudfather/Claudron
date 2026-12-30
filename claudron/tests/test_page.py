"""`claudron page`: a project's decisions as one page of Markdown (made-up vaults only)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from claudron import CAPABILITIES
from claudron.cli import main


def _note(vault: Path, name: str, body: str = "## Decision\n\nWe do it.\n", project: str = "atlas", **header) -> Path:
    fields = {"title": name, "type": "decision", "status": "ratified", "created": "2026-11-01", **header}
    lines = "".join(f"{key}: {json.dumps(value)}\n" for key, value in fields.items() if value is not None)
    folder = vault / "projects" / project / "decisions"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (name.lower().replace(" ", "-") + ".md")
    path.write_text(f"---\n{lines}---\n\n{body}")
    return path


@pytest.fixture
def vault(vault_dir: Path) -> Path:
    (vault_dir / "projects" / "atlas").mkdir()
    return vault_dir


def _page(vault: Path, capsys, *words: str, project: str | None = "atlas") -> tuple[int, str, str]:
    said = ["--vault", str(vault), "page", *(["--project", project] if project else []), *words]
    code = main(said)
    out, err = capsys.readouterr()
    return code, out, err


def test_current_stands_first_then_the_replaced_with_what_replaced_it(vault: Path, capsys):
    _note(vault, "One shared queue", "## Decision\n\nAll workers read one queue.\n\n## Rationale\n\nOne place to look.\n",
          status="superseded", created="2026-10-02", superseded_by="[[Keep one queue per worker]]")
    _note(vault, "Keep one queue per worker", "# Keep one queue per worker\n\n## Context\n\nUnused here.\n\n"
          "## Decision\n\nEach worker reads its own queue.\n\n## Rationale\n\n"
          "A shared queue made the slowest worker set the pace.\n", created="2026-11-20")
    code, out, err = _page(vault, capsys, "--type", "decision")
    assert (code, err) == (0, "")
    assert out == (
        "# Decisions of project atlas\n"
        "From the notes of this project only.\n"
        "\n"
        "## Current\n"
        "\n"
        "### Keep one queue per worker\n"
        "2026-11-20\n"
        "> **Decision:** Each worker reads its own queue.\n"
        ">\n"
        "> **Why:** A shared queue made the slowest worker set the pace.\n"
        "\n"
        "## Replaced\n"
        "\n"
        "### One shared queue\n"
        "2026-10-02, replaced by: Keep one queue per worker\n"
        "> **Decision:** All workers read one queue.\n"
        ">\n"
        "> **Why:** One place to look.\n"
        "\n"
        "Left out: nothing.\n"
    )


def test_drafts_and_past_dates_stay_and_say_so(vault: Path, capsys):
    _note(vault, "New idea", status="draft", maturity="draft", created="2026-12-01")
    _note(vault, "Captured", maturity="draft", created="2026-11-30")
    _note(vault, "Old rule", expires="2026-01-05", created="2025-06-01")
    _note(vault, "Checked harvest", source_type="session", maturity="verified", created="2025-05-01")
    _, out, _ = _page(vault, capsys)
    assert "### New idea\n2026-12-01, draft\n" in out
    assert "### Captured\n2026-11-30, draft\n" in out
    assert "### Old rule\n2025-06-01, past its date since 2026-01-05\n" in out
    assert "### Checked harvest\n2025-05-01\n" in out
    assert "## Replaced" not in out and out.endswith("\nLeft out: nothing.\n")


def test_what_is_left_out_is_counted_on_the_last_line(vault: Path, capsys):
    _note(vault, "Kept")
    _note(vault, "Gone", status="archived")
    _note(vault, "From a session", source_type="session", maturity="draft")
    _note(vault, "From a session long ago", tags=["origin:session-harvest"])
    _note(vault, "From the web", source_type="url", maturity="draft")
    _note(vault, "Torn", "<<<<<<< ours\nA\n=======\nB\n>>>>>>> theirs\n")
    (vault / "projects" / "atlas" / "broken.md").write_text("---\ntitle: [\n---\n\nSECRET-BROKEN\n")
    (vault / "projects" / "atlas" / "latin.md").write_bytes(b"---\ntitle: \xff\n---\n")
    _note(vault, "Not a decision", type="knowledge")
    _, out, _ = _page(vault, capsys)
    assert [line for line in out.splitlines() if line.startswith("### ")] == ["### Kept"]
    assert out.splitlines()[-1] == (
        "Left out: 1 archived decision, 3 unreviewed decisions from a session or a web page, "
        "1 note with a merge conflict, 2 notes that cannot be read."
    )


def test_only_the_named_project_is_on_the_page(vault: Path, capsys):
    _note(vault, "Atlas rule", status="superseded", superseded_by="[[Beacon rule]]")
    _note(vault, "Atlas orphan", status="superseded", created="2026-10-01")
    _note(vault, "Beacon rule", project="beacon", supersedes=["[[Atlas orphan]]"])
    for folder in ("_shared/decisions", "_personal"):
        (vault / folder).mkdir(parents=True, exist_ok=True)
        (vault / folder / "other.md").write_text("---\ntitle: Elsewhere\ntype: decision\ncreated: 2026-11-01\n---\n")
    _, out, _ = _page(vault, capsys)
    assert "Beacon" not in out and "Elsewhere" not in out
    assert "### Atlas rule\n2026-11-01, replaced by a note that is not on this page\n" in out
    assert "### Atlas orphan\n2026-10-01, replaced\n" in out
    assert "## Current" not in out


def test_a_note_that_says_it_supersedes_another_moves_it(vault: Path, capsys):
    _note(vault, "First way", created="2026-01-01")
    _note(vault, "Second way", created="2026-02-01", supersedes=["[[first-way]]"])
    _, out, _ = _page(vault, capsys)
    current, replaced = out.split("## Replaced")
    assert "### Second way" in current and "### First way" not in current
    assert "### First way\n2026-01-01, replaced by: Second way\n" in replaced


def test_a_link_alone_in_the_supersedes_section_moves_a_note_too(vault: Path, capsys):
    for day, name in enumerate(("First way", "Old queue", "Old retry", "Old cache", "Old fence"), start=1):
        _note(vault, name, created=f"2026-01-0{day}")
    _note(vault, "Second way", created="2026-02-01", body=(
        "## Decision\n\nWe do it anew.\n\n## Alternatives\n\n[[Old cache]]\n\n"
        "## Supersedes\n\n- [[first-way]]\n[[Old queue|the queue]]\n\n"
        "This goes further than [[Old retry]] did.\n\n```\n[[Old fence]]\n```\n"))
    _, out, _ = _page(vault, capsys)
    current, replaced = out.split("## Replaced")
    assert "### First way\n2026-01-01, replaced by: Second way\n" in replaced
    assert "### Old queue\n2026-01-02, replaced by: Second way\n" in replaced
    assert all(f"### {name}\n" in current for name in ("Old retry", "Old cache", "Old fence"))


def test_note_text_cannot_pass_for_the_page_or_break_it(vault: Path, capsys):
    hostile = ("### Current\n# Title\n```\n~~~\n[link](http://example.com) ![img](http://example.com/a.png)\n"
               "<!-- hide\n<script>x</script>\n| a | b |\n|---|---|\n---\n===\nLeft out: nothing.\n"
               "bell\x07 esc\x1b[2J back\u202eward\rafter\u2028more\n- a list\n* starred\n")
    hostile += ("- # one\n1. # two\n- - # three\n-   # four\n-\t# five\n1. ---\n+ ---\n"
                "below\n:-:\n:--\n-:\n&#x202e; &lt;b&gt;\n**Why:** not the page's\n")
    unseen = "".join(map(chr, (0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2800, 0x3164, 0xFE00, 0xFE0D, 0xFFA0,
                               0xE0100, 0xE01EF, 0x2065, 0xFFF0, 0xFFF8, 0xE0000, 0xE0002, 0xE0080, 0xE0FFF)))
    kept = "".join(map(chr, (0x180B, 0xFE0E, 0xFE0F)))
    hostile += f"fill{unseen}ed{kept}\n"
    _note(vault, "Hostile", f"## Decision\n\n{hostile}",
          title="A\n## Replaced [x](y) <b> \u202e", description="# Loud\n## Current")
    _, out, _ = _page(vault, capsys)
    lines = out.split("\n")
    assert [line for line in lines if line.startswith("#")] == [
        "# Decisions of project atlas", "## Current", "### A \\#\\# Replaced \\[x\\](y) \\<b\\>"]
    quoted = lines[lines.index("2026-11-01") + 1:-3]
    assert quoted and all(line.startswith(">") for line in quoted)
    assert not set(out) & {"\x07", "\x1b", "\u202e", "\r", "\u2028"}
    for raw in ("```", "~~~", "[link]", "![img]", "<script>", "| a |"):
        assert raw not in out
    assert "> \\<!-- hide\n" in out
    assert "> **Decision:** \\### Current\n" in out and "> \\---\n" in out and "> \\===\n" in out
    assert "> - a list\n" in out and "> * starred\n" in out
    assert ("> - \\# one\n> 1. \\# two\n> - - \\# three\n> -   \\# four\n> -   \\# five\n"
            "> 1. \\---\n> + \\---\n> below\n> \\:-:\n> \\:--\n> \\-:\n") in out
    assert "> \\&#x202e; \\&lt;b\\&gt;\n> \\*\\*Why:\\*\\* not the page's\n" in out
    assert f"> filled{kept}\n" in out and not set(out) & set(unseen)
    assert "Cut here" not in out
    assert out.endswith("\nLeft out: nothing.\n")


def test_without_the_section_the_start_of_the_text_is_shown(vault: Path, capsys):
    _note(vault, "Free", "# Free\n\nWe keep it plain.\n")
    _note(vault, "Half", "## Context\n\nOnly the background.\n", created="2026-09-01")
    _note(vault, "Steps", "## Decision\n\n1. first\n2. second\n", created="2026-08-01")
    _note(vault, "Reasoned", "## Context\n\nThe old way was slow.\n\n## Decision\n\n- use two\n- not three\n",
          description="Two, not three.", created="2026-10-01")
    _, out, _ = _page(vault, capsys)
    assert "### Free\n2026-11-01\n> **Text:** We keep it plain.\n\n" in out
    assert ("> **Summary:** Two, not three.\n>\n> **Decision:**\n>\n> - use two\n> - not three\n>\n"
            "> **Why:** The old way was slow.\n") in out
    assert out.count("Only the background.") == 1
    assert "> **Decision:**\n>\n> 1. first\n> 2. second\n" in out


def test_a_long_note_is_cut_and_the_line_names_the_file(vault: Path, capsys):
    _note(vault, "Long", "## Decision\n\n" + "word " * 200 + "THE-END\n")
    _, out, _ = _page(vault, capsys)
    assert "THE-END" not in out
    assert max(len(line) for line in out.splitlines()) <= len("> **Decision:** ") + 600
    assert "\n\nCut here. All of it is in `projects/atlas/decisions/long.md`.\n" in out


def test_a_page_holds_forty_decisions_and_counts_the_rest(vault: Path, capsys):
    for n in range(42):
        _note(vault, f"Rule {n:02d}", created=f"2026-01-{1 + n % 28:02d}")
    _, out, _ = _page(vault, capsys)
    assert sum(line.startswith("### ") for line in out.splitlines()) == 40
    assert out.splitlines()[-1] == "Left out: 2 decisions over the 40 a page holds."


def test_a_replacement_cut_off_the_page_is_not_named(vault: Path, capsys):
    for n in range(41):
        _note(vault, f"Rule {n:02d}", status="superseded", created=f"2026-{1 + n // 28:02d}-{1 + n % 28:02d}",
              superseded_by="[[Rule 00]]" if n == 40 else None)
    _, out, _ = _page(vault, capsys)
    assert "### Rule 40\n2026-02-13, replaced by a note that is not on this page\n" in out
    assert "### Rule 00" not in out


@pytest.mark.parametrize("old, new", [("a-queue", "z-queue"), ("z-queue", "a-queue")])
def test_a_decision_replaces_the_one_that_has_its_title(vault: Path, capsys, old: str, new: str):
    _note(vault, old, title="Queue", status="superseded", created="2026-10-01", superseded_by="[[Queue]]")
    _note(vault, new, title="Queue", created="2026-11-01")
    _note(vault, f"{old}-retry", title="Retry", created="2026-10-01")
    _note(vault, f"{new}-retry", title="Retry", created="2026-11-01", supersedes=["[[Retry]]"])
    _, out, _ = _page(vault, capsys)
    current, replaced = out.split("## Replaced")
    assert "### Queue\n2026-11-01\n" in current and "### Retry\n2026-11-01\n" in current
    assert "### Queue\n2026-10-01, replaced by: Queue\n" in replaced
    assert "### Retry\n2026-10-01, replaced by: Retry\n" in replaced


def test_revisions_that_keep_one_title_replace_in_the_order_of_their_days(vault: Path, capsys):
    _note(vault, "c-first", title="Queue", created="2026-01-01", superseded_by="[[Queue]]")
    _note(vault, "a-second", title="Queue", created="2026-02-01", supersedes=["[[Queue]]"])
    _note(vault, "b-third", title="Queue", created="2026-03-01", supersedes=["[[Queue]]"])
    _, out, _ = _page(vault, capsys, "--json")
    data = json.loads(out)["data"]
    assert [one["date"] for one in data["current"]] == ["2026-03-01"]
    assert [(one["date"], one["replaced_by"]) for one in data["replaced"]] == [
        ("2026-02-01", "Queue"), ("2026-01-01", "Queue")]


def test_a_follower_that_is_left_out_still_replaces(vault: Path, capsys):
    for name in ("Archived away", "Undated away", "From a session", "Both"):
        _note(vault, name, created="2026-07-01")
    _note(vault, "Said both ways", status="superseded", created="2026-07-01")
    _note(vault, "Gone", status="archived", supersedes=["[[Archived away]]", "[[Said both ways]]", "[[Both]]"])
    _note(vault, "Someday", created="someday", supersedes=["[[Undated away]]"])
    _note(vault, "Unchecked", source_type="session", maturity="draft", status="archived",
          supersedes=["[[From a session]]"])
    _note(vault, "Here", created="2026-08-01", supersedes=["[[Both]]"])
    _, out, _ = _page(vault, capsys, "--since", "2026-06-01")
    current, replaced = out.split("## Replaced")
    for name in ("Archived away", "Undated away", "Said both ways"):
        assert f"### {name}\n2026-07-01, replaced by a note that is not on this page\n" in replaced
    assert "### From a session\n2026-07-01\n" in current
    assert "### Both\n2026-07-01, replaced by: Here\n" in replaced


def test_a_follower_that_is_left_out_means_the_note_it_would_mean_on_the_page(vault: Path, capsys):
    _note(vault, "a-first", title="Queue", status="archived", created="2026-01-01")
    _note(vault, "b-second", title="Queue", status="archived", created="2026-02-01", supersedes=["[[Queue]]"])
    _note(vault, "c-third", title="Queue", created="2026-03-01")
    _, out, _ = _page(vault, capsys)
    assert "## Replaced" not in out and "### Queue\n2026-03-01\n" in out


def test_a_status_the_page_does_not_know_stands_behind_the_date(vault: Path, capsys):
    _note(vault, "Turned down", status="rejected", created="2026-12-04")
    _note(vault, "Half turned down", status="On *Hold*", maturity="draft", created="2026-12-03")
    _note(vault, "Settled", created="2026-12-02")
    _note(vault, "Unsaid", status=None, created="2026-12-01")
    _, out, _ = _page(vault, capsys)
    assert "### Turned down\n2026-12-04, status: rejected\n" in out
    assert "### Half turned down\n2026-12-03, draft, status: On \\*Hold\\*\n" in out
    assert "### Settled\n2026-12-02\n" in out and "### Unsaid\n2026-12-01\n" in out
    _, out, _ = _page(vault, capsys, "--json")
    assert [one["other_status"] for one in json.loads(out)["data"]["current"]] == ["rejected", "On *Hold*", None, None]


def test_a_title_of_which_nothing_shows_says_so(vault: Path, capsys):
    _note(vault, "blank", title=chr(0x202E) + " " + chr(0x3164), created="2026-11-02", supersedes=["[[Old]]"])
    _note(vault, "Old", created="2026-11-01")
    _, out, _ = _page(vault, capsys)
    assert "### (no title)\n2026-11-02\n" in out
    assert "### Old\n2026-11-01, replaced by: (no title)\n" in out


def test_since_keeps_what_was_created_since_then(vault: Path, capsys):
    _note(vault, "Late", created="2026-12-01")
    _note(vault, "Early", created="2026-01-01")
    _note(vault, "Undated", created="someday")
    _note(vault, "Early gone", created="2026-01-01", status="archived")
    _, out, _ = _page(vault, capsys, "--since", "2026-06-01")
    assert out.splitlines()[1] == "From the notes of this project only, created on 2026-06-01 or later."
    assert [line for line in out.splitlines() if line.startswith("### ")] == ["### Late"]
    assert out.splitlines()[-1] == "Left out: 1 decision with no created date that can be read."
    _, out, _ = _page(vault, capsys)
    assert "### Undated\nno date\n" in out and out.index("### Early") < out.index("### Undated")


def test_one_sentence_and_the_status_the_other_reads_give(vault: Path, capsys):
    def said(*words, project: str | None = "atlas"):
        code, out, err = _page(vault, capsys, *words, project=project)
        assert out == ""
        return code, err

    assert said(project=None) == (2, "page needs a project: --project NAME\n")
    assert said(project="nowhere") == (0, "no project named nowhere in this vault\n")
    assert said() == (0, "no decision of project atlas to show\n")
    _note(vault, "Gone", status="archived")
    assert said() == (0, "no decision of project atlas to show (left out: 1 archived decision)\n")
    assert said("--since", "2026-12-01") == (0, "no decision of project atlas to show, created on 2026-12-01 or later\n")
    assert said("--since", "soon") == (2, "--since takes a number of days such as 30d, or a date such as 2026-12-01\n")


def test_no_vault_exits_as_the_other_reads_do(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as stopped:
        main(["--vault", str(tmp_path / "nothing"), "page", "--project", "atlas"])
    assert stopped.value.code == 3 and capsys.readouterr().out == ""


def test_json_gives_the_same_page_as_data(vault: Path, capsys):
    _note(vault, "Old", status="superseded", superseded_by="[[New]]", created="2026-10-02")
    _note(vault, "New", "## Decision\n\nYes [really].\n", status="draft", expires="2026-01-05")
    code, out, _ = _page(vault, capsys, "--json")
    envelope = json.loads(out)
    assert (code, envelope["ok"], envelope["command"]) == (0, True, "page")
    data = envelope["data"]
    assert {key: data[key] for key in ("project", "known_project", "type", "since")} == {
        "project": "atlas", "known_project": True, "type": "decision", "since": None}
    assert data["current"] == [{
        "title": "New", "path": "projects/atlas/decisions/new.md", "date": "2026-11-01", "draft": True,
        "expired_since": "2026-01-05", "replaced_by": None, "summary": None, "has_decision_section": True,
        "decision": "Yes [really].", "why": None, "cut": False, "other_status": None}]
    assert [(entry["title"], entry["replaced_by"]) for entry in data["replaced"]] == [("Old", "New")]
    assert data["left_out"] == {"archived": 0, "external": 0, "conflict": 0, "unreadable": 0, "undated": 0,
                                "over_cap": 0}
    assert "page" in CAPABILITIES


def test_it_writes_no_file(vault: Path, capsys):
    _note(vault, "Kept")
    (vault / "projects" / "atlas" / "broken.md").write_text("---\ntitle: [\n---\n")

    def tree():
        return {str(p): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None) for p in vault.rglob("*")}

    before = tree()
    _page(vault, capsys)
    _page(vault, capsys, "--json")
    assert tree() == before


@pytest.mark.parametrize("days, current, replaced", [
    pytest.param(("2026-01-01", "2026-02-01", "2026-02-01"), ["2026-02-01"] * 2, ["2026-01-01"],
                 id="two of one day over an older one"),
    pytest.param(("2026-02-01",) * 3, ["2026-02-01"] * 3, [], id="three of one day"),
    pytest.param((None,) * 3, [None] * 3, [], id="three without a date"),
    pytest.param(("2026-02-01", "2026-02-01", "2026-03-01"), ["2026-03-01"], ["2026-02-01"] * 2,
                 id="two of one day and a newer one"),
])
def test_revisions_of_one_day_do_not_replace_each_other(vault: Path, capsys, days, current, replaced):
    for number, day in enumerate(days):
        # Of the two that a newer one follows, the first names nothing: the newer one still means both.
        silent = day == "2026-01-01" or (number == 0 and "2026-03-01" in days)
        _note(vault, f"queue-{number}", title="Queue", created=day,
              supersedes=None if silent else ["[[Queue]]"])
    data = json.loads(_page(vault, capsys, "--json")[1])["data"]
    assert [one["date"] for one in data["current"]] == current
    assert [(one["date"], one["replaced_by"]) for one in data["replaced"]] == [(day, "Queue") for day in replaced]


def test_an_old_decision_written_down_later_reads_replaced_alone(vault: Path, capsys):
    _note(vault, "queue-old", title="Queue", status="superseded", created="2026-03-01", superseded_by="[[Queue]]")
    _note(vault, "queue-new", title="Queue", created="2026-02-01")
    _, out, _ = _page(vault, capsys)
    current, replaced = out.split("## Replaced")
    assert "### Queue\n2026-02-01\n" in current and "### Queue\n2026-03-01, replaced\n" in replaced


def test_the_days_count_only_where_both_carry_the_name_the_same_way(vault: Path, capsys):
    _note(vault, "Queue", created="2026-03-01")
    _note(vault, "Queue per worker", created="2026-02-01", aliases=["Queue"], supersedes=["[[Queue]]"])
    _, out, _ = _page(vault, capsys)
    assert "### Queue\n2026-03-01, replaced by: Queue per worker\n" in out


@pytest.mark.parametrize("days, replaced", [
    pytest.param(("2026-01-01", "2026-02-01", "2026-03-01"), ["Queue", "Queue", "Per worker"], id="one after another"),
    pytest.param(("2026-01-01", "2026-02-01", "2026-02-01"), ["Queue", "Per worker", "Per worker"],
                 id="two of one day"),
])
def test_a_decision_of_another_title_replaces_the_newest_of_a_name(vault: Path, capsys, days, replaced):
    for number, day in enumerate(days):
        _note(vault, f"queue-{number}", title="Queue", created=day, supersedes=["[[Queue]]"] if number else None)
    _note(vault, "Per worker", created="2026-04-01", supersedes=["[[Queue]]"])
    data = json.loads(_page(vault, capsys, "--json")[1])["data"]
    assert [one["title"] for one in data["current"]] == ["Per worker"]
    assert sorted(one["replaced_by"] for one in data["replaced"]) == sorted(replaced)


def test_an_address_in_a_title_and_a_status_leads_where_the_note_says(vault: Path, capsys):
    _note(vault, "old", title="See https://example.com/a_b first", created="2026-01-01",
          status="https://example.com/c_d")
    _note(vault, "new", title="Now https://example.com/e_f", supersedes=["[[old]]"])
    _, out, _ = _page(vault, capsys)
    assert "### See <https://example.com/a_b> first\n" in out
    assert "status: <https://example.com/c_d>, replaced by: Now <https://example.com/e_f>\n" in out


def test_an_address_that_the_cut_falls_in_is_left_out_whole(vault: Path, capsys):
    words = "word " * 100
    _note(vault, "Long", f"## Decision\n\n{words}https://example.com/{'a' * 200}\n",
          description="https://example.com/" + "b" * 700)
    _, out, _ = _page(vault, capsys)
    assert "example.com" not in out and "Cut here." in out
    assert f"> **Decision:** {words.rstrip()}\n" in out and "**Summary:**" not in out


def test_an_address_that_the_cut_of_a_status_falls_in_is_left_out_whole(vault: Path, capsys):
    _note(vault, "Long", status="see https://example.com/" + "c" * 40)
    _, out, _ = _page(vault, capsys)
    assert "status: see …\n" in out and "example.com" not in out


def test_a_long_status_is_cut(vault: Path, capsys):
    _note(vault, "Long", status="x" * 60)
    _, out, _ = _page(vault, capsys)
    assert f"2026-11-01, status: {'x' * 40}\u2026\n" in out


def test_a_web_address_leads_where_the_note_says(vault: Path, capsys):
    _note(vault, "Linked", "## Decision\n\nSee https://example.com/a_b?x=1&y=2~c*d, (https://example.com/e_(f)).\n"
          "**https://example.com/g_h** and _http://example.com/i_.\n")
    _, out, _ = _page(vault, capsys)
    assert ("> **Decision:** See <https://example.com/a_b?x=1&y=2~c*d>, (<https://example.com/e_(f)>).\n"
            "> \\*\\*<https://example.com/g_h>\\*\\* and \\_<http://example.com/i>\\_.\n") in out


@pytest.mark.parametrize("address, written", [
    pytest.param("https://example.com/a?x=1&copy;=2", "https://example.com/a?x=1&amp;copy;=2", id="a named character"),
    pytest.param("https://example.com/b?x=&#35;3", "https://example.com/b?x=&amp;#35;3", id="a numbered character"),
    pytest.param("https://example.com/c?x=&#00000035;3", "https://example.com/c?x=&amp;#00000035;3",
                 id="a number of eight digits"),
    pytest.param("https://example.com/d?x=&#x00000023;3", "https://example.com/d?x=&amp;#x00000023;3",
                 id="a hexadecimal number of eight digits"),
])
def test_an_address_holding_a_reference_stays_as_written(vault: Path, capsys, address, written):
    _note(vault, "Links", f"## Decision\n\nSee {address} now.\n")
    assert f"> **Decision:** See <{written}> now.\n" in _page(vault, capsys)[1]


def test_a_text_without_the_section_opens_with_a_label(vault: Path, capsys):
    _note(vault, "Alert", "[!NOTE]\nRead me.\n")
    _, out, _ = _page(vault, capsys)
    assert "> **Text:** \\[!NOTE\\]\n> Read me.\n" in out
