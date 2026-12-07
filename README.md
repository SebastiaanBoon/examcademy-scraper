# Exam Practice Scraper

Scrapes any examcademy.com exam into a local Streamlit practice app.
One command sets the exam — everything else is automatic.

---

## Prerequisites

| Tool | Purpose |
|------|---------|
| Python 3.11+ | runs the scraper and app |
| Microsoft Edge | authenticated browser for scraping |
| [Claude Code](https://claude.ai/code) personal subscription | analyzes image-only question answers |

---

## Setup (once)

```bash
pip install -r requirements.txt
playwright install msedge
```

---

## How to load any exam — full pipeline

### 1. Switch to the exam (cleans up old data first)

Find your exam on examcademy.com. The exam code is the last part of the URL:

```
https://examcademy.com/exams/microsoft/az-305
                                        ^^^^^^
                                        exam code
```

Run:

```bash
python switch_exam.py az-305
```

This updates `config.json`, **deletes all stale `brons/` and `silver/` files** (including images), and prints the next steps. Always start here — skipping this step leaves old exam images mixed in with the new ones.

### 2. Scrape

```bash
python scraper.py
```

Opens a dedicated Edge window (separate from your normal profile). Log in to examcademy.com when prompted, then the scraper clicks "Show Answer" on every question and saves HTML + images to `brons/`. Takes a few minutes depending on how many pages the exam has.

### 3. Build silver layer

```bash
python pipeline.py
```

Merges all scraped pages into `silver/<exam-code>_questions.json`.

### 4. Extract image-based answers

HOTSPOT and DRAG DROP questions reveal their answers as screenshots — the correct answer is not in the HTML, only in the image. Claude Code reads those images natively.

Open Claude Code in this folder and run:

```
/analyze-exam-images
```

Claude Code reads every question image and answer image and writes two things per question to `image_fixups.json`: the answer options (all dropdown values or draggable items from the question image) and the correct answer. Without the options the app can only show a free text box instead of dropdowns. The command also re-checks questions that already have an entry and fills in missing options, then runs `preload_db.py` and verifies that no image question is left as `TEXT`.

**Run `/analyze-exam-images` again whenever questions show up as a text box in the app** (for example after a re-scrape); it is safe to repeat.

> **Why Claude Code instead of OCR?**
> It reads images natively, understands dropdowns/checkboxes/drag-slots visually,
> and produces accurate structured answers — no Tesseract, no extra API key.

### 5. Load database

```bash
python preload_db.py
```

Merges the silver layer with `image_fixups.json` and writes everything to `Practice Exam/exam_app.db`. Output looks like:

```
Loaded 218 questions
With correct_answer: 218/218
```

### 6. Start the app

```bash
cd "Practice Exam"
streamlit run app.py
```

Open `http://localhost:8501`.

---

## Switching to a different exam

Always use `switch_exam.py` — it wipes `brons/` and `silver/` so no old images or question files bleed into the new exam:

```bash
python switch_exam.py dp-600
```

Then run Steps 2–5 above.

> **Never manually edit `config.json` to switch exams.** If you do, the old `brons/images/` files stay on disk and wrong images will appear in the app.

---

## Project layout

```
switch_exam.py             <- use this to switch exams (cleans up old data)
config.json                <- your active exam setting (gitignored)
config.example.json        <- template — copy this to config.json
image_fixups.json          <- image-question answers (written by /analyze-exam-images)
brons/
  raw/page_N.html          <- saved raw HTML per page
  page_N.json              <- parsed questions per page
  images/                  <- downloaded question and answer images
silver/
  <exam-code>_questions.json
Practice Exam/
  app.py                   <- Streamlit practice app
  exam_app.db              <- SQLite session/answer store (gitignored)
```
