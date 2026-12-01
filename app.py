import json
from flask import Flask, request, jsonify, send_from_directory
from cleaner import clean_csv, SAMPLE

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024


@app.get("/")
def index():
    return send_from_directory("static", "index.html")


@app.get("/api/sample")
def sample():
    return jsonify({"filename": "sample_messy.csv", "text": SAMPLE})


@app.post("/api/clean")
def clean():
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "No file uploaded. Choose a .csv file."}), 400
    raw = f.read()
    if not raw.strip():
        return jsonify({"error": "The file is empty."}), 400
    try:
        opts = json.loads(request.form.get("options") or "{}")
        if not isinstance(opts, dict):
            raise ValueError
    except ValueError:
        return jsonify({"error": "Invalid options."}), 400
    try:
        return jsonify(clean_csv(raw, opts))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:  # never crash the demo
        return jsonify({"error": f"Could not process this file: {e}"}), 500


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
