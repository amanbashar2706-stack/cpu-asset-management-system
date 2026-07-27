import csv
import hmac
import io
from datetime import datetime

import plotly.express as px
from flask import Flask, render_template, request, redirect, url_for, session, flash, Response

import data_store as store
from config import SECRET_KEY, PASSWORD

app = Flask(__name__)
app.secret_key = SECRET_KEY

# Make sure the workbook has the ID column + History sheet before anything else runs.
store.ensure_schema()


@app.context_processor
def inject_globals():
    return dict(edit_auth=session.get("edit_auth", False))


def _asset_form_data(form):
    """Pull the asset fields out of a submitted form."""
    return {
        "LINE": form.get("line", "").strip(),
        "STATION": form.get("station", "").strip(),
        "MODEL": form.get("model", "").strip(),
        "S/NO": form.get("s_no", "").strip(),
        "DOE": form.get("doe", "").strip(),
        "HOSTNAME": form.get("hostname", "").strip(),
        "I.P ADDRESS": form.get("ip_address", "").strip(),
        "MAC ADDRESS": form.get("mac_address", "").strip(),
    }


REQUIRED_FIELDS = ["LINE", "STATION", "MODEL", "S/NO"]


def _assets_with_status():
    """Fetch all assets and annotate each with its computed warranty status."""
    assets = store.get_assets()
    for a in assets:
        a["Warranty Status"] = store.compute_warranty_status(a.get("DOE"))
        a["DOE_display"] = store.format_date(a.get("DOE"))
    return assets


# --------------------------------------------------------------- dashboard --

@app.route("/")
def dashboard():
    assets = _assets_with_status()

    total_assets = len(assets)
    active = sum(1 for a in assets if a["Warranty Status"] == "Active")
    expiring = sum(1 for a in assets if a["Warranty Status"] == "Expiring Soon")
    expired = sum(1 for a in assets if a["Warranty Status"] == "Expired")
    total_lines = len({a["LINE"] for a in assets if a.get("LINE")})

    pie_fig = px.pie(
        values=[active, expiring, expired],
        names=["Active", "Expiring Soon", "Expired"],
        hole=0.55,
        color=["Active", "Expiring Soon", "Expired"],
        color_discrete_map={
            "Active": "#28a745",
            "Expiring Soon": "#ffc107",
            "Expired": "#dc3545",
        },
    )
    pie_fig.update_layout(
        height=280,
        width=350,
        margin=dict(l=10, r=10, t=30, b=10),
        legend=dict(orientation="h", y=-0.15, x=0.2),
    )
    pie_chart = pie_fig.to_html(full_html=False)

    bar_fig = px.bar(
        x=["Active", "Expiring Soon", "Expired"],
        y=[active, expiring, expired],
        color=["Active", "Expiring Soon", "Expired"],
        color_discrete_map={
            "Active": "#28a745",
            "Expiring Soon": "#ffc107",
            "Expired": "#dc3545",
        },
    )
    bar_fig.update_layout(
        height=280,
        width=350,
        showlegend=False,
        xaxis_title="",
        yaxis_title="Count",
        margin=dict(l=10, r=10, t=30, b=10),
    )
    bar_chart = bar_fig.to_html(full_html=False)

    return render_template(
        "index.html",
        total_assets=total_assets,
        active=active,
        expiring=expiring,
        expired=expired,
        total_lines=total_lines,
        pie_chart=pie_chart,
        bar_chart=bar_chart,
        data=assets,
    )


# ------------------------------------------------------------------ export --

EXPORT_COLUMNS = [
    "ID", "LINE", "STATION", "MODEL", "S/NO", "DOE_display", "Warranty Status",
    "HOSTNAME", "I.P ADDRESS", "MAC ADDRESS",
]
EXPORT_HEADERS = [
    "ID", "Line", "Station", "Model", "S/No", "DOE", "Warranty Status",
    "Host Name", "IP Address", "MAC Address",
]

REPORTS = {
    "total": ("all_assets", lambda a: True),
    "active": ("active_warranty_assets", lambda a: a["Warranty Status"] == "Active"),
    "expired": ("expired_warranty_assets", lambda a: a["Warranty Status"] == "Expired"),
}


def _csv_response(rows, filename_stem):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(EXPORT_HEADERS)
    for row in rows:
        writer.writerow([row.get(col, "") for col in EXPORT_COLUMNS])

    timestamp = datetime.now().strftime("%Y%m%d")
    filename = f"{filename_stem}_{timestamp}.csv"
    response = Response(buffer.getvalue(), mimetype="text/csv")
    response.headers["Content-Disposition"] = f"attachment; filename={filename}"
    return response


@app.route("/download/<report>")
def download_report(report):
    if report not in REPORTS:
        flash("Unknown report requested.", "error")
        return redirect(url_for("dashboard"))

    filename_stem, predicate = REPORTS[report]
    assets = _assets_with_status()
    rows = [a for a in assets if predicate(a)]
    return _csv_response(rows, filename_stem)


# ---------------------------------------------------------------- add asset --

@app.route("/add_asset", methods=["GET", "POST"])
def add_asset():
    if request.method == "POST":
        draft = _asset_form_data(request.form)
        missing = [f for f in REQUIRED_FIELDS if not draft[f]]
        if missing:
            flash(f"Please fill in: {', '.join(missing)}", "error")
            return render_template("add_asset.html", form_data=draft)
        session["pending_asset"] = draft
        return redirect(url_for("verify_add_asset"))
    return render_template("add_asset.html", form_data={})


@app.route("/verify_add_asset", methods=["GET", "POST"])
def verify_add_asset():
    draft = session.get("pending_asset")
    if not draft:
        flash("No asset pending confirmation.", "info")
        return redirect(url_for("add_asset"))

    if request.method == "POST":
        if request.form.get("action") == "confirm":
            new_id = store.add_asset(draft)
            session.pop("pending_asset", None)
            flash(f"Asset #{new_id} added successfully.", "success")
            return redirect(url_for("dashboard"))
        else:
            session.pop("pending_asset", None)
            flash("Add asset cancelled - nothing was saved.", "info")
            return redirect(url_for("add_asset"))

    draft_display = dict(draft)
    draft_display["DOE"] = store.format_date(draft.get("DOE")) or draft.get("DOE", "")
    return render_template("verify_add_asset.html", asset=draft_display)


# ---------------------------------------------------------- edit auth (login) --

@app.route("/login", methods=["GET", "POST"])
def login():
    next_url = request.args.get("next") or request.form.get("next") or url_for("dashboard")
    if request.method == "POST":
        entered = request.form.get("password", "")
        if hmac.compare_digest(entered, PASSWORD):
            session["edit_auth"] = True
            flash("Edit mode unlocked.", "success")
            return redirect(next_url)
        flash("Incorrect password.", "error")
        return render_template("login.html", next=next_url)
    return render_template("login.html", next=next_url)


@app.route("/logout")
def logout():
    session.pop("edit_auth", None)
    flash("Edit mode locked.", "info")
    return redirect(url_for("dashboard"))


# --------------------------------------------------------------- edit asset --

@app.route("/edit/<int:asset_id>", methods=["GET", "POST"])
def edit_asset(asset_id):
    if not session.get("edit_auth"):
        return redirect(url_for("login", next=url_for("edit_asset", asset_id=asset_id)))

    asset = store.get_asset(asset_id)
    if not asset:
        flash(f"Asset #{asset_id} not found.", "error")
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        new_data = _asset_form_data(request.form)
        missing = [f for f in REQUIRED_FIELDS if not new_data[f]]
        if missing:
            flash(f"Please fill in: {', '.join(missing)}", "error")
            asset.update(new_data)
            asset["DOE_input"] = new_data.get("DOE", "")
            return render_template("edit.html", asset=asset)

        changed = store.update_asset(asset_id, new_data)
        if changed:
            flash(f"Asset #{asset_id} updated ({changed} field{'s' if changed != 1 else ''} changed).", "success")
        else:
            flash("No changes detected.", "info")
        return redirect(url_for("dashboard"))

    asset["DOE_input"] = store.format_date_input(asset.get("DOE"))
    return render_template("edit.html", asset=asset)


# --------------------------------------------------------------- history/audit --

@app.route("/history/<int:asset_id>")
def asset_history(asset_id):
    asset = store.get_asset(asset_id)
    if not asset:
        flash(f"Asset #{asset_id} not found.", "error")
        return redirect(url_for("dashboard"))
    asset["DOE_display"] = store.format_date(asset.get("DOE"))
    history = store.get_history(asset_id)
    return render_template("history.html", asset=asset, history=history)


@app.route("/audit")
def audit():
    history = store.get_history()
    return render_template("audit.html", history=history)


if __name__ == "__main__":
    app.run(debug=True)
