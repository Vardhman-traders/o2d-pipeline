# Encrypted export and the guarded delete

Two optional features, both OFF unless switched on, both behind the same lock (admin sign-in + export password + one-time authenticator code):

1. **Encrypted export** (`app/vault_export.py`): turns orders, payments, expenses, purchases, VT Decor, the customer/reference lists and
   their photos into encrypted files that only an offline key can open. This server only holds the public key, so it cannot read them.
2. **Guarded delete** (`app/vault_delete.py`, `app/vault_finished.py`): removes **finished, old** records (and their stored photos) from THIS server,
   but only after they were exported, uploaded, checked and confirmed. It is meant to be repeated: every round takes what has become finished since.

## Switching them on (environment variables)
| Variable | Meaning |
|---|---|
| `VAULT_EXPORT_ENABLED=1` | mounts the export routes (`/admin/vault/page`). Needs the four below. |
| `VAULT_PUBLIC_KEY` | base64 of the 65-byte public key. The private key is never here. |
| `VAULT_EXPORT_PASSWORD_HASH` | bcrypt hash of the export password (kept in the environment, not the database). |
| `VAULT_EXPORT_TOTP_SECRET` | base32 secret of the authenticator app used for the code. |
| `VAULT_FINGERPRINT_KEY` | 32+ character secret for the row fingerprints; keep it the same for every export. |
| `VAULT_OPEN_KEYS` | optional: a secret key sequence (6 to 64 characters). An admin types it on the home screen and presses Enter to open the export page, instead of keeping a bookmark. Only the server knows it. |
| `VAULT_DELETE_ENABLED=1` | a SEPARATE switch that also mounts the delete routes (`/admin/vault/delete/page`). |
| `VAULT_KEEP_DAYS` | how many days a finished record stays here after its last activity (default and minimum 30). |
| `VAULT_DELETE_COOLING_HOURS` | wait between a preview and the delete (default 24; 0 only for tests). |

Turn both on for the work window only, then remove them. With them off, none of these routes exist.

## One round
Export (normal, with photos) -> upload to the Vault -> validate there -> confirm the batch here -> preview -> wait 24 h -> delete. Repeat when you like.
**Update the Vault site before the first export that follows a delete.** An older Vault refuses that batch (nothing breaks, but it will not open).

## What is exported
Only **completed** records, by the same conditions as the table below but without the 30 days: an order closed today is exported today. Whatever is
still being worked on stays out with all that belongs to it (history, photos, payment entries) and goes in the first export after it is completed.
The export preview shows how many records wait, and why. Name lists (customers, vendors, people) always go whole.
- A record that was already sent and is open now (reopened, or sent before this rule existed) is **taken out of the Vault** by the next batch and
  comes back once it is completed. It is never touched on this server.
- Records that a delete already moved out are not affected: the Vault keeps every one of them.

## What leaves this server, and what stays
A record leaves only together with everything that belongs to it, only when nothing happened to it for more than 30 days, and only when the
confirmed export holds it exactly as it is now, photos included:
| Leaves | Only if |
|---|---|
| an order, with its history, photos, reminders and the Payments entries made from it | Closed (or Cancelled), confirmed by the cashier where that applies, merged into Payments and approved, payment status not an open one (pending, part, credit, due, diary ...) |
| a VT Decor client's payments, expenses, items, photos, revisions, quotations and their Payments entries | the client is Completed and has paid the contract amount |
| a typed Payments entry | Approved or Rejected, no warning on it, not in a PENDING / DIARY mode |
| an expense, a complete purchase with its photos, a challan photo, a daily report, an approved or lost quotation without a client | nothing more |

**Stays:** everything else, with the reason and the number shown in the preview. New or edited records simply wait for a later round.
**Never leaves:** staff extra-work points, voided bill numbers, VT Decor fixed expenses, the newest order / payment entry / quotation (the next number
follows it), attendance and salary, logins and permissions, settings, tasks, the audit log, and every customer and reference list.

## What this server remembers (migration 064)
- `vault_moved_total`, `vault_moved_key`: row counts, checksums and money sums of what left, so each later export states the totals of old + new
  records together and the Vault can check that it still holds every one of them. The later exports never say "remove" for these rows.
- `vault_moved_money`, `vault_moved_expense`, `vault_moved_decor`: so cash in hand, bank balance, expense balances and client totals do not move.
- `vault_moved_bill`: used Challan / Invoice numbers, so they are not reported missing and cannot be used again.
- `vault_moved_ref`: if a customer, person or list value named by a moved record is later deleted or merged here, its name is kept for the Vault.

What does change here: lists, searches, charts, counts and reports over old dates no longer include what left. The Payments summary says so when a
chosen period reaches into it. An expense summary for an old period shows the moved entries inside its opening balance.

## The steps, and what stops each one
1. **Preview** (password + code). Deletes nothing. Refuses, with the reason, unless the last batch is confirmed, covered orders, money and VT Decor
   with photos, no newer batch is waiting for confirmation, and there is something to delete.
2. **Wait** the cooling-off time (default 24 h). A preview older than 7 days is void.
3. **Delete** (password + a new code + the typed phrase + a tick):
   - the same checks run again while the tables are locked, and only rows that the preview listed can go;
   - it is ONE transaction. If anything is off, or any other row count would change, **everything is rolled back**;
   - an export that happens to be running is thrown away (make it again);
   - afterwards the space is reclaimed (`VACUUM FULL`) and the stored files are removed. Files that could not be removed stay on a list and
     can be retried (`/retry-files`). The preview is single use.
4. Every step is written to the audit log with counts and ids, never data.

**After the first delete the Vault holds the only copy.** This server then refuses a "full fresh" export, an export without photos, or one without all
three groups, because those would replace that copy. Never delete a data or photos file from the Vault, and keep a backup of its disk and of the key.

## What it cannot do
- **Backups.** Database backups and storage versioning keep the old data until they expire. Purge them (or wait) for a complete removal.
- **Switch off what depends on the data.** Reports over old dates no longer include the deleted records.
- **Undo.** There is no undo here. The only copy afterwards is the encrypted export at the destination, which is why the confirmation step exists.
- It does not look at the destination. "Confirmed" is an admin's statement, backed by the validation tools, that the upload was checked.
