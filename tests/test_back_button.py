from apprun import run_app


def test_opening_a_round_does_not_add_a_second_history_entry(exam):
    sid = exam.create_session("s", "x")
    exam.create_round(sid, 1, ["Q1", "Q2", "Q3"])
    at = run_app(session=sid, round=1)
    assert "q" not in at.query_params
    next(b for b in at.button if b.label == "Next").click().run()
    assert at.query_params["q"] == ["2"]
