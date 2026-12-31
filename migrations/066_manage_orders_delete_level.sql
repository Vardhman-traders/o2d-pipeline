-- 066: "Manage orders" becomes two levels: Manage (add, edit, cancel) and Manage + delete (also deletes orders and their photos for good).
-- Deleting is the new page "o2d_delete". Whoever holds, or is blocked from, "o2d_manage" today gets the same for it, so nobody's rights change.
-- Reuses existing tables:  page_access (by role), user_page_access (per person).

INSERT INTO page_access (page_key, role)
SELECT 'o2d_delete', role FROM page_access WHERE page_key = 'o2d_manage'
ON CONFLICT DO NOTHING;

INSERT INTO user_page_access (user_key, page_key, allowed, view_only, set_by_user_key)
SELECT user_key, 'o2d_delete', allowed, view_only, set_by_user_key FROM user_page_access WHERE page_key = 'o2d_manage'
ON CONFLICT DO NOTHING;
