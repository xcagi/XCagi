-- Read-only review of an explicitly selected tenant. Bind the tenant_id parameter as an integer.
-- Code-only lines without a chart link are valid and are outside this audit.
SELECT
    entry.id AS entry_id,
    entry.status,
    line.id AS line_id,
    line.account_id,
    line.account_code AS recorded_code,
    account.code AS authoritative_code,
    CASE
        WHEN account.id IS NULL THEN 'account_unavailable_in_tenant'
        ELSE 'code_mismatch'
    END AS finding
FROM journal_entry_lines AS line
JOIN journal_entries AS entry
    ON entry.id = line.entry_id AND entry.tenant_id = line.tenant_id
LEFT JOIN chart_of_accounts AS account
    ON account.id = line.account_id AND account.tenant_id = line.tenant_id
WHERE line.tenant_id = :tenant_id
    AND line.account_id IS NOT NULL
    AND (account.id IS NULL OR line.account_code IS NULL OR line.account_code <> account.code)
ORDER BY entry.id, line.id;
