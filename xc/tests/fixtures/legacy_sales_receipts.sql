-- Payment and refund rows written by main 44ce5e6 for three synthetic sales orders.
-- Order 1 has a customer-bound payment, order 2 an unbound payment, and order 3
-- a bound payment whose historical reversal did not record the customer.

INSERT INTO customers
    (id, tenant_id, customer_name, is_credit_limited)
VALUES
    (1, 1, 'Historical bound', 0),
    (2, 1, 'Historical unbound', 0),
    (3, 1, 'Historical reversed', 0);

INSERT INTO sales_orders
    (id, tenant_id, order_no, customer_id, customer_name, state, status, invoice_status, currency, total_amount, paid_amount, payment_state)
VALUES
    (1, 1, 'HIST-bound', 1, 'Historical bound', 'confirmed', 'confirmed', 'not_invoiced', 'CNY', 1000, 100, 'partial'),
    (2, 1, 'HIST-unbound', 2, 'Historical unbound', 'confirmed', 'confirmed', 'not_invoiced', 'CNY', 1000, 100, 'partial'),
    (3, 1, 'HIST-reversed', 3, 'Historical reversed', 'confirmed', 'confirmed', 'not_invoiced', 'CNY', 1000, 0, 'unpaid');

INSERT INTO journal_entries
    (id, tenant_id, entry_no, journal_date, status, reference_type, reference_id, debit_total, credit_total, is_credit_note)
VALUES
    (1, 1, 'JE20261206002558383994', '2026-12-06', 'posted', 'payment', 1, 100, 100, 0),
    (2, 1, 'JE20261206002558398813', '2026-12-06', 'posted', 'payment', 2, 100, 100, 0),
    (3, 1, 'JE20261206002558408601', '2026-12-06', 'posted', 'payment', 3, 100, 100, 0),
    (4, 1, 'JE20261206002558415614', '2026-12-06', 'posted', 'refund', 3, 100, 100, 0);

INSERT INTO journal_entry_lines
    (id, tenant_id, entry_id, account_code, account_name, debit, credit, partner_id, partner_name)
VALUES
    (1, 1, 1, '1001', '库存现金', 100, 0, NULL, NULL),
    (2, 1, 1, '1122', '应收账款', 0, 100, 1, NULL),
    (3, 1, 2, '1001', '库存现金', 100, 0, NULL, NULL),
    (4, 1, 2, '1122', '应收账款', 0, 100, NULL, NULL),
    (5, 1, 3, '1001', '库存现金', 100, 0, NULL, NULL),
    (6, 1, 3, '1122', '应收账款', 0, 100, 3, NULL),
    (7, 1, 4, '1122', '应收账款', 100, 0, NULL, NULL),
    (8, 1, 4, '1001', '库存现金', 0, 100, NULL, NULL);

INSERT INTO receivable_allocations
    (id, tenant_id, sales_order_id, journal_entry_id, line_id, amount, allocated_amount, status, reference_type, reference_id, reversed_of_id, request_key, request_fingerprint)
VALUES
    (1, 1, 1, 1, 2, 100, 100, 'partial', 'payment', 1, NULL, NULL, NULL),
    (2, 1, 2, 2, 4, 100, 100, 'partial', 'payment', 2, NULL, NULL, NULL),
    (3, 1, 3, 3, 6, 100, 100, 'refunded', 'payment', 3, NULL, NULL, NULL),
    (4, 1, 3, 4, 7, 100, 100, 'refunded', 'reversal', 3, 3, NULL, NULL);
