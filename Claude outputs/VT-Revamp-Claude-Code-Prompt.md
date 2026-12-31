# Code Blue (VT) look-and-feel revamp: build instructions

You are working in `D:\o2d-pipeline` on the branch `VT-Revamp`. The client is Vardhman Traders, a paints and hardware trader. The app is live and used every day by shop, godown, dispatch, receiving, cashier and accounts staff.

**Your job:** give every screen of this app the approved new look, without changing what any screen does.

The work has three parts, always in this order:

- **Part A: write the safety tests** on today's app, and switch on CI.
- **Part B: do the revamp**, one module at a time, with the same tests running after each one.
- **Part C: test everything again** and compare it with today's app.

**No screen may be restyled until Part A is approved.**

**The approved look** is the file `VT-Orders-Approved-Look.html`, in the same folder as this document. Open it in a browser before you write anything. The switch at the bottom changes between "Your current look" and "Improved look". "Improved look" is approved for the Orders screens. Every other module must look like it belongs to the same app.

If that file is missing, stop and ask for it. Do not guess the design. Do not commit that file or this document unless asked.

---

## 1. Rules that cannot be broken

1. **Look only.** No change to business logic, calculations, validation, permissions, saved values, API routes, request bodies, SQL, migrations, WhatsApp messages, scheduled jobs, or the vault export and delete feature.
2. **Do not edit any file in `app/` that ends in `.py`, any file in `migrations/`, `render.yaml`, or `requirements*.txt`.** If you believe such a change is needed, stop, explain why, and wait. New test files and new test scripts are allowed.
3. **Keep every element `id`, `name`, `data-*` attribute, `onclick` handler, function name and form field.** The page scripts and tests find things by these. You may add classes, wrappers and new elements. You may move an element if its id, events and form stay the same.
4. **Keep every feature.** Every button, filter, column, export, popup, message and link that exists today must still be reachable, for every role. Moving something is allowed. Removing something is not.
5. **Do not edit an existing test, or a Part A test once it is approved.** If a test fails, your change is wrong, not the test. Never delete, skip, loosen or add retries to a test to make it pass. If you think a test truly has to change, stop and ask.
6. **Do not copy the script from the approved-look file into the app.** It has a mock server (`window.VT` with fake data), replaces `window.confirm`, `prompt` and `alert`, and wraps app functions such as `refreshCurrent`. It is a reference for look and behaviour only. Its CSS is a good starting point.
7. **No new framework, build step, package or CDN.** Plain CSS and plain JavaScript, served from `app/static`.
8. **Work only on `VT-Revamp`.** Do not merge, push or open a pull request unless asked. Make one commit per stage. (Stage 2 needs a push to switch on CI. Ask first.)
9. **Work only against the local test database.** Never use a `DATABASE_URL` that points to Render.
10. **Stop after each stage** in section 7, show the result, and wait for approval.

---

## 2. Facts about this code that will catch you out

I checked these in the code. Confirm each one yourself before relying on it.

### Browser security rules (CSP, in `app/main.py`)
| Path | What is allowed |
|---|---|
| `/` (portal: login, home, Dashboard, Setup) | Only CSS and JS **files** from this app. **No inline `<style>`, no inline `<script>`, no `style="..."` in HTML or `innerHTML`.** The `h()` helper in `portal.js` is safe because it sets `el.style.cssText`. |
| `/sales` (Orders) | Inline CSS and JS allowed. **No outside fonts or stylesheets.** |
| `/payments`, `/delegation`, `/purchase`, `/decor`, `/attendance` | Inline allowed. Google Fonts and cdnjs stylesheets allowed. |

So all shared styles and scripts must be separate files. Never loosen the CSP.

### PDF and print output
These parts copy or draw the page, so a restyle can silently spoil a document the client sends out:
- `payments/index.html`: `expExportPdf()` clones the live expense page, **removes all ids**, and draws it with html2canvas. `exportFilteredPDF()` builds its own page.
- `decor/index.html`: the party ledger PDF, using jsPDF with html2canvas.
- `decor/quotation.html`: the customer quotation, printed on A4 (`@media print`, `#qSheet`).
- `attendance/dashboard.html`: printing of reports and salary slips (`@media print`, `body.print-rep`, `body.print-sal`).
- `purchase/index.html`: two PDFs made directly with jsPDF.

**Do not change the look of any PDF, print or Excel output.** Put the new styles inside `@media screen` wherever a page can be printed. **Do not use `color-mix()`, `oklch()` or `lab()` in any shared CSS or in the Payments and VT Decor CSS**, because html2canvas can fail on them. The approved-look file uses `color-mix()`; replace it with fixed colours.

### Same class names, different meanings
`.card`, `.btn`, `.grid`, `.tabs`, `.tab`, `.topbar`, `.pill`, `.panel` and `.field` exist in several modules with different rules. Shared component classes must have a `vt-` prefix. Overrides for one module must be limited to that module.

### Delegation uses Tailwind in the browser
`vendor/tailwind.js` creates its styles while the page runs, and the scripts switch classes such as `hidden` and `vt-tab-active`. Do not remove it. Your CSS must never beat `.hidden`.

### Orders refreshes itself every 20 seconds
- Tables and the board are redrawn, so any decoration you add must be added again after each redraw, without duplicates.
- A redraw must not close an open form, clear typed text, or untick selected orders more than it does today.
- `sales/table-sort.js` lets people sort by a column. It reads the cell's `textContent`, so **do not put extra text such as "3 days" inside a date, number or amount cell** in a way that breaks sorting. Show the age through a `data-` attribute and CSS `::after`, or in a separate non-sorted element. Dates must still sort correctly. Test this.

### Tests that limit the design
Read all of these before you start: `tests/test_access_ui.py`, `test_admin_ui.py`, `test_client_feedback_ui.py`, `test_missing_numbers_ui.py`, `test_sales_ui.py`, `test_dashboard_batch.py`, `test_modules.py`, `test_change_list.py`, `test_manage_rights_and_removal.py`. In particular:
- The blue header is the **same height** on the portal and on Orders (within 1 px).
- `#homeBtn` and `#backToPortalBtn` must stay **visible and clickable**, and the second must be under 44 px high.
- Home keeps `.app-tile` tiles at least 180 px wide, with `#tileDashboard`, `#tileO2d` and `#tileSetup`, and the words "O2D Portal".
- `.module-tabs .subtab` must contain exactly the current names, in the current order.
- In All orders, `#orderFilters` stays pinned between 100 and 140 px from the top, with the table header under it.
- In each pending list, the **first button in the row** opens that order.
- Tests fill hidden choices with `select_option`. So where buttons replace a dropdown, the real `<select>` must stay in the page, enabled, and at least 1 px in size. Never use `display:none` on it.
- `to_have_text` also reads hidden text. Do not keep a second, hidden copy of a label.

### CI is not running today
The CI files are in `ci_to_install/`. I found no `.github/workflows` folder in any branch of the local copy, so nothing is tested automatically on GitHub, and nothing blocks a changed test. Part A fixes this.

### What today's tests cover
There are about 417 tests, mostly of the API. The browser tests open the portal, Orders, Dashboard and Setup. **Payments, Delegation, VT Decor and Attendance have no browser test at all, and Purchase has one small one.** A restyle could break those screens and every test would still pass.

### Typed amounts
Some amounts are saved as the typed value divided by 100 (see "saved ÷ 100" in Payments, and the receiving and advance amounts in Orders). This is intended. Do not "correct" it, and keep the note where it is shown.

---

## 3. The approved design

### Colours
| Use | Value |
|---|---|
| Header and main button | `linear-gradient(135deg, #10263d 0%, #1c4f82 55%, #2f6fed 100%)` |
| Navy text and headings | `#10263d` |
| Selected choice, secondary blue | `#1c4f82` |
| Action blue, focus, active tab line | `#2f6fed` |
| Page background | `#f3f6fb` |
| Card | `#ffffff`, border `#e1e8f1` |
| Input border | `#cfdae8` |
| Body text | `#17222f` |
| Quiet text | `#5a677b` |
| Quiet chip | background `#e9eff8`, text `#1c4f82` |
| Late or error | background `#fbe3e2`, text `#b3261e` |
| Waiting or warning | background `#fdf0d3`, text `#7c5300` |
| Missing-number strip | background `#fff8e6`, border `#f0dcab`, text `#6b4a05` |

Stage colours stay as they are: godown `#c98a12`, dispatch `#2563eb`, receiving `#7c3aed`, closed `#1f9d55`, cancelled `#d8433f`. Icon tiles: godown `#c98a12`, dispatch `#1a8f65`, receiving `#7c3aed`, cartage `#c2410c`, cashier `#0f766e`, everything else the header gradient.

**Colour carries meaning only.** Use it for stage, late, error, success and the main action. Remove the separate brand colours each module has today: purple in Delegation, indigo in VT Decor, green and purple in Purchase.

### Type, spacing and shape
- Font everywhere: `'Segoe UI', 'Segoe UI Variable Text', system-ui, Roboto, Arial, sans-serif`. Stop using Inter, Fraunces, Poppins, Cormorant Garamond, DM Sans and Plus Jakarta Sans **on screen**. Keep a font where printed or PDF output needs it.
- Page heading 26 px, weight 600. Card heading 17 px, weight 600. Body and tables 14 px. Form inputs 15 px (16 px on phones, so iPhones do not zoom). Nothing below 12 px.
- Weights 400 and 600. Sentence case. No all-capital labels.
- Card corners 14 px, inputs and buttons 10 px, side form 18 px on its left corners. Cards have a border and no shadow.
- Page width 1320 px at most, with 22 px side padding (14 px on phones).
- Light look only. The portal turns dark today when the computer is in dark mode, but the other modules do not. Remove that so the whole app matches.

### Icons
Use simple line icons (24 px box, 1.9 stroke, round ends), drawn as SVG in the code. Replace decorative emoji in headings, tabs and tiles. Keep an emoji or symbol where a test checks the exact text, for example "⬇ Download 3 reports". Every icon-only button needs an `aria-label`.

### Shared parts
1. **Header (64 px, gradient).** From the left: VT badge and "Code Blue", the module menu, the person's name, Refresh where the page has it, and Sign out. The current module is a white pill. "Back to Portal" and "Home" become a menu item called Home, keeping their ids.
2. **Tab row (white, sticky).** The screens of the current module. The active tab has a 3 px blue line. Tabs may show a count of waiting work. The count is red if some of it is late.
3. **Page heading.** Title, one short plain sentence, and the page's main action on the right.
4. **Number strip.** One white card divided into cells, with a large number, a label and a thin colour line on top. Cells that filter the list today must still do so.
5. **List card.** Icon tile, title and count, then the table edge to edge. Header row `#f7f9fc`, row height about 52 px, light blue on hover, the bill number in bold, the action button on the right.
6. **Buttons.** One gradient button for the main action on a screen. Solid blue for the action in a row. White with a border for everything else. Say what the button does: **Prepare**, **Dispatch**, **Receive**, **Confirm**. Use "Edit" only for real editing. At least 40 px high, and 44 px on phones.
7. **Choice buttons.** A dropdown with six choices or fewer is shown as buttons. The real `<select>` stays behind it and holds the value. Picking a button sets the select and fires its `change` event. If code changes, disables or refills the select, the buttons follow. With seven or more choices, keep the dropdown.
8. **Side form.** Editing opens in a panel on the right (480 px; full width on phones) over a dimmed page, so the person keeps their place in the list. It closes with X, Cancel, Escape or a click outside. If something was typed, ask before closing by Escape or a click outside. Save and Cancel stay visible at the bottom. Focus moves into the panel and returns to the same row afterwards.
9. **Popup.** 18 px corners, a clear title, and an X at the top right.
10. **Message after saving.** A short dark message at the bottom, for example "Order updated". Show it only after the server confirms the save. Errors stay next to the form, using the server's own words.
11. **Empty list.** One plain sentence saying there is nothing waiting.
12. **Phones (760 px and below).** Each table row becomes a card with "label: value" lines and a full-width action button. The menu and the tabs scroll sideways. The page itself never scrolls sideways. Very wide report tables may scroll inside their own box.

### Words
Keep the current names of screens, stages, columns, fields and messages, including the Hindi and Hinglish ones. Staff know them. The approved-look file shortens a few (for example "Being prepared" for "Under processing (godown)"). **Keep the app's current wording there.**

### Quality
Text contrast at least 4.5 to 1, visible keyboard focus, labels on all inputs, and respect for reduced motion.

---

## 4. How to build it

Suggested files:

```
app/static/ui/theme.css        colours, type, shared vt- parts
app/static/ui/shell.js         header menu, tab row, saved message, choice buttons, side form, phone tables
app/static/ui/icons.js         the line icons
app/static/ui/<module>.css     changes for one module only
```

- Load these in each page's `<head>` after its own styles.
- Put a class such as `vt-ui` on `<html>` of each finished page, and start every rule from it. Removing that class must bring back the old look. This is the quick way back if something goes wrong.
- `shell.js` only improves the page. If it fails or loads late, the page must still work.
- React to the page's own redraws with one `MutationObserver` per list, or a small call at the end of the existing draw function. Do not poll with short timers, and do not wrap the save or load functions.
- Do not put user-entered text into `innerHTML`. Use `textContent`.

### The module menu
- Build it from what `/auth/me` already returns: `role`, `pages`, `o2d_views` and `modules`. **Never show a module the person cannot open today.** Follow the same rules as `showPortal()` in `portal.js`: Dashboard needs a dashboard page, Setup is for admin only, Orders needs at least one `o2d_views` entry.
- Dashboard and Setup live inside the portal page and have no address today. Add simple links (`/#dashboard`, `/#setup`) that `portal.js` reads after sign-in, using the same permission checks. A forced password change must still come first.
- Custom links that an admin has added stay on Home.
- "Change password" must stay easy to find. "Sign out" must do exactly what it does today on each page.
- `modules/api.js` adds its own Home button on module pages. Show only one Home in the end.
- **Do not add the menu to the staff check-in page** `/attendance/`. It opens without sign-in (`VT_PUBLIC_PAGE`).

### Tab counts in Orders
- Use only the read routes that exist today, and only for screens this person may open.
- Load counts when the page opens and after a save. **Do not load them in the 20-second refresh.** The server is small and many counters stay open all day.
- If a count cannot be loaded, show the tab without a number.

---

## 5. Part A: the safety tests

The aim: if the revamp breaks something people use, a test must fail.

### Rules for these tests
- Write them against **today's app**. They must pass before any screen changes.
- They must survive a redesign. Find things by `id`, form field, record or request. **Never** by colour, position, size, emoji, CSS class made only for looks, or words such as "Edit" that will change.
- Go straight to a page's address (for example `/payments/`), not through a Home tile or a menu.
- Set a dropdown through its real `<select>`.
- Steps that may truly change with the layout, such as "open the New Entry form", go in one small file, `tests/ui_steps.py`. During Part B, **that file is the only test file that may change**. List each change in the stage report. It may hold steps only, never checks.
- Use the throwaway test database from `tests/conftest.py`. Create the test's own records, and do not depend on the order in which tests run. Fix the date where the result depends on "today".
- No real WhatsApp, Cloudflare or outside calls. Use the fakes the current tests use.
- No fixed waiting times. Wait for something to happen.

### The checks

**A1. Page contract.** For every page, record all ids, form field names, `onclick` handlers, the functions they call, and the server functions the page calls. Save this as files in `tests/ui_contract/`. The test fails if anything recorded is missing later. New items are fine. Parts drawn by script (the portal, tables, popups) must be recorded in the browser, for each role.

**A2. Journeys.** For each item in the list below, a browser test does the work as a user would and checks two things:
1. the request sent to the server (method, address and body) is the same as recorded from today's app;
2. the record read back from the server or database is correct.

**A3. Who can see and do what.** For every role, a view-only person and a person with no access: which modules, tabs and buttons they get. Also check that the server still refuses what it refuses today.

**A4. PDF, print and Excel.** For every download and print view: the file opens, has the same number of pages, and has the same text and numbers. For picture-type PDFs (Regular Expenses and the VT Decor ledger), compare an image of each page with one made from today's app **on the same machine**, and check that no page is blank. Fonts differ between Windows and Linux, so never compare images made on different machines.

**A5. No hidden errors.** On every screen, for every role: no JavaScript error, no blocked file or style (CSP), and no failed request, except those a test causes on purpose.

**A6. Server load.** Record how many requests each page makes when it opens, and during one minute of doing nothing. This must not go up during the revamp, except the few allowed for the menu and tab counts when a page opens.

**A7. Only screen files changed.** A check that compares with the starting point and fails if any file changed other than those in `app/static`, tests, test scripts and `.github`. It must also fail if `app/static/vendor/`, the vault pages or `#qSheet` in the quotation page changed.

### Journeys that must be covered

| Area | Must work |
|---|---|
| Sign-in | Correct and wrong password, forced password change, request access and approval, sign out, session expired, returning to the portal from every module |
| Orders | New order by Challan, Invoice and Cancelled; duplicate and skipped bill number warnings; edit; advance and its lock; godown, shop dispatch, godown dispatch, receiving and cashier through to closed; Porter and Transport details; bulk "Mark done", where all are saved or none; missing numbers entered and closed; reminders sent and accepted; search; column sorting; cashier confirm, correct and undo; cartage edit and filters; an open form and ticked rows during the 20-second refresh |
| Dashboard | Filters, reversed dates, opening details, All orders search, edit, delete, Excel |
| Setup | Members, dropdown values with order and merge, access rights by role and by person, weekly off, module settings, WhatsApp texts, order changes, import with errors and undo |
| Payments | New entry of each type and mode, party search and new party, ÷ 100 amounts, approve and reject, edit, merge from Orders and VT Decor, "order changed" warning, all filters and sorting, Regular Expenses add, top-up, balance and cancel, challan upload and edit, PDF, Excel and CSV |
| Delegation | Assign, complete with photo, review accept and return, edit, revise the date, My Week, extra work, scoreboard numbers, notifications, checklist create, done, not done and calendar |
| Purchase | Add, edit, delete, vendor search and new vendor, photos to PDF, filters, Godown and Shop totals, date report |
| VT Decor | Add client, payment, expense, revise contract, complete, photos and challans, staff view, GP, ledger, settings |
| Quotation | New, save, view, edit, totals, print |
| Attendance, staff | Name choice, check-in, check-out, already marked, salary by PIN, wrong PIN, closed page. Use the browser's fake camera and a fixed location |
| Attendance, owner | Today, review list, monthly report, salary, advance, streak, employees, exports |

Compare this table with the code. Add what is missing, and tell me what you added.

### Prove that the tests work
A test that never fails protects nothing. After writing them, break today's app on purpose, one thing at a time, and confirm that a test fails each time. Do at least two breaks per module, for example: rename an id, remove an `onclick`, stop a dropdown's `change` event, hide a button from a role, send an amount without ÷ 100, blank a PDF page, close an open form on refresh. Undo every break, and show me the table of what you broke and which test caught it. If nothing caught it, write a better test.

Then run the whole suite three times in a row. All three must pass.

### Switch on CI
1. Copy the two files from `ci_to_install/` to `.github/workflows/`, and add `VT-Revamp` to the branches in `ci.yml` that run on push.
2. **A skipped browser test must fail CI.** Today these tests skip quietly when the browser is missing.
3. Add a job that compares the tests with the starting point, so that any changed or removed test shows as failed. `scripts/test_change_report.py` can already do the comparison. Only `tests/ui_steps.py` may differ. The existing report job runs only on pull requests.
4. Run A7 as its own job.
5. Keep screenshots and the Playwright trace of failed tests, using only made-up data.
6. If an old check fails on its first run (lint, secrets or tests), **report it. Do not switch it off.** If the secret scan finds a real password or key, stop and tell me at once, without printing it.
7. Ask me before you push. Then show me the green result from GitHub, not only from this computer.
8. Tell me the exact names of the checks, so I can make them required in GitHub.

### Freeze
When I approve Part A, commit it and create the tag `before-revamp` on that commit. Everything later is compared with this tag. If the tag must be on GitHub for CI, ask me before pushing it.

---

## 6. Part B: what to do on each screen

First list every screen, tab, popup, filter, button and export that exists in the module. Use that list as your checklist. The notes below are guidance, not the full list.

**Login, change password, request access** (`portal.js`, `portal.css`)
Keep the large "Mark attendance" button above the sign-in form; staff depend on it. Same fields and messages.

**Home** (`portal.js`)
Keep the tiles, with line icons in gradient squares. Show waiting work, such as access requests, as a count on the tile.

**Dashboard: Overview and All orders** (`portal.js`, `portal-tools.js`)
Put the two rows of filters into one tidy bar, with the less-used filters behind "More filters". Any filter that is switched on must be visible as a chip with an X. Filters that the tests expect to see must stay visible. Bring the charts and tiles into the new colours. Keep every click that opens details.

**Orders: all eight views** (`sales/index.html`)
Match the approved look. Also restyle what it does not show fully: filters and reports, daily reports, missing numbers and its entry form, bulk "Mark done", order details with document check and photos, reminders, search results, the date picker, view-only mode, and the "no access" page.

**Setup: all eight tabs** (`portal.js`, `portal-tools.js`)
Members, Dropdown values, Access & permissions, Weekly off, Module settings, WhatsApp, Order changes, Data. Mostly tables and forms. Make rights easy to read: who has access, and to what. Do not change how any right works.

**Payments** (`payments/index.html`)
Transactions, Merge lists, Regular Expenses, Upload Challan. The table is crowded and columns get cut off. Give Party and Amount the space, right-align amounts, and move less-used details into a second line or the details view. **No column may disappear.** The New Entry form opens as a side form.

**Delegation** (`delegation/index.html`)
My Tasks, All Pending, All Tasks, My Week, Extra Work, Scoreboard, My Checklist, Compliance Calendar, Manage Checklists, notifications. Replace purple with the shared colours, in the charts too. Overdue tasks are easy to see.

**Purchase** (`purchase/index.html`)
Same list and side form. Keep Godown and Shop clearly different by name and icon, not by a full colour theme. Photos, camera and PDF work as today.

**VT Decor** (`decor/index.html`)
Dashboard, Clients, Completed, Quotations, Site Photos, Staff, GP & Profit, Ledger, Settings. This page has about 340 inline styles, many of them written by scripts. Replace the ones used on screen with classes. **Do not touch the inline styles in the ledger PDF code.**

**Quotation** (`decor/quotation.html`)
Restyle only the builder form around the sheet. `#qSheet` and the printed quotation stay exactly the same.

**Attendance, owner** (`attendance/dashboard.html`)
Today, Monthly, Salary, Advance, Streak, Employees. Do not touch salary rules, the salary slip or printed reports.

**Attendance, staff check-in** (`attendance/index.html`)
Used on phones, often in a hurry, and without sign-in. Large buttons and few words. Restyle only: do not change the camera, face check, location, device id or PIN steps.

**Do not touch:** `app/vault_export_page.html`, `app/vault_delete_page.html`, the secret key sequence at the end of `portal.js`, and `app/static/vendor/`.

---

## 7. Stages

Do one stage at a time. Stop at the end of each and wait for "go ahead".

### Part A: safety tests (no design work)

**Stage 0: baseline**
1. Read `DEVELOPMENT.md`. Start the app locally with demo data.
2. Run the full test suite, including the browser tests. Check that the browser tests really ran. Write down passed, failed and skipped. If something already fails, tell me before going on.
3. Take "before" screenshots of every screen, tab and popup, at 1440 px and 390 px wide.
4. Save one sample of every PDF, print view and Excel file.
5. Write the checklist of all features per module.
6. Tell me anything in this document that does not match the code.

**Stage 1:** write the safety tests (section 5) and prove that they work. Go module by module and commit after each. Start with Payments and Orders, where a mistake costs money.
**Stage 2:** switch on CI, get it green, then freeze.

### Part B: revamp

**Stage 3:** shared files, module menu, login, change password, Home
**Stage 4:** Orders, all eight views
**Stage 5:** Dashboard and All orders
**Stage 6:** Payments
**Stage 7:** Delegation
**Stage 8:** Purchase
**Stage 9:** VT Decor and the quotation builder
**Stage 10:** Attendance, owner and staff
**Stage 11:** Setup

After **every** stage run the **whole** suite, not only the tests of that module.

### Part C: test again

**Stage 12**
1. Run the full suite three times on this computer and once on GitHub.
2. Compare with the tag `before-revamp`: no test removed, loosened or skipped. Only `tests/ui_steps.py` may differ; show me its full diff.
3. Repeat the "break it on purpose" check for at least one item per module on the new screens.
4. Compare every PDF, print view and Excel file with the Stage 0 samples.
5. Go through the whole feature checklist by hand, in each role.
6. Remove the `vt-ui` class on each page once, and confirm that the old look returns and still works.
7. Give me the list of what automatic tests cannot prove, for a person to try before going live: a real phone camera, face check and location, an iPhone and an older Android phone, a real printer, a real WhatsApp message, and photo upload to Cloudflare.
8. Tell me plainly whether you recommend going live, and what risk is left.

### Finished means, for every stage
The design points apply from Stage 3 on.
- [ ] All tests pass, old and new, with none edited, removed or skipped (from Stage 3 on, only `tests/ui_steps.py` may differ).
- [ ] From Stage 3 on, `git diff --stat before-revamp` shows only files in `app/static` and test files. In Part A, nothing in `app/` changes.
- [ ] Every item on the module's checklist was opened and used with the new look, not just viewed.
- [ ] Saving was tested by reading the saved record back. The request sent to the server is the same as before for the same input.
- [ ] Tested as admin, as each role that uses the module, and as a view-only person.
- [ ] PDF, print and Excel output match the Stage 0 samples.
- [ ] No errors in the browser console, and no CSP errors.
- [ ] No sideways page scroll at 1440, 1280, 1024, 768 and 390 px.
- [ ] Usable with the keyboard only.

### What to show me at the end of each stage
1. Before and after screenshots, desktop and phone.
2. Files changed, and why.
3. Test results: passed, failed, skipped.
4. Anything you moved, and where it is now.
5. Anything you could not check. Say it plainly.

During Part B, also add browser tests in new files for the new parts: the menu shows only permitted modules for each role, choice buttons save the same value as the dropdown, and the side form opens, saves and closes.

---

## 8. Decisions

**Already decided**
- Only the look changes. No new features such as product lists, stock or purchase orders.
- The approved Orders look is the standard for the whole app.

**Not decided: use the default and remind me in the Stage 2 and Stage 4 reports**

1. **Order of cards on the Orders board.** The approved look puts the oldest order first. The app today puts the **smallest bill number first**, and `test_dashboard_batch.py` checks that the server sends them that way. *Default: keep the current order, and show the age on each card.*
2. **When an order is "late".** The approved look marks an order late 3 days after its order date. The app has no such rule today. *Default: show the age ("2 days") on open orders, amber at 2 days and red from 3 days. Keep the number in one place so it is easy to change.*
3. **Late counts on the board.** The server sends only the newest 25 orders of each stage, so older orders may be missing from the page. *Default: show "2 late" only when all orders of that stage are loaded. Otherwise show no late count. Never show a number that may be wrong. A correct count for long lists needs a small server change, which needs my approval first.*
4. **Customer name on cards.** The approved look shows a customer name and then an area. The app has one address field, and it may hold only an area. *Default: show the address exactly as saved, as the card title. Do not split it. If it is empty, show the bill number.*

---

Start with Stage 0 now. Do not change any file in `app/` during Part A, except the temporary breaks in Stage 1, which must all be undone.
