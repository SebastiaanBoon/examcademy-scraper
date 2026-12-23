from apprun import page_text, run_app
from conftest import make_question

LONG = "An Azure SQL Database elastic pool with <zone redundancy> in the primary region"


def test_long_chosen_value_is_repeated_in_full(exam):
    exam.upsert_questions([make_question("Q9", qtype="HOTSPOT", options=[], correct_answer={"mode": "items"},
                                         dropdown_groups={"Box 1": [LONG, "No"]})])
    sid = exam.create_session("s", "x")
    rid = exam.create_round(sid, 1, ["Q9"])
    exam.upsert_answer(rid, "Q9", {"item_answers": {"Box 1": LONG}})
    text = page_text(run_app(session=sid, round=1))
    assert "<div class='picked-full'>An Azure SQL Database elastic pool with &lt;zone redundancy&gt;" in text
