"""Case studies that were missing in the scrape, added to the question bank at startup."""
import sqlite3

# qcode: text the question must contain, case study and explanation
CASE_FIXES = {
    "Q162": {
        "contains": "App1 maintenance task",
        "case_study": (
        '<h4>Contoso, App1</h4><p>Contoso has one Azure subscription and plans to host App1, a Python '
        'web app, in Azure App Service on Linux.</p><ul><li>App1 runs six instances, three in East US '
        'and three in West Europe.</li><li>Maintenance task: a PowerShell script runs every hour from '
        'one central location and copies files from all App1 instances.</li></ul><p><em>Summary of the '
        'parts of the case that matter for this question.</em></p>'
        ),
        "explanation": (
        'A timer-triggered Azure function can run the PowerShell script every hour from one central '
        'place and reach the App1 instances in both regions. On a serverless plan you pay only for what '
        'the function uses, so a short hourly job costs very little. A WebJob is tied to one App Service'
        ' app, so it does not run from a central location. A virtual machine costs money for as long as '
        'it runs. A logic app is a workflow service and usually needs separate compute to run a '
        'PowerShell script.'
        ),
    },
}


def apply_case_fixes(conn: sqlite3.Connection) -> int:
    """Fill the case study of questions still marked as missing one. Returns the number changed."""
    changed = 0
    for qcode, fix in CASE_FIXES.items():
        row = conn.execute(
            "SELECT question_text FROM questions WHERE qcode = ? AND case_missing = 1", (qcode,)
        ).fetchone()
        if not row or fix["contains"] not in row[0]:
            continue
        conn.execute(
            "UPDATE questions SET case_study = ?, case_missing = 0, explanation = ? WHERE qcode = ?",
            (fix["case_study"], fix["explanation"], qcode),
        )
        changed += 1
    return changed
