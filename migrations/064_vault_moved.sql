-- 064: the delete that follows an export becomes a repeating cycle (app/vault_delete.py, app/vault_finished.py). Only finished, old records
-- leave, so this server must remember a little about what left. No names, no addresses, no single amounts: running totals and
-- numbers only (the one exception is vault_moved_ref.old_row, see there).
--   vault_moved_total    per exported table: how many rows left, their combined checksum and money sums, and the column list, so a later
--                        export can still state what the other side must hold in total (old rows + new rows)
--   vault_moved_key      the ids that left, so an id can never come back as a different record unnoticed
--   vault_moved_money    per company: what the moved payment entries add to the balances on the Payments screens
--   vault_moved_expense  the same per expense account
--   vault_moved_decor    the same per VT Decor client (per stage and per month too)
--   vault_moved_bill     Challan / Invoice numbers that left: still "used", and not a gap
--   vault_moved_ref      which customers, people, modes ... the moved records name. When one of those is deleted or merged away here, its
--                        row is remembered, so the other side keeps the name. Deleting and merging work exactly as before.
--   vault_delete_row     the rows a preview listed; the delete can only ever take rows from this list

CREATE TABLE vault_moved_total (
    table_name varchar(64) PRIMARY KEY,
    row_count  bigint NOT NULL,
    digest     char(64) NOT NULL,
    sums       jsonb NOT NULL,
    columns    jsonb NOT NULL
);

CREATE TABLE vault_moved_key (
    table_name varchar(64) NOT NULL,
    row_key    text NOT NULL,
    PRIMARY KEY (table_name, row_key)
);

CREATE TABLE vault_moved_money (
    company_key integer PRIMARY KEY REFERENCES dim_company (company_key),
    up_to       date NOT NULL,
    entries     bigint NOT NULL,
    cash        numeric NOT NULL,
    bank_typed  numeric NOT NULL,   -- entries typed on the Payments screen only (its "bank balance")
    bank_all    numeric NOT NULL,   -- every entry that affects the bank (the admin overview's "bank balance")
    received    numeric NOT NULL,
    paid        numeric NOT NULL,
    cash_sales  numeric NOT NULL,
    bank_sales  numeric NOT NULL
);

CREATE TABLE vault_moved_expense (
    account_key integer PRIMARY KEY REFERENCES dim_expense_account (account_key),
    topups      numeric NOT NULL,
    spent       numeric NOT NULL
);

CREATE TABLE vault_moved_decor (
    client_key integer PRIMARY KEY REFERENCES dim_decor_client (client_key) ON DELETE CASCADE,
    paid       numeric NOT NULL,
    spent      numeric NOT NULL,
    stages     jsonb NOT NULL,
    months     jsonb NOT NULL
);

CREATE TABLE vault_moved_bill (
    doc_type   varchar(30) NOT NULL,
    order_date date NOT NULL,
    doc_no     bigint NOT NULL,
    sl_no      integer NOT NULL,
    PRIMARY KEY (doc_type, order_date, doc_no, sl_no)
);

CREATE TABLE vault_delete_row (
    plan_id    varchar(40) NOT NULL REFERENCES vault_delete_plan (plan_id) ON DELETE CASCADE,
    table_name varchar(64) NOT NULL,
    row_key    text NOT NULL,
    PRIMARY KEY (plan_id, table_name, row_key)
);

CREATE TABLE vault_moved_ref (
    table_name varchar(64) NOT NULL,
    row_key    text NOT NULL,
    old_row    jsonb,            -- filled in when the row is deleted here; never a password or any other login column
    PRIMARY KEY (table_name, row_key)
);

CREATE FUNCTION vault_keep_ref() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    gone jsonb := to_jsonb(OLD);
BEGIN
    IF TG_TABLE_NAME = 'dim_user' THEN
        gone := jsonb_build_object('user_key', gone -> 'user_key', 'username', gone -> 'username',
                                   'display_name', gone -> 'display_name', 'role', gone -> 'role');
    END IF;
    UPDATE vault_moved_ref SET old_row = gone WHERE table_name = TG_TABLE_NAME AND row_key = gone ->> TG_ARGV[0];
    RETURN OLD;
END
$$;

CREATE TRIGGER trg_vault_keep_ref BEFORE DELETE ON dim_party
FOR EACH ROW EXECUTE FUNCTION vault_keep_ref('party_key');
CREATE TRIGGER trg_vault_keep_ref BEFORE DELETE ON dim_company
FOR EACH ROW EXECUTE FUNCTION vault_keep_ref('company_key');
CREATE TRIGGER trg_vault_keep_ref BEFORE DELETE ON dim_person
FOR EACH ROW EXECUTE FUNCTION vault_keep_ref('person_key');
CREATE TRIGGER trg_vault_keep_ref BEFORE DELETE ON dim_order_channel
FOR EACH ROW EXECUTE FUNCTION vault_keep_ref('channel_key');
CREATE TRIGGER trg_vault_keep_ref BEFORE DELETE ON dim_payment_mode
FOR EACH ROW EXECUTE FUNCTION vault_keep_ref('mode_key');
CREATE TRIGGER trg_vault_keep_ref BEFORE DELETE ON dim_payment_status
FOR EACH ROW EXECUTE FUNCTION vault_keep_ref('payment_status_key');
CREATE TRIGGER trg_vault_keep_ref BEFORE DELETE ON dim_txn_type
FOR EACH ROW EXECUTE FUNCTION vault_keep_ref('txn_type_key');
CREATE TRIGGER trg_vault_keep_ref BEFORE DELETE ON dim_expense_account
FOR EACH ROW EXECUTE FUNCTION vault_keep_ref('account_key');
CREATE TRIGGER trg_vault_keep_ref BEFORE DELETE ON dim_expense_category
FOR EACH ROW EXECUTE FUNCTION vault_keep_ref('category_key');
CREATE TRIGGER trg_vault_keep_ref BEFORE DELETE ON dim_purchase_site
FOR EACH ROW EXECUTE FUNCTION vault_keep_ref('site_key');
CREATE TRIGGER trg_vault_keep_ref BEFORE DELETE ON dim_delivery_status
FOR EACH ROW EXECUTE FUNCTION vault_keep_ref('status_key');
CREATE TRIGGER trg_vault_keep_ref BEFORE DELETE ON dim_submission_type
FOR EACH ROW EXECUTE FUNCTION vault_keep_ref('submission_type_key');
CREATE TRIGGER trg_vault_keep_ref BEFORE DELETE ON dim_decor_client
FOR EACH ROW EXECUTE FUNCTION vault_keep_ref('client_key');
CREATE TRIGGER trg_vault_keep_ref BEFORE DELETE ON dim_decor_product_type
FOR EACH ROW EXECUTE FUNCTION vault_keep_ref('type_key');
CREATE TRIGGER trg_vault_keep_ref BEFORE DELETE ON dim_decor_stage
FOR EACH ROW EXECUTE FUNCTION vault_keep_ref('stage_key');
CREATE TRIGGER trg_vault_keep_ref BEFORE DELETE ON dim_user
FOR EACH ROW EXECUTE FUNCTION vault_keep_ref('user_key');
