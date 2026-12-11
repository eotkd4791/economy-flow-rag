ALTER TABLE document_versions ADD COLUMN current_seq bigserial;
UPDATE document_versions SET current_seq = version_no;
