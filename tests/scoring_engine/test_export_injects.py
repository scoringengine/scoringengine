"""Tests for the durable inject-board export (``scoring_engine.export_injects``).

Builds a small scenario -- one template with two rubric items (25 + 15 = 40 max),
two blue teams, team A's inject graded (20 + 10 = 30) with one comment and one
file, team B's inject submitted with nothing -- then checks the board dict and
the JSON / CSV / Markdown serializations.
"""

import csv
import io
import json
from datetime import datetime, timezone

import pytest

from scoring_engine.db import db
from scoring_engine.export_injects import board_to_csv, board_to_json, board_to_markdown, build_board
from scoring_engine.models.inject import Inject, InjectComment, InjectFile, InjectRubricScore, RubricItem, Template
from tests.scoring_engine.factories import make_team, make_user

TEMPLATE_TITLE = "Threat Hunting Report"


def _naive(dt):
    """Strip tzinfo to model the naive datetimes SQLite hands back."""
    return dt.replace(tzinfo=None)


def _build_scenario():
    """Create the fixture data and return ``(template, team_a, team_b)``."""
    base = datetime(2026, 3, 15, 12, 0, 0, tzinfo=timezone.utc)

    template = Template(
        title=TEMPLATE_TITLE,
        scenario="Investigate the breach and produce a threat hunting report.",
        deliverable="Threat hunting report with IoCs and evidence",
        start_time=_naive(base),
        end_time=_naive(base.replace(hour=20)),
        category="Technical",
        enabled=True,
    )
    db.session.add(template)
    db.session.flush()

    ri1 = RubricItem(title="Network Map", points=25, template=template, description="Machine inventory", order=0)
    ri2 = RubricItem(title="Evidence Quality", points=15, template=template, description="Screenshots and artifacts", order=1)
    db.session.add_all([ri1, ri2])
    db.session.flush()

    team_a = make_team(name="Blue Team A", color="Blue")
    team_b = make_team(name="Blue Team B", color="Blue")
    grader = make_user(team=make_team(name="White Team", color="White"), username="grader")
    user_a = make_user(team=team_a, username="blueuser_a")

    # Team A: Graded, two rubric scores (20 + 10), one comment, one file (model only).
    inject_a = Inject(team=team_a, template=template)
    inject_a.status = "Graded"
    inject_a.submitted = _naive(base)
    inject_a.graded = _naive(base.replace(hour=21))
    db.session.add(inject_a)
    db.session.flush()
    db.session.add_all(
        [
            InjectRubricScore(score=20, inject=inject_a, rubric_item=ri1, grader=grader),
            InjectRubricScore(score=10, inject=inject_a, rubric_item=ri2, grader=grader),
        ]
    )
    db.session.add(InjectComment("Solid report, well documented.", user_a, inject_a))
    db.session.add(InjectFile("report.pdf", user_a, inject_a, original_filename="final_report.pdf"))

    # Team B: Submitted, no scores / comments / files.
    inject_b = Inject(team=team_b, template=template)
    inject_b.status = "Submitted"
    inject_b.submitted = _naive(base)
    db.session.add(inject_b)

    db.session.commit()
    return template, team_a, team_b


@pytest.fixture()
def board(db_session):
    """Build the scenario and return ``(board_dict, team_a, team_b)``."""
    _template, team_a, team_b = _build_scenario()
    return build_board(), team_a, team_b


def test_build_board_shape(board):
    data, _team_a, _team_b = board
    assert set(data.keys()) == {"exported_at", "template_count", "inject_count", "templates"}
    assert data["template_count"] == 1
    assert data["inject_count"] == 2

    template = data["templates"][0]
    assert template["title"] == TEMPLATE_TITLE
    assert template["max_score"] == 40
    assert [i["points"] for i in template["rubric_items"]] == [25, 15]

    graded = [i for i in template["injects"] if i["status"] == "Graded"]
    assert len(graded) == 1
    graded = graded[0]
    assert graded["score"] == 30
    assert graded["max_score"] == 40
    assert any(rs["points"] == 25 and rs["score"] == 20 for rs in graded["rubric_scores"])
    assert any(rs["points"] == 15 and rs["score"] == 10 for rs in graded["rubric_scores"])
    assert len(graded["comments"]) == 1
    assert len(graded["files"]) == 1

    submitted = [i for i in template["injects"] if i["status"] == "Submitted"]
    assert len(submitted) == 1
    assert submitted[0]["score"] == 0
    assert submitted[0]["rubric_scores"] == []
    assert submitted[0]["comments"] == []
    assert submitted[0]["files"] == []


def test_board_to_json(board):
    data, team_a, team_b = board
    text = board_to_json(data)
    assert json.loads(text) == data
    assert TEMPLATE_TITLE in text
    assert team_a.name in text
    assert team_b.name in text


def test_board_to_csv(board):
    data, _team_a, _team_b = board
    text = board_to_csv(data)
    header = "template_id,template_title,team,inject_id,status,score,max_score,submitted,graded,file_count,comment_count"
    assert text.splitlines()[0] == header

    rows = list(csv.reader(io.StringIO(text)))
    data_rows = rows[1:]
    assert len(data_rows) == 2

    # status=idx 4, score=idx 5, file_count=idx 9, comment_count=idx 10
    graded_row = [r for r in data_rows if r[4] == "Graded"][0]
    assert graded_row[5] == "30"
    assert graded_row[6] == "40"
    assert graded_row[9] == "1"
    assert graded_row[10] == "1"

    submitted_row = [r for r in data_rows if r[4] == "Submitted"][0]
    assert submitted_row[5] == "0"
    assert submitted_row[9] == "0"
    assert submitted_row[10] == "0"


def test_board_to_markdown(board):
    data, team_a, _team_b = board
    text = board_to_markdown(data)
    assert TEMPLATE_TITLE in text
    assert "Graded" in text
    assert "30" in text
    assert team_a.name in text


def test_comment_author_without_team(db_session):
    """A comment whose author has no team must not crash the export; its ``team``
    serializes as None. User.team_id is nullable, so this is reachable."""
    from scoring_engine.models.user import User

    base = datetime(2026, 3, 15, 12, 0, 0, tzinfo=timezone.utc)
    template = Template(
        title="Orphan Author",
        scenario="s",
        deliverable="d",
        start_time=_naive(base),
        end_time=_naive(base.replace(hour=20)),
        category="Technical",
        enabled=True,
    )
    db.session.add(template)
    db.session.flush()

    team = make_team(name="Blue", color="Blue")
    teamless = User(username="teamless", password="x", team=None)
    db.session.add(teamless)
    inject = Inject(team=team, template=template)
    inject.status = "Submitted"
    db.session.add(inject)
    db.session.flush()
    db.session.add(InjectComment("authored by a teamless user", teamless, inject))
    db.session.commit()

    board = build_board()
    comment = board["templates"][0]["injects"][0]["comments"][0]
    assert comment["author"] == "teamless"
    assert comment["team"] is None
