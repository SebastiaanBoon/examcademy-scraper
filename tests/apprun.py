import os

from streamlit.testing.v1 import AppTest

APP = os.path.join(os.path.dirname(__file__), "..", "Practice Exam", "app.py")


def run_app(**params):
    at = AppTest.from_file(APP, default_timeout=60)
    for key, value in params.items():
        at.query_params[key] = str(value)
    return at.run()


def page_text(at):
    return "\n".join(m.value for m in at.markdown)
