CREATE UNIQUE INDEX IF NOT EXISTS one_unresolved_request_per_thread
ON message_requests(thread_id) WHERE status IN ('pending', 'failed');
