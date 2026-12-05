-- Stage 2: Seed one demo user per role (bcrypt passwords, demo-only) and Parent-Teen family link
INSERT INTO public.app_users (
    id, username, email, display_name, role, password_hash, primary_account_id,
    failed_login_attempts, locked_until, created_at
)
VALUES
    ('USR-IND', 'alex', 'alex@finsphere.demo', 'Alex Morgan (Individual)', 'individual', '$2b$10$X/lN5kO4Vk508m0FCnG2UuhFdy83YYrASnknzwGixKQXdmmCK2rYm', 'ACC-PERS-01', 0, NULL, NOW()::TEXT),
    ('USR-PARENT', 'rajesh', 'rajesh@finsphere.demo', 'Rajesh Sharma (Parent)', 'parent', '$2b$10$IVqgMFp8YqDNLu3Q8b8anezpN0OLlGxcabSiNgA7nCoIBRBjPG6P6', 'ACC-PARENT-01', 0, NULL, NOW()::TEXT),
    ('USR-TEEN', 'aarav', 'aarav@finsphere.demo', 'Aarav Sharma (Teen)', 'teen', '$2b$10$BR8bdqcrc4i7S60FNYXS4.8F.NR6AMWXr3sGJ3LasQdmW9wkpY.De', 'ACC-TEEN-01', 0, NULL, NOW()::TEXT),
    ('USR-BIZ', 'nexar', 'nexar@finsphere.demo', 'Nexar Solutions (Business Owner)', 'business_owner', '$2b$10$.cNdw1UawNQ7sTuXK2Gu.ea/7DbulWXVCAJw71UuPC9.nJ/QjRleK', 'ACC-BIZ-01', 0, NULL, NOW()::TEXT)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.family_links (
    id, parent_user_id, teen_user_id, parent_account_id, teen_account_id, created_at
)
VALUES
    ('FLINK-01', 'USR-PARENT', 'USR-TEEN', 'ACC-PARENT-01', 'ACC-TEEN-01', NOW()::TEXT)
ON CONFLICT (id) DO NOTHING;
