# Stage 0 report: baseline of today's app

Branch `VT-Revamp`, commit `fbbfc32`. No file in the repo was changed; nothing committed.

## Tests: 442 run, 438 passed, 4 failed, 0 skipped
Run in 7 parallel groups, not as one single run. The 11 browser tests really ran: 8 passed, 3 failed. Each failure came back when its file was run again.

| Test | Why it fails |
|---|---|
| `test_sales_ui.py::test_one_order_through_every_role_screen` | Screen stays on "Saving...". Very likely a real app problem: `app/doc_numbers.py` lines 345 and 348 build a list of every skipped number before keeping 20. The test types a number near 500 million. Measured on smaller numbers only. |
| `test_admin_ui.py::test_admin_filters_bulk_upload_and_undo` | Out of date: looks for a Setup tab "Import", which is now inside Data. |
| `test_missing_numbers_ui.py::test_reports_are_one_multi_select_and_download_one_pdf_each` | Out of date: the reports card is now inside the closed "Filters & reports" panel. |
| `test_attendance_face_check.py::test_the_face_alone_says_who_is_marking_...` | Passes alone, fails with the rest of its file. Likely cause: earlier tests leave people with the same fake face. |

`test_client_feedback.py` has a part that needs `pymupdf`, which is not in `requirements-dev.txt`, so it skips on a normal PC. Browser tests also skip quietly without Playwright.

## What is saved here
- `screens/`: 175 screens, tabs, popups and states, each at 1440 and 390 px (350 pictures)
- `samples/`: 97 PDF, print, Excel, CSV and ZIP files
- `feature-checklist.md`, `control-inventory.md`
- `demo-database.dump`: data behind the main pictures; `demo-database-extras.dump`: with the small changes made for the extra states
- `scripts/`: the scripts used (paths inside point to a temporary folder)

## Problems in today's app
- Sideways page scroll at 390 px: every Orders screen (about 400 to 1,030 px), every Setup tab (373 px), Attendance monthly report (41 px)
- Sort arrows in Orders tables show as a box and "95" (`app/static/sales/index.html` lines 193-195)
- Buttons and rupee amounts break over lines in Cashier and Dispatch; Home shows one giant tile when a person has one module
- No JavaScript or CSP errors on any screen; no failed requests except the wrong-password one made on purpose
- `scripts/seed_delegation_demo.py` fails on a freshly made demo database (older dates missing); worked around in the demo database only

## Where the instructions do not match the code
1. 442 tests, not about 417.
2. Delegation already uses `vt-` class names (`vt-btn`, `vt-ring`, `vt-text-navy`, `vt-tab-active` and more). Shared classes need another prefix, for example `vtu-`.
3. The printed salary slip copies the slip on the screen (`attendance/dashboard.html` lines 1238 and 1664), so restyling the screen slip would change the print.
4. Fonts to stop using: the list leaves out Space Grotesk (Purchase).
5. Not only Orders refreshes itself: Payments, VT Decor and the portal Dashboard do so every 30 seconds, and the Delegation bell every 45. The Orders refresh stops in a hidden tab and slows to one minute when idle.
6. "All tests must pass" and "never edit an existing test" cannot both hold today, because of the four failures.
7. Many features are missing from the Part A journey table; they are listed at the end of the checklist.

Checked and correct: CSP rules, PDF and print places, about 340 inline styles in VT Decor, no `.github` folder, dark mode only in the portal, which modules have browser tests.

## Not checked
- Uploaded photos, challans and photo viewing: Cloudflare storage is not set up here, so those pictures show the "not set up" message
- Real WhatsApp sending, a real phone camera, real face matching, a real printer
- The "Order changed" popup was shown on a demo entry with a hand-set warning, not after a real order change
- Every role: main roles and a view-only person were pictured, not each of the roles on each screen
- The full-size freeze in `doc_numbers.py` was not triggered on purpose
