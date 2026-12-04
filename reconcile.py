import collections
import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path
from urllib.request import Request, urlopen

from scrape import BASE, scrape


DB = Path(os.environ.get("BELLHAVEN_DB", Path(__file__).with_name("review.sqlite3")))
PARENT_NAME = "Bellhaven Senior Living (Parent Account)"
ADDRESS = ("billing_street", "billing_city", "billing_state", "billing_zip")
CREATE_FIELDS = ("name", *ADDRESS, "care_type", "status", "parent_id", "note")
TRACK = (
    "name", *ADDRESS, "care_type", "status", "parent_id", "note",
    "lifetime_revenue", "outstanding_ar", "chow_current_account",
    "duplicate_of_account",
)
WORDS = {
    "street": "st", "road": "rd", "avenue": "ave", "boulevard": "blvd",
    "drive": "dr", "lane": "ln", "pike": "pk", "north": "n", "east": "e",
    "west": "w", "south": "s", "northwest": "nw", "northeast": "ne",
    "southwest": "sw", "southeast": "se", "parkway": "pkwy", "court": "ct",
    "highway": "hwy",
}


def api(path, method="GET", payload=None):
    token = os.environ.get("BELLHAVEN_TOKEN")
    if not token:
        raise ValueError("Set BELLHAVEN_TOKEN in your terminal before running the code.")

    request = Request(
        BASE + "/api/v1" + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
        },
        method=method,
    )
    with urlopen(request, timeout=25) as response:
        return json.load(response)


def records(resource="accounts"):
    result = []
    page = 1
    while True:
        batch = api(f"/{resource}?page={page}&page_size=100")
        result.extend(batch["data"])

        if len(result) == batch["total"]:
            id_field = "account_id" if resource == "accounts" else "contact_id"
            if len({record[id_field] for record in result}) != len(result):
                raise ValueError(f"Duplicate IDs while reading {resource}")
            return result

        if not batch["data"] or len(result) > batch["total"]:
            raise ValueError(f"Inconsistent pagination for {resource}")
        page += 1


def normalize(value):
    return " ".join(re.findall(r"[a-z0-9]+", value.lower().replace("&", " and ")))


def address(row):
    street = " ".join(
        WORDS.get(word, word) for word in normalize(row["billing_street"]).split()
    )
    return (
        street,
        normalize(row["billing_city"]),
        row["billing_state"].upper(),
        row["billing_zip"][:5],
    )


def same_phone(a, b):
    digits_a = re.sub(r"\D", "", a.get("phone", ""))
    digits_b = re.sub(r"\D", "", b.get("phone", ""))
    return bool(digits_a) and digits_a == digits_b


def identity(row):
    return address(row)[1:] + (normalize(row["name"]),)


def protected(row):
    return row["lifetime_revenue"] > 0 and row["outstanding_ar"] > 0


def note(row, message):
    return "\n".join(filter(None, (row.get("note"), message)))


def proposal(kind, site, before, evidence, changes=None, target=None, candidates=()):
    item = {
        "kind": kind,
        "site": site,
        "before": before,
        "evidence": evidence,
        "changes": changes or {},
        "target": target,
        "candidates": list(candidates),
    }
    subject = before["account_id"] if before else site["source"]
    key = [kind, subject, site["source"] if site else None, item["changes"], target]
    item["key"] = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:24]
    return item


def plan(roster, accounts, contacts):
    parent, = [r["account_id"] for r in accounts if r["name"] == PARENT_NAME]
    eligible = [
        r for r in accounts
        if r["account_id"] != parent
        and not (
            r["duplicate_of_account"]
            or r["chow_current_account"]
            or "(Parent Account)" in r["name"]
        )
    ]
    active_contacts = collections.Counter(
        contact["account_id"] for contact in contacts if contact["is_active"]
    )
    proposals, findings, seen = [], [], set()

    def flag(row, site, message, candidates=(), kind="Needs review"):
        revised = row["note"] if message in row["note"] else note(row, message)
        if row["status"] != "Needs Review" or row["note"] != revised:
            proposals.append(
                proposal(
                    kind, site, row, message,
                    {"status": "Needs Review", "note": revised},
                    candidates=candidates,
                )
            )

    for site in roster:
        site_address = address(site)
        site_name = normalize(site["name"])
        same = [r for r in eligible if address(r) == site_address]
        named = [r for r in eligible if identity(r) == identity(site)]
        phone_matches = [
            r for r in eligible
            if same_phone(site, r)
            and address(r)[1:3] == site_address[1:3]
            and (address(r)[0] == site_address[0] or normalize(r["name"]) == site_name)
        ]
        exact = [r for r in same if normalize(r["name"]) == site_name]
        name_terms = set(site_name.split()) - {"bellhaven", "at", "of", "the"}
        local_options = [
            r for r in eligible
            if address(r)[1:] == site_address[1:]
            and len(set(normalize(r["name"]).split()) & name_terms) >= 2
        ]

        winner = None
        classification = "Needs review"
        if exact:
            winner = max(
                exact,
                key=lambda r: (
                    protected(r),
                    r["status"] == "Active",
                    r["parent_id"] == parent,
                    r["lifetime_revenue"],
                    same_phone(site, r),
                    active_contacts[r["account_id"]],
                    r["billing_street"] == site["billing_street"],
                    r["account_id"],
                ),
            )
        elif len(same) == 1:
            winner = same[0]
        elif not same and len(phone_matches) == 1:
            winner = phone_matches[0]
        elif not same and len(named) == 1:
            winner = named[0]

        if winner:
            account_id = winner["account_id"]
            seen.update(r["account_id"] for r in same + named)
            seen.add(account_id)

            changes = {}
            if site["name"] != winner["name"]:
                changes["name"] = site["name"]

            zip_only = (
                address(winner)[:3] == site_address[:3]
                and winner["billing_zip"] != site["billing_zip"]
                and same_phone(site, winner)
            )
            if zip_only:
                changes["billing_zip"] = site["billing_zip"]
            if winner["parent_id"] != parent:
                changes["parent_id"] = parent
            if winner["status"] != "Active":
                changes["status"] = "Active"

            if changes:
                classification = kind = "Correct account"
                reason = (
                    "The website and CRM agree on the normalized physical address."
                    if winner in same
                    else "Name and locality agree. The CRM billing address differs."
                )
                if zip_only:
                    reason = (
                        "Street, city, state and phone agree. "
                        "Correct the conflicting ZIP to the published value."
                    )
                if "parent_id" in changes and protected(winner):
                    classification = kind = "Change of ownership"
                    reason += (
                        " Revenue and outstanding AR require a new account. "
                        "The old account gets only the CHOW pointer."
                    )
                    changes = {k: site[k] for k in ("name", *ADDRESS, "care_type")}
                    changes.update(parent_id=parent, status="Active")

                proposals.append(
                    proposal(kind, site, winner, reason, changes, candidates=same)
                )
            else:
                classification = "Confident match"

            if winner not in same and not zip_only and winner["parent_id"] == parent:
                proposals.append(
                    proposal(
                        "Verify billing address", site, winner,
                        "Name and locality agree. Website gives a physical address and CRM "
                        "gives a different billing address. Approve only if the website address "
                        "is confirmed for billing.",
                        {k: site[k] for k in ADDRESS},
                    )
                )

            for other in same:
                if other is winner:
                    continue

                if (
                    other in exact
                    and other["parent_id"] == winner["parent_id"] == parent
                    and other["lifetime_revenue"] == other["outstanding_ar"] == 0
                    and other["status"] == "Active"
                ):
                    reason = (
                        "Same normalized name and physical address under Bellhaven. Keep the "
                        "survivor using billing history, the published phone, active contacts "
                        "and the published address. Contacts stay available on both records."
                    )
                    patch = {
                        "status": "Inactive",
                        "duplicate_of_account": account_id,
                        "note": note(other, reason),
                    }
                    proposals.append(
                        proposal(
                            "Duplicate", site, other, reason, patch,
                            target=account_id, candidates=[winner],
                        )
                    )
                else:
                    flag(
                        other, site,
                        "Shares the published address with the stronger Bellhaven match. "
                        "Confirm whether this is a prior operator, a separate account or a duplicate.",
                        [winner],
                    )

        elif same or named:
            contenders = same or named
            seen.update(r["account_id"] for r in contenders)
            for row in contenders:
                flag(
                    row, site,
                    "Multiple CRM accounts fit the published location. Confirm the current "
                    "account and ownership before changing name or parent.",
                    contenders,
                )
        else:
            classification = "Missing account"
            changes = {k: site[k] for k in ("name", *ADDRESS, "care_type")}
            changes.update(parent_id=parent, status="Active")
            proposals.append(
                proposal(
                    "Create account", site, None,
                    "No CRM facility matches the street and locality or the name and locality. "
                    "Compare any nearby name lookalikes before creating.",
                    changes, candidates=local_options,
                )
            )

        findings.append({
            "site": site,
            "classification": classification,
            "account_id": winner["account_id"] if winner else None,
        })

    for row in eligible:
        if row["parent_id"] == parent and row["account_id"] not in seen and row["status"] != "Inactive":
            neighbors = [
                r for r in eligible if r is not row and address(r) == address(row)
            ]
            reason = (
                "Absent from Bellhaven's complete public roster. "
                "Confirm current ownership before changing the parent."
            )
            if neighbors:
                names = ", ".join(r["name"] for r in neighbors)
                reason += f" Same-address CRM record(s): {names}."
            flag(row, None, reason, neighbors, kind="Absent from website")

    return findings, proposals


def connect():
    conn = sqlite3.connect(DB, timeout=90)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS proposals (
            key TEXT PRIMARY KEY,
            body TEXT NOT NULL,
            state TEXT DEFAULT 'pending',
            decided_at TEXT,
            result TEXT
        );
        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY,
            ran_at TEXT DEFAULT CURRENT_TIMESTAMP,
            findings TEXT,
            accounts INTEGER
        );
    """)
    return conn


def scan():
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        roster = scrape()
        accounts = records()
        findings, proposals = plan(roster, accounts, records("contacts"))

        db.execute("UPDATE proposals SET state='withdrawn' WHERE state='pending'")
        for item in proposals:
            db.execute(
                """INSERT INTO proposals(key, body) VALUES (?, ?)
                   ON CONFLICT(key) DO UPDATE SET body=excluded.body, state='pending'
                   WHERE proposals.state='withdrawn'""",
                (item["key"], json.dumps(item)),
            )
        db.execute(
            "INSERT INTO runs(findings, accounts) VALUES (?, ?)",
            (json.dumps(findings), len(accounts)),
        )
        print(f"{len(roster)} website locations, {len(accounts)} CRM accounts")
        print(dict(db.execute("SELECT state, COUNT(*) FROM proposals GROUP BY state")))


def get_account(account_id):
    row = api("/accounts/" + account_id)
    return row.get("data", row)


def contains(row, patch):
    return all(row.get(k) == value for k, value in patch.items())


def create_once(item, accounts, changes):
    marker = "Bellhaven reconciliation " + item["key"]
    marked = [r for r in accounts if marker in r["note"].splitlines()]
    if marked:
        row, = marked
        if not contains(row, changes):
            raise ValueError("Previously created account changed. Verify the CRM before proceeding.")
        return row["account_id"]

    old_id = (item["before"] or {}).get("account_id")
    if any(
        r["account_id"] != old_id
        and not r["duplicate_of_account"]
        and not r["chow_current_account"]
        and (address(r) == address(changes) or identity(r) == identity(changes))
        for r in accounts
    ):
        raise ValueError("A matching CRM account now exists. Refresh the reconciliation.")

    payload = {k: v for k, v in changes.items() if k in CREATE_FIELDS}
    payload["note"] = marker
    created = api("/accounts", "POST", payload)
    account_id = created.get("data", created)["account_id"]

    if not contains(get_account(account_id), payload):
        raise ValueError("Created account could not be verified.")
    return account_id


def apply(item):
    before = item["before"]
    changes = item["changes"]
    if not before:
        return create_once(item, records(), changes)

    account_id = before["account_id"]
    path = "/accounts/" + account_id
    current = get_account(account_id)
    chow = item["kind"] == "Change of ownership"

    if not chow and contains(current, changes):
        return account_id

    if chow and current["chow_current_account"]:
        target = get_account(current["chow_current_account"])
        marker = "Bellhaven reconciliation " + item["key"]
        if contains(target, changes) and marker in target["note"].splitlines():
            return target["account_id"]

    if any(current[k] != before[k] for k in TRACK):
        raise ValueError("The CRM record changed after review. Run a fresh scan.")

    if item["target"]:
        survivor = get_account(item["target"])
        if (
            survivor["status"] != "Active"
            or survivor["duplicate_of_account"]
            or survivor["parent_id"] != current["parent_id"]
            or address(survivor) != address(current)
            or normalize(survivor["name"]) != normalize(current["name"])
        ):
            raise ValueError("The duplicate survivor changed after review.")

    if "parent_id" in changes and changes["parent_id"] != current["parent_id"]:
        if protected(current) != chow:
            raise ValueError("Live billing data does not permit the reviewed parent change.")

    if chow:
        new_id = create_once(item, records(), changes)
        patch = {"chow_current_account": new_id}
    else:
        new_id = account_id
        patch = changes

    api(path, "PATCH", patch)
    verified = get_account(account_id)
    if not contains(verified, patch):
        raise ValueError("CRM write could not be verified.")

    if chow and any(
        verified[k] != before[k] for k in TRACK if k != "chow_current_account"
    ):
        raise ValueError("Legacy account changed beyond the CHOW pointer. Investigate before retrying.")

    return new_id


def decide(key, decision):
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM proposals WHERE key=?", (key,)).fetchone()
        if not row or row["state"] not in ("pending", "applying"):
            raise ValueError("This proposal is no longer pending.")
        if decision not in ("approved", "rejected"):
            raise ValueError("Unknown decision.")

        if decision == "rejected":
            if row["state"] != "pending":
                raise ValueError("An approved write is already in progress.")
            db.execute(
                "UPDATE proposals SET state='rejected', decided_at=CURRENT_TIMESTAMP WHERE key=?",
                (key,),
            )
            return

        db.execute(
            "UPDATE proposals SET state='applying', decided_at=CURRENT_TIMESTAMP WHERE key=?",
            (key,),
        )

    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM proposals WHERE key=?", (key,)).fetchone()
        if row["state"] == "applying":
            result = apply(json.loads(row["body"]))
            db.execute(
                "UPDATE proposals SET state='approved', result=? WHERE key=?",
                (result, key),
            )


if __name__ == "__main__":
    scan()