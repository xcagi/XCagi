-- Match the existing Python catalog_items.compliance_status column for Java-first installations.
-- Preserve all existing values, IDs, purchases and entitlements.
ALTER TABLE catalog_items ADD COLUMN IF NOT EXISTS compliance_status VARCHAR(32) DEFAULT 'approved';
