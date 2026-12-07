"""
Clinical Intelligence System - simple base version
Flask + SQLite. Run:  pip install flask  &&  python app.py
Open http://127.0.0.1:5000

Features
  - Patient registry (demographics, conditions, allergies)
  - Vitals recording with early-warning risk score (simplified NEWS-style)
  - Rule-based alerts for abnormal vitals
  - Prescription entry with drug-allergy and drug-drug interaction checks

EDUCATIONAL DEMO ONLY - not for real clinical use.
"""
import sqlite3
from datetime import datetime
from flask import Flask, g, redirect, render_template_string, request, url_for

app = Flask(__name__)
DB = "clinical.db"

# ---------------------------------------------------------------- database
def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_):
    conn = g.pop("db", None)
    if conn:
        conn.close()


def init_db():
    conn = sqlite3.connect(DB)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS patients(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL, age INTEGER, sex TEXT,
            conditions TEXT DEFAULT '', allergies TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS vitals(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER, hr INTEGER, sbp INTEGER, dbp INTEGER,
            temp REAL, spo2 INTEGER, glucose INTEGER, recorded_at TEXT);
        CREATE TABLE IF NOT EXISTS prescriptions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER, drug TEXT, dose TEXT, created_at TEXT);
        """
    )
    conn.commit()
    conn.close()


# ------------------------------------------------------- clinical knowledge
INTERACTIONS = {
    frozenset({"warfarin", "aspirin"}): "Increased bleeding risk",
    frozenset({"warfarin", "ibuprofen"}): "Increased bleeding risk",
    frozenset({"lisinopril", "spironolactone"}): "Risk of hyperkalaemia",
    frozenset({"sildenafil", "nitroglycerin"}): "Severe hypotension - contraindicated",
    frozenset({"simvastatin", "clarithromycin"}): "Risk of rhabdomyolysis",
    frozenset({"metformin", "alcohol"}): "Risk of lactic acidosis",
}
ALLERGY_CLASSES = {
    "penicillin": {"penicillin", "amoxicillin", "ampicillin", "piperacillin"},
    "sulfa": {"sulfa", "sulfamethoxazole", "co-trimoxazole"},
    "nsaid": {"nsaid", "ibuprofen", "diclofenac", "naproxen", "aspirin"},
}


def norm(s):
    return s.strip().lower()


def split_list(s):
    return [norm(x) for x in (s or "").split(",") if x.strip()]


def vital_alerts(v):
    """Return list of (severity, message) for one vitals record."""
    a = []
    if v["hr"] is not None:
        if v["hr"] > 100: a.append(("warn", f"Tachycardia (HR {v['hr']})"))
        if v["hr"] < 50: a.append(("warn", f"Bradycardia (HR {v['hr']})"))
    if v["sbp"] is not None and v["dbp"] is not None:
        if v["sbp"] < 90: a.append(("crit", f"Hypotension ({v['sbp']}/{v['dbp']})"))
        if v["sbp"] >= 180 or v["dbp"] >= 120:
            a.append(("crit", f"Hypertensive crisis ({v['sbp']}/{v['dbp']})"))
        elif v["sbp"] >= 140 or v["dbp"] >= 90:
            a.append(("warn", f"Hypertension ({v['sbp']}/{v['dbp']})"))
    if v["temp"] is not None:
        if v["temp"] >= 38: a.append(("warn", f"Fever ({v['temp']} C)"))
        if v["temp"] <= 35: a.append(("crit", f"Hypothermia ({v['temp']} C)"))
    if v["spo2"] is not None and v["spo2"] < 92:
        a.append(("crit", f"Hypoxia (SpO2 {v['spo2']}%)"))
    if v["glucose"] is not None:
        if v["glucose"] > 180: a.append(("warn", f"Hyperglycaemia ({v['glucose']} mg/dL)"))
        if v["glucose"] < 70: a.append(("crit", f"Hypoglycaemia ({v['glucose']} mg/dL)"))
    return a


def risk_score(v):
    """Simplified early-warning score. 0-4 low, 5-6 medium, 7+ high."""
    s = 0
    hr, sbp, temp, spo2 = v["hr"], v["sbp"], v["temp"], v["spo2"]
    if hr is not None:
        s += 3 if hr <= 40 or hr >= 131 else 2 if hr >= 111 else 1 if (hr >= 91 or hr <= 50) else 0
    if spo2 is not None:
        s += 3 if spo2 <= 91 else 2 if spo2 <= 93 else 1 if spo2 <= 95 else 0
    if sbp is not None:
        s += 3 if sbp <= 90 or sbp >= 220 else 2 if sbp <= 100 else 1 if sbp <= 110 else 0
    if temp is not None:
        s += 3 if temp <= 35 else 2 if temp >= 39.1 else 1 if (temp >= 38.1 or temp <= 36) else 0
    level = "high" if s >= 7 else "medium" if s >= 5 else "low"
    return s, level


def check_prescription(patient, drug, existing):
    """Return list of safety warnings for a new drug."""
    warnings, d = [], norm(drug)
    for allergy in split_list(patient["allergies"]):
        family = ALLERGY_CLASSES.get(allergy, {allergy})
        if d in family or allergy == d:
            warnings.append(f"ALLERGY: patient is allergic to {allergy}")
    for other in existing:
        msg = INTERACTIONS.get(frozenset({d, norm(other)}))
        if msg:
            warnings.append(f"INTERACTION with {other}: {msg}")
    return warnings


def latest_vitals(pid):
    return db().execute(
        "SELECT * FROM vitals WHERE patient_id=? ORDER BY id DESC LIMIT 1", (pid,)
    ).fetchone()


def to_num(val, cast):
    try:
        return cast(val) if val not in (None, "") else None
    except ValueError:
        return None


# ---------------------------------------------------------------- templates
BASE = """
<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Clinical Intelligence System</title>
<style>
 body{font-family:system-ui,sans-serif;margin:0;background:#f4f6f8;color:#1b2733}
 header{background:#0b5d7a;color:#fff;padding:14px 24px}
 header a{color:#fff;text-decoration:none;font-weight:600;font-size:20px}
 main{max-width:960px;margin:20px auto;padding:0 16px}
 .card{background:#fff;border-radius:8px;padding:16px;margin-bottom:16px;box-shadow:0 1px 3px #0002}
 table{width:100%;border-collapse:collapse} th,td{text-align:left;padding:8px;border-bottom:1px solid #e3e8ee}
 input,select{padding:7px;margin:3px 4px 3px 0;border:1px solid #bbb;border-radius:4px}
 button{background:#0b5d7a;color:#fff;border:0;padding:8px 14px;border-radius:4px;cursor:pointer}
 .badge{padding:2px 9px;border-radius:10px;color:#fff;font-size:12px}
 .low{background:#2e9e5b}.medium{background:#e0a100}.high{background:#d33}
 .crit{border-left:4px solid #d33;background:#fdeaea;padding:8px;margin:6px 0}
 .warn{border-left:4px solid #e0a100;background:#fff6dd;padding:8px;margin:6px 0}
 small{color:#667}
</style></head><body>
<header><a href="{{ url_for('index') }}">&#9877; Clinical Intelligence System</a></header>
<main>{{ body|safe }}
<p><small>Educational demo - not a substitute for clinical judgement.</small></p></main>
</body></html>
"""

INDEX = """
<div class="card"><h3>Patients</h3>
<table><tr><th>Name</th><th>Age/Sex</th><th>Conditions</th><th>Risk</th><th>Active alerts</th></tr>
{% for p in rows %}
<tr><td><a href="{{ url_for('patient', pid=p.id) }}">{{ p.name }}</a></td>
<td>{{ p.age }}/{{ p.sex }}</td><td>{{ p.conditions }}</td>
<td>{% if p.level %}<span class="badge {{ p.level }}">{{ p.level }} ({{ p.score }})</span>{% else %}<small>no vitals</small>{% endif %}</td>
<td>{{ p.alert_count }}</td></tr>
{% else %}<tr><td colspan="5"><small>No patients yet.</small></td></tr>{% endfor %}
</table></div>
<div class="card"><h3>Add patient</h3>
<form method="post" action="{{ url_for('add_patient') }}">
<input name="name" placeholder="Full name" required>
<input name="age" type="number" placeholder="Age" min="0" max="120" style="width:80px">
<select name="sex"><option>F</option><option>M</option><option>O</option></select>
<input name="conditions" placeholder="Conditions (comma separated)">
<input name="allergies" placeholder="Allergies (e.g. penicillin, nsaid)">
<button>Add</button></form></div>
"""

PATIENT = """
<div class="card"><h3>{{ p.name }} <small>{{ p.age }}y / {{ p.sex }}</small></h3>
<p><b>Conditions:</b> {{ p.conditions or '-' }}<br><b>Allergies:</b> {{ p.allergies or '-' }}</p>
{% if level %}<p>Current risk: <span class="badge {{ level }}">{{ level }} ({{ score }})</span></p>{% endif %}
{% for sev, msg in alerts %}<div class="{{ sev }}">{{ msg }}</div>{% endfor %}
{% for w in flash_warnings %}<div class="crit">{{ w }}</div>{% endfor %}
</div>

<div class="card"><h3>Record vitals</h3>
<form method="post" action="{{ url_for('add_vitals', pid=p.id) }}">
<input name="hr" type="number" placeholder="HR bpm" style="width:90px">
<input name="sbp" type="number" placeholder="Systolic" style="width:90px">
<input name="dbp" type="number" placeholder="Diastolic" style="width:90px">
<input name="temp" type="number" step="0.1" placeholder="Temp C" style="width:90px">
<input name="spo2" type="number" placeholder="SpO2 %" style="width:90px">
<input name="glucose" type="number" placeholder="Glucose" style="width:90px">
<button>Save</button></form>
<table><tr><th>Time</th><th>HR</th><th>BP</th><th>Temp</th><th>SpO2</th><th>Glucose</th></tr>
{% for v in vitals %}<tr><td>{{ v.recorded_at }}</td><td>{{ v.hr }}</td><td>{{ v.sbp }}/{{ v.dbp }}</td>
<td>{{ v.temp }}</td><td>{{ v.spo2 }}</td><td>{{ v.glucose }}</td></tr>{% endfor %}</table></div>

<div class="card"><h3>Prescriptions</h3>
<form method="post" action="{{ url_for('add_rx', pid=p.id) }}">
<input name="drug" placeholder="Drug name" required>
<input name="dose" placeholder="Dose (e.g. 5 mg daily)">
<button>Prescribe</button></form>
<table><tr><th>Drug</th><th>Dose</th><th>Date</th></tr>
{% for r in rx %}<tr><td>{{ r.drug }}</td><td>{{ r.dose }}</td><td>{{ r.created_at }}</td></tr>{% endfor %}</table></div>
"""


def page(template, **ctx):
    body = render_template_string(template, **ctx)
    return render_template_string(BASE, body=body)


# ------------------------------------------------------------------- routes
@app.route("/")
def index():
    rows = []
    for p in db().execute("SELECT * FROM patients ORDER BY name").fetchall():
        d = dict(p)
        v = latest_vitals(p["id"])
        if v:
            d["score"], d["level"] = risk_score(v)
            d["alert_count"] = len(vital_alerts(v))
        else:
            d["score"] = d["level"] = None
            d["alert_count"] = 0
        rows.append(type("Row", (), d))
    return page(INDEX, rows=rows)


@app.route("/patient/add", methods=["POST"])
def add_patient():
    f = request.form
    db().execute(
        "INSERT INTO patients(name,age,sex,conditions,allergies) VALUES(?,?,?,?,?)",
        (f["name"].strip(), to_num(f.get("age"), int), f.get("sex"),
         f.get("conditions", "").strip(), f.get("allergies", "").strip()),
    )
    db().commit()
    return redirect(url_for("index"))


@app.route("/patient/<int:pid>")
def patient(pid, flash_warnings=None):
    p = db().execute("SELECT * FROM patients WHERE id=?", (pid,)).fetchone()
    if not p:
        return "Patient not found", 404
    vitals = db().execute(
        "SELECT * FROM vitals WHERE patient_id=? ORDER BY id DESC LIMIT 10", (pid,)
    ).fetchall()
    rx = db().execute(
        "SELECT * FROM prescriptions WHERE patient_id=? ORDER BY id DESC", (pid,)
    ).fetchall()
    alerts, score, level = [], None, None
    if vitals:
        alerts = vital_alerts(vitals[0])
        score, level = risk_score(vitals[0])
    warnings = flash_warnings or request.args.getlist("w")
    return page(PATIENT, p=p, vitals=vitals, rx=rx, alerts=alerts,
                score=score, level=level, flash_warnings=warnings)


@app.route("/patient/<int:pid>/vitals", methods=["POST"])
def add_vitals(pid):
    f = request.form
    db().execute(
        "INSERT INTO vitals(patient_id,hr,sbp,dbp,temp,spo2,glucose,recorded_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (pid, to_num(f.get("hr"), int), to_num(f.get("sbp"), int),
         to_num(f.get("dbp"), int), to_num(f.get("temp"), float),
         to_num(f.get("spo2"), int), to_num(f.get("glucose"), int),
         datetime.now().strftime("%Y-%m-%d %H:%M")),
    )
    db().commit()
    return redirect(url_for("patient", pid=pid))


@app.route("/patient/<int:pid>/rx", methods=["POST"])
def add_rx(pid):
    p = db().execute("SELECT * FROM patients WHERE id=?", (pid,)).fetchone()
    drug = request.form["drug"].strip()
    existing = [r["drug"] for r in db().execute(
        "SELECT drug FROM prescriptions WHERE patient_id=?", (pid,))]
    warnings = check_prescription(p, drug, existing)
    db().execute(
        "INSERT INTO prescriptions(patient_id,drug,dose,created_at) VALUES(?,?,?,?)",
        (pid, drug, request.form.get("dose", ""), datetime.now().strftime("%Y-%m-%d %H:%M")),
    )
    db().commit()
    return redirect(url_for("patient", pid=pid, w=warnings))


if __name__ == "__main__":
    init_db()
    app.run(debug=True)
