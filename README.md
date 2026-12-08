# Overview

/engine handles al the accounting workflows, logistics as well as LLM calls to tag rows and make judgement calls with high confidence.
/portal is the interface accountants use to sign-off.

I split the sytem in two parts to utilize the strength of each language/framework:

- Python: better of LLM calls/orchestraction and document /csv handling
- Typescript/Next.js: Better for front-end web development and ideal for a vercel deployment.

Live link:
https://ua-takehome.vercel.app

Live link with improved UI/UX:

Path to filled workbook:
deliverables/Tidewell_Close_May2026_signed.xlsx

# How to run it

See [RUNNING.md](RUNNING.md).

# How it works

1. Load:
   We get the data drom the workbooks and generated csv files, read each months transactions and starting balances per account. Badly or misformatted rows are quarantined for later human review.

2. Match:
   Using code, we match a payment to bills invoices and payouts by looking at a document number in the bank description and compares the amount againts the document. In this step we also identify and flag duplicates by matching: vendor, amount, recieved date and normalized bill number.

3. Read:
   The goal of this step is to read/identify the vendors and their tag for the payments, card charges, vendor bills. invoices and prepaid items. Here we have a clear split into determinstic doe and LLM judgement. Code is used to recognize KNOWN vendors. We use the LLM for unfamiliar/ambigious rows: the LLM reads the description and relevant client messages and suggests a tag (ex: equipment reapir) and gives a its reasoning. Code is used to verify what the LLM chose.

4. Resolve:

- Use dates to decide the month (For an wholesale item invoiced in April but shipped in May we use the ship date)
- Apply corrections
- Then firm rules
- And then tag defaults
  This will decide how each row is treated in the acounting process. Ex: expense it now, record an asset or liability, match it to an existing bill or invoice, defer it to a later month, or ask the client.

5. Compute:
   Based on how each row was determined to be treated in the step above we will turn those into debit and credit lines. After we have to make sure both sides add up exactly.

6. Month end:
   It get costs that will be in May but are not fully reflected yet (ex: May's electricity bill which will not come until June, using the firm's rule we will use the most recent electricity charge). These unpaid bills and unreflected costs are used to calculate the closing balance.

7. P&L:
   The P&L is built by account totals, and income earned and expenses are used to calculate profit or loss for the month. It uses May's activity and not how much cash is in the bank.

8. Checks:
   Is used to verify that eveything adds up correctly. The totals must match the entries and the uncertain items are flaged for review by the accountant. If something does not match then the month won't be published so incorrect information is never presented.

9. Publish:
   The verified results are sent to the portal interface for accountant review. This is done by writing JSON files in the portal directory with all of the information needed.

# Decisions and trade-offs

1. Only one row per model call:
   Pro:

- One failed row does not affect all other rows
- Each answer is saved separately in engine/cache/may/ so rows can be audited and re-ran.
  Con:
- More expensive (23 calls for $0.33), ata scale it will be a sginificant amount
- More complicated routing and context providing mechanism.

\*I chose this option because accuracy and auditability are more important than cost.

2: Only high confidence gets booked:
Pro:

- The LLM does not assume wrong information without being certain
- Accountant/client does not get wrong books
  Con:
- More review items for the accountant

\*I chose this because having the acountant review more items is less harmfull than having wrong items and entries in the books. With time a production system LLM will learn and imrpove and review items will begin to decrease.

3: Rules and corrections are data: rules and corrections are kept in a JSON as ooposed to hardcoded in the code
Pro:

- It maked the rules and correction easier to change
- it makes the sytem dynamic ofr different clients
  Con:
- It is more complex to implement

\*I chose this because future customizability and less to mantain trumps over a one time complex implementation.

4: Ask Client vs blocking the publish: a person's answer can resolve ambiguity, only a fix can resolve a failure
Pro:

- Clients are only asked real question as opposed to every failure
- Failures block the publishing of a month's books
- The accountant does not review a broken book
  Con:
- One failed row does not allow an acocuntant to review the rest of the books even if he wanted
- Support is needed to fix these issues

\*I chode this because in accounting accuracy should be more important than speed. In a real system, error handling to queue retries for a later time so support does not have to intervene.

# Results

April:
Entries: 67 of 67 source rows match Apr Entries.
P&L: 23 of 23 lines and totals match the Corrected column of Apr P&L.

May:
24 of 24 cases from the plan's table (generated eval set).
I wrote an may_expected.json: 246 of 246 items agree.
8 items were flaged for acountant review.

# Limits and what's next

- New clients with differnt input data may break fixed csv schemas, account mapping or vendor aliases
- For May eval I tested with what I expected is correct and not a verified output
- With more time I would continue improving the UI and make it so May can be ran live from deployed site
