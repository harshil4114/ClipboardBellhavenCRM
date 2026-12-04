import html
import json
import os
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from reconcile import BASE, connect, decide


CSRF = secrets.token_urlsafe(32)
LABELS = {
    "name": "Account name",
    "parent_id": "Parent ID",
    "billing_street": "Street",
    "billing_city": "City",
    "billing_state": "State",
    "billing_zip": "ZIP",
    "status": "Status",
    "note": "Note",
    "duplicate_of_account": "Duplicate of",
    "care_type": "Care offerings",
}
CSS = """
* { box-sizing: border-box }
body { background: #f3f4ef; color: #202d29; font: 16px system-ui; margin: 0 }
header { background: #12372d; color: white; padding: 24px max(5vw, 24px) }
main { max-width: 1150px; margin: 30px auto; padding: 0 22px 60px }
h1, h2, p { margin: 0 0 14px }
h1 { font-size: 30px }
h2 { font-size: 24px }
h3 { font-size: 14px; color: #42665a; margin: 0 0 10px }
nav { display: flex; gap: 20px; flex-wrap: wrap; margin: 18px 0 }
a { color: #185b43 }
a:hover { text-decoration: none }
article { background: white; border: 1px solid #d5ded5; border-radius: 12px;
          padding: 24px; margin: 14px 0 }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 16px }
.evidence { padding: 16px; background: #f4f7f4; border-radius: 8px; overflow-wrap: anywhere }
.evidence p { margin-bottom: 7px }
.tag { display: inline-block; color: #1d5442; background: #e2efe7;
       border-radius: 99px; padding: 4px 10px; font-size: 13px; margin: 0 6px 12px 0 }
.muted { color: #4b6159; font-size: 14px }
ul { padding-left: 22px }
li { margin-bottom: 5px }
button { font: inherit; font-weight: 600; border-radius: 7px; padding: 9px 17px;
         cursor: pointer; border: 1px solid #29634e; background: #185b43; color: white }
button.secondary { background: white; color: #6b3030; border-color: #b78f8f }
form { display: flex; gap: 12px; margin-top: 20px }
.error { background: #fff2e6; padding: 14px; border: 1px solid #b27553; border-radius: 8px }
summary { cursor: pointer }
.queue { columns: 2; column-width: 300px }
section { margin-top: 16px }
"""


def e(value):
    return html.escape(str(value))


def address_text(row):
    fields = ("billing_street", "billing_city", "billing_state", "billing_zip")
    return e(", ".join(str(row[k]) for k in fields if row.get(k)))


def account(row):
    return (
        f'<p><strong>{e(row["name"])}</strong></p><p>{address_text(row)}</p>'
        f'<p>{e(row["parent_name"] or "No parent")} · {e(row["status"])}</p>'
        f'<p>{e(row["phone"] or "No phone")} · {e(row["care_type"] or "No care type")}</p>'
        f'<p class="muted">{e(row["account_id"])} · Revenue ${row["lifetime_revenue"]:,.2f} '
        f'· AR ${row["outstanding_ar"]:,.2f}</p>'
    )


def card(item, row):
    site, before = item["site"], item["before"]
    title = (site or before)["name"]

    if site:
        website = (
            f'<p><a href="{e(site["source"])}">{e(site["name"])}</a></p>'
            f'<p>{address_text(site)}</p><p>{e(site["care_type"])}</p>'
            f'<p>{e(site["phone"])}</p>'
        )
    else:
        website = (
            f'<p>Absent from <a href="{BASE}/communities">Bellhaven’s directory</a> '
            f'and <a href="{BASE}/">homepage announcements</a>.</p>'
        )

    patch = "".join(
        f'<li><strong>{e(LABELS.get(k, k))}</strong> · {e(v)}</li>'
        for k, v in item["changes"].items()
        if k != "parent_id"
    )
    if "parent_id" in item["changes"]:
        patch += (
            '<li><strong>Parent</strong> · Bellhaven Senior Living '
            f'({e(item["changes"]["parent_id"])})</li>'
        )
    if item["kind"] == "Change of ownership":
        patch += "<li>Keep the legacy account and set its CHOW pointer to the new account ID.</li>"

    alternatives = [
        r for r in item["candidates"]
        if not before or r["account_id"] != before["account_id"]
    ]
    supporting = ""
    if alternatives:
        supporting = (
            "<details open><summary>Other CRM records considered</summary>"
            + "".join(account(r) for r in alternatives)
            + "</details>"
        )

    state = row["state"]
    form = ""
    if state in ("pending", "applying"):
        reject = (
            '<button name="decision" value="rejected" class="secondary">Reject</button>'
            if state == "pending" else ""
        )
        verb = "Approve and write" if state == "pending" else "Retry approved write"
        form = (
            '<form method="post" action="/decision">'
            f'<input type="hidden" name="csrf" value="{CSRF}">'
            f'<input type="hidden" name="key" value="{item["key"]}">'
            f'<button name="decision" value="approved">{verb}</button>{reject}</form>'
        )

    result = (
        f'<p>Verified CRM ID <code>{e(row["result"])}</code></p>'
        if row["result"] else ""
    )
    crm = account(before) if before else "No matching account"

    return (
        f'<article><span class="tag">{e(item["kind"])}</span>'
        f'<span class="tag">{e(state.title())}</span>'
        f'<h2>{e(title)}</h2><p>{e(item["evidence"])}</p><div class="grid">'
        f'<div class="evidence"><h3>Published website</h3>{website}</div>'
        f'<div class="evidence"><h3>CRM before review</h3>{crm}</div>'
        f'<div class="evidence"><h3>Proposed CRM write</h3><ul>{patch}</ul></div></div>'
        f'<section>{supporting}{result}{form}</section></article>'
    )


class Review(BaseHTTPRequestHandler):
    def render(self, error="", focus=""):
        query = parse_qs(urlsplit(self.path).query)
        focus = focus or query.get("item", [""])[0]
        tab = query.get("tab", ["pending"])[0]

        with connect() as db:
            rows = db.execute("SELECT * FROM proposals ORDER BY rowid").fetchall()
            run = db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()

        current = [(json.loads(r["body"]), r) for r in rows if r["state"] != "withdrawn"]
        pending = sum(r["state"] in ("pending", "applying") for _, r in current)
        decided = len(current) - pending
        findings = json.loads(run["findings"]) if run else []
        stats = (
            f'{len(findings)} website locations · {run["accounts"]} CRM accounts read'
            if run else "Run reconcile.py to populate the queue."
        )
        nav = (
            f'<nav><a href="/">Pending ({pending})</a>'
            f'<a href="/?tab=history">Decided ({decided})</a>'
            '<a href="/?tab=roster">Website roster</a></nav>'
        )

        if focus:
            body = "".join(card(p, r) for p, r in current if p["key"] == focus)
        elif tab == "roster":
            body = "<article><h2>Website roster</h2>" + "".join(
                f'<p><a href="{e(f["site"]["source"])}">{e(f["site"]["name"])}</a>'
                f' · {address_text(f["site"])} · {e(f["site"]["care_type"])}'
                f' · {e(f["classification"])}</p>'
                for f in findings
            ) + "</article>"
        else:
            filtered = [
                (p, r) for p, r in current
                if (r["state"] in ("approved", "rejected")) == (tab == "history")
            ]
            title = "Decision history" if tab == "history" else "Review queue"
            links = "".join(
                f'<p><a href="/?item={p["key"]}">{e((p["site"] or p["before"])["name"])}</a><br>'
                f'<span class="muted">{e(p["kind"])} · {e(r["state"].title())}</span></p>'
                for p, r in filtered
            )
            body = (
                f'<article><h2>{title}</h2><div class="queue">'
                + (links or "<p>No items in this view.</p>")
                + "</div></article>"
            )

        message = f'<p class="error">{e(error)}</p>' if error else ""
        page = (
            '<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width">'
            f'<title>Bellhaven CRM Review</title><style>{CSS}</style></head>'
            f'<body><header><h1>Bellhaven CRM Review</h1>{stats}</header>'
            f'<main>{nav}{message}{body}</main></body></html>'
        )
        self.send_response(409 if error else 200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(page.encode("utf-8"))

    def do_GET(self):
        self.render()

    def do_POST(self):
        if self.path != "/decision":
            self.send_error(404)
            return

        length = int(self.headers.get("Content-Length", "0"))
        data = parse_qs(self.rfile.read(length).decode())
        key = data.get("key", [""])[0]
        if not secrets.compare_digest(data.get("csrf", [""])[0], CSRF):
            self.send_error(403)
            return

        try:
            decide(key, data.get("decision", [""])[0])
        except Exception as error:
            self.render(str(error), key)
            return

        self.send_response(303)
        self.send_header("Location", "/?item=" + key)
        self.end_headers()


if __name__ == "__main__":
    host = "127.0.0.1"
    port = int(os.environ.get("PORT", "3000"))
    print(f"Review app listening at http://{host}:{port}", flush=True)
    ThreadingHTTPServer((host, port), Review).serve_forever()