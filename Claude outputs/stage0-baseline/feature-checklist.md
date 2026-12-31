# Feature checklist, per module (today's app, commit fbbfc32)

Tick each line with the new look, in each role that has it. "Moved" is fine, "gone" is not.
The full list of every visible button, field and table column, screen by screen, is in [control-inventory.md](control-inventory.md).
Picture names in `screens/` start with the module name. `xportal`, `xorders`, `xmods`, `xatt` and `xfix` are extra states.

## Everywhere
- [ ] Signs in once; every module opens without a second sign-in; Home and Sign out work from every page
- [ ] Each person sees only the tiles, screens and buttons they are allowed; "no access" page has Request access
- [ ] "View only" people see the notice and cannot save
- [ ] Timers stay as today: Orders 20 s (stops in a hidden tab, slows to 1 minute when idle), Payments 30 s, VT Decor 30 s, Delegation bell 45 s, and the portal Dashboard's own timer
- [ ] A refresh does not close an open form, clear typed text or untick rows

## Portal: sign-in and Home
- [ ] "Mark attendance" button above sign-in, no sign-in needed
- [ ] Username, password, Sign in; wrong-password message
- [ ] Forced password change (cannot be skipped; Sign out offered)
- [ ] Change password: current, new, repeat, Cancel
- [ ] Home tiles: Dashboard, O2D Portal, Payments, Delegation, Purchase Report, VT Decor, Attendance - Owner, Setup, and any custom links
- [ ] Setup tile shows waiting access requests and new list values
- [ ] Request access: which page, why, Send; list of my requests with status and admin's note

## Dashboard: Overview
- [ ] From / To dates, "Last 30 days", reversed-dates message
- [ ] 11 filters: Stage, Order via, Submission type, Delivery status, Payment status, Ready by, Colour making by, Delivered by, Logged by, Challan / Invoice, Sales / Sales return
- [ ] Tiles and charts; Chart / Table switch; click opens the orders behind it
- [ ] Cancelled orders count opens the list; waiting-orders table; Open link; Download Excel

## Dashboard: All orders
- [ ] Count cards: Open, Total, Active, Archived, In progress, Closed, Photo check (click filters)
- [ ] Find by Sl number (Enter works), all filters, Clear, Hide filters (bar stays pinned)
- [ ] Column sorting, Previous / Next, Export to Excel
- [ ] + Add order; View, Edit, Delete; edit form incl. cancel by delivery status and delete for good (admin or "Manage orders")

## Orders (O2D): eight screens
- [ ] Screen switcher shows only permitted screens; Refresh; search by date and DC/Inv number; date picker; column sorting
- [ ] **Overview:** stage counts that filter; board with 5 stages, "Show more", find an order; Filters; Missing numbers; Reports; Daily delivery reports
- [ ] **Order details:** all fields, document check, photos popup, send reminder with a note
- [ ] **Reminder popup** on the receiving screen: Got it
- [ ] **Reports:** choose several, dates, PDF or Excel, one file each
- [ ] **Daily delivery reports:** choose day, download each, Generate now
- [ ] **Shop:** new order (date, thru, submission type, number, address, advance and paid by, remarks); duplicate and skipped number warnings; Save; edit own order; missing-number strip
- [ ] **Missing number entry form** (shop, godown, dispatch)
- [ ] **Godown:** pending, under processing, sent to dispatch lists; ready by, colour making by, delivery status
- [ ] **Godown Dispatch and Shop Dispatch:** delivery time, status, delivered by, cartage; Porter / Company / Transport details; receiving and payment in Shop Dispatch; photos (file or camera)
- [ ] **Bulk "Mark done":** select rows or all, fill all with the same values, save all or none
- [ ] **Receiving:** date, payment status, amount (÷ 100 note), photo; pending and received lists
- [ ] **Cartage:** dates, delivery boy, Apply, Clear; summary; paid to each person; detail list; edit cartage; 2 PDFs and 2 Excels
- [ ] **Cashier:** summary, "Orders visible to" choice; Confirm with payment and note; correct; Undo
- [ ] Debug info link

## Payments
- [ ] Tabs: Transactions, Regular Expenses, Upload Challan (per permission)
- [ ] Six summary cards; row of list tabs incl. pending, merge from Orders and from VT Decor
- [ ] Search, company, dates, Type, Mode, By, Party, min / max amount, show entries, Clear filters; sorting
- [ ] New entry: date, type, invoice no., amount (÷ 100 note), mode, company, party search, + Party, remarks
- [ ] Approve, Reject, Edit, Delete per right; ⚠ "Order changed" popup: Edit entry, Mark reviewed, Delete entry
- [ ] Merge: company, party, cash / bank split, remarks, Save, Merge; Show merged (last 30 days)
- [ ] PDF and Excel of the filtered list
- [ ] Regular Expenses: summary, balance, dates, Category, Spent by, Entered by, Show; Add expense; Add money; edit, cancel with reason, delete; PDF whole page, Excel, CSV
- [ ] Upload Challan: file, PDF or camera; date, number, note; filters; view, edit, replace, delete

## Delegation
- [ ] Bell with count, list, Mark all read; tab stays in the address (`#tab`) and browser Back works
- [ ] Delegate task (person, task, deadline); My Tasks counts; filter by deadline
- [ ] Mark complete with note, file or camera photo; Approve, Revise, Reject; Revise date with remark; Edit; Delete
- [ ] All Pending; All Tasks (search by name / ID, by task)
- [ ] My Week: person, previous / this / next week, chart, planned percentages, Save
- [ ] Extra work: add (what, hours, date, photo), filter by status and staff, approve or reject
- [ ] Scoreboard columns and numbers
- [ ] My Checklist: By status / Daily-Weekly-Monthly (choice remembered on the device), employee, Done, Not done with reason, Re-open
- [ ] Compliance Calendar: month, person, category, click a day
- [ ] Manage Checklists: new, edit, stop, restart, delete

## Purchase
- [ ] List, search, Godown and Shop totals, filters (place, vendor, dates), refresh
- [ ] New / edit entry: Godown or Shop, vendor suggestions and new vendor, dates, invoice, amount, remarks, photos (gallery or camera)
- [ ] Details popup; photos to PDF; Edit; Delete
- [ ] Report by material received date (PDF)

## VT Decor
- [ ] Tabs: Dashboard, Clients, Completed, Quotations, Site Photos, Staff, GP & Profit, Ledger, Settings (per permission)
- [ ] Dashboard cards open their lists; Refresh; add client
- [ ] Client details: stages, + Payment, + Expense, photos / challans, Party ledger, Revise amount with reason, mark completed, edit and delete payment or expense
- [ ] Clients search and type; Completed search; Quotations search, edit, Approved, Lost, Delete
- [ ] Site Photos filters and large view (Escape closes)
- [ ] Staff cards, a staff member's clients, Back to Team
- [ ] GP: month, year, which sites, staff, Load; Ledger filters, Party ledger PDF, all-clients ledger PDF
- [ ] Settings: stage percentages, Fix Duplicates
- [ ] Staff see only their own clients

## Quotation builder
- [ ] New (automatic number), view, edit; client, phone, address, GST, by; items add / remove; discount % and amount; CGST / SGST; totals
- [ ] Save & Preview; Print / Save PDF; back links

## Attendance: owner
- [ ] Today: counts, list, Refresh, Checkout (manual), Fix, remove punch; Attendance to review
- [ ] Monthly: report for one person (CSV, Excel, PDF); all employees (Excel, PDF, ZIP of PDFs); month and salary together
- [ ] Salary calculator: one person, slip, advance, CSV, Excel, Print slip; team exports
- [ ] Salary amounts; employee PIN; Advance history, add, delete
- [ ] Streak: 1, 2, more or custom days; one person's streak
- [ ] Employees: add, delete, work places, face photos; Holidays

## Attendance: staff check-in (no sign-in)
- [ ] Location check, camera, retake, name list or face, Confirm check-in / check-out, already marked, success page
- [ ] My Salary: name, PIN, wrong PIN, months; Owner Login link
- [ ] No module menu here

## Setup (admin)
- [ ] Members: search, add, edit, reset password (Generate), disable, delete, Add many (upload)
- [ ] Dropdown values: six groups; add, rename, order (drag or arrows), merge, approve, possible duplicates, delete, extra fields
- [ ] Access & permissions: level help, requests waiting, by role, one person, O2D field rules, who sees all orders
- [ ] Weekly off; Module settings; WhatsApp texts and switches (12)
- [ ] Order changes: filters, Show, Check now
- [ ] Data: Import (type, template Excel or CSV, check, errors, import, undo), Export & backup, Clean-up

## Outputs to compare (samples/)
- [ ] 97 sample files: Orders reports, daily reports, cartage, Dashboard Excel, Payments, Purchase, VT Decor ledgers, quotation, Attendance, Setup export and 16 import templates (Excel and CSV)

## Items the Part A journey table in the instructions leaves out
Sales return in Orders; order document check and photo check; daily delivery reports and Generate now; Orders reports as Excel; cartage PDFs and Excels; Payments delete and "Manage" rights, "Show merged"; Regular Expenses edit and delete; Delegation bell, My Week plan, extra-work review, checklist edit / stop / restart; Decor quotation status (Approved, Lost), Site Photos, Fix Duplicates; Attendance fix punch, holidays, work places, face photos, employee PIN; Setup order-changes check, approve new list values, bulk members; view-only people in Payments, Purchase, VT Decor and Orders.
