DELETE FROM issue_documents WHERE version_id IN
    (SELECT id FROM document_versions WHERE source_type = 'brokerage_pdf');
DELETE FROM document_versions WHERE source_type = 'brokerage_pdf';
DELETE FROM documents d WHERE NOT EXISTS (SELECT 1 FROM document_versions v WHERE v.document_id = d.id);
DROP TABLE legacy_document_links;
DROP TABLE report_chunks;
DROP TABLE reports;
ALTER TABLE document_versions DROP CONSTRAINT document_versions_source_type_check;
ALTER TABLE document_versions ADD CONSTRAINT document_versions_source_type_check CHECK (source_type IN
    ('dart', 'edgar', 'ecos', 'fred', 'central_bank', 'manual_html'));
