# Glint InvoiceDesk: audit and test report

Version 1.5, 16 December 2026.

**Scope:** the whole application. That covers invoice reading, GST checks, PO/GRN three-way matching, debit notes, approval workflow, Tally posting, the web app and its security.

**Expected load:** one server PC on the office network, 5–25 accounts users, a few hundred invoices a month.

## How it was checked

| Method | What it covered |
|---|---|
| Whole-repo code audit (ponytail-audit) | Correctness, races, data loss, dead code |
| Security review (security-reviewer) with bandit and pip-audit scanners, plus a manual review | Login, roles, input handling, cross-site requests, XML, file uploads, dependencies |
| Pre-mortem: "it's 6 months later and it went wrong, why?" (the-fool) | Double payments, wrong debit notes, lockouts, Tally drift |
| Automated tests (test-master): 55 tests in `tests/` | Business rules, Tally, security, error handling |
| Fuzz test | 300 randomly generated invoices with mixed GST, discounts, freight and round-off. Every Tally voucher must balance to the paisa. |
| Stress test (`tools/stress_test.py`) | 300 invoices from 25 simultaneous users; 10 users clicking Approve on the same invoice at once; parallel posting |

## Findings and fixes

| No. | Severity | Finding | Fixed |
|---|---|---|---|
| 1 | High | Two invoices waiting for approval on the same PO line each counted the other as "already billed". Both got a debit note for quantity that was really within the PO. | Only approved/posted invoices, or invoices that arrived earlier, count as billed. Covered by a regression test. |
| 2 | High | Two approvers clicking Approve together could both start posting to Tally. | The approval is now one atomic database update, and posting is serialised. Stress test: 10 simultaneous clicks give 1 approval. |
| 3 | High | The default `admin/admin123` login could ignore the "change password" prompt. | A forced password change now blocks every page until done. Admin password resets are temporary too. |
| 4 | High | No limit on password guesses. | The account locks for 15 minutes after 5 wrong attempts, and failed logins are audited. |
| 5 | Medium | Another website open on the same PC could submit forms using a logged-in user's session (cross-site request forgery). | Form posts from another origin are refused (HTTP 403). Security headers added. |
| 6 | Medium | A typo in an amount (e.g. `20,06O.00`) crashed the save and lost the edits. | Every number is validated, with a plain message. Negative quantities and rates are refused. |
| 7 | Medium | Tally posting used the item name as read from the vendor's PDF. A wrapped table cell ("0Printed Mono Carton…") made posting fail. Found by the tests. | Posting uses the item as named on Glint's own PO. The reader also re-joins wrapped item codes. |
| 8 | Medium | Lines with a discount sent Tally a rate that didn't match the line amount. | The effective rate after discount is sent. Covered by a test. |
| 9 | Medium | Future-dated or unreadable invoice dates passed silently. | Both are held. An invoice dated before its PO is flagged. |
| 10 | Medium | Unknown invoice IDs, the same file uploaded twice at once, and very large uploads all caused server errors. | These now return 404, are stored once, or are refused above 25 MB (50 MB for ERP files). |
| 11 | Medium | An admin could disable or demote the last admin account, locking everyone out. | Blocked. |
| 12 | Low | Tally replies were parsed with Python's standard XML parser. | Switched to the hardened `defusedxml` parser. |
| 13 | Low | A vendor or reference containing `"` broke the duplicate check against Tally. | The app's own duplicate check still applies, and the Tally check is skipped safely. |
| 14 | Low | Posted or rejected invoices could still be edited or rejected through a crafted request. | Locked server-side. |

The scanner warnings below were reviewed and accepted:
- **Listening on all network addresses:** required, so other PCs can connect.
- **"SQL built from strings":** a false positive, because every user value is passed as a parameter.
- **Placeholder `CHANGE-ME`:** this is detected and replaced by `setup.bat`.

No vulnerable dependencies were found.

## Results

* **Automated tests:** 90 passed, 0 failed. These include 12 for the real-world patterns, 8 for captured fields, 6 for the Tally setup page and 9 chaos tests for Tally failing mid-posting.
* **Fuzz test:** 300 out of 300 random vouchers balance exactly.
* **Stress test:** PASS.
  * 300 invoices uploaded by 25 users at once in 12 s.
  * All read and matched in 15 s, while users kept browsing.
  * 1,609 requests with 0 server errors. Median response 311 ms, slowest 1.9 s, under full load on a 2-core machine.
  * 10 simultaneous Approve clicks on the same invoice approved it once.
  * 300 purchase vouchers and 69 debit notes posted in parallel, with 0 duplicates and 0 failures.


## Test on Glint's real documents (v1.1)

**What was tested:** 10 real vendor invoices from December 2026, each with its PO and GRN, 30 scanned PDFs in all. They came from Top Seal, Chintamani, Dattakrupa, Mahalaxmi, Mukhi, Munani, Pragati, Rohan, V S Enterprises and V-Link.

**How:** the AI reader was stood in for by hand transcriptions of each scan, because no API key was available in the test environment. Everything else ran for real: uploads, storage, PDF import of POs and GRNs, matching, GST checks, debit notes, approvals and posting to the mock Tally.

**Gaps found and fixed**

The real data showed things the made-up samples did not:

| Found in | Gap | Fix |
|---|---|---|
| All POs and GRNs | They arrive as scanned PDFs, not Excel; GRNs are scanned sideways or upside down | POs and GRNs are now read by AI, like invoices. The offline reader auto-rotates scans. |
| Top Seal, V S, Mahalaxmi, Chintamani | The PO is quoted as `1381`, `0795` or `0985` instead of `PM/26-27/1381` | PO numbers are normalised and short references are matched. The full number is filled in on the invoice. |
| Top Seal, Dattakrupa, Munani, Chintamani | Item codes differ between the invoice, PO and GRN (`--0007`, `SHRINK-` prefix, `CAPS` vs `CAP`) | Codes are compared without punctuation, and near-identical codes are accepted. |
| Pragati | One PO line billed as two invoice lines; it would have matched the white item instead of the black | Lines for the same item now share their PO line. |
| Mukhi | Five lines that differ only by colour, with a typo ("GREN") | The best overall pairing is chosen by counting matching words, and typos are tolerated. |
| Munani | ₹4,000 freight billed with GST on a PO that says "Delivered at Glint" | Freight is now a taxable charge line, held for confirmation. When released, it posts to Freight Inward. |
| Top Seal | Handwritten bill with the rate quoted per 1,000 | The AI reader converts it to a per-piece rate. |
| Mahalaxmi | Stores booked 496 cartons under OD-1199 while the vendor billed OD-1224 | The hold message names the likely GRN line. |

**Results:** all 10 invoices reached the conclusion an experienced clerk would.

* **8 clean, ready to approve:** Top Seal, Chintamani, Dattakrupa, Mukhi, Pragati, Rohan, V S Enterprises, V-Link.
* **Mahalaxmi, on hold:** the GRN carries the wrong item code, and the vendor billed 2 honeycomb over the PO, so a debit note of ₹16.80 was drafted.
* **Munani, on hold:** freight was billed although the PO terms say "Delivered at Glint".
* **Tally:** all approved invoices posted, and every voucher balanced to the paisa.
* **Duplicates:** 10 users re-uploading the same 10 invoices at once caused no double entries. Exact copies were ignored, and all 10 re-scans were flagged as duplicates.
* **Approval race:** 10 simultaneous approvals of one invoice gave 1 approval and no duplicate in Tally.
* **Informational notes:** the HSN codes on vendor bills often differ from Glint's POs (for example 39232910 against 39269099). These are shown as notes, not holds.

## Changes in v1.5.2: faster Tally mapping page

* **Read once per visit:** the Tally mapping page reads Glint's ledgers and stock items (about 5,000 and 55,000) once per visit instead of twice. It no longer puts all 55,000 item names into the page.
* **Item names checked on save:** a stock-item name typed into Item Mapping is checked against Tally, and the closest names are offered if it's wrong.
* **"Loading…" bar:** shows while a page waits for Tally.
* **Bug fixed:** saving the ledger mapping while Tally was unreachable crashed the page. It now shows a message.

## Changes in v1.5.1: matching how Glint posts in Tally

From a real Glint voucher (Munani MP/1176/26-27):

* **Purchase voucher type:** chosen on the Tally mapping page, which suggests Glint's "PURCHASE GST" automatically.
* **Voucher number:** the supplier's bill number, as Glint's accountant enters it.
* **"Already in Tally?" check:** looks at the voucher number as well as the reference. Bills typed in by hand are found, and never posted twice.
* **Narration in Glint's wording:** "being goods pur agst po no 1358 and inv no MP/1176/26-27".
* **Ledger suggestions:**
  * "-Input" tax ledgers come first.
  * ECL, RCM and output ledgers are never suggested.
  * Old CST/VAT names come last.

## Changes in v1.5

* **Own program window.** Glint InvoiceDesk opens in its own window, with the Glint title and icon, and has no browser around it. The view of a debit note or the Tally XML stays in the window, with a Back link.
* **Supplier name read correctly offline.** The company name is picked out, not the address: correct on all 10 real bills.
* **GST rounded line by line, as on the supplier's bill.** For example ₹968.38 + ₹420.88 = ₹1,389.26, and the round-off is calculated after that.
* **Login fixed as admin / admin123** (since 1.4.1). Every install puts it back, and a Start-menu shortcut resets it.
* **The PO list now counts GRNs** that quote the PO number differently (PO/PM/26-27/0985 for PM/26-27/985).
* **Not yet tested:** the program window on Windows itself. It was built on Linux. If Windows' web engine can't start, the window falls back to an Edge app window, and the reason is written to data\window.log.

## Changes in v1.4: reading without AI

* **Built-in OCR:** RapidOCR runs offline, with its models inside the installer. It replaces the optional Tesseract, which had to be installed separately. Scanned invoices, POs and GRNs are read with no AI key and no internet.
* **Item lines are found by arithmetic** (quantity × rate = amount), so any supplier's layout works. Totals and GST are cross-checked the same way.
* **Glint's own PO and GRN formats** are read, including the GRN printed with one column per item.
* **Pages scanned sideways or upside down** are laid out the right way up.
* **Small print:** a page with no readable item lines is read again at a higher resolution.
* **Matching copes with OCR errors:**
  * words run together ("PVCZIPPERBAGPINK")
  * O and 0, I and 1 confused in codes
  * a GRN item code that couldn't be read at all, matched by its exact quantity
* **Finding stock items in Tally:** by item code when the name differs, accepted only when exactly one item clearly fits.
* **Result on Glint's 30 real documents, offline (no AI):**
  * 97% of checked fields correct. All misses are on the one handwritten bill.
  * Every invoice reached the right status, with the right debit note.
  * All 7 approved invoices posted, and every voucher balances.
* **Handwritten bills** are marked "Needs review" with a plain message, rather than guessed.

## Changes in v1.3: connecting to TallyPrime Gold

* **TallyPrime's documented XML import format** is used for every request, and the company is named on each one.
* **GST details on every voucher:** the supplier's state, GST registration type and place of supply, so Tally's GST reports pick them up.
* **Tally mapping page:**
  * suggests the right purchase, CGST, SGST and IGST ledger for each rate from Glint's own Tally ledgers
  * shows whether the waiting invoices have everything they need in Tally
  * creates missing supplier ledgers (with GSTIN and state) in one click
* **Chaos testing:** Tally closed, Tally slow or cut off, company not open, Tally rejecting a voucher, unreadable replies, retries repeated many times. Every case leaves the invoice safe with a plain reason, and nothing is ever posted twice.
* **Bug fixed:** Tally saves a voucher but its reply is lost. Before, the invoice stayed "Post failed" for good. Now the retry finds the voucher in Tally and marks the invoice Posted against it.
* **Bug fixed:** a supplier or item name containing a double quote produced broken XML for Tally. Quotes are now escaped.
* **Retested:** the real Glint documents (8 out of 8 posted, all vouchers balanced) and 300 invoices from 25 users (0 server errors, 0 duplicates). The security scan and dependency audit are clean.
* **Not yet tested:** a live TallyPrime Gold. Every Tally test here used a stand-in that behaves like Tally. The first run on Glint's PC should use a backup copy of the company (README, section 3).

## Changes in v1.2

* **Packing size** (e.g. "96 PCS x 177 BOX") is captured for every item, by both the AI and the offline reader. It can be corrected by hand, is exported to Excel, and appears under the item on the Tally voucher.
* A **Captured details** panel shows supplier, GST number, invoice number, date, items with packing, quantity and value, CGST, SGST, IGST and total.
* **Settings > Connect to your TallyPrime** sets the Tally PC, port and company without editing files. It tests the connection and lists the companies open in Tally.
* **Retested:** 75 automated tests pass, the real-data run passes (10 out of 10), and the stress test passes with 0 server errors.

## Not checked

* **A real TallyPrime Gold company.** Every test used the bundled mock Tally. Before going live, post 3–5 real invoices to a test company in Tally and compare them with manual entries.
* **The live AI call itself** on these scans. Add the API key and upload the same 30 PDFs to confirm the reader extracts what the hand transcriptions say. Handwritten bills such as Top Seal's are the ones to watch.
* **Excel/CSV exports from the ERP,** if they're used instead of PDFs.
