-- 065: removing a member / an attendance employee really removes them.
--   dim_user.deleted_at           a deleted member whose name is still needed on old records (payments, tasks, checklists ...) keeps a hidden,
--                                 signed-out row: it is in no list, its username is free again, and the history still says who did it
--   dim_user.attendance_excluded  an attendance employee deleted for good stays deleted: the member list no longer adds the person back

ALTER TABLE dim_user ADD COLUMN deleted_at timestamptz;
ALTER TABLE dim_user ADD COLUMN attendance_excluded boolean NOT NULL DEFAULT false;
