# Practice app in a container

The Streamlit app in `Practice Exam/` runs as a container. The image only holds code. Questions, sessions and
answers live in the SQLite database, the question and answer images in `brons/images`. Both go on a persistent
volume mounted at `/data`.

## Build and run locally

```bash
docker build -t exam-trainer .
docker run -p 8501:8501 -v "$PWD/data:/data" exam-trainer
```

## What goes on the volume

| Path on volume | Source on the laptop | Why |
|---|---|---|
| `/data/exam_app.db` | `Practice Exam/exam_app.db` | All sessions, rounds, answers and the question bank (287 AZ-305 questions incl. case studies) |
| `/data/brons/images/` | `brons/images/` | Question and answer images (about 16 MB) |

Not needed in the container: `silver/`, `config.json`, `case_studies.json`, `image_fixups.json`. Without the silver
file the app uses the question bank that is already in the database. Image paths in the database are Windows paths;
the app finds the file by name in `/data/brons/images`.

Copy the database while the local app is stopped (or use `sqlite3 exam_app.db ".backup out.db"`), so the copy is consistent.

## Environment variables

| Variable | Default in the image | Meaning |
|---|---|---|
| `EXAM_DB_PATH` | `/data/exam_app.db` | SQLite database |
| `EXAM_DATA_ROOT` | `/data` | Folder with `brons/images` (and optionally `silver/`) |
| `EXAM_SLUG` | `az-305` | Exam code, used when no `config.json` is present |

## Points for the Azure deployment

- Run a single replica: SQLite does not support writes from several instances at once.
- SQLite on an Azure Files (SMB) share needs the mount option `nobrl`, otherwise locking fails. Alternative: a NFS share.
- The app has no login of its own. Put authentication in front of it (Container Apps or App Service built-in
  authentication with Microsoft or Google sign-in) before it is reachable from a phone.
- Streamlit needs websockets; Container Apps and App Service support these, enable them on App Service.
