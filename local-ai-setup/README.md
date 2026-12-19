# Glint Local AI: setup guide

This puts an AI model on the server that runs InvoiceDesk and TallyPrime. InvoiceDesk uses it when its
built-in reader has trouble with a bill: a messy scan, a handwritten bill book, numbers that don't add up.
Bills are read on the server and never leave it. After the install, the AI is blocked from the internet.

## Install

1. Copy `Glint-LocalAI-Setup.zip` to the server.
2. Right-click the zip, choose **Properties**, tick **Unblock**, click **OK**, then choose **Extract All**.
3. Open the extracted folder and double-click **Install.cmd**. Click **Yes** when Windows asks.
4. Wait for **Finished**. It downloads about 20 GB (Ollama plus the AI model), so allow 30 to 90 minutes.
   If it's interrupted, run Install.cmd again and it carries on where it stopped.
5. In InvoiceDesk, open **Settings**. The **Local AI on this server** box should say **Ready**.

## What it does in InvoiceDesk

- **By itself:** when the built-in reader's result has problems (no item lines, totals that don't add up,
  a missing GSTIN or bill number), the local AI reads the bill again and InvoiceDesk keeps the better reading.
  The invoice says "Read by the local AI on this server".
- **On request:** on any invoice page, click **Read again with local AI**. It takes a minute or two; open the
  invoice again to see the new reading.
- Everything else (PO and GRN matching, GST checks, approval, posting to Tally) works as before.

What the AI knows about Glint's bills (PO number styles, item codes, packing, GST rules) is in
`data\local_ai_context.md` in the InvoiceDesk folder. Edit it with Notepad to teach it a new supplier's layout.

## What gets installed

Everything goes in `C:\GlintLocalAI`: Ollama, the model, logs and a start-up script.

- **Model:** `gemma4:26b` on a server with 32 GB of RAM or more (best quality), otherwise the smaller
  `gemma4:e4b`. Google's Gemma 4, about 18 GB.
- **Memory:** the model loads when a bill needs it (about 20 GB of RAM) and unloads 10 minutes after the last
  bill, so the memory goes back to Tally and Windows the rest of the time.
- **Processor:** it uses 4 cores at below-normal priority, so Tally stays quick. A bill takes about one to
  three minutes on a server without a graphics card.
- **Network:** Ollama only listens on the server itself (127.0.0.1:11434). Firewall rules (group
  "GlintLocalAI") stop every Ollama program from reaching the internet.
- **Start-up:** a scheduled task, **Task Scheduler > GlintLocalAI > GlintLocalAI-Ollama**, runs as SYSTEM at boot.

## Day to day

Open PowerShell with **Run as administrator**, then:

```powershell
cd C:\GlintLocalAI
.\manage.ps1 -Action Status       # running? which model? in memory?
.\manage.ps1 -Action Restart
.\manage.ps1 -Action Logs
.\manage.ps1 -Action Uninstall
```

**Adding a graphics card later:** fit the card, install the NVIDIA driver, then run Install.cmd again.
The AI uses the card automatically and becomes much faster.

## If something goes wrong

| Problem | What to do |
|---|---|
| Install stopped during a download | Run Install.cmd again. It resumes. |
| InvoiceDesk says "Local AI is not running" | Run `.\manage.ps1 -Action Restart`, then check `logs\ollama.log`. |
| The first bill after a quiet spell is slow | Normal: the model loads into memory first (a minute or two). |
| Tally feels slow while a bill is read | In InvoiceDesk's config.ini set `[local_ai] cpu_threads = 2`, then Settings > Reload config.ini. |
| The download fails on a network with a proxy | Run the install from a connection without a proxy, or ask IT to allow `registry.ollama.ai`. |

The full install log is in `C:\GlintLocalAI\logs\install-*.log`.
