from apprun import page_text, run_app


def test_home_card_counts_open_questions(exam):
    sid = exam.create_session("s", "x")
    rid = exam.create_round(sid, 1, ["Q1", "Q2", "Q3"])
    exam.upsert_answer(rid, "Q1", {"value": "A"})
    text = page_text(run_app())
    assert "1/3 answered" in text
    assert "<span class='chip'>2 open</span>" in text
