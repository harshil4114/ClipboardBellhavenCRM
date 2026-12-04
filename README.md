# Clipboard Bellhaven CRM reconciliation

This project checks Bellhaven's published community roster against a CRM sandbox.
Python 3.10 or newer is required. The project uses the Python standard library.
This 

## Running the scan and review app

Set `BELLHAVEN_TOKEN` to the candidate API key in your terminal.
Run `python3 reconcile.py` and then `python3 app.py`.
On Windows, use `python` if that is the command installed on your computer.
Open http://127.0.0.1:3000/ to review the queue.

The scan reads the website and CRM and saves proposals locally. The review
page shows the website evidence, the existing account, and the fields that
would change. Approve only when the evidence supports the proposed write.
The application verifies approved writes through the API.

## Matching approach

The scraper checks every directory page and includes community links from
the homepage. Findlay was announced separately, bringing the roster to 35.
The matcher compares normalized street, city, state and ZIP, with names and
phones as supporting evidence. A unique same-address match can support a rename.
Multiple plausible records can be flagged for review. A facility absent from
the complete roster is flagged rather than assigned a new owner on that evidence alone.

## Billing and duplicate decisions

If both lifetime revenue and outstanding AR are positive during a parent change,
approval creates a new account under the correct parent and writes only the
CHOW pointer on the old account. Otherwise, approval can update the existing
parent. For a confirmed duplicate, the losing account is marked Inactive and
linked to the surviving account through `duplicate_of_account`.

Marietta and Tiffin required new accounts and CHOW pointers. Owosso had a
confirmed duplicate. Kettering needed review because multiple candidates shared
the address. The Ashtabula billing-address proposal was rejected because the
published physical address did not establish that its billing PO box was wrong.
Three accounts absent from the website were marked Needs Review.

The original sandbox run had 35 published locations and 121 starting CRM
accounts. It recorded 28 approvals and one rejection. After the approved writes,
the CRM had 127 accounts. Two follow-up runs produced zero pending proposals
using the original decision database.

## Daily scans and decisions

`daily.cron` contains a sample schedule. The scan and app must use the same
persistent `review.sqlite3` file. Decisions are kept by a stable proposal ID
based on the subject and proposed action. The new account's proposal marker
also helps retry a partially completed CHOW without creating another account.

A new local database has no access to rejections saved in a previous database.
Use a separate database for each candidate sandbox. Keep the database and API
key out of GitHub.
