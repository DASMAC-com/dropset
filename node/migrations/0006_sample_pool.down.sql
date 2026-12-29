-- Undoes migration 6: deletes every pool sample, which the table before it
-- cannot hold, and puts back the checks that admit a book alone
-- (docs/node/records.md, "The database"). The book samples stay as they are.

DELETE FROM record_sample
WHERE shape <> 'book';

ALTER TABLE record_sample DROP CONSTRAINT whirlpool_body;
ALTER TABLE record_sample DROP CONSTRAINT pool_body;
ALTER TABLE record_sample DROP CONSTRAINT kind_known;
ALTER TABLE record_sample DROP CONSTRAINT shape_known;

ALTER TABLE record_sample ADD CONSTRAINT shape_known
CHECK (shape IN ('book'));
ALTER TABLE record_sample ADD CONSTRAINT kind_known CHECK (kind IS NULL);
