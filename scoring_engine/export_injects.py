"""Serialize the entire inject board (templates + rubric + per-team injects) to
JSON / CSV / Markdown.

Used to keep the inject grades after a competition's scoring server is shut down.

``build_board`` must be called inside a Flask app context (it queries the DB).
The ``board_to_*`` functions are pure: they take the board dict and return a
string. No third-party dependencies -- stdlib only (json, csv, io, datetime).
"""

import csv
import io
import json
from datetime import datetime, timezone

from sqlalchemy.orm import selectinload

from scoring_engine.datetime_utils import ensure_utc_aware
from scoring_engine.db import db
from scoring_engine.models.inject import Inject, InjectComment, InjectRubricScore, Template
from scoring_engine.models.user import User

# Supported serialized formats (the endpoint and CLI both normalize to these).
FORMATS = ("json", "md", "csv")


def normalize_format(fmt):
    """Map a requested format to one of ``FORMATS`` (``markdown`` is an alias for
    ``md``); return None for anything unsupported. Case-insensitive."""
    fmt = (fmt or "").lower()
    if fmt == "markdown":
        return "md"
    if fmt in FORMATS:
        return fmt
    return None


# Flat CSV header, one row per inject across all templates.
CSV_HEADER = [
    "template_id",
    "template_title",
    "team",
    "inject_id",
    "status",
    "score",
    "max_score",
    "submitted",
    "graded",
    "file_count",
    "comment_count",
]


def _iso(dt):
    """Render a datetime as ISO-8601 UTC, or None when the value is None.

    Naive datetimes (SQLite hands these back) are assumed UTC and converted to
    aware UTC before ``isoformat()`` -- same guard the API view uses.
    """
    if dt is None:
        return None
    return ensure_utc_aware(dt).isoformat()


def build_board():
    """Build the full inject board as a plain dict.

    Must be called inside a Flask app context. Returns the exact shape documented
    in the module docstring: top-level export metadata plus one entry per
    template (with its rubric and its per-team injects). Orphaned injects
    (no team or no template) are skipped, mirroring the ungraded endpoint.
    """
    # selectinload (not joinedload) for the collections: joining injects x
    # rubric_scores x comments x files in one query is a cartesian product that
    # explodes the row count and memory on a real end-of-event board. selectinload
    # issues one lean follow-up query per relationship instead. joinedload is kept
    # only for the to-one sides (team, rubric_item, comment author + their team).
    templates = (
        db.session.query(Template)
        .options(
            selectinload(Template.rubric_items),
            selectinload(Template.injects).joinedload(Inject.team),
            selectinload(Template.injects).selectinload(Inject.rubric_scores).joinedload(InjectRubricScore.rubric_item),
            selectinload(Template.injects)
            .selectinload(Inject.comments)
            .joinedload(InjectComment.user)
            .joinedload(User.team),
            selectinload(Template.injects).selectinload(Inject.files),
        )
        .all()
    )
    # Sort templates by (start_time, id); normalize tz so naive/aware sort together.
    templates = sorted(templates, key=lambda t: (ensure_utc_aware(t.start_time), t.id))

    template_out = []
    inject_count = 0
    for template in templates:
        rubric_items = [
            {
                "id": item.id,
                "title": item.title,
                "description": item.description,
                "points": item.points,
                "order": item.order,
            }
            for item in sorted(template.rubric_items, key=lambda i: (i.order, i.id))
        ]

        # Skip orphaned injects (no team or no template) -- they can't be
        # attributed and would crash dereferencing the missing relation.
        injects = [inj for inj in template.injects if inj.team is not None and inj.template is not None]
        injects = sorted(injects, key=lambda inj: (inj.team.name, inj.id))

        inject_out = []
        for inj in injects:
            rubric_scores = [
                {
                    "rubric_item_id": rs.rubric_item_id,
                    "rubric_item_title": rs.rubric_item.title,
                    "points": rs.rubric_item.points,
                    "score": rs.score,
                }
                for rs in inj.rubric_scores
            ]
            comments = [
                {
                    "author": c.user.username,
                    "team": c.user.team.name if c.user.team else None,
                    "at": _iso(c.created),
                    "text": c.content,
                }
                for c in sorted(inj.comments, key=lambda c: (ensure_utc_aware(c.created), c.id))
            ]
            files = [
                {
                    "name": f.filename,
                    "original_filename": f.original_filename,
                    "uploaded": _iso(f.uploaded),
                }
                for f in inj.files
            ]
            inject_out.append(
                {
                    "id": inj.id,
                    "team": inj.team.name,
                    "status": inj.status,
                    "enabled": inj.enabled,
                    "submitted": _iso(inj.submitted),
                    "graded": _iso(inj.graded),
                    "score": inj.score,
                    "max_score": inj.template.max_score,
                    "rubric_scores": rubric_scores,
                    "comments": comments,
                    "files": files,
                }
            )

        inject_count += len(inject_out)
        template_out.append(
            {
                "id": template.id,
                "title": template.title,
                "scenario": template.scenario,
                "deliverable": template.deliverable,
                "category": template.category,
                "start_time": _iso(template.start_time),
                "end_time": _iso(template.end_time),
                "enabled": template.enabled,
                "max_score": template.max_score,
                "rubric_items": rubric_items,
                "injects": inject_out,
            }
        )

    return {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "template_count": len(template_out),
        "inject_count": inject_count,
        "templates": template_out,
    }


def board_to_json(board):
    """Serialize the board dict to a JSON string (2-space indent, key order kept)."""
    return json.dumps(board, indent=2, sort_keys=False)


def board_to_csv(board):
    """Serialize the board to flat CSV, one row per inject across all templates.

    Header columns are exactly ``CSV_HEADER``. Returns the CSV text (no trailing
    blank line). Orphans are already excluded by ``build_board``.
    """
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(CSV_HEADER)
    for template in board["templates"]:
        for inject in template["injects"]:
            writer.writerow(
                [
                    template["id"],
                    template["title"],
                    inject["team"],
                    inject["id"],
                    inject["status"],
                    inject["score"],
                    inject["max_score"],
                    inject["submitted"],
                    inject["graded"],
                    len(inject["files"]),
                    len(inject["comments"]),
                ]
            )
    return buf.getvalue().rstrip("\r\n")


def board_to_markdown(board):
    """Render a human-readable Markdown board report."""
    lines = []
    lines.append("# Inject Board Export")
    lines.append("")
    lines.append(f"Exported: {board['exported_at']}")
    lines.append(f"Templates: {board['template_count']}  |  Injects: {board['inject_count']}")
    lines.append("")

    for n, template in enumerate(board["templates"], start=1):
        lines.append(f"## {n}. {template['title']}")
        lines.append("")
        lines.append(f"- Category: {template['category'] if template['category'] is not None else '—'}")
        lines.append(f"- Window: {template['start_time']} → {template['end_time']}")
        lines.append(f"- Max score: {template['max_score']}")
        lines.append(f"- Enabled: {'Yes' if template['enabled'] else 'No'}")
        lines.append("")

        # Rubric table
        lines.append("| Item | Points |")
        lines.append("| --- | --- |")
        for item in template["rubric_items"]:
            title = _md_cell(item["title"])
            lines.append(f"| {title} | {item['points']} |")
        lines.append("")

        # Per-team status table
        lines.append("| Team | Status | Score | Max | Submitted | Graded | Files | Comments |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for inject in template["injects"]:
            lines.append(
                "| "
                + " | ".join(
                    [
                        _md_cell(inject["team"]),
                        _md_cell(inject["status"]),
                        str(inject["score"]),
                        str(inject["max_score"]),
                        _md_cell(inject["submitted"] or "—"),
                        _md_cell(inject["graded"] or "—"),
                        str(len(inject["files"])),
                        str(len(inject["comments"])),
                    ]
                )
                + " |"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _md_cell(value):
    """Escape a value for use inside a Markdown table cell (pipes break tables)."""
    if value is None:
        return "—"
    return str(value).replace("|", "\\|").replace("\n", " ")
