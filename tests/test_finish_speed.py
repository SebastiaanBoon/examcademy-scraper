import app
from db import ExamDB


def test_finishing_copies_the_database_a_fixed_number_of_times(exam, tmp_path, monkeypatch):
    monkeypatch.setenv("EXAM_LOCAL_DB_DIR", str(tmp_path / "local"))
    db = ExamDB(exam.persistent_path)
    sid = db.create_session("s", "x")
    rid = db.create_round(sid, 1, ["Q1", "Q2", "Q3"])
    copies = []
    monkeypatch.setattr(db, "sync_to_persistent", lambda: copies.append(1))
    app.submit_and_check_round(db, db.get_session(sid), {"id": rid}, db.get_round_questions(rid))
    assert len(copies) == 2
    assert len(db.get_round_answers(rid)) == 3
