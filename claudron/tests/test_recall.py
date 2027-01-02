"""Tests for `claudron recall` — the session-start context brief (E2 PR1)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from textwrap import dedent

import pytest

from claudron.cli import main
from claudron.schema import count_tokens
from claudron.session import BRIEF_TOKEN_BUDGET, derive_project, recall
from claudron.vault import detect


def _travel_vault(root, *, maturity="verified", status="current", body=None):
    path = root / "_shared/knowledge/packing.md"
    path.write_text(f"---\ntitle: Travel packing\ntype: knowledge\nmaturity: {maturity}\nstatus: {status}\n---\n"
                    + (body or "Travel posters shipped in cold weather need tube=Red seals=2.") + "\n")
    return detect(root)


def test_question_uses_one_reviewed_answer_and_keeps_its_source(empty_vault):
    from claudron.knowledge import lookup
    from claudron.session import RECALL_ABSTENTION_FLOOR, render_brief_with_sources

    vault = _travel_vault(empty_vault)
    query = "What do travel posters need in cold weather?"
    hit, = lookup(query, vault)
    assert hit.score < RECALL_ABSTENTION_FLOOR
    data = recall(vault, query=query)
    text, sources = render_brief_with_sources(data)
    assert sources == [("_shared/knowledge/packing.md", "reviewed")]
    assert "tube=Red seals=2" in text
    assert data["notes"][0]["score"] == hit.score
    assert not recall(vault, project=query)["notes"]
    assert not recall(vault, query=query, limit=0)["notes"]


@pytest.mark.parametrize("query", [
    "What do travel posters need in cold storage?",
    "How many travel posters shipped in cold weather?",
    "Do travel posters in cold weather need insurance?",
    "Who shipped travel posters in cold weather?",
    "Where do travel posters need seals?",
    "Do travel posters need 9 seals in cold weather?",
    "Do travel posters need no seals in cold weather?",
])
def test_question_with_an_unsupported_detail_abstains(empty_vault, query):
    assert not recall(_travel_vault(empty_vault), query=query)["notes"]


@pytest.mark.parametrize("maturity,status", [("draft", "current"), ("verified", "stale")])
def test_question_cannot_rescue_draft_or_stale_guidance(empty_vault, maturity, status):
    vault = _travel_vault(empty_vault, maturity=maturity, status=status)
    assert not recall(vault, query="What do travel posters need in cold weather?")["notes"]


def test_strong_unverified_hit_does_not_decide_between_reviewed_answers(empty_vault):
    from claudron.knowledge import RECALL_ABSTENTION_FLOOR

    (empty_vault / "_shared/knowledge/draft.md").write_text(
        "---\ntitle: Draft inventory\nmaturity: draft\ntags: [travel, posters, need, cold, weather]\n---\n"
        "Unconfirmed inventory.\n")
    vault = _travel_vault(empty_vault)
    data = recall(vault, query="What do travel posters need in cold weather?")
    draft, = data["unverified"]
    assert draft["score"] >= RECALL_ABSTENTION_FLOOR
    assert [n["title"] for n in data["notes"]] == ["Travel packing"]


def test_question_does_not_mix_corrections_or_choose_between_competing_answers(empty_vault):
    from claudron.knowledge import build_index

    query = "What do travel posters need in cold weather?"
    before = "Travel posters shipped in cold weather need tube=Red seals=2."
    body = before + "\n\n## Addendum — 2026-12-01\n\n---\nTravel posters need a flat box."
    vault = _travel_vault(empty_vault, body=body)
    assert not recall(vault, query=query)["notes"]
    vault = _travel_vault(empty_vault)
    source = empty_vault / "_shared/knowledge/packing.md"
    source.with_name("other.md").write_text(source.read_text().replace("Red", "Blue"))
    build_index(vault)
    assert not recall(vault, query=query, limit=1)["notes"]


def test_question_does_not_reverse_the_role_of_matching_words(empty_vault):
    path = empty_vault / "_shared/knowledge/power.md"
    path.write_text("---\ntitle: Backup power\nmaturity: verified\n---\n"
                    "Backup batteries power porch lights during outages.\n")
    vault = detect(empty_vault)
    assert not recall(vault, query="Do porch lights power backup batteries during outages?")["notes"]
    assert not recall(vault, query="What do porch lights power during outages?")["notes"]
    assert recall(vault, query="Do backup batteries power porch lights during outages?")["notes"]


def test_question_cannot_take_the_action_from_the_title_alone(empty_vault):
    path = empty_vault / "_shared/knowledge/power.md"
    path.write_text("---\ntitle: Battery replace policy\nmaturity: verified\n---\n"
                    "Backup batteries power porch lights during outages.\n")
    assert not recall(detect(empty_vault), query="How do I replace backup batteries during outages?")["notes"]


def test_question_cannot_assemble_an_answer_from_unrelated_sentences(empty_vault):
    from claudron.knowledge import build_index

    path = empty_vault / "_shared/knowledge/trays.md"
    original = ("---\ntitle: Canvas transport\nmaturity: verified\n---\n"
                "A lined tray protects wet canvas during transport.\n")
    path.write_text(original)
    vault = detect(empty_vault)
    query = "What protects wet canvas during transport?"
    assert recall(vault, query=query)["notes"]
    path.write_text(original + "\n## Addendum — 2026-12-01\n\n"
                    "Wet canvas gets stored after transport. A lined tray protects labels during loading.\n")
    build_index(vault)
    assert not recall(vault, query=query)["notes"]


def test_competing_plural_in_a_second_answer_vetoes_the_fallback(empty_vault):
    from claudron.knowledge import build_index

    base = empty_vault / "_shared/knowledge"
    (base / "red.md").write_text("---\ntitle: Travel poster sleeves\nmaturity: verified\n---\n"
                                 "A red sleeve protects travel posters.\n")
    query = "What sleeve protects travel posters?"
    vault = detect(empty_vault)
    assert recall(vault, query=query)["notes"]
    (base / "blue.md").write_text("---\ntitle: Packing material guidance\nmaturity: verified\n---\n"
                                  "Blue sleeves protect travel posters.\n")
    build_index(vault)
    assert not recall(vault, query=query)["notes"]
    # A third result pushes the competing answer outside the rendering
    # window at limit=1. That must not turn ambiguity into an answer.
    (base / "inventory.md").write_text("---\ntitle: Travel poster sleeve inventory\nmaturity: verified\n---\n"
                                       "A sleeve display is near the loading bay.\n")
    build_index(vault)
    assert not recall(vault, query=query, limit=1)["notes"]
    assert not recall(vault, query=query, limit=2)["notes"]


@pytest.mark.parametrize("title,body,query", [
    ("Winter heather logistics", "During winter, keep greenhouse walkways clear of heather pots.",
     "Could greenhouse walkways be heated during winter?"),
    ("Restoration and stains", "During restoration, clean stains from floors while maple tables are wrapped.",
     "Could maple tables be stained during restoration?"),
    ("Storms and delays", "Festival delays during storms require late seating.",
     "Could late seating be delayed during storms?"),
    ("Storms and delays", "Delays in deliveries require late seating during storms.",
     "Could late seating be delayed during storms?"),
    ("Canvas transport", "The sleeve protects price labels while wet canvas sits on the loading dock during transport.",
     "What protects wet canvas during transport?"),
    ("Restoration and stains", "During restoration, maple tables ship next week while volunteers clean stains off floors.",
     "Could maple tables be stained during restoration?"),
    ("Canvas transport", "The sleeve protects price labels, and wet canvas needs a crate during transport.",
     "What protects wet canvas during transport?"),
    ("Canvas transport", "The sleeve protects labels when wet canvas arrives during transport.",
     "What protects wet canvas during transport?"),
])
def test_question_rejects_unrelated_prefix_or_misplaced_action(empty_vault, title, body, query):
    path = empty_vault / "_shared/knowledge/event.md"
    path.write_text(f"---\ntitle: {title}\nmaturity: verified\n---\n{body}\n")
    assert not recall(detect(empty_vault), query=query)["notes"]


@pytest.mark.parametrize("body", [
    "Late seating delays during storms require a refund.",
    "Delays in late seating during storms require a refund.",
])
def test_question_supports_a_past_tense_only_with_a_shared_stem(empty_vault, body):
    path = empty_vault / "_shared/knowledge/event.md"
    path.write_text(f"---\ntitle: Storms and delays\nmaturity: verified\n---\n{body}\n")
    vault = detect(empty_vault)
    query = "Could late seating be delayed during storms?"
    assert [n["title"] for n in recall(vault, query=query)["notes"]] == ["Storms and delays"]
    assert not recall(vault, query=query.replace("delayed", "denied"))["notes"]


def test_question_supports_a_linked_action_noun(empty_vault):
    path = empty_vault / "_shared/knowledge/heater.md"
    path.write_text("---\ntitle: Enclosure repairs\nmaturity: verified\n---\n"
                    "The enclosure of garden heaters during repairs requires ventilation.\n")
    query = "Are garden heaters enclosed during repairs?"
    assert recall(detect(empty_vault), query=query)["notes"]
    followup = "Are garden heaters enclosed during repairs? Why ventilation?"
    assert recall(detect(empty_vault), query=followup)["notes"]


def test_question_ignores_tags_alone_but_preserves_exact_names(empty_vault):
    from claudron.knowledge import lookup
    from claudron.session import RECALL_ABSTENTION_FLOOR

    path = empty_vault / "_shared/knowledge/backdrop.md"
    path.write_text("---\ntitle: Backdrop colors\nmaturity: verified\ntags: [backdrop, change, angle]\n"
                    "aliases: ['Where is the color chart?']\n---\nThe paint samples are in the studio.\n")
    vault = detect(empty_vault)
    question = "How do I change the backdrop angle?"
    assert lookup(question, vault)[0].score >= RECALL_ABSTENTION_FLOOR
    assert not recall(vault, query=question)["notes"]
    assert recall(vault, query="Where is the color chart?")["notes"]
    assert recall(vault, query="backdrop change angle")["notes"]


@pytest.mark.parametrize("title,summary,supported,unrelated", [
    ("Stage access cards", "Nora issues stage access cards at reception.",
     "Who issues stage access cards?", "Who prints stage access cards?"),
    ("Coastal tours and first aid", "Tours start at noon.",
     "When do coastal tours start?", "When did tours first start?"),
    ("Winter boots", "Clean the boots with a soft cloth.",
     "How do I clean winter boots?", "How do I order winter boots?"),
    ("Solar panels", "The solar panels charge the backup batteries.",
     "How do I charge the backup batteries?", "How do I charge solar panels?"),
    ("Ticket printer", "Hold the ticket printer's blue button for ten seconds to reset it.",
     "How do I reset the ticket printer?", "How do I reset the blue button on the ticket printer?"),
    ("Draft post workflow", "Create and publish a draft post in the editor.",
     "How do I create and publish a draft post?", "How do I publish and create a draft post?"),
    ("Studio controller", "The studio controller starts the fan.",
     "How can I start the fan using the studio controller?", "How can I start the studio controller using the fan?"),
    ("Tent rental", "Tent rental costs ten credits.",
     "How much does tent rental cost?", "How much does tent rental insurance cost?"),
    ("Lobby doors", "The lobby doors open every morning.",
     "How often do lobby doors open?", "How often do lobby doors need repairs?"),
    ("Seasonal trails", "Trail closures protect the nesting grounds.",
     "Why are there seasonal trail closures?", "Why do trail closures affect the harbor?"),
    ("Morning trains", "Morning trains stop at the market.",
     "Can morning trains stop at the market?", "Can morning freight delivery trains stop at the market?"),
    ("Ferry delays", "Ferry delays can result from strong winds.",
     "Could the ferry be late because of strong winds?", "Could the ferry be late because of road construction?"),
    ("Spare lanterns", "Stored in the hall closet.",
     "Where are spare lanterns stored?", "Where are spare lanterns sold?"),
    ("Spare lanterns", "Spare lanterns are in the hall closet.",
     "Where do I find spare lanterns?", "Where do I buy spare lanterns?"),
    ("Spare lanterns", "Spare lanterns are in the hall closet.",
     "Where are spare lanterns located?", "Where are spare lanterns repaired?"),
    ("Ticket printer", "Hold the ticket printer's button to reset the printer.",
     "How do I reset the ticket printer?", "How do I reset the printer button?"),
    ("Studio lighting", "The crew checked the lamps before lowering the curtain.",
     "Did the crew check the lamps?", "Did the curtain crew check the lamps?"),
    ("Delivery records", "Staff log the delivery before weighing the parcel.",
     "Is the delivery logged before weighing the parcel?", "Is the parcel logged after each delivery?"),
    ("Gallery hours", "We closed the museum after inspecting the roof.",
     "Why was the museum closed?", "Why was the roof closed during the museum inspection?"),
    ("Gallery hours", "We closed the museum after inspecting the east roof.",
     "Why was the museum closed?", "Why was the east roof closed during the museum inspection?"),
    ("Receipts", "After printing the receipt, the cashier signed the journal.",
     "Was the journal signed by the cashier?", "Was the receipt signed by the cashier?"),
    ("Gate duty", "The guide locked the lobby before inspecting the gate.",
     "Was the lobby locked by the guide?", "Was the gate locked by the guide?"),
    ("Payment log", "Staff logged the payment before printing the receipt.",
     "Was the receipt printed after the payment was logged?", "Was the receipt logged before printing the payment?"),
    ("Filing", "The report was filed after copying the memo.",
     "Was the report filed after copying the memo?", "Was the memo filed after copying the report?"),
    ("Loading", "Staff check each shipment before securing the load.",
     "Is each shipment checked before securing the load?", "Is the load checked before each shipment?"),
    ("Replace backup batteries", "Backup batteries cost ten credits.",
     "How much do backup batteries cost?", "How do I replace backup batteries?"),
])
def test_strong_question_needs_the_requested_detail(empty_vault, title, summary, supported, unrelated):
    from claudron.knowledge import RECALL_ABSTENTION_FLOOR, lookup
    from claudron.session import render_brief_with_sources

    # Broad metadata makes both questions strong lookup hits.
    path = "_shared/knowledge/topic.md"
    (empty_vault / path).write_text(
        f"---\ntitle: {title}\nmaturity: verified\ntags: {json.dumps([supported, unrelated])}\n---\n{summary}\n")
    vault = detect(empty_vault)
    assert all(lookup(q, vault)[0].score >= RECALL_ABSTENTION_FLOOR for q in (supported, unrelated))
    text, sources = render_brief_with_sources(recall(vault, query=supported))
    assert summary in text and sources == [(path, "reviewed")]
    assert not recall(vault, query=unrelated)["notes"]


@pytest.mark.parametrize("query,summary", [
    ("How do I reset the ticket printer?", "Use the ticket printer to reset the terminal."),
    ("How do I reset the ticket printer?", "Check the ticket printer and hold the router button to reset it."),
    ("How do I create and publish a draft post?", "Create an account and publish a draft post."),
    ("How do I reset the ticket printer if the blue light blinks?", "If the ticket printer blinks, reset the blue light."),
])
def test_question_does_not_borrow_an_instruction_from_a_different_object(empty_vault, query, summary):
    path = empty_vault / "_shared/knowledge/topic.md"
    path.write_text(f"---\ntitle: Devices\nmaturity: verified\ntags: {json.dumps([query])}\n---\n{summary}\n")
    assert not recall(detect(empty_vault), query=query)["notes"]


@pytest.mark.parametrize("instruction,summary", [
    ("Re-open the side gate", "Re-open the side gate from the outside latch."),
    ("Go through the side door after midnight", "Go through the side door after midnight."),
    ("Reset the ticket printer if the blue light blinks", "If the blue light blinks, reset the ticket printer."),
])
def test_literal_and_conditional_instructions_at_the_floor(empty_vault, instruction, summary):
    path = empty_vault / "_shared/knowledge/instruction.md"
    path.write_text(f"---\ntitle: {instruction}\nmaturity: verified\n---\n{summary}\n")
    notes = recall(detect(empty_vault), query=f"How do I {instruction.lower()}?")["notes"]
    assert [(n["summary"], n["score"]) for n in notes] == [(summary, 50)]


@pytest.mark.parametrize("query,summary", [
    ("Was the clock wound after every trip?", "Drivers log each trip before winding the clock."),
    ("Were the horses fed after staff checked the stalls?", "Staff checked the stalls before feeding the horses."),
    ("Was the letter copied by the clerk?", "The clerk signs the ledger after copying the letter."),
    ("Is the gate locked by the guide?", "The guide counts visitors before locking the gate."),
    ("Did the crew dry the curtain?", "The crew must dry the curtain before lowering the curtain."),
    ("Were the horses fed by staff?", "Staff checked the stalls before feeding the horses."),
    ("Was the clock wound by drivers?", "Drivers log each trip before winding the clock."),
    ("Was the shuttle driven by the guide?", "The guide checked the mirrors before driving the shuttle."),
    ("Was the receipt signed by the cashier?", "After printing the receipt, the cashier signed it."),
    ("Were the receipts signed by the cashier?", "After printing the receipts, the cashier signed them."),
    ("Was the parcel sent on Monday by the clerk?", "On Monday the clerk checked the address before sending the parcel."),
    ("Was the bridge raised at noon?", "At noon the operator sounded the horn before raising the bridge."),
    ("Was the parcel sent on Monday morning?", "On Monday morning the clerk checked the address before sending the parcel."),
    ("Were the horses fed in the north barn?", "In the north barn the keeper checked the gate before feeding the horses."),
    ("Was the gate locked by the guide?", "The guide locked the lobby before locking the gate."),
    ("Was the receipt signed by the cashier?", "After signing the receipt, the cashier signed the journal."),
    ("Was the letter copied by the clerk?", "The clerk copied the form before copying the letter."),
    ("Was the clock wound during the morning shift?",
     "During the morning shift, the driver logged each trip before winding the clock."),
    ("Was the record sent by the clerk?", "The clerk sent the form before sending the record."),
    ("Was the receipt checked after the ticket?", "Staff checked the ticket before inspecting the receipt."),
    ("Was the label checked before the parcel?", "Staff checked the parcel before checking the label."),
    ("Was the ticket checked before the pass?", "After printing the ticket, staff checked it before they checked the pass."),
    ("Was the receipt checked before the ticket?",
     "Staff checked the ticket before printing the receipt. Both had been checked earlier, in reverse order."),
    ("Were the samples tested after the control?",
     "After gathering the samples, staff tested the control first, then tested each sample."),
    ("Was the winner photographed after the finalists?",
     "After introducing the winner, we photographed the finalists and then her."),
    ("Were the samples tested after the control?",
     "After gathering the samples, the control was tested ahead of each sample."),
    ("Were the samples tested before the control?",
     "Staff tested each sample then tested the control before storing the samples."),
    ("Were the samples tested after the control?",
     "After collecting the samples, each sample was tested once the control was tested."),
    ("Was the winner photographed after the finalists?",
     "After introducing the winner, we photographed her as soon as we photographed the finalists."),
])
def test_question_can_refer_to_the_later_action(empty_vault, query, summary):
    path = empty_vault / "_shared/knowledge/actions.md"
    path.write_text(f"---\ntitle: Actions\nmaturity: verified\ntags: {json.dumps([query])}\n---\n{summary}\n")
    notes = recall(detect(empty_vault), query=query)["notes"]
    assert [note["summary"] for note in notes] == [summary]


@pytest.mark.parametrize("limit", [1, 5])
def test_question_keeps_the_sender_when_the_recipient_also_matches(empty_vault, limit):
    from claudron.session import render_brief_with_sources

    for name, title, body in [
        ("a", "Record sent by the clerk", "The clerk checked the address before sending the record."),
        ("b", "Record sent to the clerk", "The manager sent the record to the clerk."),
    ]:
        (empty_vault / f"_shared/knowledge/{name}.md").write_text(
            f"---\ntitle: {title}\nmaturity: verified\n---\n{body}\n")
    result = recall(detect(empty_vault), query="Was the record sent by the clerk?", limit=limit)
    _, sources = render_brief_with_sources(result)
    assert sources[0] == ("_shared/knowledge/a.md", "reviewed")


def test_question_cannot_borrow_another_project(empty_vault):
    query = "What do travel posters need in cold weather?"
    _travel_vault(empty_vault)
    source = empty_vault / "_shared/knowledge/packing.md"
    other = empty_vault / "projects/studio"
    other.mkdir(parents=True)
    source.rename(other / "packing.md")
    vault = detect(empty_vault)
    assert not recall(vault, query=query, project="venue")["notes"]
    assert not recall(vault, query=query, project="venue", restrict_tiers=True)["notes"]
    assert recall(vault, project="studio")["notes"]


def _held(root: Path, name: str, title: str, body: str, *, maturity: str = "verified", extra: str = "") -> str:
    path = f"_shared/knowledge/{name}.md"
    (root / path).write_text(f"---\ntitle: {json.dumps(title)}\nmaturity: {maturity}\n{extra}---\n{body}\n")
    return path


class TestHeldBack:
    """A question can leave out a reviewed note. Asked with recall, it is shown apart from the answers."""

    QUERY = "how do I reset the card reader"
    TITLE = "How to reset the card reader"
    BODY = "Hold the power key for ten seconds until the light turns green."
    HEADER = "Perhaps, not confirmed as an answer to your question:"

    @staticmethod
    def _plain(root: Path, query: str, capsys) -> tuple[str, str]:
        assert main(["--vault", str(root), "recall", "--project", "none", "--query", query]) == 0
        return capsys.readouterr()

    def test_alone_it_is_shown_with_its_summary(self, empty_vault, capsys):
        path = _held(empty_vault, "reader", self.TITLE, self.BODY)
        data = recall(detect(empty_vault), query=self.QUERY)
        assert data["notes"] == data["unverified"] == []
        assert data["held_back"] == [{"title": self.TITLE, "path": path, "summary": self.BODY}]
        out, err = self._plain(empty_vault, self.QUERY, capsys)
        assert out == f"{self.HEADER}\n- **{self.TITLE}** \u2014 {self.BODY} `{path}`\n"
        assert err == ""

    @pytest.mark.parametrize("query,title", [
        ("how do I reset the card reader", "Counter devices"),
        ("which payment methods does the webshop accept", "The webshop"),
        ("which day is the shop closed", "Closing the shop in the evening"),
    ])
    def test_the_title_need_not_fit(self, empty_vault, capsys, query, title):
        from claudron.knowledge import RECALL_ABSTENTION_FLOOR, lookup

        _held(empty_vault, "topic", title, "Ask at the counter.", extra=f"tags: {json.dumps([query])}\n")
        vault = detect(empty_vault)
        assert lookup(query, vault)[0].score >= RECALL_ABSTENTION_FLOOR
        data = recall(vault, query=query)
        assert data["notes"] == [] and [note["title"] for note in data["held_back"]] == [title]
        assert f"- **{title}** \u2014 Ask at the counter." in self._plain(empty_vault, query, capsys)[0]

    def test_four_are_held_back_and_the_best_three_shown(self, empty_vault, capsys):
        from claudron.knowledge import lookup

        for name in ("counter", "workshop", "office", "cellar"):
            _held(empty_vault, name, f"Reset the card reader in the {name}", self.BODY)
        vault = detect(empty_vault)
        ranked = [hit.doc.title for hit in lookup(self.QUERY, vault)]
        data = recall(vault, query=self.QUERY)
        assert len(ranked) == 4 and data["notes"] == []
        assert [note["title"] for note in data["held_back"]] == ranked[:3]
        out, _ = self._plain(empty_vault, self.QUERY, capsys)
        assert re.findall(r"^- \*\*(.+?)\*\*", out, re.M) == ranked[:3]

    def test_a_short_query_holds_nothing_back(self, empty_vault, capsys):
        _held(empty_vault, "reader", self.TITLE, self.BODY)
        data = recall(detect(empty_vault), query="card reader")
        assert [note["title"] for note in data["notes"]] == [self.TITLE] and data["held_back"] == []
        assert self.HEADER not in self._plain(empty_vault, "card reader", capsys)[0]

    @pytest.mark.parametrize("maturity,extra", [
        ("draft", ""), ("verified", "status: stale\n"), ("verified", "status: superseded\n"),
        ("verified", "status: archived\n"), ("verified", "expires: 2026-01-01\n"),
        ("verified", "type: person\nasserted_by: user\n"), ("verified", "type: Person\nasserted_by: user\n"),
    ])
    def test_only_a_reviewed_current_note_is_shown(self, empty_vault, capsys, maturity, extra):
        _held(empty_vault, "reader", self.TITLE, self.BODY, maturity=maturity, extra=extra)
        assert recall(detect(empty_vault), query=self.QUERY)["held_back"] == []
        assert self.HEADER not in self._plain(empty_vault, self.QUERY, capsys)[0]

    def test_the_field_is_always_there(self, empty_vault, capsys):
        vault = detect(empty_vault)
        path = _held(empty_vault, "reader", self.TITLE, self.BODY)
        assert recall(vault)["held_back"] == recall(vault, project=self.QUERY)["held_back"] == []
        ask = ["--vault", str(empty_vault), "recall", "--project", "none", "--json"]
        for words, held in ([], []), (["--query", self.QUERY], [{"title": self.TITLE, "path": path, "summary": self.BODY}]):
            assert main([*ask, *words]) == 0
            assert json.loads(capsys.readouterr().out)["data"]["held_back"] == held

    def test_the_block_follows_an_unchanged_brief(self, empty_vault, capsys):
        from claudron.session import render_brief

        answer = "Reset the card reader at the till"
        path = _held(empty_vault, "reader", self.TITLE, self.BODY)
        _held(empty_vault, "till", answer, "Reset the card reader with the power key.")
        data = recall(detect(empty_vault), query=self.QUERY, project="none")
        assert [note["title"] for note in data["notes"]] == [answer]
        brief = render_brief(data)
        assert self.TITLE not in brief and brief == render_brief({**data, "held_back": []})
        out, _ = self._plain(empty_vault, self.QUERY, capsys)
        assert out == f"{brief}\n\n{self.HEADER}\n- **{self.TITLE}** \u2014 {self.BODY} `{path}`\n"

    def test_it_is_folded_and_cut_like_an_answer(self, empty_vault, capsys):
        from claudron.session import SUMMARY_CUT_MARK, _one_line, _summary

        title = "Reset the\ncard\t reader\n## Not a heading"
        body = "Hold the power key " + "and count to ten " * 20
        path = _held(empty_vault, "reader", title, body)
        held = recall(detect(empty_vault), query=self.QUERY)["held_back"]
        assert held == [{"title": title, "path": path, "summary": _summary(body)}]
        assert held[0]["summary"].endswith(SUMMARY_CUT_MARK)
        out, _ = self._plain(empty_vault, self.QUERY, capsys)
        assert out.splitlines() == [self.HEADER, f"- **{_one_line(title)}** \u2014 {_summary(body)} `{path}`"]

    def test_it_takes_only_what_the_brief_leaves_of_its_budget(self):
        from claudron.session import held_back_block

        note = {"title": "Card reader", "path": "_shared/knowledge/reader.md", "summary": self.BODY}
        whole = held_back_block({"held_back": [note, note, note]}, "")
        assert whole.count("\n") == 3
        brief = "x" * (3 * BRIEF_TOKEN_BUDGET)
        while count_tokens(f"{brief}\n\n{whole}") > BRIEF_TOKEN_BUDGET:
            brief = brief[:-1]
        assert held_back_block({"held_back": [note, note, note]}, brief) == whole
        assert held_back_block({"held_back": [note, note, note]}, brief + "xxx") == (
            whole.rsplit("\n", 1)[0] + "\n1 more note may answer your question but doesn't fit here: --json shows it.")
        assert held_back_block({"held_back": []}, "x" * 4 * BRIEF_TOKEN_BUDGET) == ""

    def test_with_no_room_at_all_one_line_says_how_many(self, empty_vault, capsys):
        for name in ("counter", "workshop"):
            _held(empty_vault, name, f"Reset the card reader in the {name}", self.BODY)
        (empty_vault / "_shared/CONVENTIONS.md").write_text(
            "---\ntitle: House rules\ntype: knowledge\nstatus: current\nmaturity: verified\n---\n\n"
            + "Close the till before you leave the shop.\n" * (BRIEF_TOKEN_BUDGET // 8))
        out, err = self._plain(empty_vault, self.QUERY, capsys)
        assert out.endswith("\n\n2 more notes may answer your question but don't fit here: --json shows them.\n")
        assert "card reader" not in out and self.HEADER not in out and err == ""

    def test_a_note_that_does_not_fit_makes_way_for_the_next(self):
        from claudron.session import held_back_block

        note = {"title": "Card reader", "path": "_shared/knowledge/reader.md", "summary": self.BODY}
        deep = {**note, "path": "_shared/knowledge/" + "drawer/" * BRIEF_TOKEN_BUDGET + "reader.md"}
        assert held_back_block({"held_back": [deep, note]}, "") == (
            held_back_block({"held_back": [note]}, "")
            + "\n1 more note may answer your question but doesn't fit here: --json shows it.")

    def test_a_long_title_is_cut(self, empty_vault, capsys):
        from claudron.session import SUMMARY_CUT_MARK

        long = "How to reset the card reader " + "and the till " * 200
        _held(empty_vault, "reader", long, self.BODY)
        path = _held(empty_vault, "short", self.TITLE, self.BODY)
        lines = self._plain(empty_vault, self.QUERY, capsys)[0].splitlines()
        assert len(lines) == 3 and f"- **{self.TITLE}** \u2014 {self.BODY} `{path}`" in lines
        cut = next(line for line in lines if SUMMARY_CUT_MARK in line).split("**")[1]
        assert 70 < len(cut) <= 80 and cut[-1] == SUMMARY_CUT_MARK and long.startswith(f"{cut[:-1]} ")

    def test_it_is_printed_as_plain_text(self, empty_vault, capsys):
        path = _held(empty_vault, "reader", f"\x1b[1m {self.TITLE}\x07", "Hold the \x07power key.")
        out, _ = self._plain(empty_vault, self.QUERY, capsys)
        assert out == f"{self.HEADER}\n- **\\x1b[1m {self.TITLE}\\x07** \u2014 Hold the \\x07power key. `{path}`\n"

    def test_the_brief_at_a_sessions_start_never_has_it(self, empty_vault, monkeypatch):
        from claudron import hooks

        path = _held(empty_vault, "reader", self.TITLE, self.BODY)
        asked = recall(detect(empty_vault), query=self.QUERY)["held_back"]
        assert [note["path"] for note in asked] == [path]
        monkeypatch.setattr(hooks, "derive_project", lambda **_: "none")
        real, seen = hooks.recall, []

        def with_held_back(*args, **kwargs):
            data = real(*args, **kwargs)
            seen.append(data["held_back"])
            return {**data, "held_back": asked}

        before = hooks.session_start_brief(detect(empty_vault), "one")
        monkeypatch.setattr(hooks, "recall", with_held_back)
        for project in ("", "none"):
            monkeypatch.setenv(hooks.RECALL_PROJECT_ENV, project)
            assert hooks.session_start_brief(detect(empty_vault), "two") == before
        assert seen == [[], []] and self.TITLE not in before and self.HEADER not in before

    def test_the_capability_is_named(self, empty_vault, capsys):
        for command in ("status", "contract"):
            args = ["--vault", str(empty_vault)] if command == "status" else []
            assert main([*args, command, "--json"]) == 0
            assert "recall-held-back" in json.loads(capsys.readouterr().out)["data"]["capabilities"]


def _widget_notes(vault: Path, count: int = 40) -> None:
    """A note-heavy shared tier — enough to saturate BRIEF_TOKEN_BUDGET."""
    base = vault / "_shared" / "knowledge"
    for i in range(count):
        (base / f"widget-{i}.md").write_text(
            dedent(f"""\
                ---
                title: Widget Pattern {i}
                type: knowledge
                status: current
                owner: t
                tags: [widget]
                maturity: verified
                created: 2026-06-01
                updated: 2026-06-01
                ---

                # Widget Pattern {i}

                A long body about widget pattern number {i} with plenty of
                words to make summaries meaningful and the brief heavy.
            """)
        )


def _conventions(vault: Path) -> None:
    """A reviewed CONVENTIONS.md: the brief carries it only at a reviewed maturity."""
    (vault / "_shared" / "CONVENTIONS.md").write_text(
        "---\nmaturity: verified\n---\n\n"
        "# Vault conventions\n\n- Timezone: America/New_York.\n"
        "- Supersede, never delete.\n"
    )


@pytest.mark.parametrize("lifecycle", ["status: current\nexpires: 2026-11-29", "status: superseded"])
def test_warm_index_rechecks_live_note_eligibility(vault_dir, lifecycle):
    from datetime import date

    from claudron.vault import detect

    path = vault_dir / "_shared" / "knowledge" / "warm-note.md"
    title = "Warm index retirement"
    note = (
        f"---\ntitle: {title}\ntype: knowledge\nstatus: current\nmaturity: verified\n"
        "created: 2026-11-01\n---\nCurrent guidance.\n"
    )
    path.write_text(note)
    vault = detect(vault_dir)

    def selected():
        return recall(vault, query=title, as_of=date(2026, 11, 30))["notes"]

    assert [entry["title"] for entry in selected()] == [title]
    assert [entry["title"] for entry in selected()] == [title]  # warm the freshness cache
    path.write_text(note.replace("status: current", lifecycle))
    assert selected() == []


def _reviewed(vault: Path) -> Path:
    """Mark every note with frontmatter reviewed. The brief carries only reviewed notes as
    context, and the tests that call this are about tiers, order, budget and shape, not trust."""
    for md in vault.rglob("*.md"):
        text = md.read_text()
        head = text.split("\n---", 1)[0]
        if text.startswith("---\n") and "\nmaturity:" not in head:
            md.write_text(text.replace("---\n", "---\nmaturity: verified\n", 1))
    return vault


class TestBrief:
    def test_conventions_always_injected(self, vault_dir: Path, capsys):
        """The always-loaded layer (F4/F6): present even for junk queries."""
        _conventions(vault_dir)
        rc = main(["--vault", str(vault_dir), "recall",
                   "--query", "zzz-no-such-topic"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Supersede, never delete." in out

    def test_project_tier_first(self, vault_with_projects: Path, capsys):
        """Project notes are context by membership; they precede shared
        matches in the brief."""
        _conventions(_reviewed(vault_with_projects))
        rc = main(["--vault", str(vault_with_projects), "recall",
                   "--project", "storydump", "--query", "auth"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Neon Connection Pooling Gotchas" in out
        assert out.index("Neon Connection Pooling Gotchas") < out.index(
            "Auth Patterns Across Services"
        )

    def test_project_tier_recency_order(self, vault_dir: Path, capsys):
        proj = vault_dir / "projects" / "myrepo"
        proj.mkdir(parents=True)
        for name, updated in (("older", "2026-06-01"), ("newer", "2026-07-01")):
            (proj / f"{name}.md").write_text(
                dedent(f"""\
                    ---
                    title: {name.title()} Note
                    type: knowledge
                    status: current
                    owner: t
                    created: 2026-05-01
                    updated: {updated}
                    ---

                    # {name.title()} Note

                    Body of the {name} note.
                """)
            )
        rc = main(["--vault", str(_reviewed(vault_dir)), "recall", "--project", "myrepo"])
        assert rc == 0
        out = capsys.readouterr().out
        assert out.index("Newer Note") < out.index("Older Note")

    def test_abstention_no_weak_shared_matches(self, vault_dir: Path, capsys):
        """Blind top-k injection harms; below-threshold shared matches
        inject nothing (02_session-loop.md deliverable 1)."""
        _conventions(vault_dir)
        rc = main(["--vault", str(vault_dir), "recall",
                   "--query", "zzz-nothing-matches-this"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Auth Patterns" not in out
        assert "Deploy Checklist" not in out

    def test_budget_capped(self, vault_dir: Path, capsys):
        """Hard token budget on a note-heavy vault (acceptance criterion)."""
        _widget_notes(vault_dir)
        rc = main(["--vault", str(vault_dir), "recall", "--query", "widget",
                   "--limit", "40"])
        assert rc == 0
        out = capsys.readouterr().out
        assert count_tokens(out) <= BRIEF_TOKEN_BUDGET

    def test_a_saturated_brief_holds_the_bytes_its_tokens_allow(self, vault_dir: Path, capsys):
        """The cap is in tokens, and a token is about 2.5 bytes of brief text: a saturated brief
        holds no more bytes than its budget allows (#172). A whitespace word count let it fill
        several times that, each vault path in backticks counted as one token."""
        from claudron.schema import BYTES_PER_TOKEN

        _widget_notes(vault_dir)
        rc = main(["--vault", str(vault_dir), "recall", "--query", "widget",
                   "--limit", "40"])
        assert rc == 0
        brief = capsys.readouterr().out.removesuffix("\n")
        assert "Widget Pattern" in brief
        assert len(brief.encode("utf-8")) <= BRIEF_TOKEN_BUDGET * BYTES_PER_TOKEN

    def test_brief_carries_the_discovery_hint(self, vault_dir: Path, capsys):
        """§10.5.2: for any host running the engine's hooks, the recall brief
        IS the in-context discovery channel — the honest residual of parking
        MCP. One line names both doors."""
        from claudron.session import BRIEF_DISCOVERY_HINT

        rc = main(["--vault", str(_reviewed(vault_dir)), "recall", "--query", "auth"])
        assert rc == 0
        assert BRIEF_DISCOVERY_HINT in capsys.readouterr().out

    def test_hint_names_real_cli_surface(self, capsys):
        """The hint hardcodes CLI verbs and flags inside an engine module, and
        nothing else pins them — a rename of `lookup` or `--stdin` would go
        stale silently, which is the exact drift class this contract work
        exists to close. Gate it against the real parser."""
        import re

        from claudron.session import BRIEF_DISCOVERY_HINT

        invocations = re.findall(r"`claudron ([a-z-]+)([^`]*)`", BRIEF_DISCOVERY_HINT)
        assert invocations, "the hint no longer names any claudron invocation"
        for verb, rest in invocations:
            with pytest.raises(SystemExit) as exc_info:
                main([verb, "--help"])
            assert exc_info.value.code == 0, f"`claudron {verb}` is not a subcommand"
            help_text = capsys.readouterr().out
            for flag in re.findall(r"--[a-z-]+", rest):
                assert flag in help_text, f"`claudron {verb}` has no {flag}"

    def test_empty_brief_carries_no_hint(self, empty_vault: Path, capsys):
        """An empty brief injects nothing at all — a lone hint line would be
        context spend with no recall behind it."""
        rc = main(["--vault", str(empty_vault), "recall"])
        assert rc == 0
        assert capsys.readouterr().out == ""

    def test_hint_survives_a_full_budget(self, vault_dir: Path, capsys):
        """The hint's cost is reserved before notes are laid out, so a mature
        vault that saturates the budget still teaches the door (it costs at
        most one note). Regression guard for append-and-drop."""
        from claudron.session import BRIEF_DISCOVERY_HINT

        _widget_notes(vault_dir)
        rc = main(["--vault", str(vault_dir), "recall", "--query", "widget",
                   "--limit", "40"])
        assert rc == 0
        out = capsys.readouterr().out
        assert BRIEF_DISCOVERY_HINT in out
        assert count_tokens(out) <= BRIEF_TOKEN_BUDGET  # counted, not exempt

    def test_default_recall_is_index_only(self, vault_dir: Path, capsys):
        """The implicit default (bare project name, every SessionStart) must
        not trigger the O(vault) full-text fallback; an explicit --query
        buys it. Observable via a heading-only match — invisible to the
        index, found by full-text — for a term with zero Tier-A hits."""
        proj = vault_dir / "projects" / "flaxo"
        proj.mkdir(parents=True)
        (vault_dir / "_shared" / "knowledge" / "quirks.md").write_text(
            dedent("""\
                ---
                title: Platform Quirks
                type: knowledge
                status: current
                owner: t
                created: 2026-06-01
                updated: 2026-06-01
                ---

                # Platform Quirks

                ## flaxo ingestion quirks

                The ingest path retries on 429s.
            """)
        )
        # Implicit default: index has no 'flaxo' match and the full-text
        # fallback stays off — heading-only match must NOT surface.
        main(["--vault", str(vault_dir), "recall", "--project", "flaxo"])
        assert "Platform Quirks" not in capsys.readouterr().out
        # Explicit query: fallback allowed, heading match (70 ≥ floor) found.
        main(["--vault", str(vault_dir), "recall",
              "--project", "flaxo", "--query", "flaxo"])
        assert "Platform Quirks" in capsys.readouterr().out

    def test_json_note_shape_is_stable(self, vault_with_projects: Path, capsys):
        """Every note carries the same key set; score is None for
        membership (project) entries — the null is the signal."""
        main(["--vault", str(_reviewed(vault_with_projects)), "recall",
              "--project", "storydump", "--query", "auth", "--json"])
        env = json.loads(capsys.readouterr().out)
        notes = env["data"]["notes"]
        keys = {"title", "path", "tier", "type", "status", "maturity",
                "trust", "trusted", "source_url", "updated", "summary", "score"}
        assert all(set(n) == keys for n in notes)
        assert env["data"]["unverified"] == [] and env["data"]["unverified_more"] == 0
        by_tier = {n["tier"]: n for n in notes}
        assert by_tier["project:storydump"]["score"] is None
        assert isinstance(by_tier["shared"]["score"], int)

    def test_json_conventions_untransformed(self, vault_dir: Path, capsys):
        """recall() returns authentic data — the H1 strip is render-only."""
        _conventions(vault_dir)
        main(["--vault", str(vault_dir), "recall", "--json"])
        env = json.loads(capsys.readouterr().out)
        assert env["data"]["conventions"].startswith("# Vault conventions")

    def test_empty_recall_is_silent_payload(self, empty_vault: Path, capsys):
        """No conventions, no matches → empty stdout (fail-open posture:
        inject nothing rather than something), diagnostic on stderr."""
        rc = main(["--vault", str(empty_vault), "recall"])
        assert rc == 0
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "no context" in captured.err


class TestJsonAndChannels:
    def test_json_envelope(self, vault_with_projects: Path, capsys):
        _conventions(_reviewed(vault_with_projects))
        rc = main(["--vault", str(vault_with_projects), "recall",
                   "--project", "storydump", "--query", "auth", "--json"])
        assert rc == 0
        env = json.loads(capsys.readouterr().out)
        assert env["command"] == "recall" and env["ok"] is True
        data = env["data"]
        assert data["project"] == "storydump"
        assert "Timezone" in data["conventions"]
        titles = [n["title"] for n in data["notes"]]
        assert "Neon Connection Pooling Gotchas" in titles
        sample = data["notes"][0]
        assert {"title", "path", "tier", "type", "status", "summary"} <= set(sample)

    def test_stdout_is_pure_payload(self, vault_dir: Path, capsys):
        """recall stdout is injected into sessions verbatim — diagnostics
        must never land there (CLI contract)."""
        _conventions(vault_dir)
        rc = main(["--vault", str(vault_dir), "recall", "--query", "auth"])
        assert rc == 0
        captured = capsys.readouterr()
        assert "vault:" not in captured.out  # no status-style chrome
        assert "Auth Patterns" in captured.out


class TestProjectDerivation:
    def test_derives_from_git_root_name(self, tmp_path: Path, monkeypatch):
        repo = tmp_path / "storydump"
        (repo / ".git").mkdir(parents=True)
        nested = repo / "src" / "deep"
        nested.mkdir(parents=True)
        monkeypatch.chdir(nested)
        assert derive_project() == "storydump"

    def test_falls_back_to_cwd_name(self, tmp_path: Path, monkeypatch):
        plain = tmp_path / "just-a-dir"
        plain.mkdir()
        monkeypatch.chdir(plain)
        assert derive_project() == "just-a-dir"

    def test_cli_uses_derived_project(
        self, vault_with_projects: Path, tmp_path: Path, monkeypatch, capsys
    ):
        repo = tmp_path / "storydump"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        rc = main(["--vault", str(vault_with_projects), "recall"])
        assert rc == 0
        assert "Neon Connection Pooling Gotchas" in capsys.readouterr().out


class TestBriefBudgetEdges:
    """`render_brief`'s hint reservation, unit-tested at the boundary.

    Reserving room for the hint before laying out notes is right — a saturated
    brief is where the agent most needs to know it can ask for more. But the
    reservation must never cost a whole *section*: if holding room for the hint
    is what makes the last note not fit, the notes win. Recalled context is the
    payload; the hint is only the pointer.

    Driven through `render_brief` directly rather than through a sized vault —
    the interesting inputs are a few tokens wide, and deriving them from note
    bodies and CONVENTIONS.md makes the test about the fixture, not the rule.
    """

    @staticmethod
    def _data(conventions_tokens: int, notes: int = 3):
        from claudron.schema import BYTES_PER_TOKEN

        return {
            "project": None,
            "query": "q",
            # A conventions body that count_tokens reads as exactly that many tokens.
            "conventions": "# C\n\n" + "w" * int(conventions_tokens * BYTES_PER_TOKEN),
            "notes": [
                {"title": f"N{i}", "type": "knowledge", "maturity": None,
                 "summary": "s", "path": f"p{i}.md"}
                for i in range(notes)
            ],
        }

    def test_notes_win_when_the_reservation_would_empty_the_section(self):
        """The dead zone this guards: conventions large enough that exactly one
        note fits *without* the hint and none fit *with* it. Reserving must not
        turn that into no recalled context at all."""
        from claudron.session import BRIEF_DISCOVERY_HINT, render_brief

        # The largest conventions block beside which one note still renders: a token more and it
        # would not fit even without the hint, so at this size it fits only without it.
        conv = max(c for c in range(BRIEF_TOKEN_BUDGET) if "N0" in render_brief(self._data(c, notes=1)))
        out = render_brief(self._data(conv, notes=1))

        assert "Recalled context" in out, "the section must not vanish"
        assert "N0" in out, "the note that fits must render"
        assert BRIEF_DISCOVERY_HINT not in out, "the hint yields, not the notes"
        assert count_tokens(out) <= BRIEF_TOKEN_BUDGET

    @pytest.mark.parametrize("pad", range(5))
    def test_the_cap_holds_on_the_brief_as_joined(self, pad: int):
        """count_tokens counts bytes, so the line breaks between note lines cost too: the cap is
        checked on the brief as it is injected, never on its pieces summed (#172). Each pad gives
        the note lines another length, so one of them leaves no rounding slack for the breaks."""
        from claudron.session import render_brief

        data = self._data(0, notes=0)
        data["notes"] = [
            {"title": f"N{i:03d}", "type": "knowledge", "maturity": None,
             "summary": "s" * (10 + pad), "path": f"p{i:03d}.md"}
            for i in range(200)
        ]
        out = render_brief(data)
        assert "N000" in out and "N199" not in out  # saturated
        assert count_tokens(out) <= BRIEF_TOKEN_BUDGET

    def test_the_cap_holds_with_the_unverified_block(self):
        """The Unverified block fills what the budget has left, the line that counts the notes it
        leaves out included: whatever size comes before it, the cap holds (#172)."""
        from claudron.session import render_brief

        for conv in range(600, 890):  # past 890 the conventions block alone is over (the stated exception)
            data = self._data(conv, notes=0)
            data["unverified"] = [
                {"title": f"U{i}", "type": "knowledge", "maturity": "draft", "path": f"u{i}.md", "source_url": ""}
                for i in range(3)
            ]
            data["unverified_more"] = 40
            assert count_tokens(render_brief(data)) <= BRIEF_TOKEN_BUDGET, conv

    def test_hint_present_when_there_is_room(self):
        from claudron.session import BRIEF_DISCOVERY_HINT, render_brief

        out = render_brief(self._data(20))
        assert "Recalled context" in out
        assert BRIEF_DISCOVERY_HINT in out
        assert count_tokens(out) <= BRIEF_TOKEN_BUDGET

    def test_hint_never_renders_without_notes(self):
        """A lone hint is context spend with no recall behind it."""
        from claudron.session import BRIEF_DISCOVERY_HINT, render_brief

        data = self._data(20, notes=0)
        out = render_brief(data)
        assert BRIEF_DISCOVERY_HINT not in out

    @pytest.mark.parametrize("conv", [0, 20, 400, 800, 890])
    def test_budget_holds_across_the_reservation_branches(self, conv: int):
        """Whichever branch the reservation takes, the cap is never exceeded.

        Bounded to conventions within their own budget regime — see
        `test_oversized_conventions_is_the_stated_exception` for past it.
        """
        from claudron.session import render_brief

        out = render_brief(self._data(conv, notes=10))
        assert count_tokens(out) <= BRIEF_TOKEN_BUDGET, conv

    def test_oversized_conventions_is_the_stated_exception(self):
        """The one documented way the brief exceeds its cap, enforced.

        `CLI_CONTRACT.md` §Session-loop protocol states the budget honestly:
        the cap holds *given a `CONVENTIONS.md` within its own budget*. That
        block is the always-loaded layer — recall injects it unconditionally,
        so past W105's ceiling (160) it can carry the brief over on its own,
        and the engine will not silently drop the layer a vault declared
        always-loaded. Nothing hard-enforces the cap: W105 warns in *both*
        validation tiers, so `validate --strict` surfaces an over-budget
        `CONVENTIONS.md` and still exits 0 — a consumer needing a hard ceiling
        gates on the warning code itself.

        Two halves, both contract: the overflow is bounded to that one block,
        and everything below it still degrades correctly — zero notes, no hint,
        rather than compounding. Previously pinned as an unowned pre-existing
        gap (Claudron #81); C2 gave it an owner in the contract, so it now
        gates the sentence instead of recording a surprise.
        """
        from claudron.session import BRIEF_DISCOVERY_HINT, render_brief

        out = render_brief(self._data(BRIEF_TOKEN_BUDGET + 300, notes=10))
        assert count_tokens(out) > BRIEF_TOKEN_BUDGET  # the gap, stated
        assert "Recalled context" not in out  # but notes degrade to nothing
        assert BRIEF_DISCOVERY_HINT not in out


def test_project_freshness_filters_before_limits(empty_vault):
    from claudron.vault import detect

    project = empty_vault / "projects" / "widget"
    project.mkdir(parents=True)
    for title, note_type, status, maturity, updated, expires in [
        ("replacement", "decision", "ratified", "verified", "2026-01-01", None),
        ("authored", "knowledge", "current", "draft", "2026-01-02", None),
        ("expired", "knowledge", "current", "verified", "2026-02-01", "2026-02-01"),
        ("superseded", "knowledge", "superseded", "verified", "2026-03-01", None),
        ("superseded-external", "knowledge", "superseded", "draft", "2026-04-01", None),
        ("expired-external", "knowledge", "current", "draft", "2026-05-01", "2026-02-01"),
    ]:
        expiry = f"expires: {expires}\n" if expires else ""
        source = "source_type: url\n" if title.endswith("-external") else ""
        (project / f"{title}.md").write_text(
            f"---\ntitle: {title}\ntype: {note_type}\nstatus: {status}\nmaturity: {maturity}\n"
            f"updated: {updated}\n{expiry}{source}---\n\n{title} fact.\n",
            encoding="utf-8",
        )

    data = recall(detect(empty_vault), project="widget", limit=2)
    assert [note["title"] for note in data["notes"]] == ["replacement"]
    assert [note["title"] for note in data["unverified"]] == ["authored"]
    assert data["unverified_more"] == 0


def test_effective_day_shared_by_membership_and_lookup(empty_vault):
    from datetime import date

    from claudron.vault import detect

    project = empty_vault / "projects" / "atlas"
    project.mkdir(parents=True)
    shared = empty_vault / "_shared" / "knowledge"
    for base, name, title, heading in (
        (project, "membership", "Member note", None),
        (shared, "indexed", "Atlas lookup", None),
        (shared, "heading", "Heading result", "pineapple"),
    ):
        (base / f"{name}.md").write_text(
            f"---\ntitle: {title}\ntype: knowledge\nstatus: current\nmaturity: verified\n"
            "updated: 2026-01-01\nexpires: 2026-02-01\n---\n"
            + (f"\n## {heading}\n" if heading else "\n")
            + "A reviewed finding.\n",
            encoding="utf-8",
        )

    vault = detect(empty_vault)
    same_day = date(2026, 2, 1)
    next_day = date(2026, 2, 2)
    assert [item["title"] for item in recall(vault, project="atlas", as_of=same_day)["notes"]] == [
        "Member note", "Atlas lookup",
    ]
    assert recall(vault, project="atlas", as_of=next_day)["notes"] == []
    assert [item["title"] for item in recall(vault, query="pineapple", as_of=same_day)["notes"]] == [
        "Heading result",
    ]
    assert recall(vault, query="pineapple", as_of=next_day)["notes"] == []


@pytest.mark.parametrize("status,expires,visible", [
    ("archived", "2026-02-03", False),
    ("current", "2026-02-01", False),
    ("current", "2026-02-02", True),
])
def test_personal_note_lifecycle(empty_vault, monkeypatch, status, expires, visible):
    from datetime import date

    from claudron.session import render_brief

    monkeypatch.delenv("BOT_NAME", raising=False)
    path = empty_vault / "_personal" / "person" / "me.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        "---\ntitle: Me\ntype: person\nmaturity: verified\n"
        f"status: {status}\nexpires: {expires}\n---\n\nI prefer UTF-8.\n",
        encoding="utf-8",
    )
    data = recall(detect(empty_vault), as_of=date(2026, 2, 2))
    assert data["me"] == ("> I prefer UTF-8." if visible else None)
    brief = render_brief(data)
    assert ("## About me" in brief) is visible
    assert ("I prefer UTF-8." in brief) is visible


def test_personal_omission_preserves_live_bot_rule(empty_vault, monkeypatch):
    from claudron.vault import detect

    path = empty_vault / "_personal" / "person" / "me.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        "---\ntitle: Me\ntype: person\nmaturity: verified\n---\n\nI prefer UTF-8.\n",
        encoding="utf-8",
    )
    vault = detect(empty_vault)
    monkeypatch.delenv("BOT_NAME", raising=False)
    assert "I prefer UTF-8." in recall(vault)["me"]
    assert recall(vault, include_personal=False)["me"] is None
    monkeypatch.setenv("BOT_NAME", "test-bot")
    assert recall(vault)["me"] is None


def _note(path: Path, title: str, updated: str = "2026-09-01") -> None:
    """A reviewed knowledge note."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\ntitle: {title}\ntype: knowledge\nstatus: current\nowner: t\n"
                    f"created: 2026-09-01\nupdated: {updated}\nmaturity: verified\n---\n\n"
                    f"# {title}\n\nWhat {title.lower()} says.\n")


class TestPerTierLimit:
    """`recall --limit N` is N notes per tier (#172): the project's own notes come through the
    project tier, and past its limit the shared pass never picks them up again."""

    def test_the_shared_pass_never_re_selects_the_projects_own_notes(self, vault_dir: Path):
        for n in range(8):
            _note(vault_dir / "projects" / "webapp" / f"w{n}.md", f"Webapp note {n}", f"2026-09-0{n + 1}")
        _note(vault_dir / "_shared" / "knowledge" / "webapp-guide.md", "Webapp guide")
        notes = recall(detect(vault_dir), project="webapp", limit=5)["notes"]
        own = [n["title"] for n in notes if n["tier"] == "project:webapp"]
        assert own == [f"Webapp note {n}" for n in (7, 6, 5, 4, 3)]  # the newest five, once
        assert "Webapp guide" in [n["title"] for n in notes]  # the shared pass still runs

    def test_a_shared_match_ranked_below_the_projects_notes_still_comes(self, vault_dir: Path):
        """The overfetch makes room for the project's notes it now skips. The guide scores as each
        of them does (on its title alone), and at an equal score a project's note ranks first, so
        all nine come before it: a window of limit * 2 would hold none but theirs."""
        from claudron import lookup

        for n in range(9):
            _note(vault_dir / "projects" / "webapp" / f"w{n}.md", f"Webapp note {n}", f"2026-09-0{n + 1}")
        _note(vault_dir / "_shared" / "knowledge" / "guide.md", "Webapp guide")
        vault = detect(vault_dir)
        ranked = [r.doc.title for r in lookup("webapp", vault, limit=20, tier_b=False)]
        assert ranked.index("Webapp guide") == 9, ranked  # the premise: below all nine
        notes = recall(vault, project="webapp", limit=2)["notes"]
        assert [n["tier"] for n in notes].count("project:webapp") == 2
        assert "Webapp guide" in [n["title"] for n in notes]


class TestSummary:
    """A note's one-line summary (#172): at most 140 characters, cut after a whole word, marked."""

    def test_last_substantive_addendum_in_file_order(self):
        from claudron.session import _summary

        heading = "\n\n## Addendum — 2026-11-01\n\n"
        body = "Original." + heading + "First." + heading + "Second.\nMore detail."
        assert _summary(body) == "Second."
        assert _summary(body + heading + "\n## History\nRetired.") == "Second."
        assert _summary(body + "\n```md" + heading + "Example.\n```") == "Second."
        assert _summary(body + heading + "~~~\nExample.\n~~~\nNew fact.") == "New fact."
        assert _summary("Original.\n## Addendum — proposal\nExample.") == "Original."

    @pytest.mark.parametrize("divider", ["---", " * * * ", "____"])
    def test_addendum_skips_dividers_but_keeps_prose(self, divider):
        from claudron.session import _summary

        heading = "\n\n## Addendum — 2026-11-01\n\n"
        update = heading + divider + "\n\n## Revision\n\n"
        assert _summary("Original." + update + "- Use room B.") == "- Use room B."
        assert _summary("Original." + heading + "Earlier." + update) == "Earlier."
        assert _summary("Original." + update) == "Original."
        assert _summary("# Venue" + update) == ""

    def test_stale_note_keeps_its_status_and_path_without_competing_with_current_guidance(self, empty_vault):
        from claudron.session import render_brief

        for name, status, body in (("old", "stale", "Use room A."), ("new", "current", "Use room B.")):
            (empty_vault / "_shared/knowledge" / f"{name}.md").write_text(
                f"---\ntitle: Venue {name}\ntype: knowledge\nmaturity: verified\nstatus: {status}\n---\n{body}\n"
            )
        data = recall(detect(empty_vault), query="Venue")
        brief = render_brief(data)
        assert "Use room B." in brief and "Use room A." not in brief
        assert "stale" in brief and "_shared/knowledge/old.md" in brief
        assert {n["status"]: n["summary"] for n in data["notes"]} == {"stale": "Use room A.", "current": "Use room B."}

    def test_a_long_line_is_cut_after_a_whole_word_and_marked(self):
        from claudron.session import SUMMARY_CUT_MARK, _summary

        line = " ".join(f"word{i:02d}" for i in range(40))
        out = _summary(line)
        assert out.endswith(SUMMARY_CUT_MARK) and len(out) <= 140
        kept = out[: -len(SUMMARY_CUT_MARK)]
        assert line.startswith(kept) and line[len(kept)] == " ", "it ends at a word's end"
        assert len(kept) + len(" word00") + len(SUMMARY_CUT_MARK) > 140, "no word that fit was dropped"

    def test_a_line_that_fits_is_whole_and_unmarked(self):
        from claudron.session import _summary

        assert _summary("a" * 140) == "a" * 140
        assert _summary("# Heading\n\n  Short line.  \n") == "Short line."

    def test_one_word_longer_than_the_limit_is_cut_inside_it_and_marked(self):
        from claudron.session import SUMMARY_CUT_MARK, _summary

        assert _summary("z" * 200) == "z" * 139 + SUMMARY_CUT_MARK

    def test_the_brief_line_carries_the_mark(self, vault_dir: Path):
        from claudron.session import SUMMARY_CUT_MARK, render_brief

        path = vault_dir / "projects" / "webapp" / "long.md"
        _note(path, "Long note")
        path.write_text(path.read_text().replace("What long note says.", "Words on the topic. " * 20))
        brief = render_brief(recall(detect(vault_dir), project="webapp"))
        (line,) = [ln for ln in brief.splitlines() if "**Long note**" in ln]
        assert SUMMARY_CUT_MARK + " `projects/webapp/long.md`" in line


class TestAboutMeBudget:
    """The about-me budget counts the block as every consumer gets it (#172): the quoted lines
    joined, rounded once, as the brief's cap and W105 count their text. Counted a line at a time,
    each rounded up on its own and without its quote or line break, both shapes below summed to
    exactly the budget and were kept whole, so the block rendered at 128 and 134."""

    @pytest.mark.parametrize(("count", "width", "kept"), [(8, 37, 7), (12, 25, 10)])
    def test_the_quoted_block_is_counted_whole(self, count: int, width: int, kept: int):
        from claudron.session import ME_TOKEN_BUDGET, _quoted_me

        lines = [f"{n:02d}" + "x" * (width - 2) for n in range(count)]
        assert sum(count_tokens(line) for line in lines) == ME_TOKEN_BUDGET  # the per-line count kept them all
        block, _, notice = _quoted_me("\n".join(lines)).partition("\n\n")
        assert count_tokens(block) <= ME_TOKEN_BUDGET, f"the block counts {count_tokens(block)}"
        assert block == "\n".join(f"> {line}" for line in lines[:kept])  # the most whole lines that fit
        assert count_tokens(f"{block}\n> {lines[kept]}") > ME_TOKEN_BUDGET  # one more would not
        assert f"over its {ME_TOKEN_BUDGET}-token budget" in notice
