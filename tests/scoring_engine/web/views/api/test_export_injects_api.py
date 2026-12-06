"""Tests for the inject-board export endpoint (GET /api/admin/injects/export): white team only,
three formats, and a refusal for anything else."""

import json
from datetime import datetime

import pytest

from scoring_engine.db import db
from scoring_engine.export_injects import normalize_format
from scoring_engine.models.inject import Template
from scoring_engine.models.team import Team
from scoring_engine.models.user import User

URL = "/api/admin/injects/export"


class TestExportInjectsApi:
    @pytest.fixture(autouse=True)
    def setup(self, test_client, db_session):
        self.client = test_client
        white, red, blue = Team(name="White Team", color="White"), Team(name="Red Team", color="Red"), Team(name="Blue Team", color="Blue")
        db.session.add_all([white, red, blue])
        db.session.commit()
        db.session.add_all([
            User(username="whiteuser", password="testpass", team=white),
            User(username="reduser", password="testpass", team=red),
            User(username="blueuser", password="testpass", team=blue),
        ])
        db.session.add(Template(title="Firewall Report", scenario="s", deliverable="d", start_time=datetime(2026, 3, 15, 12), end_time=datetime(2026, 3, 15, 20), category="Technical", enabled=True))
        db.session.commit()

    def login(self, username):
        return self.client.post("/login", data={"username": username, "password": "testpass"}, follow_redirects=True)

    def test_requires_login(self):
        resp = self.client.get(URL)
        assert resp.status_code == 302 and "/login" in resp.location

    @pytest.mark.parametrize("user", ["blueuser", "reduser"])
    def test_only_white_team(self, user):
        self.login(user)
        assert self.client.get(URL).status_code == 403

    def test_json_is_the_default(self):
        self.login("whiteuser")
        resp = self.client.get(URL)
        assert resp.status_code == 200 and resp.mimetype == "application/json"
        assert resp.headers["Content-Disposition"].startswith('attachment; filename="injects_board_')
        assert resp.headers["Content-Disposition"].endswith('.json"')
        data = json.loads(resp.data)
        assert data["template_count"] == 1 and data["templates"][0]["title"] == "Firewall Report"

    @pytest.mark.parametrize("fmt,mime,ext", [("csv", "text/csv", "csv"), ("md", "text/markdown", "md"), ("markdown", "text/markdown", "md")])
    def test_other_formats(self, fmt, mime, ext):
        self.login("whiteuser")
        resp = self.client.get(URL + "?format=" + fmt)
        assert resp.status_code == 200 and resp.mimetype == mime
        assert resp.headers["Content-Disposition"].endswith('.%s"' % ext)
        # CSV is one row per team inject (none here), Markdown lists every template
        assert resp.data.startswith(b"template_id,") if fmt == "csv" else b"Firewall Report" in resp.data

    def test_unknown_format_refused(self):
        self.login("whiteuser")
        resp = self.client.get(URL + "?format=xlsx")
        assert resp.status_code == 400 and resp.get_json()["status"] == "Invalid format"


@pytest.mark.parametrize("raw,fmt", [("json", "json"), ("JSON", "json"), ("md", "md"), ("markdown", "md"), ("csv", "csv"), ("pdf", None), ("", None)])
def test_normalize_format(raw, fmt):
    assert normalize_format(raw) == fmt
