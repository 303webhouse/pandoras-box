-- 058: closed_positions.quantity holds a number with decimals (R-IV.1672(b)1)
--
-- MIRRORS backend/database/closed_quantity.py, which init_database() runs at boot.
-- Nothing in the app executes migrations/*.sql; this file is the reviewable copy.
--
-- The column was INTEGER, and the driver turns a float into an int for one without a word: a close
-- of 12.345 shares was stored as 12. The change runs once, while the column is still a whole-number
-- type, and rewrites a few hundred rows under a short exclusive lock. Stored values stay as they are.
--
-- Rollback cuts every fraction stored since: ALTER COLUMN quantity TYPE INTEGER USING trunc(quantity).

BEGIN;
SET LOCAL lock_timeout = '5s';
ALTER TABLE closed_positions ALTER COLUMN quantity TYPE NUMERIC USING quantity::numeric;
COMMIT;
