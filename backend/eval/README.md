# eval

Reference data for the evaluation protocol. Nothing here runs in the request path.

- `questions.yaml`: the 30 evaluation items (21 answerable, 9 not-found; categories A7 B4 C2 D4 V1
  S3 T6 X1 P2). Written from `corpus_facts.md` and frozen once committed. Never edit an item to
  make a run pass; a document change means re-checking the items that cite it.
- `holdout.yaml`: empty until after the first tuning run; then 6 new items (3 answerable, 3
  unanswerable), run once at the end.
- `corpus_facts.md`: ground truth for the seed documents; the source of every question.
- `uploads/`: the Section 2 personal test documents.

Check the question files (schema, counts, cited files and pages, strings found in the sources)
from `backend/`:

```
uv run pytest tests/unit/test_eval_questions.py
```
