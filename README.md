# Glint InvoiceDesk

Purchase invoice automation for Glint Cosmetics Pvt Ltd, posting to TallyPrime.

A small web app that runs on one Windows PC (the "server"). Everyone else on the office network uses it in their browser at `http://SERVER-PC-NAME:8080`, so all users see the same invoices, approvals and status.

## What it does

| Step | What happens | Who |
|---|---|---|
| 1. Receipt | Invoices are uploaded in the browser or saved into the shared **Inbox** folder. AI reads vendor, GSTIN, invoice no/date, PO no, items, quantities, rates, taxable value and GST. | Automatic |
| 2. GST check | GSTIN format, check digit, state code, match with the PO vendor, CGST+SGST vs IGST, valid rates, line and total arithmetic. Optional live GST-portal check through a GSP. | Automatic |
| 3–5. PO + GRN three-way match | Each invoice line is matched to the PO line (item code, or HSN + description), then to accepted/rejected GRN quantities, minus quantities already billed on earlier invoices. Problems put the invoice **On hold**. | Automatic |
| 6. Debit notes | Calculated automatically for rejected material billed, shortage, billing above the PO quantity, and rates above the PO rate, with GST. | Automatic |
| 7. Approval | The approver sees one screen showing the invoice PDF, findings, debit note and net payable, and clicks **Approve**. Holds can be overridden with a note, or the invoice rejected. Every action is in the audit trail. | Approver |
| 8. Tally posting | Purchase voucher (vendor, purchase ledger, stock items, qty, rate, GST ledgers, supplier invoice ref) and then the debit note go into TallyPrime. Duplicates are blocked both in the app and by checking Tally first. | Automatic |
| 9. Records | Tally voucher number is stored. Excel reports cover the register, line-wise reconciliation, discrepancies, debit notes and the audit trail. | Automatic |

The accounts team only opens invoices listed under **Needs your attention**.

---

## 1. What you need

* **The server PC**: the Windows 11 PC that stays on during office hours. Turn off sleep: *Settings > System > Power > Screen and sleep > When plugged in, put my device to sleep after: Never*.
* **TallyPrime Gold** open on that PC (or on any PC the server can reach) with the company loaded.
* **Python 3.11+** from <https://www.python.org/downloads/>. On the first installer screen, tick **"Add python.exe to PATH"**.
* **An AI key** (recommended) from <https://console.anthropic.com>. Create an API key and add a little credit. Without a key the app still works, but it reads only clean digital PDFs, and scans need manual entry.
* **ERP exports** of Purchase Orders and GRNs as Excel or CSV (see section 5).

## 2. Install on Windows (once, about 5 minutes)

Run **Glint_InvoiceDesk_Setup_1.5.2.exe** on the PC that runs TallyPrime and click through. The installer:

* installs Python automatically if the PC doesn't have it (internet is needed for that step only)
* installs the app's components from the installer itself, with no download needed
* adds **Glint InvoiceDesk** to the desktop and the Start menu
* starts InvoiceDesk in the background whenever Windows starts
* allows other office PCs through the Windows Firewall

Double-click **Glint InvoiceDesk** to open it in its own program window, with no browser, tabs or address bar. Pages are drawn by Windows' built-in WebView2 engine inside the program. Closing the window doesn't stop it: other office PCs keep using it at `http://<this-PC-name>:8080`.

To upgrade, run a newer installer over the old one. Settings and invoice records are kept. Uninstalling, from Windows Settings > Apps, also keeps the `data` folder and `config.ini`.

To build the installer yourself (on Linux): `bash windows/build_windows.sh`.

## 2b. Manual install (without the installer)

1. Copy the `invoice_automation` folder to the server PC, e.g. `C:\InvoiceAutomation`.
2. Right-click **`setup.bat` > Run as administrator**. This installs everything, creates `config.ini`, and opens the Windows Firewall port so other PCs can connect.
3. Fill in `config.ini` (it opens in Notepad). The minimum is:
   * `[company] gstin`: your GSTIN
   * `[ai] api_key`: your AI key
   * `[tally] company`: the exact company name in Tally
   * `[tally]` ledger names: these must match your Tally ledgers (see section 3)
4. Double-click **`start_server.bat`**. Keep the window open (minimised is fine).
5. Open <http://localhost:8080> and log in as `admin` / `admin123`. This standard login is set again by every install or update. If it is ever changed and forgotten, use **Start menu → Glint InvoiceDesk → Reset admin password**.
6. Go to **Settings**, click **Test Tally connection** and **Test AI connection**, and add a user for each person.
7. Optional: run **`install_autostart.bat`** so the server starts every time Windows logs in.

**Other PCs:** open `http://SERVER-PC-NAME:8080`. The black server window shows the exact address.

## 3. Connect to Glint's TallyPrime (once)

InvoiceDesk posts into **your own TallyPrime Gold**, through Tally's built-in connection on port 9000. No add-on is installed in Tally.

1. **In TallyPrime:** press **F1 (Help)**, then go to **Settings**, then **Connectivity**, then **Client/Server configuration**.
   * Set **TallyPrime acts as** to **Both**.
   * Set **Enable ODBC** to **Yes**.
   * Set **Port** to **9000**.

   Restart Tally, open the Glint company, and keep it open while InvoiceDesk is in use.
2. **In InvoiceDesk:** go to **Settings**, then **Connect to your TallyPrime**.
   * **PC running TallyPrime:** `localhost` if it's the same PC as InvoiceDesk, otherwise that PC's name or IP address, e.g. `192.168.1.20`.
   * **Port:** `9000`.
   * **Company:** click **Test only** first. The companies open in Tally are listed, so pick Glint's.

   Then click **Save and test connection**. It reports how many ledgers and stock items it found.
3. **If Tally is on a different PC,** allow port 9000 in that PC's Windows Firewall.
4. **Open Tally mapping** (admin). The page reads Glint's ledgers straight from Tally:
   * **Which Tally ledgers to post to:** for each GST rate it suggests the purchase, CGST, SGST and IGST ledgers. It goes by the GST rate set on each ledger, or the rate in its name. Check the suggestions and click **Save ledger mapping**. Only names that exist in Tally are accepted.
   * **Ready to post?** lists anything the waiting invoices need that Tally doesn't have yet: a supplier ledger, a GST ledger or a stock item.
   * **Missing suppliers** can be created in Tally from this page with one click (approver). They are created under Sundry Creditors with their GSTIN and state. The group is set in `config.ini [tally] vendor_group`.
5. **Vendors and items:** vendors are found by the GSTIN on their Tally ledger. Items are found by the PO's item code or name. Where names differ, map them once under **Tally mapping**.
6. **Preview first:** on any invoice, **View the Tally XML** shows exactly what will be posted before you approve.
7. **First live test:** in Tally, back up the company, or use a copy of it. Post two or three invoices and open them in Tally (Day Book). Check the party, items, GST and total, then switch to the real company.

The purchase ledgers must have **Inventory values are affected: Yes**, so that items post in item-invoice mode. The Purchase voucher type must be the one Glint already uses. Both names are in `config.ini [tally]`.

## What is captured from each invoice

For each invoice the app captures:

* supplier name, GST number, invoice number and invoice date
* for every item: name, **packing size** (e.g. "96 PCS x 177 BOX"), quantity, rate and value
* taxable value, CGST, SGST, IGST and the invoice total

These appear in the **Captured details** panel at the top of each invoice. The Excel export's **Invoice Lines** sheet has one row per item. Packing is also printed under each item on the Tally voucher.

## 3b. Local AI on the server (optional)

For bills the built-in reader struggles with (messy scans, handwritten bill books), an AI model can run on the
server itself: run the **Glint Local AI setup** (`Glint-LocalAI-Setup.zip`, Install.cmd) once. It installs Ollama
and Google's Gemma 4 in `C:\GlintLocalAI`, listening on 127.0.0.1 only and blocked from the internet.

- InvoiceDesk finds it by itself: **Settings > Local AI on this server** says **Ready**.
- When the built-in reading has problems (no lines, totals that don't add up, a missing GSTIN or bill number),
  the local AI reads the bill again and the better reading is kept. Invoice pages also have
  **Read again with local AI**.
- What it knows about Glint's bills is in `data\local_ai_context.md`; edit it with Notepad.
- InvoiceDesk refuses a `[local_ai] url` that is not this server, so bills never leave it.

## 4. Shared folders

* **Inbox** (`data\inbox`): right-click > *Properties > Sharing > Share* so staff can save or scan invoices into `\\SERVER-PC-NAME\inbox`. If your email can auto-save attachments to a folder (Outlook rules, Gmail desktop tools), point it here for fully hands-off intake. Picked-up files move to `inbox\picked_up`.
* **ERP import** (`data\erp_import`): see below.

Both paths can be changed in `config.ini [paths]`, including to network paths like `\\NAS\Accounts\Inbox`.

## 5. Getting POs and GRNs into the app

There are two ways. Use whichever your ERP makes easiest.

* **PDFs or scans of the PO and GRN** (how Glint's paperwork comes today). Upload them on the **PO & GRN** page, or save them into `data\erp_import`. They are read by the built-in OCR (or by AI, if a key is set). Scans that are sideways or upside down are fine. A file whose name contains "GRN" is treated as a GRN, anything else as a PO, e.g. `PO of Top Seal bill no 550.pdf` and `GRN of Top Seal bill no 550.pdf`.
* **Excel/CSV exports** from the ERP. Save them into `data\erp_import` with a name containing `po` or `grn`, or upload them on the PO & GRN page. Expected columns are in `sample_data\po_template.xlsx` and `grn_template.xlsx`, and common heading variations are recognised automatically. Map unusual headings in `config.ini [erp_columns]`.

After every import, the app **re-checks every waiting invoice**. An invoice on hold for "no goods receipt yet" is released on its own when the GRN arrives. Re-importing the same PO or GRN number replaces it.

**What the matching copes with**, taken from Glint's own vendor bills:
* PO numbers written as `1381`, `0985`, `PM/26-27/985` or `PO/PM/26-27/0985`
* item codes with different punctuation (`FOIL-WAD-105MM--0007`), prefixes (`SHRINK-285 x 440MM…` vs `285 x 440MM…`) or near-misses (`CAPS-24MM-0204` vs `CAP-24MM-0204`)
* one PO line billed as several invoice lines (split pack sizes)
* lines that differ only by colour (`PVC ZIPPER BAG PINK` vs `… Colour - DARK PINK`, typos included)
* handwritten bills, and rates quoted per 1,000
* freight charged with GST, which is held if the PO says "Delivered"
* Stores booking a GRN under the wrong item code (the app names the likely GRN line)

## 6. Daily use

* **Accounts staff:** drop invoices onto the Dashboard, or into the Inbox folder. Then work through **Needs your attention**:
  * *Needs review*: the AI couldn't read something. Fix the fields with the PDF alongside, then **Save corrections and re-check**.
  * *On hold*: GST, PO or GRN problem. Chase the vendor or Stores. After new ERP data arrives it re-checks itself, or click **Re-check**.
  * *Duplicate*: the same vendor GSTIN + invoice no in the same financial year. Reject it.
* **Approver:** open *Awaiting approval*, look at the findings and debit note, then click **Approve**. The invoice and debit note post to Tally straight away (if `auto_post = yes`).
* **Tally post failed:** the reason is shown in plain words (e.g. a missing ledger). Fix it in Tally, then click **Retry posting**.

**Roles:** `accounts` uploads and corrects · `approver` also approves, rejects, overrides and posts · `admin` also manages users and settings.

## 7. Try it safely first (recommended)

This uses a fake Tally so your real books are not touched.

1. In `config.ini` set `[company] gstin = 27AACCG1285E1ZT` (a made-up demo GSTIN), `[tally] port = 9001`, `company = Glint Cosmetics Pvt Ltd`, and `[server] environment = DEMO`.
2. Run `test_with_mock_tally.bat`, then `start_server.bat`.
3. On **PO & GRN**, import `sample_data\po_template.xlsx` and `grn_template.xlsx`.
4. On the Dashboard, drop the three `Invoice_*.pdf` files from `sample_data`. You'll see:
   * **A** (Shree Ganesh Packaging): 200 rejected PET bottles were billed, and caps billed at ₹1.95 against a PO rate of ₹1.85. This creates a debit note of ₹2,643.20 and the invoice goes to approval. Open the debit note and print it for the vendor.
   * **B**: clean, goes straight to approval.
   * **C** (Vasundhara Aromatics): Gujarat, so IGST, with 18% and 5% lines and freight. It goes on hold because the shea butter has no GRN yet. Import `grn_late_delivery.xlsx` and it is released automatically.
5. Approve them. The "Tally" vouchers are saved in `tools\mock_tally_vouchers` for inspection.
6. Afterwards, delete `data\invoices.db` and put your real settings back.

## Automated checks

* `venv\Scripts\python -m pytest tests`: 98 tests covering GST rules, three-way matching, debit notes, Tally posting, the Tally setup page, offline OCR (including a sideways phone photo), security, error handling and the real-world patterns above. They also cover Tally failing mid-posting: Tally closed, Tally saving a voucher but its reply getting lost, the company not open, garbage replies and repeated retries. Run after any change.
* `venv\Scripts\python tools\stress_test.py`: about 1 minute. 300 invoices from 25 simultaneous users, a race on the Approve button, and parallel posting. Prints PASS or FAIL.

See `AUDIT_AND_TEST_REPORT.md` for what was found and fixed.

## 8. Good to know

* **Backups:** the whole system is the `data` folder (`invoices.db` plus the invoice files). Include it in your daily backup.
* **Reading without AI (built in):** with no AI key, InvoiceDesk reads invoices, POs and GRNs itself:
  * **Digital PDFs:** from their text.
  * **Scans and photos:** with its built-in OCR (RapidOCR), which needs no internet and works on sideways or upside-down pages.
  * **Tested on Glint's real documents:**
    * Every field on the 9 printed bills was read correctly, along with all 10 POs and every line of all 10 GRNs.
    * Every invoice reached the right status, and all posted to Tally balanced.
  * **Handwritten bills can't be read reliably.** They are marked "Needs review" so a person types the lines in.
  * **Speed:** about 5 to 15 seconds per scanned page.
* **AI reading (optional):** add an AI key under Settings for handwritten bills. Each invoice is one AI call, typically a few rupees (see console.anthropic.com).
* **Live GSTIN status** (active/cancelled) requires a GSP API subscription (e.g. Masters India, ClearTax, Cygnet). Put its URL and key in `config.ini [gst]`. Without it, every offline check still runs.
* **Tolerances** (rate %, rupee rounding, how strictly descriptions must match) are in `config.ini [matching]`.
* **Auto-approve clean invoices:** `[workflow] auto_approve_clean = yes` posts invoices with zero discrepancies without a click. It is off by default, because the process requires approval.
* After editing `config.ini`, click **Settings > Reload config.ini**. A port change needs a server restart.

## Troubleshooting

| Problem | Fix |
|---|---|
| Other PCs can't open the page | Run `setup.bat` as administrator (firewall rule). Use the PC name or IP shown in the server window. Both PCs must be on the same network. |
| "Cannot reach TallyPrime" | Tally must be open with the company loaded. Check port 9000 (section 3). Click *Settings > Test Tally connection*. |
| "The company ... is not open in TallyPrime" | Open Glint's company in Tally, or correct the company name under **Settings**, then click **Post to Tally** again. |
| "Already in Tally ... Not posted again" | Not an error. Tally already has this voucher, for example because it was saved but its reply was lost, or it was entered by hand. The invoice is marked Posted with that voucher number. Nothing is posted twice. |
| "Ledgers do not exist in Tally" | Create them, or change the names in `config.ini [tally]`. |
| "Stock item not found" | Map it under **Tally Mapping**, or create it in Tally. |
| "No Tally ledger found for vendor" | Add the GSTIN on the vendor's ledger in Tally, or map it under **Tally Mapping**. |
| ERP file not imported | Look in `data\erp_import\failed`. The `.error.txt` file next to it explains why, usually a column heading. |
| Server window closed by mistake | Double-click `start_server.bat` again. |
