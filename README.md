# Messy CSV Cleaner

    pip install -r requirements.txt
    python app.py        # open http://localhost:5000

Upload a CSV in the browser, download `<name>_cleaned.csv` and `<name>_change_report.csv`.

## Files
- `cleaner.py` - all cleaning logic (stdlib only). `clean_csv(bytes, options) -> dict`
- `app.py` - Flask: `GET /`, `GET /api/sample`, `POST /api/clean` (multipart `file`, JSON `options`)
- `static/index.html` - UI (vanilla JS)

## Rules (all configurable from the UI "Customise the rules" panel)
Dates -> chosen format; ambiguous a/b/yyyy resolved by column evidence, else by the DD/MM or MM/DD setting and flagged.
Phones -> +91 variants normalised, invalid kept/cleared/row-removed. Names -> case + spelling merge (difflib).
Duplicates -> after cleaning. Every change is logged with row, column, before, after, reason.

## Known limits
Phone validation is Indian-mobile specific. Spelling merge can join genuinely different but similar names;
each merge is logged with its similarity so it can be checked.



## All the prompts used:
i am in a hackathon for making this in 30 min 
please do this without any mistakes
please make full stack

check if these are in the csv cleaner or not ?
if not please just add them

generate a messy data

explain what you have done for the evaluation round interview
