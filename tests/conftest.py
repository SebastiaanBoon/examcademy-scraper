import os
import sys

APP_DIR = os.path.join(os.path.dirname(__file__), "..", "Practice Exam")
sys.path.insert(0, APP_DIR)


import pytest


def make_question(qcode, **over):
    q = {
        "qcode": qcode, "question_number": int(qcode[1:]), "topic": "t", "qtype": "MC", "select_count": 1,
        "question_text": f"Question {qcode}", "question_markdown": f"Question {qcode}", "question_html": "",
        "options": [{"label": "A", "text": "yes"}, {"label": "B", "text": "no"}],
        "correct_answer": {"value": "A"}, "explanation": "because", "images_question": [], "images_answer": [],
        "statements": [], "dropdown_groups": {}, "available_values": [],
    }
    q.update(over)
    return q


@pytest.fixture
def exam(tmp_path, monkeypatch):
    """A small database plus the environment the app reads, for db tests and streamlit AppTest."""
    from db import ExamDB

    monkeypatch.setenv("EXAM_DB_PATH", str(tmp_path / "exam.db"))
    monkeypatch.setenv("EXAM_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("EXAM_SLUG", "test")
    monkeypatch.delenv("EXAM_LOCAL_DB_DIR", raising=False)
    db = ExamDB(str(tmp_path / "exam.db"))
    db.upsert_questions([make_question("Q1"), make_question("Q2"), make_question("Q3")])
    return db
