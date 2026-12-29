from conftest import make_question


def test_missing_case_is_added_once_and_reaches_the_persistent_file(exam, tmp_path, monkeypatch):
    from db import ExamDB

    text = "You need to recommend a solution for the App1 maintenance task."
    exam.upsert_questions([make_question("Q162", question_text=text, case_missing=1)])
    monkeypatch.setenv("EXAM_LOCAL_DB_DIR", str(tmp_path / "local"))
    q = ExamDB(str(tmp_path / "exam.db")).get_question("Q162")
    assert "every hour" in q["case_study"] and not q["case_missing"]
    monkeypatch.delenv("EXAM_LOCAL_DB_DIR")
    import sqlite3

    row = sqlite3.connect(str(tmp_path / "exam.db")).execute(
        "SELECT case_missing FROM questions WHERE qcode = 'Q162'"
    ).fetchone()
    assert row[0] == 0


def test_other_question_with_the_same_code_is_left_alone(exam, tmp_path):
    from db import ExamDB

    exam.upsert_questions([make_question("Q162", case_missing=1)])
    q = ExamDB(str(tmp_path / "exam.db")).get_question("Q162")
    assert q["case_missing"] and not q["case_study"]
